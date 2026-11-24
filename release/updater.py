#!/usr/bin/env python3
"""Independent root-only updater; fixed GitHub repo, signed artifacts, no shell input."""
import json, os, re, stat, subprocess, sys, tempfile, time, zipfile, shutil, io
from pathlib import Path, PurePosixPath
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from urllib.parse import urlsplit
try:
    from .protocol import parse_target, version_tuple, manifest, digest
except ImportError:
    from protocol import parse_target, version_tuple, manifest, digest
ROOT=Path('/var/lib/codepug-updater'); QUEUE=ROOT/'job.json'; CONFIG=Path('/etc/codepug-agent/release.json'); KEY=Path('/etc/codepug-agent/release-public.pem')
AGENT=Path('/opt/codepug-agent'); HUB=Path('/opt/codepug-homelab-control'); POLICY=Path('/etc/codepug-agent/allowlist.json')
MAX=32*1024*1024

def trusted_file(p, secret=False):
    s=p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or s.st_mode & (0o077 if secret else 0o022): raise ValueError('Onveilig lokaal bestand: '+p.name)
    return p

def atomic_json(p,d):
    fd,name=tempfile.mkstemp(dir=p.parent)
    with os.fdopen(fd,'w') as f: json.dump(d,f); f.flush(); os.fsync(f.fileno())
    os.replace(name,p)

def run(args,timeout=120,cwd=None):
    # Command output stays in the local service journal, never in the MCP result.
    subprocess.run(args, cwd=cwd, check=True, timeout=timeout)

class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        u=urlsplit(newurl)
        if u.scheme!='https' or u.username or u.password or u.port not in (None,443) or u.hostname not in ('api.github.com','github.com','release-assets.githubusercontent.com','objects.githubusercontent.com','github-releases.githubusercontent.com'): raise ValueError('Onveilige GitHub redirect')
        # Never forward token to redirects (including another API endpoint).
        return Request(newurl,headers={'Accept':req.headers.get('Accept','application/octet-stream'),'User-Agent':'CodePug-Updater/1'})

def fetch(url,token,accept,limit):
    if not url.startswith('https://api.github.com/'): raise ValueError('Alleen GitHub API')
    req=Request(url,headers={'Authorization':'Bearer '+token,'Accept':accept,'User-Agent':'CodePug-Updater/1','X-GitHub-Api-Version':'2022-11-28'})
    with build_opener(SafeRedirect()).open(req,timeout=30) as r:
        data=r.read(limit+1)
    if len(data)>limit: raise ValueError('Download te groot')
    return data

def settings():
    d=json.loads(trusted_file(CONFIG,True).read_text()); trusted_file(KEY)
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',str(d.get('repository',''))) or any(s in ('.','..') for s in d['repository'].split('/')): raise ValueError('Configureer vaste GitHub-repository')
    if not isinstance(d.get('token'),str) or not d['token'] or any(c.isspace() for c in d['token']): raise ValueError('GitHub read-token ontbreekt')
    return d

def verified_asset(target,kind,tmp):
    version,_=parse_target(target); cfg=settings(); base='https://api.github.com/repos/'+cfg['repository']
    meta=json.loads(fetch(base+'/releases/tags/v'+version,cfg['token'],'application/vnd.github+json',2*1024*1024))
    if meta.get('draft') or meta.get('prerelease') or meta.get('tag_name')!='v'+version: raise ValueError('Geen definitieve release')
    def asset(name,limit):
        matches=[a for a in meta.get('assets',[]) if a.get('name')==name and a.get('state')=='uploaded' and type(a.get('id')) is int and a['id']>0]
        if len(matches)!=1: raise ValueError('Asset ontbreekt: '+name)
        return fetch(base+'/releases/assets/'+str(matches[0]['id']),cfg['token'],'application/octet-stream',limit)
    raw=asset('manifest.json',16384); sig=asset('manifest.sig',8192)
    d=manifest(raw,target)
    (tmp/'manifest.json').write_bytes(raw); (tmp/'manifest.sig').write_bytes(sig)
    run(['/usr/bin/openssl','dgst','-sha256','-verify',str(KEY),'-signature',str(tmp/'manifest.sig'),str(tmp/'manifest.json')],15)
    name='codepug-'+kind+'.zip'; info=d['assets'][name]; data=asset(name,info['size'])
    if len(data)!=info['size'] or digest(data)!=info['sha256']: raise ValueError('Assetchecksum wijkt af')
    return data

def extract(data,dest,kind):
    # Only fixed files in release payload; no links, traversal or executable installers.
    allowed_agent={'agent/agent.py','agent/release_protocol.py','VERSION'}
    allowed_hub={'hub/server.py','hub/release_protocol.py','hub/static/index.html','hub/static/app.js','hub/static/style.css','mcp_gateway.py','Dockerfile','Dockerfile.mcp','VERSION'}
    allowed=allowed_agent if kind=='agent' else allowed_hub
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries=z.infolist()
        if len(entries)!=len(allowed) or {i.filename for i in entries}!=allowed or sum(i.file_size for i in entries)>MAX: raise ValueError('Onverwachte releasebestanden')
        for i in entries:
            if i.is_dir() or stat.S_ISLNK(i.external_attr>>16) or i.file_size>MAX: raise ValueError('Onveilig ZIP-item')
            p=dest/PurePosixPath(i.filename); p.parent.mkdir(parents=True,exist_ok=True); p.write_bytes(z.read(i))

def version_at(path):
    return (path/'VERSION').read_text().strip()

