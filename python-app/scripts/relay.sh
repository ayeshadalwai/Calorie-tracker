#!/usr/bin/env bash
# Switch the bot between direct Telegram polling and the Cloudflare relay
# (cloudflare/worker.js), which keeps your messages while this computer is off.
#
#   ./scripts/relay.sh secrets        show the values to paste into Cloudflare
#   ./scripts/relay.sh on <helper-url> collect messages through the relay
#   ./scripts/relay.sh off             go back to direct polling
#
# Everything stays in .env on this computer.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  echo "No .env found. Run ./scripts/setup-local.sh first."; exit 1
fi

get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- || true; }

set_value() {
  python3 - "$1" "$2" <<'PY'
import sys
name, value = sys.argv[1], sys.argv[2]
lines = open(".env", encoding="utf-8").read().splitlines()
for i, line in enumerate(lines):
    if line.split("=", 1)[0] == name and not line.startswith("#"):
        lines[i] = f"{name}={value}"
        break
else:
    lines.append(f"{name}={value}")
open(".env", "w", encoding="utf-8").write("\n".join(lines) + "\n")
PY
}

case "${1:-}" in
  secrets)
    if [ -z "$(get RELAY_PASSWORD)" ]; then
      set_value RELAY_PASSWORD "$(openssl rand -hex 24)"
    fi
    echo "Paste each of these into Cloudflare (Worker > Settings > Variables and Secrets)."
    echo "Add the first three as type 'Secret' and the last as type 'Text'."
    echo
    echo "BOT_TOKEN        $(get TELEGRAM_BOT_TOKEN)"
    echo "WEBHOOK_SECRET   $(get TELEGRAM_WEBHOOK_SECRET)"
    echo "RELAY_PASSWORD   $(get RELAY_PASSWORD)"
    echo "ALLOWED_USER_IDS $(get ADMIN_TELEGRAM_USER_IDS)"
    echo
    echo "Don't share these anywhere else. Run 'clear' afterwards to wipe them from this window."
    ;;
  on)
    url="${2:-}"
    case "$url" in https://*) ;; *) echo "Give the helper's address, starting with https://"; exit 1 ;; esac
    if [ -z "$(get RELAY_PASSWORD)" ]; then echo "Run './scripts/relay.sh secrets' first."; exit 1; fi
    if ! curl -fsS "${url%/}/" >/dev/null; then echo "Can't reach $url. Check the address and that the helper is deployed."; exit 1; fi
    set_value RELAY_URL "${url%/}"
    set_value TELEGRAM_DELIVERY_MODE relay
    docker compose up -d
    echo "Relay is on. Messages now wait in Cloudflare while this computer is off."
    ;;
  off)
    set_value TELEGRAM_DELIVERY_MODE polling
    docker compose up -d
    echo "Relay is off. The bot talks to Telegram directly again."
    echo "Anything still waiting in Cloudflare stays there until you turn the relay back on."
    ;;
  *)
    sed -n '2,9p' "$0"; exit 1 ;;
esac
