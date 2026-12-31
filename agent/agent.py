#!/usr/bin/env python3
"""CodePug Agent - restricted host runner. Outbound HTTP(S), no shell execution."""
import json
import os
from datetime import datetime
from http.client import HTTPConnection, HTTPException
import platform
import re
import shutil
import subprocess
import time
import tempfile
import stat
import heapq
import hashlib
import socket
import ipaddress
from pathlib import Path
from urllib.error import URLError, HTTPError
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler

NODE = os.environ.get('CP_NODE', platform.node())
HUB = os.environ.get('CP_HUB', '').rstrip('/')
TOKEN = os.environ.get('CP_TOKEN', '')
INTERVAL = int(os.environ.get('CP_INTERVAL', '30'))
VERSION = '1.4.1'
UPDATER_ROOT = Path('/var/lib/codepug-updater')
QUEUE = UPDATER_ROOT / 'job.json'
try:
    from .release_protocol import parse_target
except ImportError:
    from release_protocol import parse_target

def updater_ready():
    try:
        if not HUB.startswith('https://') or policy().get('allow_release_updates') is not True or not UPDATER_ROOT.is_dir(): return False
        for path,mask in [(Path('/opt/codepug-updater/updater.py'),0o022),(Path('/etc/codepug-agent/release.json'),0o077),(Path('/etc/codepug-agent/release-public.pem'),0o022),(POLICY_FILE,0o077)]:
            info=path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&mask: return False
        cfg=json.loads(Path('/etc/codepug-agent/release.json').read_text())
        if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',str(cfg.get('repository',''))) or not cfg.get('token'): return False
        return proc(['systemctl','is-active','--quiet','codepug-updater.timer'],timeout=5)['ok']
    except (OSError,ValueError,AttributeError,TypeError): return False


def queue_release(job):
    if not updater_ready(): return {'ok':False,'summary':'Release-updater niet lokaal geconfigureerd of toegestaan'}
    if job['action']=='release_hub' and NODE!='EB-UBU-HOME': return {'ok':False,'summary':'Hub alleen op HOME'}
    try:
        parse_target(job['target'])
        if not re.fullmatch('[a-f0-9]{24}',job['id']): raise ValueError('Ongeldige job-ID')
        fd,name=tempfile.mkstemp(dir=UPDATER_ROOT)
        try:
            with os.fdopen(fd,'w') as f:
                json.dump({**job,'state':'queued'},f); f.flush(); os.fsync(f.fileno())
            os.link(name,QUEUE) # atomic, never overwrite a queued job
        finally: Path(name).unlink(missing_ok=True)
        return None # independent updater reports final result
    except (OSError,ValueError): return {'ok':False,'summary':'Releasejob kon niet veilig worden klaargezet'}

POLICY_FILE = Path(os.environ.get('CP_POLICY', '/etc/codepug-agent/allowlist.json'))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None


def call(path, value=None):
    headers = {'Authorization': 'Bearer ' + TOKEN, 'X-Node': NODE}
    data = None
    if value is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps({'node': NODE, **value}).encode('utf-8')
    req = Request(HUB + path, data=data, headers=headers)
    with (build_opener(NoRedirect()).open(req, timeout=15) if HUB.startswith('https://') else urlopen(req, timeout=15)) as resp:
        return json.load(resp)


def proc(args, timeout=30, limit=4000):
    """Fixed argv only: NEVER use shell=True or interpolate commands."""
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False,
                           env={**os.environ, 'DEBIAN_FRONTEND': 'noninteractive', 'LC_ALL': 'C'})
        return {'ok': p.returncode == 0, 'exit_code': p.returncode,
                'output': (p.stdout + '\n' + p.stderr)[-limit:] if limit is not None else p.stdout,
                'stderr': p.stderr[-500:]}
    except (OSError, subprocess.TimeoutExpired) as e:
        return {'ok': False, 'exit_code': -1, 'output': str(e)[:500]}


def memory():
    try:
        m = {}
        for line in Path('/proc/meminfo').read_text().splitlines():
            key, _, val = line.partition(':')
            if key in ('MemTotal', 'MemAvailable'):
                m[key] = int(val.strip().split()[0]) * 1024
        return {'total': m['MemTotal'], 'available': m['MemAvailable']}
    except (ValueError, OSError, KeyError):
        return {}


