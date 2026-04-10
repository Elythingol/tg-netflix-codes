# tg-netflix

Telegram bot that fetches the latest Netflix verification code from a Gmail
mailbox on demand. Send `/getcode` in a DM and the bot returns the current
code, or `No code found.` if there is no recent Netflix email or the verify
page cannot be parsed.

See [PLAN.md](PLAN.md) for the architecture and design rationale.

## Requirements

- Python 3.12
- [`uv`](https://docs.astral.sh/uv/) for dependency management
- A Google Cloud project with the Gmail API enabled and a **Desktop** OAuth
  client credential
- A Telegram bot token from [@BotFather](https://t.me/BotFather)

## Setup (local / first run)

> All Python tooling runs inside the project-local `.venv/` managed by `uv`.
> Never `pip install` into the system interpreter.

```bash
# 1. Install dependencies and Chromium
uv sync
uv run playwright install chromium

# 2. Provide credentials and config
cp .env.example .env
# edit .env: set TELEGRAM_BOT_TOKEN and ALLOWED_TELEGRAM_USER_IDS

# Place the Desktop OAuth client JSON here
# (download from Google Cloud Console - APIs & Services - Credentials)
mv ~/Downloads/client_secret_*.json credentials/client_secret.json

# 3. Mint a Gmail refresh token (opens a browser once)
uv run python scripts/authorize_gmail.py
# writes credentials/token.json

# 4. Run the bot
uv run python -m tg_netflix
```

Then DM your bot `/start` (it will show your user ID if you're not on the
allowlist) and `/getcode`.

## Tests

```bash
uv run pytest -q
```

Unit tests cover the email parser against recorded Netflix HTML fixtures.
The Gmail client and Playwright browser are validated manually via the
smoke steps in `PLAN.md`.

## Deploying to a VPS (Docker)

1. Copy the project (including `.env` and `credentials/token.json`) to the
   VPS. `credentials/` and `.env` are gitignored, so use `scp` or `rsync`.
2. `docker compose up -d --build`
3. `docker compose logs -f` to tail output.

The container builds its own isolated Python environment and Playwright
Chromium install; the host venv is not used at runtime.

## Configuration

All configuration is via environment variables (loaded from `.env`):

| Variable                       | Required | Default                             | Notes |
|--------------------------------|----------|-------------------------------------|-------|
| `TELEGRAM_BOT_TOKEN`           | yes      | -                                   | From @BotFather |
| `ALLOWED_TELEGRAM_USER_IDS`    | yes      | -                                   | Comma-separated Telegram @usernames (case-insensitive) |
| `GMAIL_CLIENT_SECRET_PATH`     | no       | `credentials/client_secret.json`    | Path to Google OAuth client JSON |
| `GMAIL_TOKEN_PATH`             | no       | `credentials/token.json`            | Path to persisted refresh token |
| `EMAIL_MAX_AGE_MINUTES`        | no       | `15`                                | Ignore Netflix mail older than this |
| `BROWSER_TIMEOUT_SECONDS`      | no       | `30`                                | Total Playwright budget per request |
| `LOG_LEVEL`                    | no       | `INFO`                              | Python logging level |

## Commands

- `/start` - friendly ack; shows your Telegram user ID if you're not on the allowlist.
- `/getcode` - fetches the latest Netflix verification code, or replies
  `No code found.` on any failure.

## Security notes

- `credentials/` and `.env` are gitignored. Do not commit them.
- The Gmail OAuth scope is read-only (`gmail.readonly`). The bot cannot
  modify or delete mail.
- Only Telegram @usernames in `ALLOWED_TELEGRAM_USER_IDS` can trigger
  `/getcode`; everyone else gets `Not authorized.`. Users must have a
  public Telegram username set.
