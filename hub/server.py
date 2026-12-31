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
import threading
from urllib.request import Request, build_opener, HTTPRedirectHandler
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
ACTIONS = ('file_copy','wake_on_lan','file_inventory','disk_diagnosis','cleanup_apt_cache','cleanup_lidarr_cache','start_container', 'stop_container', 'mount_recovery', 'schedule_shutdown', 'snapshot', 'apt_simulate', 'apt_refresh', 'apt_upgrade', 'restart_container', 'docker_logs', 'docker_health_logs', 'docker_image_check', 'docker_update', 'service_status', 'service_restart', 'network_diagnosis', 'schedule_reboot', 'maintenance_backup')
MCP_TOOLS = ['homelab_job_result','homelab_overview','homelab_activity','homelab_request_maintenance','homelab_node_details','homelab_docker_list','homelab_update_details','homelab_docker_logs','homelab_docker_health_logs','homelab_health_check','homelab_report_check','homelab_capabilities']
from .release_protocol import parse_target, version_tuple
VERSION = '1.4.1'
RELEASE_NODES = ('EB-UBU-MEDIA','EB-UBU-ARR','EB-RASP1','EB-UBU-HOME') # legacy migration order only

def release_members(c):
    host=os.getenv('HUB_AGENT_NODE','EB-UBU-HOME')
    known=set(TOKEN_MAP) | {r['name'] for r in c.execute('SELECT name FROM enrolled_agents')}
    if host not in known: raise ValueError('Configureer HUB_AGENT_NODE als geregistreerde agent')
    # Preserve legacy order where applicable; append newly registered agents before hub.
    legacy=[n for n in RELEASE_NODES if n in known and n!=host]
    return legacy+sorted(known-set(legacy)-{host})+[host],host
MCP_TOOLS += ['homelab_release_status','homelab_request_release','homelab_storage_diagnostics','homelab_request_container_power','homelab_request_mount_recovery','homelab_request_disk_diagnosis','homelab_request_cache_cleanup','homelab_network_inventory']
SESSION_LIFETIME = 8 * 3600
READ_ACTIONS = frozenset(('file_inventory','snapshot','disk_diagnosis','apt_simulate','service_status','network_diagnosis','docker_logs','docker_health_logs','docker_image_check'))
STANDARD_ACTIONS = READ_ACTIONS | {'start_container','stop_container','restart_container','mount_recovery','cleanup_apt_cache','cleanup_lidarr_cache'}
EXTENDED_ACTIONS = STANDARD_ACTIONS | {'apt_refresh','apt_upgrade','docker_update','schedule_reboot'}
PROFILES = {'read':READ_ACTIONS,'standard':STANDARD_ACTIONS,'extended':EXTENDED_ACTIONS}
MCP_TOOLS += ['homelab_request_file_copy','homelab_request_wake_on_lan','homelab_request_plan','homelab_storage_inventory','homelab_request_file_inventory']