def docker_status():
    compose_keys = ('project','service','depends_on')
    if policy().get('docker_compose_paths') is True:
        compose_keys += ('project.working_dir','project.config_files')
    # Query specific labels individually: Docker's comma-separated Labels field
    # is ambiguous when a dependency or config-file label contains commas.
    fields = ['"'+key+'":{{json .'+key+'}}' for key in ('Names','Image','State','Status','Networks')]
    fields += ['"'+key+'":{{json (.Label "com.docker.compose.'+key+'")}}' for key in compose_keys]
    r = proc(['docker', 'ps', '-a', '--format', '{'+','.join(fields)+'}'], timeout=12, limit=None)
    if not r['ok']:
        return {'error': r.get('stderr') or r['output'][-300:], 'containers': []}
    out = []
    for line in r['output'].splitlines():
        try:
            val = json.loads(line)
            labels = {key: val[key][:500] for key in compose_keys if isinstance(val.get(key),str) and val[key]}
            status = str(val.get('Status', ''))
            health = re.search(r'\((healthy|unhealthy|health: starting)\)', status)
            out.append({'name': val.get('Names', ''), 'image': val.get('Image', ''),
                        'state': val.get('State', ''), 'status': status,
                        'health': health[1].removeprefix('health: ') if health else 'unknown',
                        'networks': str(val.get('Networks') or '').split(',')[:32] if val.get('Networks') else [],
                        'compose': {key: labels[key] for key in ('project','service','project.working_dir','project.config_files','depends_on') if key in labels}})
        except json.JSONDecodeError:
            continue
    return {'containers': out[:150], 'count': len(out), 'truncated': len(out) > 150}


def apt_packages():
    r = proc(['apt', 'list', '--upgradable'], timeout=30, limit=None)
    names = []
    details = []
    if r['ok']:
        for line in r['output'].splitlines():
            if '/' in line and 'upgradable from:' in line:
                names.append(line.split('/')[0])
                details.append(line[:300])
    return {'count': len(names), 'packages': names[:300], 'details': details[:300], 'checked_at': int(time.time()), 'truncated': len(names) > 300,
            'note': 'Lokaal gecachete apt-lijst (geen apt-get update uitgevoerd)',
            'error': '' if r['ok'] else r.get('stderr') or r['output'][-250:]}



def network_neighbors():
    """Passive IPv4 neighbor cache from the designated LAN observer."""
    if policy().get('network_discovery') is not True: return []
    r=proc(['ip','-j','-4','neigh','show'],timeout=5,limit=None)
    if not r['ok']: return []
    try:
        return [{'ip':x.get('dst',''),'mac':x.get('lladdr','')} for x in json.loads(r['output']) if x.get('lladdr') and not set(x.get('state',[])) & {'FAILED','INCOMPLETE'}][:256]
    except (ValueError,TypeError,AttributeError): return []


def diagnostic_snapshot():
    """Bounded, read-only host measurements. No environment or credentials."""
    mounts = proc(['findmnt','-rn','-t','cifs,nfs,nfs4','-o','TARGET,SOURCE,FSTYPE'], timeout=8, limit=12000)
    expected = []
    try:
        for line in Path('/etc/fstab').read_text().splitlines():
            fields = line.split()
            if len(fields) >= 3 and not line.lstrip().startswith('#') and fields[2] in ('cifs','nfs','nfs4'):
                expected.append({'source':fields[0], 'target':fields[1], 'type':fields[2]})
    except OSError:
        pass
    inventory = []
    for c in docker_status().get('containers', [])[:40]:
        name = c['name']
        if not SAFE_NAME.fullmatch(name):
            continue
        r = proc(['docker','inspect','--format','{{json .Mounts}}','--',name],timeout=5,limit=None)
        try:
            if r['ok']:
                inventory.append({'name':name,'mounts':[{k:m.get(k) for k in ('Source','Destination','Type','RW')} for m in json.loads(r['output'])]})
        except (ValueError,TypeError):
            pass
    usage = []
    paths=sorted({m['Source'] for c in inventory for m in c['mounts'] if isinstance(m.get('Source'),str) and m['Source'].startswith('/') and not private_path(m['Source'])})
    for path in paths[:5]:
        if Path(path).is_dir():
            r = proc(['du','-sxB1','--',path], timeout=10)
            usage.append({'path':path,'ok':r['ok'],'output':r['output'][:1000]})
    return {'measured_at':int(time.time()),'mounts':mounts['output'],'expected_mounts':expected,'docker_mounts':inventory,'disk_usage':usage,'storage':storage_inventory()}


def valid_wol_mac(mac):
    return bool(re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}',mac)) and mac!='00:00:00:00:00:00' and not int(mac[:2],16)&1


def wol_targets(p):
    # Local owner explicitly chooses MAC and broadcast address, never remote input.
    raw=p.get('wol_targets')
    if not isinstance(raw,dict): return {}
    result={}
    for mac,broadcast in raw.items():
        if not isinstance(mac,str) or not valid_wol_mac(mac) or not isinstance(broadcast,str): continue
        try:
            ip=ipaddress.IPv4Address(broadcast)
            if ip.is_multicast or ip.is_loopback or ip.is_unspecified: continue
        except ValueError: continue
        result[mac]=str(ip)
    return result


def wol_interfaces():
    result=[]
    if not shutil.which('ethtool'): return result
    for interface in sorted(Path('/sys/class/net').glob('*'))[:32]:
        if not (interface/'device').exists() or not re.fullmatch(r'[A-Za-z0-9_.-]{1,15}',interface.name): continue
        try: mac=(interface/'address').read_text().strip().lower()
        except OSError: continue
        if not valid_wol_mac(mac): continue
        r=proc(['ethtool',interface.name],timeout=2)
        supports=re.search(r'^\s*Supports Wake-on:\s*([a-z]+)',r['output'],re.M)
        enabled=re.search(r'^\s*Wake-on:\s*([a-z]+)',r['output'],re.M)
        if supports:
            result.append({'interface':interface.name,'mac':mac,'magic_supported':'g' in supports[1],'magic_enabled':bool(enabled and 'g' in enabled[1])})
    return result


