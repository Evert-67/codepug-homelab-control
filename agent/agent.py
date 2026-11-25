#!/usr/bin/env python3
"""CodePug Agent - restricted host runner. Outbound HTTP(S), no shell execution."""
import json
import os
import platform
import re
import shutil
import subprocess
import time
import tempfile
import stat
from pathlib import Path
from urllib.error import URLError, HTTPError
from urllib.request import Request, urlopen, build_opener, HTTPRedirectHandler

NODE = os.environ.get('CP_NODE', platform.node())
HUB = os.environ.get('CP_HUB', 'http://192.168.2.20:8780').rstrip('/')
TOKEN = os.environ.get('CP_TOKEN', '')
INTERVAL = int(os.environ.get('CP_INTERVAL', '30'))
VERSION = '1.4.0'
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
    r = proc(['docker', 'ps', '-a', '--format', '{{json .}}'], timeout=12, limit=None)
    if not r['ok']:
        return {'error': r.get('stderr') or r['output'][-300:], 'containers': []}
    out = []
    for line in r['output'].splitlines():
        try:
            val = json.loads(line)
            out.append({'name': val.get('Names', ''), 'image': val.get('Image', ''),
                        'state': val.get('State', ''), 'status': val.get('Status', '')})
        except json.JSONDecodeError:
            continue
    return {'containers': out[:150], 'count': len(out), 'truncated': len(out) > 150}


def docker_diagnostics(containers):
    # Fixed field projection: never export environment, commands or health output.
    fmt = '{{json .State.Health}}\t{{json (index .Config.Labels "com.docker.compose.project")}}\t{{json (index .Config.Labels "com.docker.compose.service")}}\t{{json (index .Config.Labels "com.docker.compose.project.working_dir")}}\t{{json (index .Config.Labels "com.docker.compose.project.config_files")}}\t{{json (index .Config.Labels "com.docker.compose.depends_on")}}\t{{json .NetworkSettings.Networks}}'
    p = policy()
    names = [c['name'] for c in containers if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', c['name'])]
    result = []
    if not names:
        return {'containers': [], 'checked_at': int(time.time())}
    r = proc(['docker','inspect','--type','container','--format',fmt,'--',*names],timeout=20,limit=None)
    lines = r['output'].splitlines()
    if not r['ok'] or len(lines) != len(names):
        return {'error':'Docker-inspect mislukt of onvolledig','containers':[],'checked_at':int(time.time())}
    for name,line in zip(names,lines):
        try:
            health,project,service,path,files,depends,networks = [json.loads(x) for x in line.split('\t')]
            h = health or {}
            def bounded(value, maximum=256):
                return value[:maximum] if isinstance(value, str) else None
            checks = [{'start':x.get('Start'),'end':x.get('End'),'exit_code':x.get('ExitCode')} for x in h.get('Log', [])[-5:]]
            result.append({'name':name,'health':{'status':h.get('Status','not_configured'),'failing_streak':h.get('FailingStreak',0),'checks':checks},
                'compose':{'project':bounded(project),'service':bounded(service),'working_dir':bounded(path, 512) if p.get('allow_compose_paths') is True else None,'config_files':bounded(files, 1024) if p.get('allow_compose_paths') is True else None,'depends_on':bounded(depends, 512)},
                'networks':sorted(k[:128] for k in (networks or {}).keys())[:16]})
        except (ValueError,TypeError,AttributeError):
            return {'error':'Docker-inspect onleesbaar','containers':[],'checked_at':int(time.time())}
    # Reserve room for legacy inventory and APT details within hub's 450k limit.
    truncated = len(containers)>=150
    while len(json.dumps(result, ensure_ascii=False)) > 180000:
        result.pop(); truncated = True
    return {'containers':result,'checked_at':int(time.time()),'truncated':truncated}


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
    data['docker']['diagnostics'] = docker_diagnostics(data['docker'].get('containers', []))
    return data


def policy():
    try:
        p = json.loads(POLICY_FILE.read_text())
        return {'log_containers': [str(x) for x in p.get('log_containers', [])] if isinstance(p.get('log_containers'),list) else [],
                'allow_apt_refresh': p.get('allow_apt_refresh') is True,
                'allow_apt_upgrade': p.get('allow_apt_upgrade') is True,
                'restart_containers': [str(x) for x in p.get('restart_containers', [])] if isinstance(p.get('restart_containers'),list) else [],
                **{k:p.get(k) for k in ('image_checks','compose_updates','services','allow_network_diagnosis','allow_reboot','backup_paths','allow_release_updates','allow_compose_paths','health_log_containers')}}
    except (OSError, ValueError, TypeError, AttributeError):
        return {'allow_apt_refresh': False, 'allow_apt_upgrade': False,
                'restart_containers': []}


def redact_logs(text):
    # Best effort: logs may still contain sensitive values; local opt-in is required.
    text = re.sub(r'(?i)(bearer\s+)[^\s,;]+', r'\1[REDACTED]', text)
    text = re.sub(r'(?i)(["\']?(?:password|passwd|token|api[_-]?key|secret|authorization)["\']?\s*[:=]\s*)(?:"[^"\n]*"|\'[^\'\n]*\'|[^\s,;]+)', r'\1[REDACTED]', text)
    return re.sub(r'(https?://)[^/\s:@]+:[^/\s@]+@', r'\1[REDACTED]@', text)


def execute(action, target, current_policy=None):
    p = current_policy if current_policy is not None else policy()
    if action == 'snapshot':
        return {'ok': True, 'summary': 'Status opnieuw opgevraagd', 'snapshot': snapshot()}
    if action in EXTRA_ACTIONS:
        return extra_execute(action, target, p)
    if action == 'docker_logs' and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', target) and target in p.get('log_containers', []):
        result = proc(['docker', 'logs', '--tail', '100', '--timestamps', '--', target], timeout=15)
        result['output'] = redact_logs(result['output'])
        result.pop('stderr', None)
    elif action == 'docker_health_logs' and SAFE_NAME.fullmatch(target) and isinstance(p.get('health_log_containers'), list) and target in p['health_log_containers']:
        r = proc(['docker','inspect','--type','container','--format','{{json .State.Health}}','--',target], timeout=10, limit=None)
        if not r['ok']:
            return {'ok':False,'summary':'Healthcheck-inspectie mislukt','output':''}
        try:
            health = json.loads(r['output']) or {}
            checks = [{'start':x.get('Start'),'end':x.get('End'),'exit_code':x.get('ExitCode'),
                       'output':redact_logs(str(x.get('Output','')))[:1000]} for x in health.get('Log', [])[-5:]]
            return {'ok':True,'summary':'Healthcheck-uitvoer (best effort gefilterd)','output':json.dumps(checks)}
        except (ValueError,TypeError,AttributeError):
            return {'ok':False,'summary':'Healthcheckgegevens onleesbaar','output':''}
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
EXTRA_ACTIONS = ('docker_image_check','docker_update','service_status','service_restart','network_diagnosis','schedule_reboot','maintenance_backup')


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


def extra_execute(action, target, p):
    deny = {'ok':False,'summary':'Geblokkeerd door lokale agent-allowlist','output':''}
    valid = bool(SAFE_NAME.fullmatch(target))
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
    next_heartbeat = 0
    next_apt = 0
    while True:
        try:
            t = time.time()
            if t >= next_heartbeat:
                do_apt = t >= next_apt
                snap = snapshot(do_apt, packages)
                packages = snap['packages']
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
