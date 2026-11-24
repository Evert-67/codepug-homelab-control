#!/usr/bin/env bash
# Use on an Ubuntu host with agent-config/HOSTNAME.env already present in this bundle.
set -euo pipefail
NODE="${1:-}"
if [[ ! "$NODE" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$ ]]; then
  echo 'Gebruik: sudo ./install-agent.sh EB-UBU-HOME' >&2; exit 2
fi
cd "$(dirname "$0")"
if [[ ! -f "agent-config/$NODE.env" ]]; then
  echo "agent-config/$NODE.env ontbreekt. Start bootstrap.py op HOME, kopieer het bestand veilig naar deze server." >&2; exit 3
fi
if [[ $(id -u) -ne 0 ]]; then echo 'Gebruik sudo' >&2; exit 1; fi
install -d -m 700 /etc/codepug-agent
install -d -m 755 /opt/codepug-agent
install -m 600 "agent-config/$NODE.env" /etc/codepug-agent/agent.env
if [[ ! -f /etc/codepug-agent/allowlist.json ]]; then
  install -m 600 agent/allowlist.json /etc/codepug-agent/allowlist.json
else
  echo 'Bestaande agent-allowlist blijft behouden.'
fi
install -m 755 agent/agent.py /opt/codepug-agent/agent.py
install -m 644 agent/codepug-agent.service /etc/systemd/system/codepug-agent.service
systemctl daemon-reload
systemctl enable codepug-agent
bash ./upgrade-agent.sh
systemctl --no-pager status codepug-agent | head -20
printf '\nAgent %s geïnstalleerd. Bekijk: journalctl -u codepug-agent -f\n' "$NODE"
