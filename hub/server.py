"""CodePug Homelab Control hub. Python standard library only."""
import base64
import hashlib
import hmac
import http.cookies
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

DATA_PATH = Path(os.getenv('DB_PATH', '/data/homelab.sqlite3'))
STATIC = Path(__file__).resolve().parent / 'static'
PASSWORD_HASH = os.getenv('ADMIN_PASSWORD_HASH', '')
MCP_KEY = os.getenv('MCP_BRIDGE_KEY', '')
TOKEN_MAP = json.loads(os.getenv('NODE_TOKENS_JSON', '{}'))
PORT = int(os.getenv('PORT', '8780'))
NODE_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$')
CONTAINER_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')
ACTIONS = ('disk_diagnosis','cleanup_apt_cache','cleanup_lidarr_cache','start_container', 'stop_container', 'mount_recovery', 'schedule_shutdown', 'snapshot', 'apt_simulate', 'apt_refresh', 'apt_upgrade', 'restart_container', 'docker_logs', 'docker_image_check', 'docker_update', 'service_status', 'service_restart', 'network_diagnosis', 'schedule_reboot', 'maintenance_backup')
MCP_TOOLS = ['homelab_overview','homelab_activity','homelab_request_maintenance','homelab_node_details','homelab_docker_list','homelab_update_details','homelab_docker_logs','homelab_health_check','homelab_report_check','homelab_capabilities']
from .release_protocol import parse_target, version_tuple
VERSION = '1.4.0'
RELEASE_NODES = ('EB-UBU-MEDIA','EB-UBU-ARR','EB-RASP1','EB-UBU-HOME')
MCP_TOOLS += ['homelab_release_status','homelab_request_release','homelab_storage_diagnostics','homelab_request_container_power','homelab_request_mount_recovery','homelab_request_disk_diagnosis','homelab_request_cache_cleanup','homelab_network_inventory']
SESSION_LIFETIME = 8 * 3600
READ_ACTIONS = frozenset(('snapshot','disk_diagnosis','apt_simulate','service_status','network_diagnosis','docker_logs','docker_image_check'))
STANDARD_ACTIONS = READ_ACTIONS | {'start_container','stop_container','restart_container','mount_recovery','cleanup_apt_cache','cleanup_lidarr_cache'}
EXTENDED_ACTIONS = STANDARD_ACTIONS | {'apt_refresh','apt_upgrade','docker_update','schedule_reboot'}
PROFILES = {'read':READ_ACTIONS,'standard':STANDARD_ACTIONS,'extended':EXTENDED_ACTIONS}
MCP_TOOLS += ['homelab_request_plan']


def now():
    return int(time.time())


def db_connect():
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATA_PATH, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('PRAGMA busy_timeout=15000')
    return conn


@contextmanager
def db():
    con = db_connect()
    try:
        yield con
    finally:
        con.close()


