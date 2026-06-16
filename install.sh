#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

config_dir="$HOME/.config/copilot-telegram-bot"
mkdir -p "$config_dir"
if [ -f .env ] && [ ! -f "$config_dir/.env" ]; then
  cp .env "$config_dir/.env"
  echo "Copied .env -> $config_dir/.env"
fi

uv tool install --force .
echo "Installed. Run: copilot-telegram-bot"
