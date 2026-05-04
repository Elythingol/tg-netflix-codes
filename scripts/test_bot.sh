#!/usr/bin/env bash
# Sanity-check the deployed Telegram bot using TELEGRAM_BOT_TOKEN from .env.
#
# Runs three Telegram Bot API calls:
#   - getMe           : is the token valid, and who does it identify as?
#   - getMyCommands   : is the "/" menu populated correctly?
#   - getWebhookInfo  : are we in polling mode with no backlog?
#
# Exit 0 if all three succeed, 1 otherwise.

set -euo pipefail

cd "$(dirname "$0")/.."

if [[ ! -f .env ]]; then
  echo "no .env at $(pwd)/.env" >&2
  exit 1
fi

set -a
# shellcheck disable=SC1091
source .env
set +a

if [[ -z "${TELEGRAM_BOT_TOKEN:-}" ]]; then
  echo "TELEGRAM_BOT_TOKEN missing from .env" >&2
  exit 1
fi

API="https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}"

pretty() {
  python3 -m json.tool
}

ok=1
for method in getMe getMyCommands getWebhookInfo; do
  echo "=== ${method} ==="
  if ! response=$(curl -sS --fail "${API}/${method}"); then
    echo "HTTP error calling ${method}" >&2
    ok=0
    continue
  fi
  echo "$response" | pretty
  if ! echo "$response" | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin).get("ok") else 1)'; then
    echo "${method} returned ok=false" >&2
    ok=0
  fi
  echo
done

if [[ $ok -eq 1 ]]; then
  echo "Bot is reachable and healthy."
  exit 0
else
  echo "Bot health check FAILED." >&2
  exit 1
fi