# Embedded installer source preserves compatibility with the fixed v1.3 signed hub asset layout.
# CI verifies that embedded source matches the repository.
INSTALLER_FILES = json.loads("{\"agent/agent.py\": \"#!/usr/bin/env python3\\n\\\"\\\"\\\"CodePug Agent - restricted host runner. Outbound HTTP(S), no shell execution.\\\"\\\"\\\"\\nimport json\\nimport os\\nfrom datetime import datetime\\nfrom http.client import HTTPConnection, HTTPException\\nimport platform\\nimport re\\nimport shutil\\nimport subprocess\\nimport time\\nimport tempfile\\nimport stat\\nimport heapq\\nimport hashlib\\nimport socket\\nimport ipaddress\\nfrom pathlib import Path\\nfrom urllib.error import URLError, HTTPError\\nfrom urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler\\n\\nNODE = os.environ.get('CP_NODE', platform.node())\\nHUB = os.environ.get('CP_HUB', '').rstrip('/')\\nTOKEN = os.environ.get('CP_TOKEN', '')\\nINTERVAL = int(os.environ.get('CP_INTERVAL', '30'))\\nVERSION = '1.4.1'\\nUPDATER_ROOT = Path('/var/lib/codepug-updater')\\nQUEUE = UPDATER_ROOT / 'job.json'\\ntry:\\n    from .release_protocol import parse_target\\nexcept ImportError:\\n    from release_protocol import parse_target\\n\\ndef updater_ready():\\n    try:\\n        if not HUB.startswith('https://') or policy().get('allow_release_updates') is not True or not UPDATER_ROOT.is_dir(): return False\\n        for path,mask in [(Path('/opt/codepug-updater/updater.py'),0o022),(Path('/etc/codepug-agent/release.json'),0o077),(Path('/etc/codepug-agent/release-public.pem'),0o022),(POLICY_FILE,0o077)]:\\n            info=path.lstat()\\n            if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&mask: return False\\n        cfg=json.loads(Path('/etc/codepug-agent/release.json').read_text())\\n        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',str(cfg.get('repository',''))) or not cfg.get('token'): return False\\n        return proc(['systemctl','is-active','--quiet','codepug-updater.timer'],timeout=5)['ok']\\n    except (OSError,ValueError,AttributeError,TypeError): return False\\n\\n\\ndef queue_release(job):\\n    if not updater_ready(): return {'ok':False,'summary':'Release-updater niet lokaal geconfigureerd of toegestaan'}\\n    if job['action']=='release_hub' and NODE!='EB-UBU-HOME': return {'ok':False,'summary':'Hub alleen op HOME'}\\n    try:\\n        parse_target(job['target'])\\n        if not re.fullmatch('[a-f0-9]{24}',job['id']): raise ValueError('Ongeldige job-ID')\\n        fd,name=tempfile.mkstemp(dir=UPDATER_ROOT)\\n        try:\\n            with os.fdopen(fd,'w') as f:\\n                json.dump({**job,'state':'queued'},f); f.flush(); os.fsync(f.fileno())\\n            os.link(name,QUEUE) # atomic, never overwrite a queued job\\n        finally: Path(name).unlink(missing_ok=True)\\n        return None # independent updater reports final result\\n    except (OSError,ValueError): return {'ok':False,'summary':'Releasejob kon niet veilig worden klaargezet'}\\n\\nPOLICY_FILE = Path(os.environ.get('CP_POLICY', '/etc/codepug-agent/allowlist.json'))\\n\\n\\nclass NoRedirect(HTTPRedirectHandler):\\n    def redirect_request(self,*args,**kwargs): return None\\n\\n\\ndef call(path, value=None):\\n    headers = {'Authorization': 'Bearer ' + TOKEN, 'X-Node': NODE}\\n    data = None\\n    if value is not None:\\n        headers['Content-Type'] = 'application/json'\\n        data = json.dumps({'node': NODE, **value}).encode('utf-8')\\n    req = Request(HUB + path, data=data, headers=headers)\\n    with (build_opener(NoRedirect()).open(req, timeout=15) if HUB.startswith('https://') else urlopen(req, timeout=15)) as resp:\\n        return json.load(resp)\\n\\n\\ndef proc(args, timeout=30, limit=4000):\\n    \\\"\\\"\\\"Fixed argv only: NEVER use shell=True or interpolate commands.\\\"\\\"\\\"\\n    try:\\n        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False,\\n                           env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive', 'LC_ALL': 'C'})\\n        return {'ok': p.returncode == 0, 'exit_code': p.returncode,\\n                'output': (p.stdout + '\\\\n' + p.stderr)[-limit:] if limit is not None else p.stdout,\\n                'stderr': p.stderr[-500:]}\\n    except (OSError, subprocess.TimeoutExpired) as e:\\n        return {'ok': False, 'exit_code': -1, 'output': str(e)[:500]}\\n\\n\\ndef memory():\\n    try:\\n        m = {}\\n        for line in Path('/proc/meminfo').read_text().splitlines():\\n            key, _, val = line.partition(':')\\n            if key in ('MemTotal', 'MemAvailable'):\\n                m[key] = int(val.strip().split()[0]) * 1024\\n        return {'total': m['MemTotal'], 'available': m['MemAvailable']}\\n    except (ValueError, OSError, KeyError):\\n        return {}\\n\\n\\ndef docker_status():\\n    compose_keys = ('project','service','depends_on')\\n    if policy().get('docker_compose_paths') is True:\\n        compose_keys += ('project.working_dir','project.config_files')\\n    # Query specific labels individually: Docker's comma-separated Labels field\\n    # is ambiguous when a dependency or config-file label contains commas.\\n    fields = ['\\\"'+key+'\\\":{{json .'+key+'}}' for key in ('Names','Image','State','Status','Networks')]\\n    fields += ['\\\"'+key+'\\\":{{json (.Label \\\"com.docker.compose.'+key+'\\\")}}' for key in compose_keys]\\n    r = proc(['docker', 'ps', '-a', '--format', '{'+','.join(fields)+'}'], timeout=12, limit=None)\\n    if not r['ok']:\\n        return {'error': r.get('stderr') or r['output'][-300:], 'containers': []}\\n    out = []\\n    for line in r['output'].splitlines():\\n        try:\\n            val = json.loads(line)\\n            labels = {key: val[key][:500] for key in compose_keys if isinstance(val.get(key),str) and val[key]}\\n            status = str(val.get('Status', ''))\\n            health = re.search(r'\\\\((healthy|unhealthy|health: starting)\\\\)', status)\\n            out.append({'name': val.get('Names', ''), 'image': val.get('Image', ''),\\n                        'state': val.get('State', ''), 'status': status,\\n                        'health': health[1].removeprefix('health: ') if health else 'unknown',\\n                        'networks': str(val.get('Networks') or '').split(',')[:32] if val.get('Networks') else [],\\n                        'compose': {key: labels[key] for key in ('project','service','project.working_dir','project.config_files','depends_on') if key in labels}})\\n        except json.JSONDecodeError:\\n            continue\\n    return {'containers': out[:150], 'count': len(out), 'truncated': len(out) > 150}\\n\\n\\ndef apt_packages():\\n    r = proc(['apt', 'list', '--upgradable'], timeout=30, limit=None)\\n    names = []\\n    details = []\\n    if r['ok']:\\n        for line in r['output'].splitlines():\\n            if '/' in line and 'upgradable from:' in line:\\n                names.append(line.split('/')[0])\\n                details.append(line[:300])\\n    return {'count': len(names), 'packages': names[:300], 'details': details[:300], 'checked_at': int(time.time()), 'truncated': len(names) > 300,\\n            'note': 'Lokaal gecachete apt-lijst (geen apt-get update uitgevoerd)',\\n            'error': '' if r['ok'] else r.get('stderr') or r['output'][-250:]}\\n\\n\\n\\ndef network_neighbors():\\n    \\\"\\\"\\\"Passive IPv4 neighbor cache from the designated LAN observer.\\\"\\\"\\\"\\n    if policy().get('network_discovery') is not True: return []\\n    r=proc(['ip','-j','-4','neigh','show'],timeout=5,limit=None)\\n    if not r['ok']: return []\\n    try:\\n        return [{'ip':x.get('dst',''),'mac':x.get('lladdr','')} for x in json.loads(r['output']) if x.get('lladdr') and not set(x.get('state',[])) & {'FAILED','INCOMPLETE'}][:256]\\n    except (ValueError,TypeError,AttributeError): return []\\n\\n\\ndef diagnostic_snapshot():\\n    \\\"\\\"\\\"Bounded, read-only host measurements. No environment or credentials.\\\"\\\"\\\"\\n    mounts = proc(['findmnt','-rn','-t','cifs,nfs,nfs4','-o','TARGET,SOURCE,FSTYPE'], timeout=8, limit=12000)\\n    expected = []\\n    try:\\n        for line in Path('/etc/fstab').read_text().splitlines():\\n            fields = line.split()\\n            if len(fields) >= 3 and not line.lstrip().startswith('#') and fields[2] in ('cifs','nfs','nfs4'):\\n                expected.append({'source':fields[0], 'target':fields[1], 'type':fields[2]})\\n    except OSError:\\n        pass\\n    inventory = []\\n    for c in docker_status().get('containers', [])[:40]:\\n        name = c['name']\\n        if not SAFE_NAME.fullmatch(name):\\n            continue\\n        r = proc(['docker','inspect','--format','{{json .Mounts}}','--',name],timeout=5,limit=None)\\n        try:\\n            if r['ok']:\\n                inventory.append({'name':name,'mounts':[{k:m.get(k) for k in ('Source','Destination','Type','RW')} for m in json.loads(r['output'])]})\\n        except (ValueError,TypeError):\\n            pass\\n    usage = []\\n    paths=sorted({m['Source'] for c in inventory for m in c['mounts'] if isinstance(m.get('Source'),str) and m['Source'].startswith('/') and not private_path(m['Source'])})\\n    for path in paths[:5]:\\n        if Path(path).is_dir():\\n            r = proc(['du','-sxB1','--',path], timeout=10)\\n            usage.append({'path':path,'ok':r['ok'],'output':r['output'][:1000]})\\n    return {'measured_at':int(time.time()),'mounts':mounts['output'],'expected_mounts':expected,'docker_mounts':inventory,'disk_usage':usage,'storage':storage_inventory()}\\n\\n\\ndef valid_wol_mac(mac):\\n    return bool(re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}',mac)) and mac!='00:00:00:00:00:00' and not int(mac[:2],16)&1\\n\\n\\ndef wol_targets(p):\\n    # Local owner explicitly chooses MAC and broadcast address, never remote input.\\n    raw=p.get('wol_targets')\\n    if not isinstance(raw,dict): return {}\\n    result={}\\n    for mac,broadcast in raw.items():\\n        if not isinstance(mac,str) or not valid_wol_mac(mac) or not isinstance(broadcast,str): continue\\n        try:\\n            ip=ipaddress.IPv4Address(broadcast)\\n            if ip.is_multicast or ip.is_loopback or ip.is_unspecified: continue\\n        except ValueError: continue\\n        result[mac]=str(ip)\\n    return result\\n\\n\\ndef wol_interfaces():\\n    result=[]\\n    if not shutil.which('ethtool'): return result\\n    for interface in sorted(Path('/sys/class/net').glob('*'))[:32]:\\n        if not (interface/'device').exists() or not re.fullmatch(r'[A-Za-z0-9_.-]{1,15}',interface.name): continue\\n        try: mac=(interface/'address').read_text().strip().lower()\\n        except OSError: continue\\n        if not valid_wol_mac(mac): continue\\n        r=proc(['ethtool',interface.name],timeout=2)\\n        supports=re.search(r'^\\\\s*Supports Wake-on:\\\\s*([a-z]+)',r['output'],re.M)\\n        enabled=re.search(r'^\\\\s*Wake-on:\\\\s*([a-z]+)',r['output'],re.M)\\n        if supports:\\n            result.append({'interface':interface.name,'mac':mac,'magic_supported':'g' in supports[1],'magic_enabled':bool(enabled and 'g' in enabled[1])})\\n    return result\\n\\n\\ndef wake_device(mac,p):\\n    targets=wol_targets(p)\\n    if mac not in targets: return {'ok':False,'summary':'Wake-on-LAN target not locally authorized'}\\n    packet=b'\\\\xff'*6+bytes.fromhex(mac.replace(':',''))*16\\n    try:\\n        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:\\n            sock.setsockopt(socket.SOL_SOCKET,socket.SO_BROADCAST,1)\\n            sock.settimeout(3)\\n            sock.sendto(packet,(targets[mac],9))\\n    except OSError:\\n        return {'ok':False,'summary':'Wake-on-LAN packet could not be sent'}\\n    return {'ok':True,'summary':'Magic packet sent; device startup not yet verified'}\\n\\n\\ndef home_checks():\\n    \\\"\\\"\\\"Only fixed local endpoints. Never return response bodies or follow redirects.\\\"\\\"\\\"\\n    checks = {}\\n    for name, port, path in [('immich', 2283, '/api/server/version'), ('homarr', 7575, '/')]:\\n        conn = HTTPConnection('127.0.0.1', port, timeout=2)\\n        try:\\n            conn.request('GET', path)\\n            response = conn.getresponse()\\n            checks[name] = {'http': response.status}\\n            if name == 'immich' and response.status == 200:\\n                data = json.loads(response.read(1024))\\n                parts = [data[k] for k in ('major', 'minor', 'patch')]\\n                if all(type(v) is int and 0 <= v < 100000 for v in parts):\\n                    checks[name]['version'] = '.'.join(map(str, parts))\\n        except (OSError, HTTPException, ValueError, KeyError, TypeError, RecursionError):\\n            checks.setdefault(name, {'http': None})\\n        finally:\\n            conn.close()\\n\\n    fields = ('ActiveState', 'SubState', 'Result', 'UnitFileState', 'NextElapseUSecRealtime')\\n    for unit in ('immich-foto.service', 'immich-qnap.service', 'immich-qnap.timer'):\\n        result = proc(['systemctl', 'show', '--property=' + ','.join(fields), '--', unit], timeout=3)\\n        info = {}\\n        if result['ok']:\\n            for line in result['output'].splitlines():\\n                key, _, value = line.partition('=')\\n                if key in fields:\\n                    info[key] = value[:80]\\n        checks[unit] = info\\n    checks['last_verified'] = verified_backup(Path('/var/lib/immich-qnap/laatste-controle'))\\n    return checks\\n\\n\\ndef verified_backup(marker):\\n    try:\\n        stamp, snapshot_id = marker.read_text().split()\\n        when = datetime.fromisoformat(stamp)\\n        if when.tzinfo and re.fullmatch('[a-f0-9]{8,64}', snapshot_id):\\n            return {'at': when.isoformat(), 'snapshot': snapshot_id[:12],\\n                    'age_seconds': int(time.time() - when.timestamp())}\\n    except (OSError, ValueError, OverflowError):\\n        pass\\n    return None\\n\\n\\ndef operational_checks():\\n    checks = {'checked_at': int(time.time())}\\n    try:\\n        run = shutil.disk_usage('/run')\\n        checks['run'] = {'total': run.total, 'free': run.free}\\n    except OSError:\\n        pass\\n    audit = proc(['dpkg', '--audit'], timeout=5)\\n    checks['dpkg'] = ('unknown' if not audit['ok'] else\\n                      'attention' if audit['output'].strip() else 'ok')\\n    if NODE == 'EB-UBU-HOME':\\n        checks['home'] = home_checks()\\n    return checks\\n\\n\\ndef snapshot(include_packages=True, previous_packages=None):\\n    drive = shutil.disk_usage('/')\\n    try:\\n        uptime = float(Path('/proc/uptime').read_text().split()[0])\\n    except (OSError, ValueError):\\n        uptime = 0\\n    try:\\n        load = list(os.getloadavg())\\n    except OSError:\\n        load = []\\n    data = {'agent_version': VERSION, 'hostname': NODE, 'platform': platform.platform(), 'uptime_s': int(uptime),\\n            'memory': memory(), 'disk': {'total': drive.total, 'free': drive.free},\\n            'updater_ready': updater_ready(), 'load': load, 'docker': docker_status(), 'packages':\\n            apt_packages() if include_packages else (previous_packages or {})}\\n    data['diagnostics'] = diagnostic_snapshot() if include_packages else {}\\n    if include_packages:\\n        data['diagnostics']['checks'] = operational_checks()\\n    data['network_neighbors'] = network_neighbors()\\n    data['storage'] = storage_inventory()\\n    data['wol_targets'] = sorted(wol_targets(policy()))\\n    data['wol_interfaces'] = wol_interfaces() if include_packages else []\\n    return data\\n\\n\\ndef central_policy(p):\\n    \\\"\\\"\\\"Explicit local opt-in delegates bounded operational permissions to the hub.\\n    Release signing, configured Compose paths and backup paths remain local.\\\"\\\"\\\"\\n    if p.get('central_management') is not True:\\n        return p\\n    names=[c['name'] for c in docker_status().get('containers',[]) if SAFE_NAME.fullmatch(c['name'])]\\n    return {**p,'restart_containers':names,'log_containers':names,\\n            'image_checks':names,'allow_apt_refresh':True,'allow_apt_upgrade':True,\\n            'allow_network_diagnosis':True,'allow_reboot':True,\\n            'allow_mount_recovery':True,'allow_lidarr_cache_cleanup':True}\\n\\n\\ndef policy():\\n    try:\\n        p = json.loads(POLICY_FILE.read_text())\\n        return {'log_containers': [str(x) for x in p.get('log_containers', [])] if isinstance(p.get('log_containers'),list) else [],\\n                'allow_apt_refresh': p.get('allow_apt_refresh') is True,\\n                'allow_apt_upgrade': p.get('allow_apt_upgrade') is True,\\n                'restart_containers': [str(x) for x in p.get('restart_containers', [])] if isinstance(p.get('restart_containers'),list) else [],\\n                **{k:p.get(k) for k in ('image_checks','compose_updates','services','allow_network_diagnosis','allow_reboot','backup_paths','allow_release_updates','allow_mount_recovery','allow_lidarr_cache_cleanup','central_management','network_discovery','mount_recovery_paths','wol_targets','file_transfer_roots','docker_compose_paths')}}\\n    except (OSError, ValueError, TypeError, AttributeError):\\n        return {'allow_apt_refresh': False, 'allow_apt_upgrade': False,\\n                'restart_containers': []}\\n\\n\\ndef redact_logs(text):\\n    # Best effort: logs may still contain sensitive values; local opt-in is required.\\n    text = re.sub(r'(?i)(bearer\\\\s+)[^\\\\s,;]+', r'\\\\1[REDACTED]', text)\\n    text = re.sub(r'(?i)([\\\"\\\\']?(?:password|passwd|token|api[_-]?key|secret|authorization)[\\\"\\\\']?\\\\s*[:=]\\\\s*)(?:\\\"[^\\\"\\\\n]*\\\"|\\\\'[^\\\\'\\\\n]*\\\\'|[^\\\\s,;]+)', r'\\\\1[REDACTED]', text)\\n    return re.sub(r'(https?://)[^/\\\\s:@]+:[^/\\\\s@]+@', r'\\\\1[REDACTED]@', text)\\n\\n\\ndef execute(action, target, current_policy=None):\\n    p = current_policy if current_policy is not None else central_policy(policy())\\n    if action == 'snapshot':\\n        return {'ok': True, 'summary': 'Status opnieuw opgevraagd', 'snapshot': snapshot()}\\n    if action in EXTRA_ACTIONS:\\n        return extra_execute(action, target, p)\\n    if action == 'docker_logs' and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', target) and target in p.get('log_containers', []):\\n        result = proc(['docker', 'logs', '--tail', '100', '--timestamps', '--', target], timeout=15)\\n        result['output'] = redact_logs(result['output'])\\n        result.pop('stderr', None)\\n    elif action == 'docker_health_logs' and SAFE_NAME.fullmatch(target) and target in p.get('log_containers', []):\\n        result = proc(['docker','inspect','--format','{{json .State.Health}}','--',target], timeout=15, limit=None)\\n        if result['ok']:\\n            try:\\n                health = json.loads(result['output'])\\n                entries = (health or {}).get('Log', [])[-5:]\\n                result['output'] = json.dumps([{'Start':e.get('Start'), 'End':e.get('End'), 'ExitCode':e.get('ExitCode'), 'Output':redact_logs(str(e.get('Output','')))[:1000]} for e in entries], ensure_ascii=False)\\n            except (ValueError, TypeError, AttributeError):\\n                result = {'ok':False,'output':'Ongeldige healthcheck-uitvoer'}\\n        else:\\n            result['output'] = 'Docker healthcheck kon niet worden gelezen'\\n        result.pop('stderr',None)\\n    elif action == 'apt_simulate':\\n        result = proc(['apt-get', '-s', 'upgrade'], timeout=120)\\n    elif action == 'apt_refresh' and p.get('allow_apt_refresh'):\\n        result = proc(['apt-get', 'update'], timeout=300)\\n    elif action == 'apt_upgrade' and p.get('allow_apt_upgrade'):\\n        backup = maintenance_backup(p)\\n        if not backup['ok']: return backup\\n        result = proc(['apt-get', '-y', 'upgrade'], timeout=1800)\\n    elif action == 'restart_container' and target in p.get('restart_containers', []) and SAFE_NAME.fullmatch(target):\\n        result = proc(['docker', 'restart', '--time', '20', target], timeout=90)\\n    else:\\n        return {'ok': False, 'summary': 'Geblokkeerd door lokale agent-allowlist', 'output': ''}\\n    result['summary'] = action + ((' ' + target) if target else '') + (' geslaagd' if result['ok'] else ' mislukt')\\n    return result\\n\\n\\n\\nSAFE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')\\nEXTRA_ACTIONS = ('file_copy','wake_on_lan','file_inventory','disk_diagnosis','cleanup_apt_cache','cleanup_lidarr_cache','start_container','stop_container','schedule_shutdown','mount_recovery','docker_image_check','docker_update','service_status','service_restart','network_diagnosis','schedule_reboot','maintenance_backup')\\n\\n\\ndef maintenance_backup(p, extra=()):\\n    # Configuration backup only, not a volume/database backup. Explicit local paths.\\n    import tarfile\\n    import tempfile\\n    paths = p.get('backup_paths')\\n    if not isinstance(paths, list) or not paths or len(paths)>30:\\n        return {'ok':False,'summary':'Back-up geblokkeerd: configureer backup_paths lokaal'}\\n    try:\\n        root = Path('/var/backups/codepug-agent')\\n        root.mkdir(mode=0o700, parents=True, exist_ok=True)\\n        if root.is_symlink() or root.stat().st_uid != 0 or root.stat().st_mode & 0o077:\\n            raise ValueError('Onveilige back-upmap')\\n        with tempfile.NamedTemporaryFile(dir=root, prefix='config-', suffix='.tar.gz', delete=False) as f:\\n            dest = f.name\\n        try:\\n            with tarfile.open(dest, 'w:gz', dereference=False) as archive:\\n                for raw in [*paths, *extra]:\\n                    path = Path(raw)\\n                    if not path.is_absolute() or not path.is_file() or path.is_symlink() or path.stat().st_size > 20*1024*1024:\\n                        raise ValueError('Alleen reguliere configuratiebestanden tot 20 MiB')\\n                    archive.add(path, arcname=str(path).lstrip('/'), recursive=False)\\n        except Exception:\\n            Path(dest).unlink(missing_ok=True)\\n            raise\\n        return {'ok':True,'summary':'Configuratieback-up gemaakt','output':dest}\\n    except (OSError, ValueError, TypeError, tarfile.TarError) as e:\\n        return {'ok':False,'summary':'Configuratieback-up mislukt','output':str(e)[:300]}\\n\\n\\n# Filesystem discovery is dynamic; never assume a hostname or container name.\\nPSEUDO_FS = {'proc','sysfs','devtmpfs','devpts','tmpfs','cgroup','cgroup2','securityfs','debugfs','tracefs','pstore','mqueue','hugetlbfs','configfs','fusectl','autofs','nsfs','bpf','ramfs'}\\nREMOTE_FS = {'cifs','smb3','nfs','nfs4','sshfs','fuse.sshfs','9p','ceph','glusterfs'}\\nPRIVATE_ROOTS = ('/proc','/sys','/dev','/run','/etc','/root','/home','/var/lib/codepug-updater','/opt/codepug-agent','/opt/codepug-updater')\\n\\ndef private_path(path):\\n    return any(path==x or path.startswith(x+'/') for x in PRIVATE_ROOTS)\\n\\ndef storage_inventory():\\n    r=proc(['findmnt','-J','-l','-o','TARGET,FSTYPE,SIZE,USED,AVAIL','-b'],timeout=8,limit=None)\\n    if not r['ok']: return []\\n    try:\\n        return [{'path':m['target'],'type':m['fstype'],'remote':m['fstype'] in REMOTE_FS,\\n                 **{k:m.get(k) for k in ('size','used','avail')}}\\n                for m in json.loads(r['output']).get('filesystems',[])\\n                if m.get('fstype') not in PSEUDO_FS and isinstance(m.get('target'),str)\\n                and not private_path(m['target'])][:256]\\n    except (ValueError,TypeError,KeyError): return []\\n\\ndef file_inventory(target):\\n    \\\"\\\"\\\"Bounded metadata scan of an absolute directory, without file contents.\\\"\\\"\\\"\\n    root=Path(target)\\n    if not root.is_absolute() or str(root)!=target or '..' in root.parts or private_path(target):\\n        return {'ok':False,'summary':'Ongeldige of beschermde directory'}\\n    try:\\n        if root.resolve()!=root or not root.is_dir(): raise ValueError()\\n        device=root.stat().st_dev\\n    except (OSError,ValueError):\\n        return {'ok':False,'summary':'Map ontbreekt of is een symlink'}\\n    started=time.monotonic()\\n    count=0; total=0; largest=[]; incomplete=False; errors=0; directories={}\\n    mount_paths={m['path'] for m in storage_inventory()}\\n    def walk_error(exc):\\n        nonlocal errors\\n        errors+=1\\n    # fwalk uses directory descriptors and does not follow directory symlinks.\\n    for directory,dirs,files,fd in os.fwalk(root,topdown=True,onerror=walk_error,follow_symlinks=False):\\n        if count>=50000 or time.monotonic()-started>15:\\n            incomplete=True;break\\n        for name in list(dirs):\\n            p=os.path.join(directory,name)\\n            try:\\n                info=os.stat(name,dir_fd=fd,follow_symlinks=False)\\n                if private_path(p) or p in mount_paths or info.st_dev!=device or not stat.S_ISDIR(info.st_mode):\\n                    dirs.remove(name)\\n            except OSError:\\n                dirs.remove(name);errors+=1\\n        for name in files:\\n            count+=1\\n            if count>50000 or time.monotonic()-started>15:\\n                incomplete=True;break\\n            try:\\n                info=os.stat(name,dir_fd=fd,follow_symlinks=False)\\n                if info.st_dev!=device or not stat.S_ISREG(info.st_mode): continue\\n                relative=Path(directory,name).relative_to(root)\\n                total+=info.st_size\\n                top=relative.parts[0] if len(relative.parts)>1 else '.'\\n                directories[top]=directories.get(top,0)+info.st_size\\n                item=(info.st_size,str(relative)[:500])\\n                if len(largest)<30: heapq.heappush(largest,item)\\n                elif item>largest[0]: heapq.heapreplace(largest,item)\\n            except OSError: errors+=1\\n        if incomplete: break\\n    return {'ok':True,'summary':'Bestandsinventarisatie (alleen metadata)','root':str(root),\\n            'entries_examined':count,'logical_bytes':total,'partial':incomplete or bool(errors),\\n            'errors':errors,'largest':[{'bytes':n,'relative_path':p} for n,p in sorted(largest,reverse=True)],\\n            'directories':[{'relative_path':p,'bytes':n} for p,n in sorted(directories.items(),key=lambda x:x[1],reverse=True)[:30]]}\\n\\n\\ndef transfer_path(path,p,role):\\n    \\\"\\\"\\\"Only locally configured roots on the expected mounted filesystem.\\\"\\\"\\\"\\n    if not isinstance(path,str) or len(path)>1024 or any(ord(x)<32 for x in path):\\n        raise ValueError('Invalid path')\\n    q=Path(path)\\n    if not q.is_absolute() or str(q)!=path or '..' in q.parts or private_path(path) or q.resolve()!=q:\\n        raise ValueError('Protected or noncanonical path')\\n    roots=p.get('file_transfer_roots')\\n    if not isinstance(roots,list): raise ValueError('No transfer roots')\\n    for cfg in roots:\\n        if not isinstance(cfg,dict) or cfg.get(role) is not True: continue\\n        base=Path(str(cfg.get('path','')))\\n        mount=Path(str(cfg.get('mount','')))\\n        if not base.is_absolute() or not mount.is_absolute() or base==Path('/') or base.resolve()!=base or mount.resolve()!=mount: continue\\n        if not q.is_relative_to(base) or q==base or not base.is_relative_to(mount): continue\\n        if not os.path.ismount(mount): continue\\n        expected=cfg.get('source')\\n        actual=proc(['findmnt','-rn','-M',str(mount),'-o','SOURCE'],timeout=5)\\n        if not isinstance(expected,str) or not expected or not actual['ok'] or actual['output'].strip()!=expected: continue\\n        if q.parent.stat().st_dev!=base.stat().st_dev or base.stat().st_dev!=mount.stat().st_dev: continue\\n        return q\\n    raise ValueError('Path or expected mount not locally authorized')\\n\\n\\ndef copy_verified(target,p):\\n    \\\"\\\"\\\"Copy one regular file, verify both copies, publish without replacement.\\n    Never delete or rename the source. Never execute a shell.\\n    \\\"\\\"\\\"\\n    temp=None; parentfd=None; sourcefd=None\\n    started=time.monotonic()\\n    try:\\n        spec=json.loads(target)\\n        if not isinstance(spec,dict) or set(spec)!={'source','destination'}: raise ValueError('Invalid copy request')\\n        src=transfer_path(spec['source'],p,'read')\\n        dst=transfer_path(spec['destination'],p,'write')\\n        if src==dst: raise ValueError('Identical paths')\\n        sourcefd=os.open(src,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)\\n        initial=os.fstat(sourcefd)\\n        if not stat.S_ISREG(initial.st_mode): raise ValueError('Only regular files')\\n        parentfd=os.open(dst.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)\\n        if os.fstatvfs(parentfd).f_bavail*os.fstatvfs(parentfd).f_frsize<initial.st_size+16*1024*1024:\\n            raise ValueError('Insufficient destination space')\\n        try: os.stat(dst.name,dir_fd=parentfd,follow_symlinks=False)\\n        except FileNotFoundError: pass\\n        else: raise ValueError('Destination already exists')\\n        temp='.codepug-copy-'+os.urandom(16).hex()\\n        outfd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parentfd)\\n        def digest_stream(stream,output=None):\\n            h=hashlib.sha256(); size=0\\n            while True:\\n                if time.monotonic()-started>300: raise ValueError('Copy verification time limit')\\n                block=stream.read(1024*1024)\\n                if not block: break\\n                size+=len(block)\\n                if size>initial.st_size: raise ValueError('Source size changed')\\n                h.update(block)\\n                if output is not None: output.write(block)\\n            return size,h.hexdigest()\\n        with os.fdopen(outfd,'wb') as output, os.fdopen(os.dup(sourcefd),'rb') as source:\\n            copied=digest_stream(source,output)\\n            output.flush();os.fsync(output.fileno())\\n        with os.fdopen(os.open(temp,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=parentfd),'rb') as check:\\n            verified=digest_stream(check)\\n        os.lseek(sourcefd,0,os.SEEK_SET)\\n        with os.fdopen(os.dup(sourcefd),'rb') as source: rechecked=digest_stream(source)\\n        end=os.fstat(sourcefd)\\n        if copied!=verified or copied!=rechecked or copied[0]!=initial.st_size or (initial.st_size,initial.st_mtime_ns,initial.st_ctime_ns)!=(end.st_size,end.st_mtime_ns,end.st_ctime_ns):\\n            raise ValueError('Verification failed or source modified')\\n        # Hard-link publication is atomic and refuses an existing destination.\\n        # Filesystems without this primitive fail closed.\\n        os.link(temp,dst.name,src_dir_fd=parentfd,dst_dir_fd=parentfd,follow_symlinks=False)\\n        os.unlink(temp,dir_fd=parentfd);temp=None\\n        os.fsync(parentfd)\\n        return {'ok':True,'summary':'Verified copy created; original retained','bytes':copied[0],'sha256':copied[1]}\\n    except (OSError,ValueError,TypeError,KeyError):\\n        return {'ok':False,'summary':'Copy refused or failed; original retained; check destination before retry'}\\n    finally:\\n        if temp is not None and parentfd is not None:\\n            try: os.unlink(temp,dir_fd=parentfd)\\n            except OSError: pass\\n        for fd in (sourcefd,parentfd):\\n            if fd is not None: os.close(fd)\\n\\n\\ndef extra_execute(action, target, p):\\n    deny = {'ok':False,'summary':'Geblokkeerd door lokale agent-allowlist','output':''}\\n    valid = bool(SAFE_NAME.fullmatch(target))\\n\\n\\n    if action == 'file_copy':\\n        return copy_verified(target,p)\\n    if action == 'wake_on_lan':\\n        return wake_device(target,p)\\n    if action == 'file_inventory':\\n        return file_inventory(target)\\n    if action == 'disk_diagnosis' and not target:\\n        return {'ok':True,'summary':'Storage diagnostic snapshot','diagnostics':diagnostic_snapshot()}\\n    if action == 'cleanup_apt_cache' and not target and p.get('allow_apt_refresh') is True:\\n        before=shutil.disk_usage('/').free\\n        result=proc(['apt-get','clean'],timeout=60)\\n        return {'ok':result['ok'],'summary':'APT package cache cleanup','output':redact_logs(result['output']),'bytes_recovered':shutil.disk_usage('/').free-before}\\n    if action == 'cleanup_lidarr_cache' and not target and p.get('allow_lidarr_cache_cleanup') is True:\\n        root=Path('/opt/arr/config-lidarr/MediaCover')\\n        if root.resolve()!=root or not root.is_dir() or os.path.ismount(root):\\n            return deny\\n        if proc(['docker','inspect','--format','{{.State.Running}}','--','lidarr'],timeout=10)['output'].strip()!='false':\\n            return {'ok':False,'summary':'Stop Lidarr first; cache not modified','output':''}\\n        if any(x.is_symlink() or os.path.ismount(x) for x in root.rglob('*')):\\n            return deny\\n        before=shutil.disk_usage('/').free\\n        for child in root.iterdir():\\n            if child.is_dir(): shutil.rmtree(child)\\n            elif child.is_file(): child.unlink()\\n        return {'ok':True,'summary':'Lidarr artwork cache removed; database and backups unchanged','bytes_recovered':shutil.disk_usage('/').free-before}\\n\\n    if action in ('start_container','stop_container') and valid and target in (p.get('restart_containers') or []):\\n        result = proc(['docker', 'start' if action=='start_container' else 'stop', '--', target],timeout=90)\\n        return {'ok':result['ok'],'summary':action+' '+target,'output':redact_logs(result['output'])}\\n    if action == 'schedule_shutdown' and re.fullmatch(r'[0-9]{1,3}',target) and 5 <= int(target) <= 120 and p.get('allow_reboot') is True:\\n        return proc(['shutdown','-h','+'+target,'CodePug approved shutdown'],timeout=15)\\n    if action == 'mount_recovery' and not target and p.get('allow_mount_recovery') is True:\\n        # Never hide local files or mount arbitrary paths requested remotely.\\n        mounts = []\\n        allowed=p.get('mount_recovery_paths')\\n        if not isinstance(allowed,list): return deny\\n        for line in Path('/etc/fstab').read_text().splitlines():\\n            fields = line.split()\\n            if len(fields)>=3 and not line.lstrip().startswith('#') and fields[2] in ('cifs','nfs','nfs4') and fields[1] in allowed:\\n                path=Path(fields[1])\\n                if path.is_absolute() and str(path)==fields[1] and '..' not in path.parts and str(path)!='/' and not private_path(str(path)):\\n                    mounts.append((fields[1],fields[2],fields[0]))\\n        if not mounts: return deny\\n        for path,fstype,source in mounts:\\n            check = proc(['findmnt','-rn','-M',path,'-o','SOURCE,FSTYPE'],timeout=5)\\n            if check['ok']:\\n                if check['output'].strip().split()==[source,fstype]: continue\\n                return {'ok':False,'summary':'Unexpected existing mount; no changes','output':path}\\n            if os.path.ismount(path): return deny\\n            root = Path(path)\\n            if root.resolve()!=root or not root.is_dir(): return deny\\n            if any(not x.is_dir() or x.is_symlink() for x in root.rglob('*')):\\n                return {'ok':False,'summary':'Local files exist; mount recovery stopped','output':path}\\n            result = proc(['mount','--',path],timeout=40)\\n            if not result['ok']: return {'ok':False,'summary':'Mount failed','output':redact_logs(result['output'])}\\n            verified=proc(['findmnt','-rn','-M',path,'-o','SOURCE,FSTYPE'],timeout=5)\\n            if not verified['ok'] or verified['output'].strip().split()!=[source,fstype]: return {'ok':False,'summary':'Mount verification failed','output':path}\\n        return {'ok':True,'summary':'Configured NAS mounts restored; container bind mounts may need restart','output':str(mounts)}\\n    if action == 'maintenance_backup' and not target:\\n        return maintenance_backup(p)\\n    if action == 'network_diagnosis' and not target and p.get('allow_network_diagnosis') is True:\\n        results = [proc(argv, timeout=10) for argv in (['ip','-brief','address'],['ip','route','show'],['ss','-lntu'])]\\n        return {'ok':all(r['ok'] for r in results),'summary':'Lokale netwerkdiagnose','output': '\\\\n'.join(r['output'] for r in results)[:12000]}\\n    if action in ('service_status','service_restart') and valid and target.endswith('.service') and isinstance(p.get('services'),list) and target in p['services']:\\n        if action == 'service_restart':\\n            b = maintenance_backup(p)\\n            if not b['ok']: return b\\n        result = proc(['systemctl','show','--property=ActiveState,SubState,UnitFileState','--',target] if action=='service_status' else ['systemctl','restart','--',target],timeout=60)\\n    elif action == 'schedule_reboot' and re.fullmatch(r'[0-9]{1,3}',target) and 5 <= int(target) <= 120 and p.get('allow_reboot') is True:\\n        b = maintenance_backup(p)\\n        if not b['ok']: return b\\n        result = proc(['shutdown','-r','+'+target,'CodePug approved reboot'],timeout=15)\\n    elif action == 'docker_image_check' and valid and isinstance(p.get('image_checks'),list) and target in p['image_checks']:\\n        local = proc(['docker','inspect','--format','{{.Config.Image}}','--',target],timeout=10)\\n        if not local['ok']: return local\\n        image = local['output'].strip()\\n        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./:@-]{0,255}',image): return deny\\n        actual = proc(['docker','inspect','--format','{{.Image}}','--',target],timeout=10)\\n        if not actual['ok'] or not re.fullmatch(r'sha256:[0-9a-f]{64}',actual['output'].strip()): return deny\\n        digests = proc(['docker','image','inspect','--format','{{json .RepoDigests}}','--',actual['output'].strip()],timeout=10)\\n        remote = proc(['docker','buildx','imagetools','inspect','--format','{{json .Manifest}}',image],timeout=45,limit=None)\\n        try:\\n            if not digests['ok'] or not remote['ok']: raise ValueError('Inspectie mislukt')\\n            digest=json.loads(remote['output']).get('digest')\\n            local_digests=json.loads(digests['output']) or []\\n            if not digest or not local_digests: raise ValueError('Geen vergelijkbare digest')\\n            same=any(x.endswith('@'+digest) for x in local_digests)\\n            result={'ok':True,'output':'Digest gelijk' if same else 'Digest wijkt af: mogelijke update (platform/index controleren)'}\\n        except (ValueError,TypeError,AttributeError):\\n            result={'ok':False,'output':'Update niet vast te stellen; registry/buildx/digests controleren'}\\n    elif action == 'docker_update' and valid and isinstance(p.get('compose_updates'),dict) and target in p['compose_updates']:\\n        cfg=p['compose_updates'][target]\\n        if not isinstance(cfg,dict): return deny\\n        file=Path(str(cfg.get('file',''))); service=str(cfg.get('service',''))\\n        if not file.is_absolute() or not file.is_file() or not SAFE_NAME.fullmatch(service): return deny\\n        argv=['docker','compose','--project-directory',str(file.parent),'-f',str(file)]\\n        # Verify target is actually owned by this configured Compose service.\\n        inspect=proc(['docker','inspect','--format','{{.Id}}','--',target],timeout=10)\\n        ids=proc(argv+['ps','-a','-q',service],timeout=15)\\n        if not inspect['ok'] or not ids['ok'] or not any(len(x)>=12 and inspect['output'].strip().startswith(x) for x in ids['output'].split()): return deny\\n        b=maintenance_backup(p,[str(file)])\\n        if not b['ok']: return b\\n        pull=proc(argv+['pull',service],timeout=600)\\n        if not pull['ok']: return {'ok':False,'summary':'Image pull mislukt; geen recreate','output':redact_logs(pull['output'])}\\n        result=proc(argv+['up','-d','--no-deps','--no-build',service],timeout=180)\\n        result['output']='Back-up: '+b['output']+'\\\\n'+result['output']\\n    else: return deny\\n    result['summary']=action+(' '+target if target else '')+(' geslaagd' if result['ok'] else ' mislukt')\\n    result['output']=redact_logs(result.get('output',''))[:12000]\\n    result.pop('stderr',None)\\n    return result\\n\\n\\ndef main():\\n    if not TOKEN or not NODE or not (HUB.startswith('https://') or HUB.startswith('http://')):\\n        raise SystemExit('CP_NODE, CP_HUB en CP_TOKEN zijn verplicht')\\n    packages = None\\n    diagnostics = None\\n    wol_hardware = []\\n    next_heartbeat = 0\\n    next_apt = 0\\n    while True:\\n        try:\\n            t = time.time()\\n            if t >= next_heartbeat:\\n                do_apt = t >= next_apt\\n                snap = snapshot(do_apt, packages)\\n                packages = snap['packages']\\n                if do_apt: wol_hardware = snap.get('wol_interfaces', [])\\n                else: snap['wol_interfaces'] = wol_hardware\\n                if do_apt: diagnostics = snap.get('diagnostics', {})\\n                else: snap['diagnostics'] = diagnostics or {}\\n                if do_apt:\\n                    next_apt = t + 900\\n                call('/api/agent/heartbeat', {'snapshot': snap})\\n                if UPDATER_ROOT.is_dir():\\n                    marker=UPDATER_ROOT/'heartbeat.json'\\n                    fd,name=tempfile.mkstemp(dir=UPDATER_ROOT)\\n                    with os.fdopen(fd,'w') as f: json.dump({'version':VERSION,'at':time.time()},f)\\n                    os.replace(name,marker)\\n                next_heartbeat = t + 60\\n            job = None if QUEUE.exists() else call('/api/agent/next').get('job')\\n            if job:\\n                result = queue_release(job) if job['action'] in ('release_agent','release_hub') else execute(str(job['action']), str(job.get('target', '')))\\n                if job['action'] == 'snapshot' and result and result.get('ok'):\\n                    diagnostics = result['snapshot']['diagnostics']\\n                    packages = result['snapshot']['packages']\\n                if result is None:\\n                    time.sleep(max(10,INTERVAL)); continue\\n                try:\\n                    call('/api/agent/result', {'id': job['id'], 'ok': result['ok'], 'result': result})\\n                except (URLError, HTTPError) as ex:\\n                    print('Resultaat verzenden mislukt; handmatig in dashboard controleren:', ex, flush=True)\\n            time.sleep(max(10, INTERVAL))\\n        except (URLError, HTTPError, OSError, ValueError, KeyError) as e:\\n            print('Verbindings-/leesfout:', type(e).__name__, str(e)[:300], flush=True)\\n            time.sleep(max(10, INTERVAL))\\n\\n\\nif __name__ == '__main__':\\n    main()\\n\", \"agent/release_protocol.py\": \"\\\"\\\"\\\"Stable release protocol v1: signed manifest and fixed asset names.\\\"\\\"\\\"\\nimport re, hashlib, json\\nVERSION = re.compile(r'(?:0|[1-9][0-9]{0,3})\\\\.(?:0|[1-9][0-9]{0,3})\\\\.(?:0|[1-9][0-9]{0,3})')\\nTARGET = re.compile(r'([^@]+)@([a-f0-9]{64})')\\nASSETS = ('codepug-agent.zip','codepug-hub.zip')\\ndef version_tuple(v):\\n    if not isinstance(v,str) or not VERSION.fullmatch(v): raise ValueError('Ongeldige releaseversie (x.y.z)')\\n    return tuple(map(int,v.split('.')))\\ndef parse_target(t):\\n    m=TARGET.fullmatch(t) if isinstance(t,str) else None\\n    if not m: raise ValueError('Doel: x.y.z@sha256 (64 hextekens)')\\n    version_tuple(m[1]); return m[1],m[2]\\ndef digest(data): return hashlib.sha256(data).hexdigest()\\ndef manifest(data, target):\\n    v,h=parse_target(target)\\n    if digest(data)!=h: raise ValueError('Manifestchecksum wijkt af')\\n    d=json.loads(data)\\n    if not isinstance(d,dict) or d.get('schema')!=1 or d.get('version')!=v or d.get('updater_protocol')!=1: raise ValueError('Manifestprotocol of versie onjuist')\\n    a=d.get('assets')\\n    if not isinstance(a,dict) or set(a)!=set(ASSETS): raise ValueError('Onjuiste assets')\\n    for x in a.values():\\n        if not isinstance(x,dict) or not re.fullmatch('[a-f0-9]{64}',str(x.get('sha256',''))) or type(x.get('size')) is not int or not 0<x['size']<=32*1024*1024: raise ValueError('Ongeldige assetmetadata')\\n    return d\\n\", \"agent/allowlist.json\": \"{\\n  \\\"allow_apt_refresh\\\": false,\\n  \\\"allow_apt_upgrade\\\": false,\\n  \\\"restart_containers\\\": [],\\n  \\\"log_containers\\\": [],\\n  \\\"image_checks\\\": [],\\n  \\\"compose_updates\\\": {},\\n  \\\"services\\\": [],\\n  \\\"allow_network_diagnosis\\\": false,\\n  \\\"allow_reboot\\\": false,\\n  \\\"backup_paths\\\": [],\\n  \\\"allow_release_updates\\\": false,\\n  \\\"allow_mount_recovery\\\": false,\\n  \\\"allow_lidarr_cache_cleanup\\\": false\\n}\\n\", \"agent/codepug-agent.service\": \"[Unit]\\nDescription=CodePug Homelab outbound agent\\nWants=network-online.target\\nAfter=network-online.target docker.service\\n\\n[Service]\\nType=simple\\nEnvironmentFile=/etc/codepug-agent/agent.env\\nExecStart=/usr/bin/python3 -u /opt/codepug-agent/agent.py\\nRestart=always\\nRestartSec=20\\nUser=root\\nGroup=root\\nNoNewPrivileges=yes\\nPrivateTmp=yes\\nProtectHome=yes\\nUMask=0077\\nLimitNOFILE=1024\\n\\n[Install]\\nWantedBy=multi-user.target\\n\", \"release/updater.py\": \"#!/usr/bin/env python3\\n\\\"\\\"\\\"Independent root-only updater; fixed GitHub repo, signed artifacts, no shell input.\\\"\\\"\\\"\\nimport json, os, re, stat, subprocess, sys, tempfile, time, zipfile, shutil, io\\nfrom pathlib import Path, PurePosixPath\\nfrom urllib.request import Request, build_opener, HTTPRedirectHandler\\nfrom urllib.error import HTTPError\\nfrom urllib.parse import urlsplit\\ntry:\\n    from .protocol import parse_target, version_tuple, manifest, digest\\nexcept ImportError:\\n    from protocol import parse_target, version_tuple, manifest, digest\\nROOT=Path('/var/lib/codepug-updater'); QUEUE=ROOT/'job.json'; CONFIG=Path('/etc/codepug-agent/release.json'); KEY=Path('/etc/codepug-agent/release-public.pem')\\nAGENT=Path('/opt/codepug-agent'); HUB=Path('/opt/codepug-homelab-control'); POLICY=Path('/etc/codepug-agent/allowlist.json')\\nMAX=32*1024*1024\\n\\ndef trusted_file(p, secret=False):\\n    s=p.lstat()\\n    if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_mode & (0o077 if secret else 0o022): raise ValueError('Onveilig lokaal bestand: '+p.name)\\n    return p\\n\\ndef atomic_json(p,d):\\n    fd,name=tempfile.mkstemp(dir=p.parent)\\n    with os.fdopen(fd,'w') as f: json.dump(d,f); f.flush(); os.fsync(f.fileno())\\n    os.replace(name,p)\\n\\ndef run(args,timeout=120,cwd=None):\\n    # Command output stays in the local service journal, never in the MCP result.\\n    subprocess.run(args, cwd=cwd, check=True, timeout=timeout)\\n\\nclass SafeRedirect(HTTPRedirectHandler):\\n    def redirect_request(self,req,fp,code,msg,headers,newurl):\\n        u=urlsplit(newurl)\\n        if u.scheme!='https' or u.username or u.password or u.port not in (None,443) or u.hostname not in ('api.github.com','github.com','release-assets.githubusercontent.com','objects.githubusercontent.com','github-releases.githubusercontent.com'): raise ValueError('Onveilige GitHub redirect')\\n        # Never forward token to redirects (including another API endpoint).\\n        return Request(newurl,headers={'Accept':req.headers.get('Accept','application/octet-stream'),'User-Agent':'CodePug-Updater/1'})\\n\\ndef fetch(url,token,accept,limit):\\n    if not url.startswith('https://api.github.com/'): raise ValueError('Alleen GitHub API')\\n    req=Request(url,headers={'Authorization':'Bearer '+token,'Accept':accept,'User-Agent':'CodePug-Updater/1','X-GitHub-Api-Version':'2022-11-28'})\\n    with build_opener(SafeRedirect()).open(req,timeout=30) as r:\\n        data=r.read(limit+1)\\n    if len(data)>limit: raise ValueError('Download te groot')\\n    return data\\n\\ndef settings():\\n    d=json.loads(trusted_file(CONFIG,True).read_text()); trusted_file(KEY)\\n    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',str(d.get('repository',''))) or any(s in ('.','..') for s in d['repository'].split('/')): raise ValueError('Configureer vaste GitHub-repository')\\n    if not isinstance(d.get('token'),str) or not d['token'] or any(c.isspace() for c in d['token']): raise ValueError('GitHub read-token ontbreekt')\\n    return d\\n\\ndef verified_asset(target,kind,tmp):\\n    version,_=parse_target(target); cfg=settings(); base='https://api.github.com/repos/'+cfg['repository']\\n    meta=json.loads(fetch(base+'/releases/tags/v'+version,cfg['token'],'application/vnd.github+json',2*1024*1024))\\n    if meta.get('draft') or meta.get('prerelease') or meta.get('tag_name')!='v'+version: raise ValueError('Geen definitieve release')\\n    def asset(name,limit):\\n        matches=[a for a in meta.get('assets',[]) if a.get('name')==name and a.get('state')=='uploaded' and type(a.get('id')) is int and a['id']>0]\\n        if len(matches)!=1: raise ValueError('Asset ontbreekt: '+name)\\n        return fetch(base+'/releases/assets/'+str(matches[0]['id']),cfg['token'],'application/octet-stream',limit)\\n    raw=asset('manifest.json',16384); sig=asset('manifest.sig',8192)\\n    d=manifest(raw,target)\\n    (tmp/'manifest.json').write_bytes(raw); (tmp/'manifest.sig').write_bytes(sig)\\n    run(['/usr/bin/openssl','dgst','-sha256','-verify',str(KEY),'-signature',str(tmp/'manifest.sig'),str(tmp/'manifest.json')],15)\\n    name='codepug-'+kind+'.zip'; info=d['assets'][name]; data=asset(name,info['size'])\\n    if len(data)!=info['size'] or digest(data)!=info['sha256']: raise ValueError('Assetchecksum wijkt af')\\n    return data\\n\\ndef extract(data,dest,kind):\\n    # Only fixed files in release payload; no links, traversal or executable installers.\\n    allowed_agent={'agent/agent.py','agent/release_protocol.py','VERSION'}\\n    allowed_hub={'hub/server.py','hub/release_protocol.py','hub/static/index.html','hub/static/app.js','hub/static/style.css','mcp_gateway.py','Dockerfile','Dockerfile.mcp','VERSION'}\\n    allowed=allowed_agent if kind=='agent' else allowed_hub\\n    with zipfile.ZipFile(io.BytesIO(data)) as z:\\n        entries=z.infolist()\\n        if len(entries)!=len(allowed) or {i.filename for i in entries}!=allowed or sum(i.file_size for i in entries)>MAX: raise ValueError('Onverwachte releasebestanden')\\n        for i in entries:\\n            if i.is_dir() or stat.S_ISLNK(i.external_attr>>16) or i.file_size>MAX: raise ValueError('Onveilig ZIP-item')\\n            p=dest/PurePosixPath(i.filename); p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(z.read(i))\\n\\ndef version_at(path):\\n    return (path/'VERSION').read_text().strip()\\n\\ndef atomic_copy(src,dst,mode=0o644):\\n    fd,n=tempfile.mkstemp(dir=dst.parent); os.close(fd)\\n    try: shutil.copyfile(src,n); os.chmod(n,mode); os.replace(n,dst)\\n    finally: Path(n).unlink(missing_ok=True)\\n\\ndef agent_install(src,version,backup):\\n    old=version_at(AGENT)\\n    if version_tuple(version)<=version_tuple(old): raise ValueError('Downgrade of herinstallatie geweigerd')\\n    for name in ('agent.py','release_protocol.py','VERSION'): shutil.copy2(AGENT/name,backup/name)\\n    for name in ('agent.env','allowlist.json','release.json','release-public.pem'):\\n        config=Path('/etc/codepug-agent')/name\\n        if config.is_file(): shutil.copy2(config,backup/name)\\n    run(['/usr/bin/python3','-m','py_compile',str(src/'agent/agent.py'),str(src/'agent/release_protocol.py')])\\n    marker=ROOT/'heartbeat.json'; marker.unlink(missing_ok=True)\\n    try:\\n        for name in ('agent.py','release_protocol.py'): atomic_copy(src/'agent'/name,AGENT/name)\\n        atomic_copy(src/'VERSION',AGENT/'VERSION')\\n        run(['/usr/bin/systemctl','restart','codepug-agent'])\\n        deadline=time.monotonic()+150\\n        while time.monotonic()<deadline:\\n            try:\\n                if json.loads(marker.read_text()).get('version')==version:\\n                    run(['/usr/bin/systemctl','is-active','--quiet','codepug-agent']); return\\n            except (OSError,ValueError,subprocess.CalledProcessError): pass\\n            time.sleep(3)\\n        raise RuntimeError('Nieuwe heartbeat ontbreekt')\\n    except Exception:\\n        for name in ('agent.py','release_protocol.py','VERSION'): atomic_copy(backup/name,AGENT/name)\\n        run(['/usr/bin/systemctl','restart','codepug-agent']); raise\\n\\ndef hub_install(src,version,backup):\\n    # Stable local installer is independent of hub/MCP containers; signed source only.\\n    root=Path(settings().get('hub_path',str(HUB)))\\n    if not root.is_absolute() or root.resolve()!=root or not root.is_dir() or root.stat().st_uid!=0 or root.stat().st_mode&0o022: raise ValueError('Hubpad moet lokaal, root-beheerd en absoluut zijn')\\n    if version_tuple(version)<=version_tuple(version_at(root)): raise ValueError('Downgrade of herinstallatie geweigerd')\\n    run(['/bin/bash','/opt/codepug-updater/hub-install.sh',str(src),str(root),str(backup),version],timeout=1800)\\n\\ndef work(job):\\n    if urlsplit(os.environ.get('CP_HUB','')).scheme!='https': raise ValueError('Release vereist geverifieerde HTTPS naar hub')\\n    if not re.fullmatch('[a-f0-9]{24}',job['id']) or job['action'] not in ('release_agent','release_hub'): raise ValueError('Ongeldige job')\\n    if json.loads(trusted_file(POLICY,True).read_text()).get('allow_release_updates') is not True: raise ValueError('Release-updates lokaal niet toegestaan')\\n    kind=job['action'].split('_')[1]; v,_=parse_target(job['target'])\\n    if kind=='hub' and os.environ.get('CP_NODE')!='EB-UBU-HOME': raise ValueError('Hubupgrade uitsluitend HOME')\\n    backup=ROOT/'backups'/job['id']; backup.mkdir(parents=True,mode=0o700,exist_ok=False)\\n    with tempfile.TemporaryDirectory(dir=ROOT) as t:\\n        tmp=Path(t); data=verified_asset(job['target'],kind,tmp); src=tmp/'src';src.mkdir();extract(data,src,kind)\\n        if version_at(src)!=v: raise ValueError('Assetversie wijkt af')\\n        (agent_install if kind=='agent' else hub_install)(src,v,backup)\\n    return {'ok':True,'summary':'Release '+v+' ge\\u00efnstalleerd en gecontroleerd','backup':str(backup)}\\n\\nclass NoRedirect(HTTPRedirectHandler):\\n    def redirect_request(self,*args,**kwargs): return None\\n\\n\\ndef send_result(job):\\n    # The worker never imports code from the newly installed agent.\\n    hub=os.environ['CP_HUB'].rstrip('/')\\n    if not hub.startswith('https://'): raise ValueError('Resultaat vereist HTTPS naar hub')\\n    node=os.environ['CP_NODE']; token=os.environ['CP_TOKEN']\\n    raw=json.dumps({'node':node,'id':job['id'],'ok':job['result']['ok'],'result':job['result']}).encode()\\n    request=Request(hub+'/api/agent/result',data=raw,headers={'X-Node':node,'Authorization':'Bearer '+token,'Content-Type':'application/json'})\\n    with build_opener(NoRedirect()).open(request,timeout=20) as r:\\n        if not json.load(r).get('ok'): raise ValueError('Hub accepteert resultaat niet')\\n\\n\\ndef main():\\n    if not QUEUE.exists(): return\\n    job=json.loads(QUEUE.read_text())\\n    if job.get('state')=='queued':\\n        job['state']='working'; atomic_json(QUEUE,job)\\n        try: result=work(job)\\n        except Exception as e: result={'ok':False,'summary':'Release mislukt: '+type(e).__name__+'; controleer lokale updater en back-up','detail':str(e)[:200] if isinstance(e,ValueError) else 'Lokale diagnose vereist'}\\n        job['result']=result;job['state']='done';atomic_json(QUEUE,job)\\n    elif job.get('state')=='working':\\n        # Crash/power failure: never repeat a partially executed privileged upgrade.\\n        job['result']={'ok':False,'summary':'Updater onderbroken; handmatige herstelcontrole vereist'};job['state']='done';atomic_json(QUEUE,job)\\n    if job.get('state')=='done':\\n        try: send_result(job)\\n        except HTTPError as e:\\n            if e.code!=409: raise\\n            # Already recorded or no longer running; retain local record.\\n        archive=ROOT/'history';archive.mkdir(mode=0o700,exist_ok=True);os.replace(QUEUE,archive/(job['id']+'.json'))\\nif __name__=='__main__': main()\\n\", \"release/protocol.py\": \"\\\"\\\"\\\"Stable release protocol v1: signed manifest and fixed asset names.\\\"\\\"\\\"\\nimport re, hashlib, json\\nVERSION = re.compile(r'(?:0|[1-9][0-9]{0,3})\\\\.(?:0|[1-9][0-9]{0,3})\\\\.(?:0|[1-9][0-9]{0,3})')\\nTARGET = re.compile(r'([^@]+)@([a-f0-9]{64})')\\nASSETS = ('codepug-agent.zip','codepug-hub.zip')\\ndef version_tuple(v):\\n    if not isinstance(v,str) or not VERSION.fullmatch(v): raise ValueError('Ongeldige releaseversie (x.y.z)')\\n    return tuple(map(int,v.split('.')))\\ndef parse_target(t):\\n    m=TARGET.fullmatch(t) if isinstance(t,str) else None\\n    if not m: raise ValueError('Doel: x.y.z@sha256 (64 hextekens)')\\n    version_tuple(m[1]); return m[1],m[2]\\ndef digest(data): return hashlib.sha256(data).hexdigest()\\ndef manifest(data, target):\\n    v,h=parse_target(target)\\n    if digest(data)!=h: raise ValueError('Manifestchecksum wijkt af')\\n    d=json.loads(data)\\n    if not isinstance(d,dict) or d.get('schema')!=1 or d.get('version')!=v or d.get('updater_protocol')!=1: raise ValueError('Manifestprotocol of versie onjuist')\\n    a=d.get('assets')\\n    if not isinstance(a,dict) or set(a)!=set(ASSETS): raise ValueError('Onjuiste assets')\\n    for x in a.values():\\n        if not isinstance(x,dict) or not re.fullmatch('[a-f0-9]{64}',str(x.get('sha256',''))) or type(x.get('size')) is not int or not 0<x['size']<=32*1024*1024: raise ValueError('Ongeldige assetmetadata')\\n    return d\\n\", \"release/hub-install.sh\": \"#!/usr/bin/env bash\\nset -Eeuo pipefail\\nsrc=$(realpath \\\"$1\\\"); dst=$(realpath \\\"$2\\\"); backup=$(realpath \\\"$3\\\"); version=$4\\n[[ $EUID == 0 && \\\"$version\\\" =~ ^[0-9]+\\\\.[0-9]+\\\\.[0-9]+$ && \\\"$src\\\" != \\\"$dst\\\" ]]\\ncd \\\"$dst\\\"\\ntest -s .env; test -f compose.yaml\\n# Never overwrite the currently installed version's image tag.\\nif [[ -f VERSION ]]; then\\n  python3 - \\\"$version\\\" <<'PYVER'\\nimport pathlib,sys\\nold=tuple(map(int,pathlib.Path('VERSION').read_text().strip().split('.')))\\nnew=tuple(map(int,sys.argv[1].split('.')))\\nif new<=old: raise SystemExit('Release must be newer than installed hub')\\nPYVER\\nfi\\n# Existing compose config stays authoritative; only our two image references change.\\nservices=(hub)\\nif [[ -n $(docker compose --profile mcp ps -q --status running mcp) ]]; then services+=(mcp); fi\\ncp -a hub mcp_gateway.py Dockerfile Dockerfile.mcp compose.yaml .env \\\"$backup/\\\"\\nif [[ -f VERSION ]]; then cp -a VERSION \\\"$backup/\\\"; fi\\n# Online SQLite backup, streamed out instead of stored in limited container tmpfs.\\ndocker compose exec -T hub python -c 'import sqlite3,os,sys; a=sqlite3.connect(os.getenv(\\\"DB_PATH\\\",\\\"/data/homelab.sqlite3\\\")); b=sqlite3.connect(\\\":memory:\\\"); a.backup(b); sys.stdout.buffer.write(b.serialize())' > \\\"$backup/homelab.sqlite3\\\"\\ntest -s \\\"$backup/homelab.sqlite3\\\"\\npython3 - \\\"$backup/homelab.sqlite3\\\" <<'PYDB'\\nimport sqlite3,sys\\nwith sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True) as c:\\n    if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise SystemExit('SQLite backup integrity check failed')\\nPYDB\\nrollback(){\\n  trap - ERR INT TERM\\n  echo 'Hubupgrade mislukt; vorige broncode en images herstellen' >&2\\n  rm -rf hub; cp -a \\\"$backup/hub\\\" hub\\n  cp -a \\\"$backup/mcp_gateway.py\\\" \\\"$backup/Dockerfile\\\" \\\"$backup/Dockerfile.mcp\\\" \\\"$backup/compose.yaml\\\" .\\n  if [[ -f \\\"$backup/VERSION\\\" ]]; then cp -a \\\"$backup/VERSION\\\" .; else rm -f VERSION; fi\\n  docker compose --profile mcp up -d --no-build --wait --wait-timeout 120 \\\"${services[@]}\\\" || echo 'Rollback vereist lokale interventie' >&2\\n  exit 1\\n}\\ntrap rollback ERR INT TERM\\ncp -a \\\"$src/hub/.\\\" hub/\\ncp -a \\\"$src/mcp_gateway.py\\\" \\\"$src/Dockerfile\\\" \\\"$src/Dockerfile.mcp\\\" .\\ncp -a \\\"$src/VERSION\\\" .\\n# Refuse custom/unknown image definitions instead of rebuilding an existing rollback tag.\\npython3 - \\\"$version\\\" <<'PY'\\nimport re,sys,pathlib\\np=pathlib.Path('compose.yaml'); s=p.read_text()\\nfor name in ('hub','mcp'):\\n    s,n=re.subn(r'(?m)(^\\\\s*image:\\\\s*[\\\\'\\\\\\\"]?codepug-homelab-'+name+r':)[0-9]+\\\\.[0-9]+(?:\\\\.[0-9]+)?(?=[\\\\s\\\\'\\\\\\\"]|$)',lambda m:m[1]+sys.argv[1],s)\\n    if n!=1: raise SystemExit('Onbekende Compose imageconfiguratie; stop veilig')\\np.write_text(s)\\nPY\\ndocker compose --profile mcp build \\\"${services[@]}\\\"\\ndocker compose --profile mcp up -d --no-build --wait --wait-timeout 120 \\\"${services[@]}\\\"\\ndocker compose exec -T hub python -c 'import json,sys; from urllib.request import urlopen; sys.exit(0 if json.load(urlopen(\\\"http://127.0.0.1:8780/healthz\\\",timeout=5))[\\\"version\\\"]==sys.argv[1] else 1)' \\\"$version\\\"\\nif [[ \\\" ${services[*]} \\\" == *' mcp '* ]]; then\\n  # MCP must actually expose the release tools on its local endpoint, not just run.\\n  docker compose exec -T mcp python - <<'PYMCP'\\nimport json\\nfrom urllib.request import Request,urlopen\\nurl='http://127.0.0.1:8781/mcp'\\ndef rpc(method,params,ident,version=None):\\n    headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream'}\\n    if version: headers['MCP-Protocol-Version']=version\\n    req=Request(url,data=json.dumps({'jsonrpc':'2.0','id':ident,'method':method,'params':params}).encode(),headers=headers)\\n    with urlopen(req,timeout=15) as r:\\n        if 'text/event-stream' in r.headers.get('Content-Type',''):\\n            for line in r:\\n                if line.startswith(b'data:'):\\n                    d=json.loads(line[5:]);\\n                    if d.get('id')==ident: return d['result']\\n            raise RuntimeError('MCP event result missing')\\n        return json.load(r)['result']\\ninit=rpc('initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'codepug-updater','version':'1'}},1)\\nnames={t['name'] for t in rpc('tools/list',{},2,init['protocolVersion'])['tools']}\\nif not {'homelab_overview','homelab_request_release','homelab_release_status'}<=names: raise RuntimeError('MCP tool catalog incomplete')\\nPYMCP\\nfi\\ntrap - ERR INT TERM\\nprintf 'Hub %s gecontroleerd; back-up %s\\\\n' \\\"$version\\\" \\\"$backup\\\"\\n\", \"release/codepug-updater.service\": \"[Unit]\\nDescription=CodePug independent signed release updater\\nAfter=network-online.target\\n[Service]\\nType=oneshot\\nEnvironmentFile=/etc/codepug-agent/agent.env\\nExecStart=/usr/bin/python3 -u /opt/codepug-updater/updater.py\\nUser=root\\nUMask=0077\\nTimeoutStartSec=2400\\nNoNewPrivileges=yes\\nPrivateTmp=yes\\nProtectHome=yes\\n\", \"release/codepug-updater.timer\": \"[Unit]\\nDescription=Poll durable CodePug release queue\\n[Timer]\\nOnBootSec=30s\\nOnUnitInactiveSec=30s\\nUnit=codepug-updater.service\\n[Install]\\nWantedBy=timers.target\\n\", \"VERSION\": \"1.4.1\\n\"}")
INSTALLER_PROGRAM = "#!/usr/bin/env python3\n\"\"\"Personal CodePug installer for a NEW Linux/systemd host.\"\"\"\nimport os, json, pathlib, shutil, subprocess, sys\nfrom urllib.parse import urlsplit\nP=pathlib.Path\ndef run(*args):\n    subprocess.run(args,check=True,timeout=60)\ndef main():\n    if os.geteuid()!=0: raise SystemExit('Gebruik: sudo python3 '+sys.argv[0])\n    if not shutil.which('systemctl') or not shutil.which('openssl') or not P('/run/systemd/system').is_dir():\n        raise SystemExit('Linux met systemd, Python 3 en OpenSSL vereist.')\n    config=P('/etc/codepug-agent')\n    agent=P('/opt/codepug-agent')\n    updater=P('/opt/codepug-updater')\n    state=P('/var/lib/codepug-updater')\n    units=P('/etc/systemd/system')\n    unitnames=('codepug-agent.service','codepug-updater.service','codepug-updater.timer')\n    roots=(config,agent,updater,state)\n    if any(p.exists() or p.is_symlink() for p in (*roots,*(units/n for n in unitnames))):\n        raise SystemExit('Bestaande installatie aangetroffen. Gebruik de ondertekende upgrade; niets gewijzigd.')\n    if input('Nieuwe CodePug-agent installeren op deze server? [ja/N] ').strip().lower()!='ja':\n        raise SystemExit('Afgebroken; niets gewijzigd.')\n    created=[]\n    installed=[]\n    try:\n        for path,mode in zip(roots,(0o700,0o755,0o700,0o700)):\n            path.mkdir(mode=mode);created.append(path)\n        def write(path,data,mode):\n            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)\n            installed.append(path)\n            with os.fdopen(fd,'w') as stream: stream.write(data)\n        write(config/'agent.env',CONFIG,0o600)\n        write(config/'allowlist.json',FILES['agent/allowlist.json'],0o600)\n        for name in ('agent.py','release_protocol.py'):\n            compile(FILES['agent/'+name],name,'exec')\n            write(agent/name,FILES['agent/'+name],0o644)\n        write(agent/'VERSION',FILES['VERSION'],0o644)\n        for name in ('updater.py','protocol.py','hub-install.sh'):\n            write(updater/name,FILES['release/'+name],0o644)\n        for name in unitnames:\n            write(units/name,FILES[('agent/' if name=='codepug-agent.service' else 'release/')+name],0o644)\n        run('systemctl','daemon-reload')\n        run('systemctl','enable','--now','codepug-agent.service')\n        run('systemctl','is-active','--quiet','codepug-agent.service')\n        print('Agent geïnstalleerd. Controleer de heartbeat in het dashboard.')\n        print('Ondertekende updates blijven uit tot de eigenaar de releasesleutel configureert.')\n    except BaseException:\n        for name in unitnames:\n            subprocess.run(['systemctl','disable','--now',name],check=False,timeout=30)\n        for p in reversed(installed): p.unlink(missing_ok=True)\n        for p in reversed(created): shutil.rmtree(p)\n        subprocess.run(['systemctl','daemon-reload'],check=False,timeout=30)\n        raise\n"