def wake_device(mac,p):
    targets=wol_targets(p)
    if mac not in targets: return {'ok':False,'summary':'Wake-on-LAN target not locally authorized'}
    packet=b'\xff'*6+bytes.fromhex(mac.replace(':',''))*16
    try:
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET,socket.SO_BROADCAST,1)
            sock.settimeout(3)
            sock.sendto(packet,(targets[mac],9))
    except OSError:
        return {'ok':False,'summary':'Wake-on-LAN packet could not be sent'}
    return {'ok':True,'summary':'Magic packet sent; device startup not yet verified'}


def home_checks():
    """Only fixed local endpoints. Never return response bodies or follow redirects."""
    checks = {}
    for name, port, path in [('immich', 2283, '/api/server/version'), ('homarr', 7575, '/')]:
        conn = HTTPConnection('127.0.0.1', port, timeout=2)
        try:
            conn.request('GET', path)
            response = conn.getresponse()
            checks[name] = {'http': response.status}
            if name == 'immich' and response.status == 200:
                data = json.loads(response.read(1024))
                parts = [data[k] for k in ('major', 'minor', 'patch')]
                if all(type(v) is int and 0 <= v < 100000 for v in parts):
                    checks[name]['version'] = '.'.join(map(str, parts))
        except (OSError, HTTPException, ValueError, KeyError, TypeError, RecursionError):
            checks.setdefault(name, {'http': None})
        finally:
            conn.close()

    fields = ('ActiveState', 'SubState', 'Result', 'UnitFileState', 'NextElapseUSecRealtime')
    for unit in ('immich-foto.service', 'immich-qnap.service', 'immich-qnap.timer'):
        result = proc(['systemctl', 'show', '--property=' + ','.join(fields), '--', unit], timeout=3)
        info = {}
        if result['ok']:
            for line in result['output'].splitlines():
                key, _, value = line.partition('=')
                if key in fields:
                    info[key] = value[:80]
        checks[unit] = info
    checks['last_verified'] = verified_backup(Path('/var/lib/immich-qnap/laatste-controle'))
    return checks


def verified_backup(marker):
    try:
        stamp, snapshot_id = marker.read_text().split()
        when = datetime.fromisoformat(stamp)
        if when.tzinfo and re.fullmatch('[a-f0-9]{8,64}', snapshot_id):
            return {'at': when.isoformat(), 'snapshot': snapshot_id[:12],
                    'age_seconds': int(time.time() - when.timestamp())}
    except (OSError, ValueError, OverflowError):
        pass
    return None


def operational_checks():
    checks = {'checked_at': int(time.time())}
    try:
        run = shutil.disk_usage('/run')
        checks['run'] = {'total': run.total, 'free': run.free}
    except OSError:
        pass
    audit = proc(['dpkg', '--audit'], timeout=5)
    checks['dpkg'] = ('unknown' if not audit['ok'] else
                      'attention' if audit['output'].strip() else 'ok')
    if NODE == 'EB-UBU-HOME':
        checks['home'] = home_checks()
    return checks


def snapshot(include_packages=True, previous_packages=None):
    drive = shutil.disk_usage('/')
    try:
        uptime = float(Path('/proc/uptime').read_text().split()[0])
    except (OSError, ValueError):
        uptime = 0
    try:
        load = list(os.getloadavg())
    except OSError:
        load = []
    data = {'agent_version': VERSION, 'hostname': NODE, 'platform': platform.platform(), 'uptime_s': int(uptime),
            'memory': memory(), 'disk': {'total': drive.total, 'free': drive.free},
            'updater_ready': updater_ready(), 'load': load, 'docker': docker_status(), 'packages':
            apt_packages() if include_packages else (previous_packages or {})}
    data['diagnostics'] = diagnostic_snapshot() if include_packages else {}
    if include_packages:
        data['diagnostics']['checks'] = operational_checks()
    data['network_neighbors'] = network_neighbors()
    data['storage'] = storage_inventory()
    data['wol_targets'] = sorted(wol_targets(policy()))
    data['wol_interfaces'] = wol_interfaces() if include_packages else []
    return data


def central_policy(p):
    """Explicit local opt-in delegates bounded operational permissions to the hub.
    Release signing, configured Compose paths and backup paths remain local."""
    if p.get('central_management') is not True:
        return p
    names=[c['name'] for c in docker_status().get('containers',[]) if SAFE_NAME.fullmatch(c['name'])]
    return {**p,'restart_containers':names,'log_containers':names,
            'image_checks':names,'allow_apt_refresh':True,'allow_apt_upgrade':True,
            'allow_network_diagnosis':True,'allow_reboot':True,
            'allow_mount_recovery':True,'allow_lidarr_cache_cleanup':True}


