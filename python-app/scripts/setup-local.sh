#!/usr/bin/env bash
# One-time local setup: creates python-app/.env with generated passwords,
# asks for your Telegram token, Telegram user ID and OpenAI key (typed here,
# kept only in .env on this computer), then starts the bot with Docker.
# Safe to run again: it keeps an existing .env unless you choose to replace it.
set -euo pipefail

cd "$(dirname "$0")/.."

if ! docker info >/dev/null 2>&1; then
  echo "Docker isn't running. Open Docker Desktop, wait until it says it's running, then run this again."
  exit 1
fi

mkdir -p personal
if [ ! -f personal/my_foods.csv ]; then
  echo "Tip: put your saved-foods list at $(pwd)/personal/my_foods.csv and it will be loaded on start."
fi

write_env=yes
if [ -f .env ]; then
  read -r -p "A .env file already exists. Replace it? (y/N) " answer
  case "$answer" in y|Y) write_env=yes ;; *) write_env=no ;; esac
fi

if [ "$write_env" = yes ]; then
  read -r -s -p "Paste your Telegram bot token (from @BotFather), then Enter: " telegram_token; echo
  read -r -p "Your Telegram user ID (a number, from @userinfobot): " telegram_id
  read -r -s -p "Paste your OpenAI API key, then Enter: " openai_key; echo

  case "$telegram_id" in ''|*[!0-9]*) echo "The Telegram user ID should be only digits."; exit 1 ;; esac
  if [ -z "$telegram_token" ] || [ -z "$openai_key" ]; then
    echo "The token and the key can't be empty."; exit 1
  fi

  db_password=$(openssl rand -hex 16)
  webhook_secret=$(openssl rand -hex 24)
  timezone=$(readlink /etc/localtime 2>/dev/null | sed 's#.*/zoneinfo/##')
  [ -n "$timezone" ] || timezone=Asia/Muscat

  umask 077
  cp .env.example .env
  python3 - "$db_password" "$telegram_token" "$webhook_secret" "$telegram_id" "$openai_key" "$timezone" <<'PY'
import sys
db, token, secret, uid, key, tz = sys.argv[1:]
values = {
    "DATABASE_PASSWORD": db,
    "TELEGRAM_BOT_TOKEN": token,
    "TELEGRAM_WEBHOOK_SECRET": secret,
    "ADMIN_TELEGRAM_USER_IDS": uid,
    "OPENAI_API_KEY": key,
    "DEFAULT_TIMEZONE": tz,
    "TELEGRAM_DELIVERY_MODE": "polling",
    "SAVED_FOODS_FILE": "/app/personal/my_foods.csv",
}
lines = []
for line in open(".env", encoding="utf-8").read().splitlines():
    name = line.split("=", 1)[0]
    if name in values and not line.startswith("#"):
        line = f"{name}={values.pop(name)}"
    lines.append(line)
lines += [f"{k}={v}" for k, v in values.items()]
open(".env", "w", encoding="utf-8").write("\n".join(lines) + "\n")
PY
  echo "Saved your settings in $(pwd)/.env (only on this computer)."
fi

echo "Starting the bot. The first time takes a few minutes..."
docker compose up --build -d
echo
echo "Done. Open Telegram, find your bot, and send /start."
echo "To stop it later: docker compose -f $(pwd)/compose.yaml down"