def enrollment_installer(node,token,origin):
    from urllib.parse import urlsplit
    u=urlsplit(origin)
    if u.scheme!='https' or not u.hostname or u.username or u.password or u.path or u.query or u.fragment or not re.fullmatch(r'https://[A-Za-z0-9.-]+(?::[0-9]{1,5})?',origin):
        raise ValueError('Geldige HTTPS-dashboardorigin vereist')
    config='CP_NODE='+node+'\nCP_HUB='+origin+'\nCP_TOKEN='+token+'\nCP_INTERVAL=30\nCP_POLICY=/etc/codepug-agent/allowlist.json\n'
    return INSTALLER_PROGRAM+'\nCONFIG = '+repr(config)+'\nFILES = '+repr(INSTALLER_FILES)+'\nif __name__ == "__main__": main()\n'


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
        CREATE TABLE IF NOT EXISTS hub_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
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
        CREATE TABLE IF NOT EXISTS netalertx_observations (
            mac TEXT NOT NULL, instance TEXT NOT NULL, name TEXT NOT NULL,
            vendor TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
            ip TEXT NOT NULL, synced_at INTEGER NOT NULL,
            PRIMARY KEY(mac,instance)
        );
        CREATE TABLE IF NOT EXISTS netalertx_sync (
            instance TEXT PRIMARY KEY, synced_at INTEGER NOT NULL, ok INTEGER NOT NULL, count INTEGER NOT NULL
        );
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
            d['netalertx']=[dict(x) for x in c.execute('SELECT * FROM netalertx_observations WHERE mac=? ORDER BY instance',(d['mac'],))]
            result.append(d)
        return result



class NoNetAlertXRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        raise ValueError('NetAlertX redirect refused')


def netalertx_instances():
    # Deployment-owned configuration; never accepted from MCP or remote agents.
    raw=json.loads(os.getenv('NETALERTX_INSTANCES_JSON','[]'))
    if not isinstance(raw,list) or len(raw)>10: raise ValueError('Invalid NetAlertX configuration')
    seen=set()
    for cfg in raw:
        if not isinstance(cfg,dict): raise ValueError('Invalid NetAlertX instance')
        name=cfg.get('name','');url=cfg.get('url','');token=cfg.get('token','')
        if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',name) or name in seen: raise ValueError('Invalid NetAlertX name')
        if not isinstance(url,str) or not isinstance(token,str) or not token or len(token)>4096 or any(ord(x)<32 for x in token): raise ValueError('Invalid NetAlertX credentials')
        u=urlsplit(url)
        if u.scheme not in ('http','https') or not u.hostname or u.username or u.password or u.query or u.fragment or u.path not in ('','/'): raise ValueError('Invalid NetAlertX API origin')
        if u.scheme=='http' and cfg.get('allow_http') is not True: raise ValueError('HTTP requires explicit local opt-in')
        seen.add(name)
    return raw


def import_netalertx(c,instance,payload):
    if not isinstance(payload,dict) or payload.get('success') is not True or not isinstance(payload.get('devices'),list):
        raise ValueError('Unexpected NetAlertX response')
    rows=payload['devices']
    if len(rows)>10000: raise ValueError('Too many NetAlertX devices')
    stamp=now();count=0
    c.execute('DELETE FROM netalertx_observations WHERE instance=?',(instance,))
    for item in rows:
        if not isinstance(item,dict): continue
        mac=str(item.get('devMAC') or item.get('devMac') or '').lower()
        if not re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}',mac) or mac=='00:00:00:00:00:00' or int(mac[:2],16)&1: continue
        ip=str(item.get('devIP') or item.get('devLastIP') or '')
        try: ip=str(ipaddress.ip_address(ip))
        except ValueError: ip=''
        name=str(item.get('devName') or ip or mac)[:100]
        kind=str(item.get('devType') or '')[:80]
        vendor=str(item.get('devVendor') or '')[:100]
        status=str(item.get('devStatus') or 'unknown')[:40]
        # Never overwrite owner's label, candidate, ignore flag, or agent links.
        c.execute("""INSERT INTO devices(id,label,ip,mac,seen_at,source) VALUES(?,?,?,?,0,'netalertx')
                     ON CONFLICT(mac) WHERE mac!='' DO NOTHING""",(secrets.token_hex(12),name,ip,mac))
        c.execute('INSERT OR REPLACE INTO netalertx_observations VALUES(?,?,?,?,?,?,?,?)',(mac,instance,name,vendor,kind,status,ip,stamp))
        count+=1
    c.execute('INSERT OR REPLACE INTO netalertx_sync VALUES(?,?,1,?)',(instance,stamp,count))
    return count