def policy():
    try:
        p = json.loads(POLICY_FILE.read_text())
        return {'log_containers': [str(x) for x in p.get('log_containers', [])] if isinstance(p.get('log_containers'),list) else [],
                'allow_apt_refresh': p.get('allow_apt_refresh') is True,
                'allow_apt_upgrade': p.get('allow_apt_upgrade') is True,
                'restart_containers': [str(x) for x in p.get('restart_containers', [])] if isinstance(p.get('restart_containers'),list) else [],
                **{k:p.get(k) for k in ('image_checks','compose_updates','services','allow_network_diagnosis','allow_reboot','backup_paths','allow_release_updates','allow_mount_recovery','allow_lidarr_cache_cleanup','central_management','network_discovery','mount_recovery_paths','wol_targets','file_transfer_roots','docker_compose_paths')}}
    except (OSError, ValueError, TypeError, AttributeError):
        return {'allow_apt_refresh': False, 'allow_apt_upgrade': False,
                'restart_containers': []}


def redact_logs(text):
    # Best effort: logs may still contain sensitive values; local opt-in is required.
    text = re.sub(r'(?i)(bearer\s+)[^\s,;]+', r'\1[REDACTED]', text)
    text = re.sub(r'(?i)(["\']?(?:password|passwd|token|api[_-]?key|secret|authorization)["\']?\s*[:=]\s*)(?:"[^"\n]*"|\'[^\'\n]*\'|[^\s,;]+)', r'\1[REDACTED]', text)
    return re.sub(r'(https?://)[^/\s:@]+:[^/\s@]+@', r'\1[REDACTED]@', text)


def execute(action, target, current_policy=None):
    p = current_policy if current_policy is not None else central_policy(policy())
    if action == 'snapshot':
        return {'ok': True, 'summary': 'Status opnieuw opgevraagd', 'snapshot': snapshot()}
    if action in EXTRA_ACTIONS:
        return extra_execute(action, target, p)
    if action == 'docker_logs' and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', target) and target in p.get('log_containers', []):
        result = proc(['docker', 'logs', '--tail', '100', '--timestamps', '--', target], timeout=15)
        result['output'] = redact_logs(result['output'])
        result.pop('stderr', None)
    elif action == 'docker_health_logs' and SAFE_NAME.fullmatch(target) and target in p.get('log_containers', []):
        result = proc(['docker','inspect','--format','{{json .State.Health}}','--',target], timeout=15, limit=None)
        if result['ok']:
            try:
                health = json.loads(result['output'])
                entries = (health or {}).get('Log', [])[-5:]
                result['output'] = json.dumps([{'Start':e.get('Start'), 'End':e.get('End'), 'ExitCode':e.get('ExitCode'), 'Output':redact_logs(str(e.get('Output','')))[:1000]} for e in entries], ensure_ascii=False)
            except (ValueError, TypeError, AttributeError):
                result = {'ok':False,'output':'Ongeldige healthcheck-uitvoer'}
        else:
            result['output'] = 'Docker healthcheck kon niet worden gelezen'
        result.pop('stderr',None)
    elif action == 'apt_simulate':
        result = proc(['apt-get', '-s', 'upgrade'], timeout=120)
    elif action == 'apt_refresh' and p.get('allow_apt_refresh'):
        result = proc(['apt-get', 'update'], timeout=300)
    elif action == 'apt_upgrade' and p.get('allow_apt_upgrade'):
        backup = maintenance_backup(p)
        if not backup['ok']: return backup
        result = proc(['apt-get', '-y', 'upgrade'], timeout=1800)
    elif action == 'restart_container' and target in p.get('restart_containers', []) and SAFE_NAME.fullmatch(target):
        result = proc(['docker', 'restart', '--time', '20', target], timeout=90)
    else:
        return {'ok': False, 'summary': 'Geblokkeerd door lokale agent-allowlist', 'output': ''}
    result['summary'] = action + ((' ' + target) if target else '') + (' geslaagd' if result['ok'] else ' mislukt')
    return result



SAFE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
EXTRA_ACTIONS = ('file_copy','wake_on_lan','file_inventory','disk_diagnosis','cleanup_apt_cache','cleanup_lidarr_cache','start_container','stop_container','schedule_shutdown','mount_recovery','docker_image_check','docker_update','service_status','service_restart','network_diagnosis','schedule_reboot','maintenance_backup')


