#!/usr/bin/env bash
# macOS: double-click installer
set -euo pipefail
cd "$(dirname "$0")"
if [ -f "./install.sh" ]; then
  exec bash ./install.sh
fi
exec bash -lc 'curl -fsSL https://raw.githubusercontent.com/mostafaYasserDev/audio-tag-bot/main/install.sh | bash'