def sync_netalertx(cfg):
    name=cfg['name']
    try:
        req=Request(cfg['url'].rstrip('/')+'/devices',headers={'Authorization':'Bearer '+cfg['token'],'Accept':'application/json'})
        with build_opener(NoNetAlertXRedirect()).open(req,timeout=10) as response:
            data=response.read(4*1024*1024+1)
        if len(data)>4*1024*1024: raise ValueError('Response too large')
        payload=json.loads(data)
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            import_netalertx(c,name,payload)
            c.commit()
    except Exception:
        # Keep previous successful observations. Do not log URLs or credentials.
        with db() as c:
            c.execute('INSERT INTO netalertx_sync VALUES(?,?,0,0) ON CONFLICT(instance) DO UPDATE SET ok=0',(name,now()))


def netalertx_worker():
    while True:
        try:
            for cfg in netalertx_instances(): sync_netalertx(cfg)
        except Exception:
            print('NetAlertX configuration or sync failed',flush=True)
        time.sleep(300)


def ensure_legacy_devices():
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        for node in TOKEN_MAP:
            if not c.execute('SELECT 1 FROM device_agents WHERE node=?',(node,)).fetchone():
                ident=secrets.token_hex(12)
                c.execute('INSERT INTO devices(id,label,kind,candidate,source) VALUES(?,?,?,?,?)',(ident,node,'linux',1,'registration'))
                c.execute('INSERT INTO device_agents(node,device_id) VALUES(?,?)',(node,ident))
        c.commit()


