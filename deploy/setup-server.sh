#!/usr/bin/env bash
# First-time setup on a Linux VPS (Ubuntu/Debian).
# Usage (on the server):
#   curl -fsSL ... | bash   # or copy this repo and run:
#   sudo bash deploy/setup-server.sh [/opt/telegram-admin-bot]

set -euo pipefail

APP_DIR="${1:-/opt/telegram-admin-bot}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run as root: sudo bash $0 $APP_DIR" >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive

apt-get update
apt-get install -y ca-certificates curl git

if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sh
fi

systemctl enable --now docker

mkdir -p "$APP_DIR/config" "$APP_DIR/data"
chmod 750 "$APP_DIR"

echo
echo "Server ready."
echo "Next:"
echo "  1. Clone or copy the project into $APP_DIR"
echo "  2. Create $APP_DIR/.env from deploy/env.production.example"
echo "  3. Create $APP_DIR/config/admins.json from config/admins.example.json"
echo "  4. From $APP_DIR run: docker compose up -d --build"
echo "  5. Check logs: docker compose logs -f bot"