def atomic_copy(src,dst,mode=0o644):
    fd,n=tempfile.mkstemp(dir=dst.parent); os.close(fd)
    try: shutil.copyfile(src,n); os.chmod(n,mode); os.replace(n,dst)
    finally: Path(n).unlink(missing_ok=True)

def agent_install(src,version,backup):
    old=version_at(AGENT)
    if version_tuple(version)<=version_tuple(old): raise ValueError('Downgrade of herinstallatie geweigerd')
    for name in ('agent.py','release_protocol.py','VERSION'): shutil.copy2(AGENT/name,backup/name)
    for name in ('agent.env','allowlist.json','release.json','release-public.pem'):
        config=Path('/etc/codepug-agent')/name
        if config.is_file(): shutil.copy2(config,backup/name)
    run(['/usr/bin/python3','-m','py_compile',str(src/'agent/agent.py'),str(src/'agent/release_protocol.py')])
    marker=ROOT/'heartbeat.json'; marker.unlink(missing_ok=True)
    try:
        for name in ('agent.py','release_protocol.py'): atomic_copy(src/'agent'/name,AGENT/name)
        atomic_copy(src/'VERSION',AGENT/'VERSION')
        run(['/usr/bin/systemctl','restart','codepug-agent'])
        deadline=time.monotonic()+150
        while time.monotonic()<deadline:
            try:
                if json.loads(marker.read_text()).get('version')==version:
                    run(['/usr/bin/systemctl','is-active','--quiet','codepug-agent']); return
            except (OSError,ValueError,subprocess.CalledProcessError): pass
            time.sleep(3)
        raise RuntimeError('Nieuwe heartbeat ontbreekt')
    except Exception:
        for name in ('agent.py','release_protocol.py','VERSION'): atomic_copy(backup/name,AGENT/name)
        run(['/usr/bin/systemctl','restart','codepug-agent']); raise

def hub_install(src,version,backup):
    # Stable local installer is independent of hub/MCP containers; signed source only.
    root=Path(settings().get('hub_path',str(HUB)))
    if not root.is_absolute() or root.resolve()!=root or not root.is_dir() or root.stat().st_uid!=0 or root.stat().st_mode&0o022: raise ValueError('Hubpad moet lokaal, root-beheerd en absoluut zijn')
    if version_tuple(version)<=version_tuple(version_at(root)): raise ValueError('Downgrade of herinstallatie geweigerd')
    run(['/bin/bash','/opt/codepug-updater/hub-install.sh',str(src),str(root),str(backup),version],timeout=1800)

def work(job):
    if urlsplit(os.environ.get('CP_HUB','')).scheme!='https': raise ValueError('Release vereist geverifieerde HTTPS naar hub')
    if not re.fullmatch('[a-f0-9]{24}',job['id']) or job['action'] not in ('release_agent','release_hub'): raise ValueError('Ongeldige job')
    if json.loads(trusted_file(POLICY,True).read_text()).get('allow_release_updates') is not True: raise ValueError('Release-updates lokaal niet toegestaan')
    kind=job['action'].split('_')[1]; v,_=parse_target(job['target'])
    if kind=='hub' and os.environ.get('CP_NODE')!='EB-UBU-HOME': raise ValueError('Hubupgrade uitsluitend HOME')
    backup=ROOT/'backups'/job['id']; backup.mkdir(parents=True,mode=0o700,exist_ok=False)
    with tempfile.TemporaryDirectory(dir=ROOT) as t:
        tmp=Path(t); data=verified_asset(job['target'],kind,tmp); src=tmp/'src';src.mkdir();extract(data,src,kind)
        if version_at(src)!=v: raise ValueError('Assetversie wijkt af')
        (agent_install if kind=='agent' else hub_install)(src,v,backup)
    return {'ok':True,'summary':'Release '+v+' geïnstalleerd en gecontroleerd','backup':str(backup)}

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None


def send_result(job):
    # The worker never imports code from the newly installed agent.
    hub=os.environ['CP_HUB'].rstrip('/')
    if not hub.startswith('https://'): raise ValueError('Resultaat vereist HTTPS naar hub')
    node=os.environ['CP_NODE']; token=os.environ['CP_TOKEN']
    raw=json.dumps({'node':node,'id':job['id'],'ok':job['result']['ok'],'result':job['result']}).encode()
    request=Request(hub+'/api/agent/result',data=raw,headers={'X-Node':node,'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    with build_opener(NoRedirect()).open(request,timeout=20) as r:
        if not json.load(r).get('ok'): raise ValueError('Hub accepteert resultaat niet')


def main():
    if not QUEUE.exists(): return
    job=json.loads(QUEUE.read_text())
    if job.get('state')=='queued':
        job['state']='working'; atomic_json(QUEUE,job)
        try: result=work(job)
        except Exception as e: result={'ok':False,'summary':'Release mislukt: '+type(e).__name__+'; controleer lokale updater en back-up','detail':str(e)[:200] if isinstance(e,ValueError) else 'Lokale diagnose vereist'}
        job['result']=result;job['state']='done';atomic_json(QUEUE,job)
    elif job.get('state')=='working':
        # Crash/power failure: never repeat a partially executed privileged upgrade.
        job['result']={'ok':False,'summary':'Updater onderbroken; handmatige herstelcontrole vereist'};job['state']='done';atomic_json(QUEUE,job)
    if job.get('state')=='done':
        try: send_result(job)
        except HTTPError as e:
            if e.code!=409: raise
            # Already recorded or no longer running; retain local record.
        archive=ROOT/'history';archive.mkdir(mode=0o700,exist_ok=True);os.replace(QUEUE,archive/(job['id']+'.json'))
if __name__=='__main__': main()
