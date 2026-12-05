#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $EUID == 0 ]] || { echo 'Gebruik sudo'; exit 1; }
test -s /etc/codepug-agent/agent.env; test -f /etc/codepug-agent/allowlist.json
command -v openssl >/dev/null
[[ ! -e /var/lib/codepug-updater/job.json ]] || { echo 'Er loopt een releasejob'; exit 1; }
backup=$(mktemp -d /root/codepug-agent-backup.XXXXXX)
cp -a /opt/codepug-agent/agent.py /etc/codepug-agent/allowlist.json /etc/codepug-agent/agent.env "$backup/"
python3 -m py_compile agent/agent.py agent/release_protocol.py release/updater.py release/protocol.py
install -d -m 700 /var/lib/codepug-updater /opt/codepug-updater
install -m 644 release/updater.py release/protocol.py release/hub-install.sh /opt/codepug-updater/
install -m 644 release/codepug-updater.service release/codepug-updater.timer /etc/systemd/system/
install -m 644 agent/release_protocol.py /opt/codepug-agent/
install -m 644 VERSION /opt/codepug-agent/
install -m 755 agent/agent.py /opt/codepug-agent/agent.py
systemctl daemon-reload
if ! systemctl restart codepug-agent || ! systemctl is-active --quiet codepug-agent; then
  cp -a "$backup/agent.py" /opt/codepug-agent/agent.py; systemctl restart codepug-agent; exit 1
fi
systemctl enable --now codepug-updater.timer
printf 'Agent 1.4.0; configuratie behouden. Back-up: %s\n' "$backup"