def discovery_settings(c):
    row=c.execute("SELECT value FROM hub_settings WHERE key='discovery'").fetchone()
    if row: return json.loads(row['value'])
    return {'agents':[x.strip() for x in os.getenv('DISCOVERY_AGENTS','').split(',') if x.strip()],
            'networks':[x.strip() for x in os.getenv('DISCOVERY_NETWORKS','').split(',') if x.strip()]}


def ingest_neighbors(c, observations):
    # Discovery is inventory only, never automatic enrollment or authorization.
    if not isinstance(observations,list): return
    for item in observations[:256]:
        if not isinstance(item,dict): continue
        try: ip=ipaddress.IPv4Address(str(item.get('ip','')))
        except ValueError: continue
        networks=[]
        for cidr in discovery_settings(c)['networks']:
            try:
                network=ipaddress.IPv4Network(cidr.strip(),strict=False)
                if network.prefixlen>=16: networks.append(network)
            except ValueError: continue
        if not any(ip in n and ip not in (n.network_address,n.broadcast_address) for n in networks): continue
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
    if action in ('start_container', 'stop_container', 'restart_container', 'docker_logs', 'docker_health_logs', 'docker_image_check', 'docker_update', 'service_status', 'service_restart'):
        if not CONTAINER_RE.fullmatch(target):
            raise ValueError('Geef een geldige containernaam op')
    elif action == 'wake_on_lan':
        if not re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}',target) or target=='00:00:00:00:00:00' or int(target[:2],16)&1:
            raise ValueError('Ongeldig MAC-adres')
        with db() as c:
            row=c.execute('SELECT seen_at,snapshot FROM nodes WHERE name=?',(node,)).fetchone()
            if not row or now()-row['seen_at']>180 or target not in json.loads(row['snapshot']).get('wol_targets',[]):
                raise ValueError('Geen actieve, lokaal geautoriseerde Wake-on-LAN-zender')
    elif action == 'file_copy':
        try:
            spec=json.loads(target)
            if not isinstance(spec,dict) or set(spec)!={'source','destination'} or spec['source']==spec['destination']: raise ValueError()
            for path in spec.values():
                if not isinstance(path,str) or not path.startswith('/') or len(path)>1024 or any(ord(x)<32 for x in path) or str(Path(path))!=path or '..' in Path(path).parts: raise ValueError()
        except (ValueError,TypeError):
            raise ValueError('Geef twee verschillende absolute bestandspaden op')
    elif action == 'file_inventory':
        if not target.startswith('/') or len(target)>1024 or any(ord(x)<32 for x in target) or str(Path(target))!=target or '..' in Path(target).parts:
            raise ValueError('Geef een absolute directory zonder relatieve onderdelen op')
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
        status='approved' if action in PROFILES[profile] and action!='docker_health_logs' else 'pending'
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


