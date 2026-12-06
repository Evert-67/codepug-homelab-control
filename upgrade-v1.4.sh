#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
dst=${1:-/opt/codepug-homelab-control}
[[ $EUID == 0 ]] || { echo 'Gebruik sudo'; exit 1; }
[[ $(cat "$src/VERSION") == 1.4.0 ]] || { echo 'Onjuiste bronversie'; exit 1; }
[[ $(cat "$dst/VERSION") == 1.3.0 ]] || { echo 'Deze upgrade vereist hub 1.3.0'; exit 1; }
backup=$(mktemp -d /root/codepug-hub-backup.XXXXXX)
echo "Back-up: $backup"
bash "$src/release/hub-install.sh" "$src" "$dst" "$backup" 1.4.0
