#!/usr/bin/env bash
set -euo pipefail

[[ $EUID == 0 ]] || { echo 'Gebruik sudo'; exit 1; }
[[ $(hostname -s | tr '[:lower:]' '[:upper:]') == EB-UBU-HOME ]] || {
  echo 'Dit script is bedoeld voor EB-UBU-HOME.'
  exit 1
}
src=$(cd "$(dirname "$0")" && pwd)
dst=${1:-/opt/codepug-homelab-control}
version=$(cat "$src/VERSION")
[[ $version == 1.4.0 ]] || { echo 'Verwacht versie 1.4.0'; exit 1; }

backup=$(mktemp -d /root/codepug-hub-backup.XXXXXX)
bash "$src/release/hub-install.sh" "$src" "$dst" "$backup" "$version"