def init_db():
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS node_profiles (
            node TEXT PRIMARY KEY, profile TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS maintenance_plans (
            id TEXT PRIMARY KEY, node TEXT NOT NULL, reason TEXT NOT NULL,
            status TEXT NOT NULL, created_at INTEGER NOT NULL, approved_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS maintenance_steps (
            plan_id TEXT NOT NULL, position INTEGER NOT NULL, job_id TEXT NOT NULL UNIQUE,
            PRIMARY KEY(plan_id,position)
        );
        CREATE TABLE IF NOT EXISTS profile_jobs (job_id TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS devices (
            id TEXT PRIMARY KEY, label TEXT NOT NULL, ip TEXT NOT NULL DEFAULT '',
            mac TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'unknown',
            candidate INTEGER NOT NULL DEFAULT 0, ignored INTEGER NOT NULL DEFAULT 0,
            seen_at INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL DEFAULT 'manual'
        );
        CREATE UNIQUE INDEX IF NOT EXISTS devices_mac ON devices(mac) WHERE mac!='';
        CREATE TABLE IF NOT EXISTS device_agents (
            node TEXT PRIMARY KEY, device_id TEXT NOT NULL REFERENCES devices(id),
            role TEXT NOT NULL DEFAULT 'linux'
        );
        CREATE TABLE IF NOT EXISTS enrolled_agents (
            name TEXT PRIMARY KEY, token_hash TEXT NOT NULL, created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS nodes (
            name TEXT PRIMARY KEY, seen_at INTEGER NOT NULL, snapshot TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, node TEXT NOT NULL, action TEXT NOT NULL,
            target TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
            created_by TEXT NOT NULL, status TEXT NOT NULL, created_at INTEGER NOT NULL,
            approved_at INTEGER, started_at INTEGER, finished_at INTEGER,
            result TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
            node TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL, detail TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rollouts (
            id TEXT PRIMARY KEY, target TEXT NOT NULL, status TEXT NOT NULL,
            created_at INTEGER NOT NULL, approved_at INTEGER, reason TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS rollout_steps (
            rollout_id TEXT NOT NULL, position INTEGER NOT NULL, job_id TEXT NOT NULL UNIQUE,
            PRIMARY KEY(rollout_id,position)
        );
        CREATE TABLE IF NOT EXISTS sessions (
            session_hash TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires_at INTEGER NOT NULL
        );
        ''')


def event(c, node, kind, detail):
    c.execute('INSERT INTO events(at,node,kind,detail) VALUES(?,?,?,?)',
              (now(), node, kind, str(detail)[:600]))


def registered_names():
    with db() as c:
        return set(TOKEN_MAP) | {r['name'] for r in c.execute('SELECT name FROM enrolled_agents')}


def network_devices():
    with db() as c:
        result=[]
        for r in c.execute('SELECT * FROM devices ORDER BY ignored,label'):
            d=dict(r)
            d['agents']=[dict(a) for a in c.execute('SELECT node,role FROM device_agents WHERE device_id=?',(d['id'],))]
            result.append(d)
        return result


def ensure_legacy_devices():
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        for node in TOKEN_MAP:
            if not c.execute('SELECT 1 FROM device_agents WHERE node=?',(node,)).fetchone():
                ident=secrets.token_hex(12)
                c.execute('INSERT INTO devices(id,label,kind,candidate,source) VALUES(?,?,?,?,?)',(ident,node,'linux',1,'registration'))
                c.execute('INSERT INTO device_agents(node,device_id) VALUES(?,?)',(node,ident))
        c.commit()


def ingest_neighbors(c, observations):
    # Discovery is inventory only, never automatic enrollment or authorization.
    if not isinstance(observations,list): return
    for item in observations[:256]:
        if not isinstance(item,dict): continue
        try: ip=ipaddress.IPv4Address(str(item.get('ip','')))
        except ValueError: continue
        if ip not in ipaddress.IPv4Network('192.168.2.0/24') or ip in (ipaddress.IPv4Address('192.168.2.0'),ipaddress.IPv4Address('192.168.2.255')): continue
        mac=str(item.get('mac','')).lower()
        if not re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}',mac) or mac=='00:00:00:00:00:00' or int(mac[:2],16)&1: continue
        c.execute("""INSERT INTO devices(id,label,ip,mac,seen_at,source) VALUES(?,?,?,?,?,'neighbor')
                     ON CONFLICT(mac) WHERE mac!='' DO UPDATE SET ip=excluded.ip,seen_at=excluded.seen_at""",
                  (secrets.token_hex(12),str(ip),str(ip),mac,now()))


def validate_action(node, action, target):
    if node not in registered_names():
        raise ValueError('Onbekende server')
    if action not in ACTIONS:
        raise ValueError('Actie niet toegestaan')
    if action in ('start_container', 'stop_container', 'restart_container', 'docker_logs', 'docker_image_check', 'docker_update', 'service_status', 'service_restart'):
        if not CONTAINER_RE.fullmatch(target):
            raise ValueError('Geef een geldige containernaam op')
    elif action in ('schedule_reboot', 'schedule_shutdown'):
        if not re.fullmatch(r'[0-9]{1,3}', target) or not 5 <= int(target) <= 120:
            raise ValueError('Herstartvertraging: 5-120 minuten')
    elif target:
        raise ValueError('Deze actie heeft geen doelparameter')


def profile_for(c,node):
    r=c.execute('SELECT profile FROM node_profiles WHERE node=?',(node,)).fetchone()
    return r['profile'] if r and r['profile'] in PROFILES else 'read'


def job_status(jid):
    with db() as c:
        return c.execute('SELECT status FROM jobs WHERE id=?',(jid,)).fetchone()['status']


def request_job(node, action, target, reason, actor):
    validate_action(node, action, target)
    job_id = secrets.token_hex(12)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        profile=profile_for(c,node)
        status='approved' if action in PROFILES[profile] else 'pending'
        if profile=='read' and action not in READ_ACTIONS: raise ValueError('Serverprofiel staat geen wijzigingen toe')
        c.execute('INSERT INTO jobs(id,node,action,target,reason,created_by,status,created_at,approved_at) VALUES(?,?,?,?,?,?,?,?,?)', (job_id,node,action,target,str(reason)[:300],actor,status,now(),now() if status=='approved' else None))
        if status=='approved': c.execute('INSERT INTO profile_jobs VALUES(?)',(job_id,))
        event(c, node, 'requested', f'{action} {target} ({actor}; {status})')
        c.commit()
    return job_id



def request_plan(node,steps,reason):
    if not isinstance(steps,list) or not 1<=len(steps)<=12: raise ValueError('Plan: 1-12 stappen')
    clean=[]
    for step in steps:
        if not isinstance(step,dict): raise ValueError('Ongeldige stap')
        action=str(step.get('action',''));target=str(step.get('target',''))
        validate_action(node,action,target);clean.append((action,target))
    ident=secrets.token_hex(12)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        if profile_for(c,node)=='read' and any(a not in READ_ACTIONS for a,t in clean): raise ValueError('Serverprofiel staat geen wijzigingen toe')
        c.execute('INSERT INTO maintenance_plans VALUES(?,?,?,?,?,?)',(ident,node,str(reason)[:300],'pending',now(),None))
        for pos,(action,target) in enumerate(clean):
            jid=secrets.token_hex(12)
            c.execute('INSERT INTO jobs(id,node,action,target,reason,created_by,status,created_at) VALUES(?,?,?,?,?,?,?,?)',(jid,node,action,target,str(reason)[:300],'maintenance-plan','plan_waiting',now()))
            c.execute('INSERT INTO maintenance_steps VALUES(?,?,?)',(ident,pos,jid))
        event(c,node,'plan_requested',ident);c.commit()
    return ident


def decide_plan(ident,choice):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        r=c.execute("SELECT * FROM maintenance_plans WHERE id=? AND status='pending'",(ident,)).fetchone()
        if not r: raise ValueError('Geen openstaand plan')
        if choice=='approve':
            if active_rollout(c): raise ValueError('Release loopt')
            if c.execute("SELECT 1 FROM maintenance_plans WHERE node=? AND status='running'",(r['node'],)).fetchone(): raise ValueError('Er loopt al een onderhoudsplan op deze server')
            if profile_for(c,r['node'])=='read' and c.execute("SELECT 1 FROM jobs JOIN maintenance_steps ON jobs.id=maintenance_steps.job_id WHERE plan_id=? AND action NOT IN ("+','.join('?' for _ in READ_ACTIONS)+")",(ident,*READ_ACTIONS)).fetchone(): raise ValueError('Serverprofiel staat geen wijzigingen toe')
            c.execute("UPDATE maintenance_plans SET status='running',approved_at=? WHERE id=?",(now(),ident))
            c.execute("UPDATE jobs SET status='approved',approved_at=? WHERE id=(SELECT job_id FROM maintenance_steps WHERE plan_id=? AND position=0)",(now(),ident))
        else:
            c.execute("UPDATE maintenance_plans SET status='denied' WHERE id=?",(ident,))
            c.execute("UPDATE jobs SET status='denied' WHERE id IN (SELECT job_id FROM maintenance_steps WHERE plan_id=?)",(ident,))
        event(c,r['node'],'plan_'+choice,ident);c.commit()


def finish_plan_step(c,jid,ok):
    step=c.execute('SELECT * FROM maintenance_steps WHERE job_id=?',(jid,)).fetchone()
    if not step: return
    ident=step['plan_id']
    if not ok:
        c.execute("UPDATE jobs SET status='cancelled' WHERE status='plan_waiting' AND id IN (SELECT job_id FROM maintenance_steps WHERE plan_id=?)",(ident,))
        c.execute("UPDATE maintenance_plans SET status='failed' WHERE id=?",(ident,))
        return
    nxt=c.execute('SELECT job_id FROM maintenance_steps WHERE plan_id=? AND position=?',(ident,step['position']+1)).fetchone()
    if nxt:
        c.execute("UPDATE jobs SET status='approved',approved_at=? WHERE id=? AND status='plan_waiting'",(now(),nxt['job_id']))
    else: c.execute("UPDATE maintenance_plans SET status='completed' WHERE id=?",(ident,))


def plans_state(c):
    result=[]
    for row in c.execute('SELECT * FROM maintenance_plans ORDER BY created_at DESC LIMIT 30'):
        p=dict(row);p['steps']=[dict(x) for x in c.execute('SELECT jobs.* FROM jobs JOIN maintenance_steps ON jobs.id=maintenance_steps.job_id WHERE plan_id=? ORDER BY position',(p['id'],))]
        result.append(p)
    return result


def active_rollout(c):
    return c.execute("SELECT id FROM rollouts WHERE status IN ('running','stopping')").fetchone()


def expire_rollouts(c):
    # An expired, unclaimed step may be cancelled; never assume a running worker stopped.
    for r in c.execute("SELECT id FROM rollouts WHERE status='running' AND approved_at<=?",(now()-7200,)).fetchall():
        rid=r['id']
        if c.execute("SELECT 1 FROM jobs WHERE status='running' AND id IN (SELECT job_id FROM rollout_steps WHERE rollout_id=?)",(rid,)).fetchone(): continue
        c.execute("UPDATE jobs SET status='cancelled' WHERE status IN ('approved','release_waiting') AND id IN (SELECT job_id FROM rollout_steps WHERE rollout_id=?)",(rid,))
        c.execute("UPDATE rollouts SET status='failed' WHERE id=?",(rid,));event(c,'','release_expired',rid)


def stop_rollout(rid):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        r=c.execute("SELECT id FROM rollouts WHERE id=? AND status='running'",(rid,)).fetchone()
        if not r: raise ValueError('Geen actieve uitrol')
        c.execute("UPDATE jobs SET status='cancelled' WHERE status IN ('release_waiting','approved') AND id IN (SELECT job_id FROM rollout_steps WHERE rollout_id=?)",(rid,))
        running=c.execute("SELECT 1 FROM jobs WHERE status='running' AND id IN (SELECT job_id FROM rollout_steps WHERE rollout_id=?)",(rid,)).fetchone()
        c.execute('UPDATE rollouts SET status=? WHERE id=?',('stopping' if running else 'cancelled',rid))
        event(c,'','release_stop',rid+'; lopende stap wordt niet onderbroken');c.commit()


def release_preflight(c, target):
    v,_=parse_target(target)
    if os.getenv('COOKIE_SECURE','false').lower()!='true': raise ValueError('Release vereist HTTPS-dashboard met COOKIE_SECURE=true')
    expire_rollouts(c)
    if set(TOKEN_MAP)!=set(RELEASE_NODES): raise ValueError('Precies de vier bekende servers vereist')
    if active_rollout(c) or c.execute("SELECT 1 FROM jobs WHERE status IN ('approved','running')").fetchone(): raise ValueError('Eerst lopend/goedgekeurd onderhoud afronden')
    if version_tuple(v)<=version_tuple(VERSION): raise ValueError('Release moet nieuwer zijn dan de hub')
    for n in RELEASE_NODES:
        r=c.execute('SELECT seen_at,snapshot FROM nodes WHERE name=?',(n,)).fetchone()
        if not r or now()-r['seen_at']>180: raise ValueError(n+': offline of verouderde heartbeat')
        snap=json.loads(r['snapshot'])
        if snap.get('updater_ready') is not True: raise ValueError(n+': updater niet gereed')
        if version_tuple(v)<=version_tuple(snap.get('agent_version','')): raise ValueError(n+': geen hogere versie')


def request_rollout(target,reason):
    with db() as c:
        c.execute('BEGIN IMMEDIATE'); release_preflight(c,target)
        if c.execute("SELECT 1 FROM rollouts WHERE status='pending'").fetchone(): raise ValueError('Er wacht al een releasevoorstel')
        rid=secrets.token_hex(12)
        c.execute('INSERT INTO rollouts VALUES(?,?,?,?,?,?)',(rid,target,'pending',now(),None,str(reason)[:300]))
        for pos,(node,action) in enumerate([(n,'release_agent') for n in RELEASE_NODES]+[('EB-UBU-HOME','release_hub')]):
            jid=secrets.token_hex(12)
            c.execute('INSERT INTO jobs(id,node,action,target,reason,created_by,status,created_at) VALUES(?,?,?,?,?,?,?,?)',(jid,node,action,target,'Release '+rid,'release-plan','release_waiting',now()))
            c.execute('INSERT INTO rollout_steps VALUES(?,?,?)',(rid,pos,jid))
        event(c,'','release_requested',rid+' '+target);c.commit()
        return rid


def decide_rollout(rid,choice):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        r=c.execute("SELECT * FROM rollouts WHERE id=? AND status='pending'",(rid,)).fetchone()
        if not r: raise ValueError('Geen openstaand releasevoorstel')
        if choice=='approve':
            release_preflight(c,r['target'])
            c.execute("UPDATE rollouts SET status='running',approved_at=? WHERE id=?",(now(),rid))
            c.execute("UPDATE jobs SET status='approved',approved_at=? WHERE id=(SELECT job_id FROM rollout_steps WHERE rollout_id=? AND position=0)",(now(),rid))
        else:
            c.execute("UPDATE rollouts SET status='denied' WHERE id=?",(rid,))
            c.execute("UPDATE jobs SET status='denied' WHERE id IN (SELECT job_id FROM rollout_steps WHERE rollout_id=?)",(rid,))
        event(c,'','release_'+choice,rid+' '+r['target']);c.commit()


def finish_release_step(c,jid,ok):
    step=c.execute('SELECT * FROM rollout_steps WHERE job_id=?',(jid,)).fetchone()
    if not step: return
    rid=step['rollout_id']; r=c.execute('SELECT * FROM rollouts WHERE id=?',(rid,)).fetchone()
    if r['status']=='stopping':
        c.execute("UPDATE rollouts SET status='cancelled' WHERE id=?",(rid,));event(c,'','release_cancelled',rid);return
    if r['status']!='running': return
    nxt=c.execute('SELECT job_id FROM rollout_steps WHERE rollout_id=? AND position=?',(rid,step['position']+1)).fetchone()
    if ok and nxt and now()-r['approved_at']<7200:
        c.execute("UPDATE jobs SET status='approved',approved_at=? WHERE id=? AND status='release_waiting'",(now(),nxt['job_id']))
    else:
        status='completed' if ok and not nxt else 'failed'
        c.execute('UPDATE rollouts SET status=? WHERE id=?',(status,rid))
        c.execute("UPDATE jobs SET status='cancelled' WHERE status='release_waiting' AND id IN (SELECT job_id FROM rollout_steps WHERE rollout_id=?)",(rid,))
        event(c,'','release_'+status,rid)


def rollout_state(c):
    plans=[]
    for r in c.execute('SELECT * FROM rollouts ORDER BY created_at DESC LIMIT 20'):
        d=dict(r);d['steps']=[dict(j) for j in c.execute('SELECT j.id,j.node,j.action,j.status,j.result FROM rollout_steps s JOIN jobs j ON s.job_id=j.id WHERE s.rollout_id=? ORDER BY s.position',(r['id'],))];plans.append(d)
    return plans


def view_state():
    with db() as c:
        c.execute('BEGIN IMMEDIATE');expire_rollouts(c);c.commit()
        nodes = {r['name']: {**json.loads(r['snapshot']), 'last_seen': r['seen_at']}
                 for r in c.execute('SELECT * FROM nodes')}
        for name in registered_names():
            nodes.setdefault(name, {'hostname': name, 'last_seen': 0, 'offline': True})
        jobs = [dict(r) for r in c.execute('SELECT * FROM jobs ORDER BY created_at DESC LIMIT 60')]
        events = [dict(r) for r in c.execute('SELECT * FROM events ORDER BY id DESC LIMIT 80')]
        rollouts = rollout_state(c)
        plans = plans_state(c)
        profiles = {name:profile_for(c,name) for name in nodes}
    for n in nodes.values():
        n['offline'] = now() - n['last_seen'] > 180
    ensure_legacy_devices()
    return {'generated_at': now(), 'devices':network_devices(), 'nodes': nodes, 'jobs': jobs, 'events': events,
            'rollouts':rollouts, 'plans':plans, 'profiles':profiles, 'actions': list(ACTIONS), 'version':VERSION, 'mcp_tools': MCP_TOOLS}


def verify_password(candidate):
    try:
        scheme, salt_hex, digest_hex = PASSWORD_HASH.split('$', 2)
        if scheme != 'pbkdf2_sha256':
            return False
        digest = hashlib.pbkdf2_hmac('sha256', candidate.encode(), bytes.fromhex(salt_hex), 600000)
        return hmac.compare_digest(digest, bytes.fromhex(digest_hex))
    except (ValueError, TypeError):
        return False


class HubHandler(BaseHTTPRequestHandler):
    server_version = 'CodePug-Hub/'+VERSION
    failed_logins = {}

    def log_message(self, fmt, *args):
        print('%s %s' % (self.address_string(), fmt % args), flush=True)

    def headers_secure(self, content_type='application/json; charset=utf-8'):
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")

    def send_json(self, value, code=200, extra=None):
        body = json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode()
        self.send_response(code)
        self.headers_secure()
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_static(self, filename, kind):
        data = (STATIC / filename).read_bytes()
        self.send_response(200)
        self.headers_secure(kind)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body_json(self):
        n = int(self.headers.get('Content-Length', '0'))
        if n < 2 or n > 2000000:
            raise ValueError('Ongeldige berichtgrootte')
        raw = self.rfile.read(n)
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError('JSON object vereist')
        return payload

    def session(self):
        cookies = http.cookies.SimpleCookie()
        try:
            cookies.load(self.headers.get('Cookie', ''))
            sid = cookies['cp_sid'].value if 'cp_sid' in cookies else ''
        except http.cookies.CookieError:
            return None
        if not sid or len(sid) != 64:
            return None
        with db() as c:
            row = c.execute('SELECT csrf,expires_at FROM sessions WHERE session_hash=?',
                            (hashlib.sha256(sid.encode()).hexdigest(),)).fetchone()
        return {'sid': sid, 'csrf': row['csrf']} if row and row['expires_at'] > now() else None

    def agent_node(self):
        node = self.headers.get('X-Node', '')
        auth = self.headers.get('Authorization', '')
        token = TOKEN_MAP.get(node, '')
        if not auth.startswith('Bearer ') or len(auth)>256:
            return None
        if token:
            return node if hmac.compare_digest(auth[7:], token) else None
        with db() as c:
            row=c.execute('SELECT token_hash FROM enrolled_agents WHERE name=?',(node,)).fetchone()
        digest=hashlib.sha256(auth[7:].encode()).hexdigest()
        return node if row and hmac.compare_digest(row['token_hash'],digest) else None

    def is_mcp(self):
        key = self.headers.get('X-MCP-Key', '')
        return bool(MCP_KEY and hmac.compare_digest(key, MCP_KEY))

    def protected_post(self):
        session = self.session()
        if not session:
            self.send_json({'error': 'Niet ingelogd'}, 401)
            return False
        if not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), session['csrf']):
            self.send_json({'error': 'CSRF-controle mislukt'}, 403)
            return False
        return True

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/healthz':
            return self.send_json({'ok': True, 'service': 'codepug-homelab-control', 'version':VERSION})
        if path == '/':
            return self.send_static('index.html', 'text/html; charset=utf-8')
        if path == '/style.css':
            return self.send_static('style.css', 'text/css; charset=utf-8')
        if path == '/app.js':
            return self.send_static('app.js', 'text/javascript; charset=utf-8')
        if path.startswith('/api/mcp/'):
            if not self.is_mcp():
                return self.send_json({'error': 'Geen toegang'}, 403)
            if path == '/api/mcp/status':
                with db() as c:
                    event(c, '', 'mcp_check', 'Serveroverzicht opgevraagd via MCP')
                return self.send_json(view_state())
            if path == '/api/mcp/releases':
                with db() as c: return self.send_json({'rollouts':rollout_state(c)})
            if path == '/api/mcp/events':
                return self.send_json({'events': view_state()['events']})
            return self.send_json({'error': 'Niet gevonden'}, 404)
        if path == '/api/auth':
            session = self.session()
            return self.send_json({'authenticated': bool(session), 'csrf': session['csrf'] if session else ''})
        if path == '/api/dashboard':
            if not self.session():
                return self.send_json({'error': 'Niet ingelogd'}, 401)
            return self.send_json(view_state())
        if path == '/api/agent/next':
            node = self.agent_node()
            if not node:
                return self.send_json({'error': 'Agent geweigerd'}, 403)
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                # At most one executing job per node; during rollout only release steps.
                expire_rollouts(c)
                r=None
                if not c.execute("SELECT 1 FROM jobs WHERE node=? AND status='running'",(node,)).fetchone():
                    q="SELECT * FROM jobs WHERE node=? AND status='approved'"
                    if active_rollout(c): q+=" AND action IN ('release_agent','release_hub')"
                    elif c.execute("SELECT 1 FROM maintenance_plans WHERE node=? AND status='running'",(node,)).fetchone(): q+=" AND id IN (SELECT job_id FROM maintenance_steps JOIN maintenance_plans ON maintenance_steps.plan_id=maintenance_plans.id WHERE maintenance_plans.status='running')"
                    r=c.execute(q+' ORDER BY created_at LIMIT 1',(node,)).fetchone()
                    if r and r['action'].startswith('release_'):
                        plan=c.execute('SELECT r.* FROM rollouts r JOIN rollout_steps s ON s.rollout_id=r.id WHERE s.job_id=?',(r['id'],)).fetchone()
                        if not plan or plan['status']!='running' or now()-plan['approved_at']>=7200:
                            c.execute("UPDATE jobs SET status='failed',finished_at=? WHERE id=?",(now(),r['id']));finish_release_step(c,r['id'],False);r=None
                if r and not r['action'].startswith('release_'):
                    profile=profile_for(c,node)
                    automatic=c.execute('SELECT 1 FROM profile_jobs WHERE job_id=?',(r['id'],)).fetchone()
                    if (profile=='read' and r['action'] not in READ_ACTIONS) or (automatic and r['action'] not in PROFILES[profile]):
                        c.execute("UPDATE jobs SET status='cancelled',finished_at=? WHERE id=?",(now(),r['id']))
                        finish_plan_step(c,r['id'],False);r=None
                if r:
                    c.execute('UPDATE jobs SET status=?, started_at=? WHERE id=? AND status=?',
                              ('running', now(), r['id'], 'approved'))
                    event(c, node, 'started', r['action'] + ' ' + r['target'])
                c.commit()
            return self.send_json({'job': {'id': r['id'], 'node': r['node'], 'action': r['action'],
                                           'target': r['target']} if r else None})
        return self.send_json({'error': 'Niet gevonden'}, 404)

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            value = self.body_json()
        except (ValueError, json.JSONDecodeError) as e:
            return self.send_json({'error': str(e)}, 400)
        if path == '/api/login':
            ip = self.client_address[0]
            count, start = self.failed_logins.get(ip, (0, now()))
            if now() - start > 300:
                count, start = 0, now()
            if count >= 6:
                return self.send_json({'error': 'Te veel pogingen; probeer later opnieuw'}, 429)
            if not verify_password(str(value.get('password', ''))):
                self.failed_logins[ip] = (count+1, start)
                return self.send_json({'error': 'Onjuist wachtwoord'}, 401)
            self.failed_logins.pop(ip, None)
            sid = secrets.token_hex(32)
            csrf = secrets.token_hex(20)
            with db() as c:
                c.execute('DELETE FROM sessions WHERE expires_at < ?', (now(),))
                c.execute('INSERT INTO sessions VALUES(?,?,?)',
                          (hashlib.sha256(sid.encode()).hexdigest(), csrf, now()+SESSION_LIFETIME))
                event(c, '', 'login', 'Dashboardaanmelding')
            secure = '; Secure' if os.getenv('COOKIE_SECURE', 'false').lower() == 'true' else ''
            return self.send_json({'ok': True, 'csrf': csrf}, extra={
                'Set-Cookie': 'cp_sid='+sid+'; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800'+secure})
        if path.startswith('/api/agent/'):
            node = self.agent_node()
            if not node or node != value.get('node'):
                return self.send_json({'error': 'Agent geweigerd'}, 403)
            if path == '/api/agent/heartbeat':
                snap = value.get('snapshot', {})
                if not isinstance(snap, dict):
                    return self.send_json({'error': 'Snapshot ongeldig'}, 400)
                serial = json.dumps(snap, ensure_ascii=False)
                if len(serial) > 450000:
                    return self.send_json({'error': 'Snapshot te groot'}, 400)
                with db() as c:
                    first = c.execute('SELECT 1 FROM nodes WHERE name=?', (node,)).fetchone() is None
                    c.execute('INSERT INTO nodes(name,seen_at,snapshot) VALUES(?,?,?) '
                              'ON CONFLICT(name) DO UPDATE SET seen_at=excluded.seen_at,snapshot=excluded.snapshot',
                              (node, now(), serial))
                    if node=='EB-UBU-HOME':
                        ingest_neighbors(c,snap.get('network_neighbors',[]))
                    if first:
                        event(c, node, 'connected', 'Agent voor het eerst gezien')
                return self.send_json({'ok': True})
            if path == '/api/agent/result':
                job_id = str(value.get('id', ''))
                payload = value.get('result', {})
                if not isinstance(payload, dict):
                    return self.send_json({'error': 'Ongeldig resultaat'}, 400)
                result = json.dumps(payload, ensure_ascii=False)
                if len(result) > 450000:
                    return self.send_json({'error': 'Resultaat te groot'}, 400)
                status = 'completed' if bool(value.get('ok')) else 'failed'
                with db() as c:
                    c.execute('BEGIN IMMEDIATE')
                    updated = c.execute('UPDATE jobs SET status=?,result=?,finished_at=? '
                                        'WHERE id=? AND node=? AND status=?',
                                        (status, result, now(), job_id, node, 'running')).rowcount
                    if updated:
                        event(c, node, status, str(value.get('result', {}).get('summary', ''))[:300])
                        finish_release_step(c,job_id,status=='completed')
                        finish_plan_step(c,job_id,status=='completed')
                    c.commit()
                return self.send_json({'ok': bool(updated)}, 200 if updated else 409)
            return self.send_json({'error': 'Niet gevonden'}, 404)
        if path == '/api/mcp/release-request':
            if not self.is_mcp(): return self.send_json({'error':'Geen toegang'},403)
            try:
                rid=request_rollout(str(value.get('target','')),value.get('reason',''))
                return self.send_json({'id':rid,'status':'pending','note':'Dashboardgoedkeuring vereist'},201)
            except ValueError as e: return self.send_json({'error':str(e)},400)
        if path == '/api/mcp/report':
            if not self.is_mcp():
                return self.send_json({'error': 'Geen toegang'}, 403)
            report = value.get('report')
            if not isinstance(report, str) or not report.strip() or len(report) > 600:
                return self.send_json({'error': 'Rapport moet 1-600 tekens bevatten'}, 400)
            with db() as c:
                event(c, '', 'mcp_report', report)
            return self.send_json({'ok': True}, 201)
        if path == '/api/mcp/plan':
            if not self.is_mcp(): return self.send_json({'error':'Geen toegang'},403)
            try: return self.send_json({'id':request_plan(str(value.get('node','')),value.get('steps'),value.get('reason','')),'status':'pending'},201)
            except ValueError as e: return self.send_json({'error':str(e)},400)
        if path == '/api/mcp/request':
            if not self.is_mcp():
                return self.send_json({'error': 'Geen toegang'}, 403)
            try:
                job = request_job(str(value.get('node', '')), str(value.get('action', '')),
                                  str(value.get('target', '')), str(value.get('reason', '')), 'ChatGPT/MCP')
                return self.send_json({'id': job, 'status': job_status(job),
                                       'note': 'Serverprofiel bepaalt of goedkeuring nodig is'}, 201)
            except ValueError as e:
                return self.send_json({'error': str(e)}, 400)
        if not self.protected_post():
            return
        if path == '/api/profiles':
            node=str(value.get('node','')); profile=str(value.get('profile',''))
            if node not in registered_names() or profile not in PROFILES: return self.send_json({'error':'Ongeldig profiel'},400)
            with db() as c:
                c.execute('INSERT INTO node_profiles VALUES(?,?) ON CONFLICT(node) DO UPDATE SET profile=excluded.profile',(node,profile))
                event(c,node,'profile_changed',profile)
            return self.send_json({'ok':True})
        pm=re.fullmatch(r'/api/plans/([0-9a-f]{24})/(approve|deny)',path)
        if pm:
            try: decide_plan(*pm.groups());return self.send_json({'ok':True})
            except ValueError as e: return self.send_json({'error':str(e)},409)
        if path == '/api/devices/update':
            ident=str(value.get('id',''))
            label=str(value.get('label','')).strip()
            kind=str(value.get('kind','unknown'))
            if not re.fullmatch(r'[0-9a-f]{24}',ident) or not 1<=len(label)<=100 or kind not in ('unknown','linux','nas','router','switch','windows','other'):
                return self.send_json({'error':'Ongeldig apparaat'},400)
            if type(value.get('candidate')) is not bool or type(value.get('ignored')) is not bool:
                return self.send_json({'error':'Ongeldige selectie'},400)
            with db() as c:
                changed=c.execute('UPDATE devices SET label=?,kind=?,candidate=?,ignored=? WHERE id=?',(label,kind,int(value['candidate']),int(value['ignored']),ident)).rowcount
                if changed: event(c,'','device_update',ident)
            return self.send_json({'ok':bool(changed)},200 if changed else 404)
        if path == '/api/devices/link':
            node=str(value.get('node','')); ident=str(value.get('id','')); role=str(value.get('role','linux'))
            if node not in registered_names() or role not in ('linux','nas','monitor','service'):
                return self.send_json({'error':'Ongeldige agent of rol'},400)
            with db() as c:
                if not c.execute('SELECT 1 FROM devices WHERE id=?',(ident,)).fetchone():
                    return self.send_json({'error':'Onbekend apparaat'},404)
                c.execute('INSERT INTO device_agents(node,device_id,role) VALUES(?,?,?) ON CONFLICT(node) DO UPDATE SET device_id=excluded.device_id,role=excluded.role',(node,ident,role))
                event(c,node,'device_link',ident)
            return self.send_json({'ok':True})
        if path == '/api/enroll':
            if os.getenv('COOKIE_SECURE','false').lower()!='true':
                return self.send_json({'error':'Agentregistratie vereist HTTPS met COOKIE_SECURE=true'},400)
            name=str(value.get('node',''))
            if not NODE_RE.fullmatch(name) or name in TOKEN_MAP:
                return self.send_json({'error':'Ongeldige of bestaande servernaam'},400)
            token=secrets.token_urlsafe(36)
            try:
                with db() as c:
                    c.execute('BEGIN IMMEDIATE')
                    c.execute('INSERT INTO enrolled_agents VALUES(?,?,?)',(name,hashlib.sha256(token.encode()).hexdigest(),now()))
                    ident=str(value.get('device_id',''))
                    role=str(value.get('role','linux'))
                    if role not in ('linux','nas','monitor','service'): role='linux'
                    if not ident or not c.execute('SELECT 1 FROM devices WHERE id=?',(ident,)).fetchone():
                        ident=secrets.token_hex(12)
                        c.execute('INSERT INTO devices(id,label,kind,candidate,source) VALUES(?,?,?,?,?)',(ident,name,'linux',1,'registration'))
                    c.execute('INSERT INTO device_agents(node,device_id,role) VALUES(?,?,?)',(name,ident,role))
                    event(c,name,'enroll','Agentregistratie aangemaakt')
                    c.commit()
            except sqlite3.IntegrityError:
                return self.send_json({'error':'Server bestaat al'},409)
            return self.send_json({'node':name,'token':token},201)
        if path == '/api/releases':
            try: return self.send_json({'id':request_rollout(str(value.get('target','')),value.get('reason',''))},201)
            except ValueError as e: return self.send_json({'error':str(e)},400)
        release_match=re.fullmatch(r'/api/releases/([0-9a-f]{24})/(approve|deny|stop)',path)
        if release_match:
            try:
                rid,choice=release_match.groups()
                if choice=='stop': stop_rollout(rid)
                else: decide_rollout(rid,choice)
                return self.send_json({'ok':True})
            except ValueError as e: return self.send_json({'error':str(e)},409)
        if path == '/api/logout':
            sess = self.session()
            with db() as c:
                c.execute('DELETE FROM sessions WHERE session_hash=?',
                          (hashlib.sha256(sess['sid'].encode()).hexdigest(),))
            return self.send_json({'ok': True}, extra={
                'Set-Cookie': 'cp_sid=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'})
        if path == '/api/requests':
            try:
                job = request_job(str(value.get('node', '')), str(value.get('action', '')),
                                  str(value.get('target', '')), str(value.get('reason', '')), 'dashboard')
                return self.send_json({'id': job, 'status': job_status(job)}, 201)
            except ValueError as e:
                return self.send_json({'error': str(e)}, 400)
        m = re.fullmatch(r'/api/requests/([0-9a-f]{24})/(approve|deny)', path)
        if m:
            job_id, choice = m.groups()
            with db() as c:
                c.execute('BEGIN IMMEDIATE')
                if choice=='approve' and active_rollout(c):
                    return self.send_json({'error':'Release loopt; wacht op voltooiing'},409)
                r = c.execute('SELECT * FROM jobs WHERE id=? AND status=?', (job_id, 'pending')).fetchone()
                if r:
                    c.execute('UPDATE jobs SET status=?,approved_at=? WHERE id=?',
                              ('approved' if choice == 'approve' else 'denied', now(), job_id))
                    event(c, r['node'], choice, r['action']+' '+r['target']+' (dashboard)')
                c.commit()
            return self.send_json({'ok': bool(r)}, 200 if r else 409)
        return self.send_json({'error': 'Niet gevonden'}, 404)


def run():
    if not PASSWORD_HASH or not MCP_KEY or not TOKEN_MAP:
        raise SystemExit('Voer eerst bootstrap.py uit; .env mist vereiste waarden.')
    init_db()
    ensure_legacy_devices()
    server = ThreadingHTTPServer(('0.0.0.0', PORT), HubHandler)
    print('CodePug Homelab Control hub gestart op poort', PORT, flush=True)
    server.serve_forever()


if __name__ == '__main__':
    run()
