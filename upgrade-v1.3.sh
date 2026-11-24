#!/usr/bin/env bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
dst=${1:-/opt/codepug-homelab-control}
[[ $EUID == 0 ]] || { echo 'Gebruik sudo'; exit 1; }
backup=$(mktemp -d /root/codepug-hub-backup.XXXXXX)
bash "$src/release/hub-install.sh" "$src" "$dst" "$backup" 1.3.0
