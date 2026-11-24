#!/usr/bin/env bash
set -Eeuo pipefail
src=$(realpath "$1"); dst=$(realpath "$2"); backup=$(realpath "$3"); version=$4
[[ $EUID == 0 && "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && "$src" != "$dst" ]]
cd "$dst"
test -s .env; test -f compose.yaml
# Never overwrite the currently installed version's image tag.
if [[ -f VERSION ]]; then
  python3 - "$version" <<'PYVER'
import pathlib,sys
old=tuple(map(int,pathlib.Path('VERSION').read_text().strip().split('.')))
new=tuple(map(int,sys.argv[1].split('.')))
if new<=old: raise SystemExit('Release must be newer than installed hub')
PYVER
fi
# Existing compose config stays authoritative; only our two image references change.
services=(hub)
if [[ -n $(docker compose --profile mcp ps -q --status running mcp) ]]; then services+=(mcp); fi
cp -a hub mcp_gateway.py Dockerfile Dockerfile.mcp compose.yaml .env "$backup/"
if [[ -f VERSION ]]; then cp -a VERSION "$backup/"; fi
# Online SQLite backup, streamed out instead of stored in limited container tmpfs.
docker compose exec -T hub python -c 'import sqlite3,os,sys; a=sqlite3.connect(os.getenv("DB_PATH","/data/homelab.sqlite3")); b=sqlite3.connect(":memory:"); a.backup(b); sys.stdout.buffer.write(b.serialize())' > "$backup/homelab.sqlite3"
test -s "$backup/homelab.sqlite3"
python3 - "$backup/homelab.sqlite3" <<'PYDB'
import sqlite3,sys
with sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True) as c:
    if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise SystemExit('SQLite backup integrity check failed')
PYDB
rollback(){
  trap - ERR INT TERM
  echo 'Hubupgrade mislukt; vorige broncode en images herstellen' >&2
  rm -rf hub; cp -a "$backup/hub" hub
  cp -a "$backup/mcp_gateway.py" "$backup/Dockerfile" "$backup/Dockerfile.mcp" "$backup/compose.yaml" .
  if [[ -f "$backup/VERSION" ]]; then cp -a "$backup/VERSION" .; else rm -f VERSION; fi
  docker compose --profile mcp up -d --no-build --wait --wait-timeout 120 "${services[@]}" || echo 'Rollback vereist lokale interventie' >&2
  exit 1
}
trap rollback ERR INT TERM
cp -a "$src/hub/." hub/
cp -a "$src/mcp_gateway.py" "$src/Dockerfile" "$src/Dockerfile.mcp" .
cp -a "$src/VERSION" .
# Refuse custom/unknown image definitions instead of rebuilding an existing rollback tag.
python3 - "$version" <<'PY'
import re,sys,pathlib
p=pathlib.Path('compose.yaml'); s=p.read_text()
for name in ('hub','mcp'):
    s,n=re.subn(r'(?m)(^\s*image:\s*[\'\"]?codepug-homelab-'+name+r':)[0-9]+\.[0-9]+(?:\.[0-9]+)?(?=[\s\'\"]|$)',lambda m:m[1]+sys.argv[1],s)
    if n!=1: raise SystemExit('Onbekende Compose imageconfiguratie; stop veilig')
p.write_text(s)
PY
docker compose --profile mcp build "${services[@]}"
docker compose --profile mcp up -d --no-build --wait --wait-timeout 120 "${services[@]}"
docker compose exec -T hub python -c 'import json,sys; from urllib.request import urlopen; sys.exit(0 if json.load(urlopen("http://127.0.0.1:8780/healthz",timeout=5))["version"]==sys.argv[1] else 1)' "$version"
if [[ " ${services[*]} " == *' mcp '* ]]; then
  # MCP must actually expose the release tools on its local endpoint, not just run.
  docker compose exec -T mcp python - <<'PYMCP'
import json
from urllib.request import Request,urlopen
url='http://127.0.0.1:8781/mcp'
def rpc(method,params,ident,version=None):
    headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
    if version: headers['MCP-Protocol-Version']=version
    req=Request(url,data=json.dumps({'jsonrpc':'2.0','id':ident,'method':method,'params':params}).encode(),headers=headers)
    with urlopen(req,timeout=15) as r:
        if 'text/event-stream' in r.headers.get('Content-Type',''):
            for line in r:
                if line.startswith(b'data:'):
                    d=json.loads(line[5:]);
                    if d.get('id')==ident: return d['result']
            raise RuntimeError('MCP event result missing')
        return json.load(r)['result']
init=rpc('initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'codepug-updater','version':'1'}},1)
names={t['name'] for t in rpc('tools/list',{},2,init['protocolVersion'])['tools']}
if not {'homelab_overview','homelab_request_release','homelab_release_status'}<=names: raise RuntimeError('MCP tool catalog incomplete')
PYMCP
fi
trap - ERR INT TERM
printf 'Hub %s gecontroleerd; back-up %s\n' "$version" "$backup"
