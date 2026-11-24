#!/usr/bin/env python3
"""Create fixed unsigned release assets; signing is a separate owner-only operation."""
import json, sys, zipfile, re
from pathlib import Path
from protocol import version_tuple, digest
ROOT=Path(__file__).resolve().parents[1]
FILES={'agent':['agent/agent.py','agent/release_protocol.py','VERSION'], 'hub':['hub/server.py','hub/release_protocol.py','hub/static/index.html','hub/static/app.js','hub/static/style.css','mcp_gateway.py','Dockerfile','Dockerfile.mcp','VERSION']}
def build(out):
    v=(ROOT/'VERSION').read_text().strip();version_tuple(v)
    if "VERSION = '"+v+"'" not in (ROOT/'agent/agent.py').read_text(): raise ValueError('Agentversie niet gelijk')
    s=(ROOT/'hub/server.py').read_text()
    if "VERSION = '"+v+"'" not in s: raise ValueError('Hubversie niet gelijk')
    if len({(ROOT/f).read_bytes() for f in ('release/protocol.py','hub/release_protocol.py','agent/release_protocol.py')})!=1: raise ValueError('Releaseprotocolkopieën verschillen')
    if any((ROOT/p).is_symlink() for files in FILES.values() for p in files): raise ValueError('Symlink niet toegestaan')
    out.mkdir(parents=True,exist_ok=False)
    assets={}
    for kind,files in FILES.items():
        name='codepug-'+kind+'.zip'; path=out/name
        with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as z:
            for file in sorted(files):
                info=zipfile.ZipInfo(file,date_time=(2020,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;info.external_attr=0o100644<<16
                z.writestr(info,(ROOT/file).read_bytes())
        data=path.read_bytes();assets[name]={'sha256':digest(data),'size':len(data)}
    manifest=json.dumps({'schema':1,'updater_protocol':1,'version':v,'assets':assets},sort_keys=True,separators=(',',':')).encode()+b'\n'
    (out/'manifest.json').write_bytes(manifest)
    print('Release target:',v+'@'+digest(manifest))
if __name__=='__main__':
    if len(sys.argv)!=2: raise SystemExit('Gebruik: python3 release/build_release.py NIEUWE-UITVOERMAP')
    build(Path(sys.argv[1]))
