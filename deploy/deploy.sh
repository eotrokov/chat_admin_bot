#!/usr/bin/env bash
# Deploy the bot to a remote VPS over SSH.
#
# Required env:
#   DEPLOY_HOST          e.g. 203.0.113.10 or bot.example.com
#   DEPLOY_USER          e.g. root or ubuntu
#
# Optional env:
#   DEPLOY_PATH          default: /opt/telegram-admin-bot
#   DEPLOY_SSH_KEY       path to private key (otherwise uses ssh-agent / default keys)
#   DEPLOY_SSH_PORT      default: 22
#   DEPLOY_BRANCH        default: main
#
# Example:
#   DEPLOY_HOST=1.2.3.4 DEPLOY_USER=ubuntu ./deploy/deploy.sh

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

: "${DEPLOY_HOST:?Set DEPLOY_HOST}"
: "${DEPLOY_USER:?Set DEPLOY_USER}"

DEPLOY_PATH="${DEPLOY_PATH:-/opt/telegram-admin-bot}"
DEPLOY_SSH_PORT="${DEPLOY_SSH_PORT:-22}"
DEPLOY_BRANCH="${DEPLOY_BRANCH:-main}"

SSH_OPTS=(-p "$DEPLOY_SSH_PORT" -o StrictHostKeyChecking=accept-new)
if [[ -n "${DEPLOY_SSH_KEY:-}" ]]; then
  SSH_OPTS+=(-i "$DEPLOY_SSH_KEY")
fi

REMOTE="${DEPLOY_USER}@${DEPLOY_HOST}"
ssh_cmd() { ssh "${SSH_OPTS[@]}" "$REMOTE" "$@"; }
rsync_ssh() { printf 'ssh'; printf ' %q' "${SSH_OPTS[@]}"; }

echo "==> Ensuring remote directories and rsync exist"
ssh_cmd "mkdir -p $(printf %q "$DEPLOY_PATH")/config $(printf %q "$DEPLOY_PATH")/data; \
  if ! command -v rsync >/dev/null 2>&1; then \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update -qq && apt-get install -y -qq rsync >/dev/null; \
  fi"

echo "==> Syncing project files to $REMOTE:$DEPLOY_PATH"
RSYNC_RSH="$(rsync_ssh)"
rsync -az --delete \
  --exclude '.git/' \
  --exclude '.venv/' \
  --exclude 'venv/' \
  --exclude '__pycache__/' \
  --exclude '.pytest_cache/' \
  --exclude 'data/' \
  --exclude '.env' \
  --exclude 'config/admins.json' \
  -e "$RSYNC_RSH" \
  "$ROOT_DIR/" \
  "$REMOTE:$DEPLOY_PATH/"

echo "==> Checking remote secrets"
MISSING="$(ssh_cmd "set -e; missing=; \
  [[ -f $(printf %q "$DEPLOY_PATH")/.env ]] || missing=\"\$missing .env\"; \
  [[ -f $(printf %q "$DEPLOY_PATH")/config/admins.json ]] || missing=\"\$missing config/admins.json\"; \
  echo \"\$missing\"")"

if [[ -n "${MISSING// /}" ]]; then
  cat >&2 <<EOF
Remote is missing required files:$MISSING

On the server, create them once:
  cd $DEPLOY_PATH
  cp deploy/env.production.example .env
  cp config/admins.example.json config/admins.json
  # edit .env and config/admins.json, then re-run this script
EOF
  exit 1
fi

echo "==> Ensuring monetization env vars on remote .env"
REMOTE_ENV_PATH="$DEPLOY_PATH/.env"
ssh_cmd "python3 - $(printf %q "$REMOTE_ENV_PATH")" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8") if path.exists() else ""
lines = text.splitlines()
wanted = {
    "MONETIZATION_ENABLED": "true",
    "PREMIUM_STARS_PRICE": "150",
    "PREMIUM_DAYS": "30",
    "CLOSED_DM_STARS_PRICE": "50",
    "FREE_MAX_CHATS": "1",
    "PREMIUM_MAX_CHATS": "20",
}
keys = set()
out = []
for line in lines:
    if not line or line.lstrip().startswith("#") or "=" not in line:
        out.append(line)
        continue
    key, _, _value = line.partition("=")
    key = key.strip()
    if key in wanted:
        out.append(f"{key}={wanted[key]}")
        keys.add(key)
    else:
        out.append(line)
for key, value in wanted.items():
    if key not in keys:
        out.append(f"{key}={value}")
path.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
print("updated", path)
PY

echo "==> Building and restarting container (branch hint: $DEPLOY_BRANCH)"
ssh_cmd "cd $(printf %q "$DEPLOY_PATH") && docker compose up -d --build --remove-orphans && docker compose ps"

echo "==> Recent logs"
ssh_cmd "cd $(printf %q "$DEPLOY_PATH") && docker compose logs --tail=40 bot"

echo "==> Deploy finished"