def maintenance_backup(p, extra=()):
    # Configuration backup only, not a volume/database backup. Explicit local paths.
    import tarfile
    import tempfile
    paths = p.get('backup_paths')
    if not isinstance(paths, list) or not paths or len(paths)>30:
        return {'ok':False,'summary':'Back-up geblokkeerd: configureer backup_paths lokaal'}
    try:
        root = Path('/var/backups/codepug-agent')
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or root.stat().st_uid != 0 or root.stat().st_mode & 0o077:
            raise ValueError('Onveilige back-upmap')
        with tempfile.NamedTemporaryFile(dir=root, prefix='config-', suffix='.tar.gz', delete=False) as f:
            dest = f.name
        try:
            with tarfile.open(dest, 'w:gz', dereference=False) as archive:
                for raw in [*paths, *extra]:
                    path = Path(raw)
                    if not path.is_absolute() or not path.is_file() or path.is_symlink() or path.stat().st_size > 20*1024*1024:
                        raise ValueError('Alleen reguliere configuratiebestanden tot 20 MiB')
                    archive.add(path, arcname=str(path).lstrip('/'), recursive=False)
        except Exception:
            Path(dest).unlink(missing_ok=True)
            raise
        return {'ok':True,'summary':'Configuratieback-up gemaakt','output':dest}
    except (OSError, ValueError, TypeError, tarfile.TarError) as e:
        return {'ok':False,'summary':'Configuratieback-up mislukt','output':str(e)[:300]}


# Filesystem discovery is dynamic; never assume a hostname or container name.
PSEUDO_FS = {'proc','sysfs','devtmpfs','devpts','tmpfs','cgroup','cgroup2','securityfs','debugfs','tracefs','pstore','mqueue','hugetlbfs','configfs','fusectl','autofs','nsfs','bpf','ramfs'}
REMOTE_FS = {'cifs','smb3','nfs','nfs4','sshfs','fuse.sshfs','9p','ceph','glusterfs'}
PRIVATE_ROOTS = ('/proc','/sys','/dev','/run','/etc','/root','/home','/var/lib/codepug-updater','/opt/codepug-agent','/opt/codepug-updater')

def private_path(path):
    return any(path==x or path.startswith(x+'/') for x in PRIVATE_ROOTS)

def storage_inventory():
    r=proc(['findmnt','-J','-l','-o','TARGET,FSTYPE,SIZE,USED,AVAIL','-b'],timeout=8,limit=None)
    if not r['ok']: return []
    try:
        return [{'path':m['target'],'type':m['fstype'],'remote':m['fstype'] in REMOTE_FS,
                 **{k:m.get(k) for k in ('size','used','avail')}}
                for m in json.loads(r['output']).get('filesystems',[])
                if m.get('fstype') not in PSEUDO_FS and isinstance(m.get('target'),str)
                and not private_path(m['target'])][:256]
    except (ValueError,TypeError,KeyError): return []

def file_inventory(target):
    """Bounded metadata scan of an absolute directory, without file contents."""
    root=Path(target)
    if not root.is_absolute() or str(root)!=target or '..' in root.parts or private_path(target):
        return {'ok':False,'summary':'Ongeldige of beschermde directory'}
    try:
        if root.resolve()!=root or not root.is_dir(): raise ValueError()
        device=root.stat().st_dev
    except (OSError,ValueError):
        return {'ok':False,'summary':'Map ontbreekt of is een symlink'}
    started=time.monotonic()
    count=0; total=0; largest=[]; incomplete=False; errors=0; directories={}
    mount_paths={m['path'] for m in storage_inventory()}
    def walk_error(exc):
        nonlocal errors
        errors+=1
    # fwalk uses directory descriptors and does not follow directory symlinks.
    for directory,dirs,files,fd in os.fwalk(root,topdown=True,onerror=walk_error,follow_symlinks=False):
        if count>=50000 or time.monotonic()-started>15:
            incomplete=True;break
        for name in list(dirs):
            p=os.path.join(directory,name)
            try:
                info=os.stat(name,dir_fd=fd,follow_symlinks=False)
                if private_path(p) or p in mount_paths or info.st_dev!=device or not stat.S_ISDIR(info.st_mode):
                    dirs.remove(name)
            except OSError:
                dirs.remove(name);errors+=1
        for name in files:
            count+=1
            if count>50000 or time.monotonic()-started>15:
                incomplete=True;break
            try:
                info=os.stat(name,dir_fd=fd,follow_symlinks=False)
                if info.st_dev!=device or not stat.S_ISREG(info.st_mode): continue
                relative=Path(directory,name).relative_to(root)
                total+=info.st_size
                top=relative.parts[0] if len(relative.parts)>1 else '.'
                directories[top]=directories.get(top,0)+info.st_size
                item=(info.st_size,str(relative)[:500])
                if len(largest)<30: heapq.heappush(largest,item)
                elif item>largest[0]: heapq.heapreplace(largest,item)
            except OSError: errors+=1
        if incomplete: break
    return {'ok':True,'summary':'Bestandsinventarisatie (alleen metadata)','root':str(root),
            'entries_examined':count,'logical_bytes':total,'partial':incomplete or bool(errors),
            'errors':errors,'largest':[{'bytes':n,'relative_path':p} for n,p in sorted(largest,reverse=True)],
            'directories':[{'relative_path':p,'bytes':n} for p,n in sorted(directories.items(),key=lambda x:x[1],reverse=True)[:30]]}


