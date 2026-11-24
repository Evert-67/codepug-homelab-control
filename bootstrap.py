#!/usr/bin/env python3
"""Local bootstrap. Creates unique agent credentials and hashed dashboard password."""
import getpass
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import sys

ROOT = Path(__file__).parent
NODES = ['EB-UBU-HOME', 'EB-UBU-MEDIA', 'EB-UBU-ARR', 'EB-RASP1']
ENV = ROOT / '.env'


def main():
    if ENV.exists():
        print('.env bestaat al. Behouden! Gebruik dit script niet om sleutels ongepland te vervangen.')
        return 1
    print('CodePug Homelab Control — eerste configuratie')
    password = getpass.getpass('Kies dashboardwachtwoord (min. 12 tekens): ')
    if len(password) < 12:
        print('Wachtwoord te kort.'); return 2
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 600000)
    pw_hash = f'pbkdf2_sha256${salt.hex()}${digest.hex()}'
    keys = {n: secrets.token_urlsafe(36) for n in NODES}
    bridge = secrets.token_urlsafe(40)
    values = [f"ADMIN_PASSWORD_HASH='{pw_hash}'", f'MCP_BRIDGE_KEY={bridge}',
              'NODE_TOKENS_JSON=\''+json.dumps(keys, separators=(',',':'))+'\'',
              'PORT=8780', 'DB_PATH=/data/homelab.sqlite3', 'COOKIE_SECURE=false']
    os.umask(0o077)
    with ENV.open('x') as f:
        f.write('\n'.join(values) + '\n')
    out = ROOT / 'agent-config'
    out.mkdir(mode=0o700, exist_ok=True)
    for node, token in keys.items():
        (out / (node+'.env')).write_text(f'CP_NODE={node}\nCP_HUB=http://192.168.2.20:8780\nCP_TOKEN={token}\nCP_INTERVAL=30\nCP_POLICY=/etc/codepug-agent/allowlist.json\n')
    print('Aangemaakt: .env (bevat secrets) en vier agent-config/*.env-bestanden.')
    print('Bewaar deze bestanden privé, voeg ze nooit toe aan GitHub!')
    return 0


if __name__ == '__main__':
    sys.exit(main())