def release_preflight(c, target, members=None):
    v,_=parse_target(target)
    if os.getenv('COOKIE_SECURE','false').lower()!='true': raise ValueError('Release vereist HTTPS-dashboard met COOKIE_SECURE=true')
    expire_rollouts(c)
    nodes,host=release_members(c)
    if members is not None and members != [(n,'release_agent') for n in nodes]+[(host,'release_hub')]:
        raise ValueError('Agentregistratie gewijzigd; maak een nieuw releasevoorstel')
    if active_rollout(c) or c.execute("SELECT 1 FROM jobs WHERE status IN ('approved','running')").fetchone(): raise ValueError('Eerst lopend/goedgekeurd onderhoud afronden')
    if version_tuple(v)<=version_tuple(VERSION): raise ValueError('Release moet nieuwer zijn dan de hub')
    for n in nodes:
        r=c.execute('SELECT seen_at,snapshot FROM nodes WHERE name=?',(n,)).fetchone()
        if not r or now()-r['seen_at']>180: raise ValueError(n+': offline of verouderde heartbeat')
        snap=json.loads(r['snapshot'])
        if snap.get('updater_ready') is not True: raise ValueError(n+': updater niet gereed')
        if version_tuple(v)<=version_tuple(snap.get('agent_version','')): raise ValueError(n+': geen hogere versie')
    return nodes,host