def transfer_path(path,p,role):
    """Only locally configured roots on the expected mounted filesystem."""
    if not isinstance(path,str) or len(path)>1024 or any(ord(x)<32 for x in path):
        raise ValueError('Invalid path')
    q=Path(path)
    if not q.is_absolute() or str(q)!=path or '..' in q.parts or private_path(path) or q.resolve()!=q:
        raise ValueError('Protected or noncanonical path')
    roots=p.get('file_transfer_roots')
    if not isinstance(roots,list): raise ValueError('No transfer roots')
    for cfg in roots:
        if not isinstance(cfg,dict) or cfg.get(role) is not True: continue
        base=Path(str(cfg.get('path','')))
        mount=Path(str(cfg.get('mount','')))
        if not base.is_absolute() or not mount.is_absolute() or base==Path('/') or base.resolve()!=base or mount.resolve()!=mount: continue
        if not q.is_relative_to(base) or q==base or not base.is_relative_to(mount): continue
        if not os.path.ismount(mount): continue
        expected=cfg.get('source')
        actual=proc(['findmnt','-rn','-M',str(mount),'-o','SOURCE'],timeout=5)
        if not isinstance(expected,str) or not expected or not actual['ok'] or actual['output'].strip()!=expected: continue
        if q.parent.stat().st_dev!=base.stat().st_dev or base.stat().st_dev!=mount.stat().st_dev: continue
        return q
    raise ValueError('Path or expected mount not locally authorized')


