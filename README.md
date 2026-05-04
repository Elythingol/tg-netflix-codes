# tg-netflix

Telegram bot that fetches Netflix verification codes from Gmail on demand.
Send `/getcode` in a DM and get the code within seconds — or `No code found.`
if nothing actionable is in the inbox.

## How it works

```
Telegram /getcode → Allowlist check → Gmail API search
  → Parse verify link → Playwright headless browser → Reply with code
```

## Requirements

- Python 3.12+
- [uv](https://docs.astral.sh/uv/) for dependency management
- A Telegram bot token from [@BotFather](https://t.me/BotFather)
- A Google Cloud project with Gmail API enabled (see [GMAIL-SETUP.md](GMAIL-SETUP.md))

## Setup

```bash
# Install dependencies and browser
uv sync
uv run playwright install chromium

# Configure
cp .env.example .env
# Edit .env — set TELEGRAM_BOT_TOKEN, ALLOWED_TELEGRAM_USER_IDS,
# NETFLIX_EMAIL, and NETFLIX_PASSWORD

# Place Gmail OAuth credentials (see GMAIL-SETUP.md for step-by-step)
mv ~/Downloads/client_secret_*.json credentials/client_secret.json
uv run python scripts/authorize_gmail.py   # one-time browser auth → writes token.json

# Run
uv run python -m tg_netflix
```

## Configuration

All config is via environment variables (loaded from `.env`):

| Variable | Required | Default | Notes |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | yes | — | From @BotFather |
| `ALLOWED_TELEGRAM_USER_IDS` | yes | — | Comma-separated Telegram @usernames |
| `NETFLIX_EMAIL` | yes | — | Netflix account email (for auto-login) |
| `NETFLIX_PASSWORD` | yes | — | Netflix account password |
| `GMAIL_CLIENT_SECRET_PATH` | no | `credentials/client_secret.json` | Google OAuth client JSON |
| `GMAIL_TOKEN_PATH` | no | `credentials/token.json` | Persisted refresh token |
| `EMAIL_MAX_AGE_MINUTES` | no | `180` | Ignore Netflix mail older than this |
| `BROWSER_TIMEOUT_SECONDS` | no | `30` | Playwright timeout per request |
| `LOG_LEVEL` | no | `INFO` | Python logging level |

## Docker

```bash
docker compose up -d --build
```

The container manages its own Python environment and Playwright install.
Mount `credentials/` and provide `.env`.

## Commands

- `/start` — shows whether you're authorized
- `/getcode` — fetch the latest Netflix verification code
- `/help` — list available commands

## Tests

```bash
uv run pytest -q
```

The test suite covers:

- **Email parser** (`test_email_parser.py`) — parses Netflix verification emails
  from HTML fixtures, distinguishing CODE-flow (travel verify) from CONFIRM-flow
  (household update) links. Rejects non-Netflix hosts, password-reset links
  disguised with `nftoken`, and bare browse URLs. Also tests login-code
  extraction from the `lrg-number` cell with a regex fallback.

- **Config** (`test_config.py`) — validates that required fields (`TELEGRAM_BOT_TOKEN`)
  raise on missing values, `ALLOWED_TELEGRAM_USER_IDS` is split from CSV and
  normalised (case-insensitive, `@`-prefix stripped, empties ignored),
  `is_allowed()` / `is_admin()` helpers work correctly, path defaults resolve
  to `credentials/`, numeric bounds are enforced, and `NETFLIX_PASSWORD` is
  stored as `SecretStr`.

## Security

- `credentials/` and `.env` are gitignored — never commit them.
- Gmail scope is read-only (`gmail.readonly`).
- Only allowlisted Telegram usernames can trigger `/getcode`.

## Gmail setup

See [GMAIL-SETUP.md](GMAIL-SETUP.md) for the complete step-by-step guide to
create a Google Cloud project, enable the Gmail API, and mint the OAuth
refresh token.