def request_rollout(target,reason):
    with db() as c:
        c.execute('BEGIN IMMEDIATE'); nodes,host=release_preflight(c,target)
        if c.execute("SELECT 1 FROM rollouts WHERE status='pending'").fetchone(): raise ValueError('Er wacht al een releasevoorstel')
        rid=secrets.token_hex(12)
        c.execute('INSERT INTO rollouts VALUES(?,?,?,?,?,?)',(rid,target,'pending',now(),None,str(reason)[:300]))
        for pos,(node,action) in enumerate([(n,'release_agent') for n in nodes]+[(host,'release_hub')]):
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
            members=[(j['node'],j['action']) for j in c.execute('SELECT j.node,j.action FROM rollout_steps s JOIN jobs j ON s.job_id=j.id WHERE s.rollout_id=? ORDER BY s.position',(rid,))]
            release_preflight(c,r['target'],members)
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
        netalertx=[dict(x) for x in c.execute('SELECT * FROM netalertx_sync ORDER BY instance')]
        discovery=discovery_settings(c)
    for n in nodes.values():
        n['offline'] = now() - n['last_seen'] > 180
    ensure_legacy_devices()
    return {'generated_at': now(), 'devices':network_devices(), 'netalertx':netalertx, 'discovery':discovery, 'nodes': nodes, 'jobs': jobs, 'events': events,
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
            match = re.fullmatch(r'/api/mcp/jobs/([a-f0-9]{24})', path)
            if match:
                with db() as c:
                    row = c.execute('SELECT id,node,action,target,status,created_at,finished_at,result '
                                    'FROM jobs WHERE id=?', (match[1],)).fetchone()
                    if not row:
                        return self.send_json({'error': 'Onbekende opdracht'})
                    job = dict(row)
                    event(c, job['node'], 'mcp_check', 'Opdracht gelezen ' + job['id'])
                    c.commit()
                try:
                    job['result'] = json.loads(job['result']) if job['result'] else None
                except ValueError:
                    pass
                return self.send_json(job)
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
                    if node in discovery_settings(c)['agents']:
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
                        job=c.execute('SELECT action FROM jobs WHERE id=?',(job_id,)).fetchone()
                        fresh=payload.get('snapshot')
                        if status=='completed' and job and job['action']=='snapshot' and isinstance(fresh,dict):
                            fresh_serial=json.dumps(fresh,ensure_ascii=False)
                            if len(fresh_serial)<=450000:
                                c.execute('INSERT INTO nodes(name,seen_at,snapshot) VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET seen_at=excluded.seen_at,snapshot=excluded.snapshot',(node,now(),fresh_serial))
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
        if path == '/api/settings/discovery':
            agents=value.get('agents'); networks=value.get('networks')
            if not isinstance(agents,list) or not isinstance(networks,list) or len(agents)>100 or len(networks)>100 or any(not isinstance(n,str) or n not in registered_names() for n in agents):
                return self.send_json({'error':'Ongeldige netwerkverkenners'},400)
            try:
                parsed=[ipaddress.IPv4Network(n,strict=True) for n in networks if isinstance(n,str)]
                if len(parsed)!=len(networks) or any(n.prefixlen<16 for n in parsed): raise ValueError()
            except ValueError: return self.send_json({'error':'Gebruik IPv4-subnetten van /16 of kleiner'},400)
            with db() as c:
                c.execute("INSERT INTO hub_settings VALUES('discovery',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(json.dumps({'agents':sorted(set(agents)),'networks':sorted(set(map(str,parsed)))}),))
                event(c,'','settings_changed','Netwerkdetectie aangepast')
            return self.send_json({'ok':True})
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
                installer=enrollment_installer(name,token,str(value.get('origin','')))
            except ValueError as e:
                return self.send_json({'error':str(e)},400)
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
            return self.send_json({'node':name,'installer':installer},201)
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
    if os.getenv('NETALERTX_INSTANCES_JSON'):
        threading.Thread(target=netalertx_worker,daemon=True,name='netalertx-sync').start()
    server = ThreadingHTTPServer(('0.0.0.0', PORT), HubHandler)
    print('CodePug Homelab Control hub gestart op poort', PORT, flush=True)
    server.serve_forever()


if __name__ == '__main__':
    run()