def copy_verified(target,p):
    """Copy one regular file, verify both copies, publish without replacement.
    Never delete or rename the source. Never execute a shell.
    """
    temp=None; parentfd=None; sourcefd=None
    started=time.monotonic()
    try:
        spec=json.loads(target)
        if not isinstance(spec,dict) or set(spec)!={'source','destination'}: raise ValueError('Invalid copy request')
        src=transfer_path(spec['source'],p,'read')
        dst=transfer_path(spec['destination'],p,'write')
        if src==dst: raise ValueError('Identical paths')
        sourcefd=os.open(src,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        initial=os.fstat(sourcefd)
        if not stat.S_ISREG(initial.st_mode): raise ValueError('Only regular files')
        parentfd=os.open(dst.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        if os.fstatvfs(parentfd).f_bavail*os.fstatvfs(parentfd).f_frsize<initial.st_size+16*1024*1024:
            raise ValueError('Insufficient destination space')
        try: os.stat(dst.name,dir_fd=parentfd,follow_symlinks=False)
        except FileNotFoundError: pass
        else: raise ValueError('Destination already exists')
        temp='.codepug-copy-'+os.urandom(16).hex()
        outfd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parentfd)
        def digest_stream(stream,output=None):
            h=hashlib.sha256(); size=0
            while True:
                if time.monotonic()-started>300: raise ValueError('Copy verification time limit')
                block=stream.read(1024*1024)
                if not block: break
                size+=len(block)
                if size>initial.st_size: raise ValueError('Source size changed')
                h.update(block)
                if output is not None: output.write(block)
            return size,h.hexdigest()
        with os.fdopen(outfd,'wb') as output, os.fdopen(os.dup(sourcefd),'rb') as source:
            copied=digest_stream(source,output)
            output.flush();os.fsync(output.fileno())
        with os.fdopen(os.open(temp,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=parentfd),'rb') as check:
            verified=digest_stream(check)
        os.lseek(sourcefd,0,os.SEEK_SET)
        with os.fdopen(os.dup(sourcefd),'rb') as source: rechecked=digest_stream(source)
        end=os.fstat(sourcefd)
        if copied!=verified or copied!=rechecked or copied[0]!=initial.st_size or (initial.st_size,initial.st_mtime_ns,initial.st_ctime_ns)!=(end.st_size,end.st_mtime_ns,end.st_ctime_ns):
            raise ValueError('Verification failed or source modified')
        # Hard-link publication is atomic and refuses an existing destination.
        # Filesystems without this primitive fail closed.
        os.link(temp,dst.name,src_dir_fd=parentfd,dst_dir_fd=parentfd,follow_symlinks=False)
        os.unlink(temp,dir_fd=parentfd);temp=None
        os.fsync(parentfd)
        return {'ok':True,'summary':'Verified copy created; original retained','bytes':copied[0],'sha256':copied[1]}
    except (OSError,ValueError,TypeError,KeyError):
        return {'ok':False,'summary':'Copy refused or failed; original retained; check destination before retry'}
    finally:
        if temp is not None and parentfd is not None:
            try: os.unlink(temp,dir_fd=parentfd)
            except OSError: pass
        for fd in (sourcefd,parentfd):
            if fd is not None: os.close(fd)


def extra_execute(action, target, p):
    deny = {'ok':False,'summary':'Geblokkeerd door lokale agent-allowlist','output':''}
    valid = bool(SAFE_NAME.fullmatch(target))


    if action == 'file_copy':
        return copy_verified(target,p)
    if action == 'wake_on_lan':
        return wake_device(target,p)
    if action == 'file_inventory':
        return file_inventory(target)
    if action == 'disk_diagnosis' and not target:
        return {'ok':True,'summary':'Storage diagnostic snapshot','diagnostics':diagnostic_snapshot()}
    if action == 'cleanup_apt_cache' and not target and p.get('allow_apt_refresh') is True:
        before=shutil.disk_usage('/').free
        result=proc(['apt-get','clean'],timeout=60)
        return {'ok':result['ok'],'summary':'APT package cache cleanup','output':redact_logs(result['output']),'bytes_recovered':shutil.disk_usage('/').free-before}
    if action == 'cleanup_lidarr_cache' and not target and p.get('allow_lidarr_cache_cleanup') is True:
        root=Path('/opt/arr/config-lidarr/MediaCover')
        if root.resolve()!=root or not root.is_dir() or os.path.ismount(root):
            return deny
        if proc(['docker','inspect','--format','{{.State.Running}}','--','lidarr'],timeout=10)['output'].strip()!='false':
            return {'ok':False,'summary':'Stop Lidarr first; cache not modified','output':''}
        if any(x.is_symlink() or os.path.ismount(x) for x in root.rglob('*')):
            return deny
        before=shutil.disk_usage('/').free
        for child in root.iterdir():
            if child.is_dir(): shutil.rmtree(child)
            elif child.is_file(): child.unlink()
        return {'ok':True,'summary':'Lidarr artwork cache removed; database and backups unchanged','bytes_recovered':shutil.disk_usage('/').free-before}

    if action in ('start_container','stop_container') and valid and target in (p.get('restart_containers') or []):
        result = proc(['docker', 'start' if action=='start_container' else 'stop', '--', target],timeout=90)
        return {'ok':result['ok'],'summary':action+' '+target,'output':redact_logs(result['output'])}
    if action == 'schedule_shutdown' and re.fullmatch(r'[0-9]{1,3}',target) and 5 <= int(target) <= 120 and p.get('allow_reboot') is True:
        return proc(['shutdown','-h','+'+target,'CodePug approved shutdown'],timeout=15)
    if action == 'mount_recovery' and not target and p.get('allow_mount_recovery') is True:
        # Never hide local files or mount arbitrary paths requested remotely.
        mounts = []
        allowed=p.get('mount_recovery_paths')
        if not isinstance(allowed,list): return deny
        for line in Path('/etc/fstab').read_text().splitlines():
            fields = line.split()
            if len(fields)>=3 and not line.lstrip().startswith('#') and fields[2] in ('cifs','nfs','nfs4') and fields[1] in allowed:
                path=Path(fields[1])
                if path.is_absolute() and str(path)==fields[1] and '..' not in path.parts and str(path)!='/' and not private_path(str(path)):
                    mounts.append((fields[1],fields[2],fields[0]))
        if not mounts: return deny
        for path,fstype,source in mounts:
            check = proc(['findmnt','-rn','-M',path,'-o','SOURCE,FSTYPE'],timeout=5)
            if check['ok']:
                if check['output'].strip().split()==[source,fstype]: continue
                return {'ok':False,'summary':'Unexpected existing mount; no changes','output':path}
            if os.path.ismount(path): return deny
            root = Path(path)
            if root.resolve()!=root or not root.is_dir(): return deny
            if any(not x.is_dir() or x.is_symlink() for x in root.rglob('*')):
                return {'ok':False,'summary':'Local files exist; mount recovery stopped','output':path}
            result = proc(['mount','--',path],timeout=40)
            if not result['ok']: return {'ok':False,'summary':'Mount failed','output':redact_logs(result['output'])}
            verified=proc(['findmnt','-rn','-M',path,'-o','SOURCE,FSTYPE'],timeout=5)
            if not verified['ok'] or verified['output'].strip().split()!=[source,fstype]: return {'ok':False,'summary':'Mount verification failed','output':path}
        return {'ok':True,'summary':'Configured NAS mounts restored; container bind mounts may need restart','output':str(mounts)}
    if action == 'maintenance_backup' and not target:
        return maintenance_backup(p)
    if action == 'network_diagnosis' and not target and p.get('allow_network_diagnosis') is True:
        results = [proc(argv, timeout=10) for argv in (['ip','-brief','address'],['ip','route','show'],['ss','-lntu'])]
        return {'ok':all(r['ok'] for r in results),'summary':'Lokale netwerkdiagnose','output': '\n'.join(r['output'] for r in results)[:12000]}
    if action in ('service_status','service_restart') and valid and target.endswith('.service') and isinstance(p.get('services'),list) and target in p['services']:
        if action == 'service_restart':
            b = maintenance_backup(p)
            if not b['ok']: return b
        result = proc(['systemctl','show','--property=ActiveState,SubState,UnitFileState','--',target] if action=='service_status' else ['systemctl','restart','--',target],timeout=60)
    elif action == 'schedule_reboot' and re.fullmatch(r'[0-9]{1,3}',target) and 5 <= int(target) <= 120 and p.get('allow_reboot') is True:
        b = maintenance_backup(p)
        if not b['ok']: return b
        result = proc(['shutdown','-r','+'+target,'CodePug approved reboot'],timeout=15)
    elif action == 'docker_image_check' and valid and isinstance(p.get('image_checks'),list) and target in p['image_checks']:
        local = proc(['docker','inspect','--format','{{.Config.Image}}','--',target],timeout=10)
        if not local['ok']: return local
        image = local['output'].strip()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./:@-]{0,255}',image): return deny
        actual = proc(['docker','inspect','--format','{{.Image}}','--',target],timeout=10)
        if not actual['ok'] or not re.fullmatch(r'sha256:[0-9a-f]{64}',actual['output'].strip()): return deny
        digests = proc(['docker','image','inspect','--format','{{json .RepoDigests}}','--',actual['output'].strip()],timeout=10)
        remote = proc(['docker','buildx','imagetools','inspect','--format','{{json .Manifest}}',image],timeout=45,limit=None)
        try:
            if not digests['ok'] or not remote['ok']: raise ValueError('Inspectie mislukt')
            digest=json.loads(remote['output']).get('digest')
            local_digests=json.loads(digests['output']) or []
            if not digest or not local_digests: raise ValueError('Geen vergelijkbare digest')
            same=any(x.endswith('@'+digest) for x in local_digests)
            result={'ok':True,'output':'Digest gelijk' if same else 'Digest wijkt af: mogelijke update (platform/index controleren)'}
        except (ValueError,TypeError,AttributeError):
            result={'ok':False,'output':'Update niet vast te stellen; registry/buildx/digests controleren'}
    elif action == 'docker_update' and valid and isinstance(p.get('compose_updates'),dict) and target in p['compose_updates']:
        cfg=p['compose_updates'][target]
        if not isinstance(cfg,dict): return deny
        file=Path(str(cfg.get('file',''))); service=str(cfg.get('service',''))
        if not file.is_absolute() or not file.is_file() or not SAFE_NAME.fullmatch(service): return deny
        argv=['docker','compose','--project-directory',str(file.parent),'-f',str(file)]
        # Verify target is actually owned by this configured Compose service.
        inspect=proc(['docker','inspect','--format','{{.Id}}','--',target],timeout=10)
        ids=proc(argv+['ps','-a','-q',service],timeout=15)
        if not inspect['ok'] or not ids['ok'] or not any(len(x)>=12 and inspect['output'].strip().startswith(x) for x in ids['output'].split()): return deny
        b=maintenance_backup(p,[str(file)])
        if not b['ok']: return b
        pull=proc(argv+['pull',service],timeout=600)
        if not pull['ok']: return {'ok':False,'summary':'Image pull mislukt; geen recreate','output':redact_logs(pull['output'])}
        result=proc(argv+['up','-d','--no-deps','--no-build',service],timeout=180)
        result['output']='Back-up: '+b['output']+'\n'+result['output']
    else: return deny
    result['summary']=action+(' '+target if target else '')+(' geslaagd' if result['ok'] else ' mislukt')
    result['output']=redact_logs(result.get('output',''))[:12000]
    result.pop('stderr',None)
    return result


def main():
    if not TOKEN or not NODE or not (HUB.startswith('https://') or HUB.startswith('http://')):
        raise SystemExit('CP_NODE, CP_HUB en CP_TOKEN zijn verplicht')
    packages = None
    diagnostics = None
    wol_hardware = []
    next_heartbeat = 0
    next_apt = 0
    while True:
        try:
            t = time.time()
            if t >= next_heartbeat:
                do_apt = t >= next_apt
                snap = snapshot(do_apt, packages)
                packages = snap['packages']
                if do_apt: wol_hardware = snap.get('wol_interfaces', [])
                else: snap['wol_interfaces'] = wol_hardware
                if do_apt: diagnostics = snap.get('diagnostics', {})
                else: snap['diagnostics'] = diagnostics or {}
                if do_apt:
                    next_apt = t + 900
                call('/api/agent/heartbeat', {'snapshot': snap})
                if UPDATER_ROOT.is_dir():
                    marker=UPDATER_ROOT/'heartbeat.json'
                    fd,name=tempfile.mkstemp(dir=UPDATER_ROOT)
                    with os.fdopen(fd,'w') as f: json.dump({'version':VERSION,'at':time.time()},f)
                    os.replace(name,marker)
                next_heartbeat = t + 60
            job = None if QUEUE.exists() else call('/api/agent/next').get('job')
            if job:
                result = queue_release(job) if job['action'] in ('release_agent','release_hub') else execute(str(job['action']), str(job.get('target', '')))
                if job['action'] == 'snapshot' and result and result.get('ok'):
                    diagnostics = result['snapshot']['diagnostics']
                    packages = result['snapshot']['packages']
                if result is None:
                    time.sleep(max(10,INTERVAL)); continue
                try:
                    call('/api/agent/result', {'id': job['id'], 'ok': result['ok'], 'result': result})
                except (URLError, HTTPError) as ex:
                    print('Resultaat verzenden mislukt; handmatig in dashboard controleren:', ex, flush=True)
            time.sleep(max(10, INTERVAL))
        except (URLError, HTTPError, OSError, ValueError, KeyError) as e:
            print('Verbindings-/leesfout:', type(e).__name__, str(e)[:300], flush=True)
            time.sleep(max(10, INTERVAL))


if __name__ == '__main__':
    main()
