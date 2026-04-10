"""Smoke-test Gmail OAuth and save the latest matching Netflix email HTML.

Picks the newest mail from Netflix senders whose subject contains
``Netflix: код для входу`` (same filter as the bot). Uses `GmailClient`.

From the repo root:

    uv run python scripts/test_gmail.py

Writes markup to `artifacts/last_netflix_email.html` (gitignored).

Requires `credentials/token.json` from `scripts/authorize_gmail.py`.
Paths follow `.env` (`GMAIL_TOKEN_PATH` if set) via `load_gmail_smoke_settings`.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from tg_netflix.config import load_gmail_smoke_settings
from tg_netflix.errors import NoEmailError
from tg_netflix.gmail_client import GmailClient

_OUTPUT_REL = Path("artifacts") / "last_netflix_email2.html"


async def _run() -> int:
    settings = load_gmail_smoke_settings()
    client = GmailClient(
        token_path=settings.gmail_token_path,
        max_age_minutes=settings.email_max_age_minutes,
    )
    try:
        email = await client.fetch_last_netflix_email()
    except FileNotFoundError as e:
        print(e, file=sys.stderr)
        print("Run: uv run python scripts/authorize_gmail.py", file=sys.stderr)
        return 1
    except NoEmailError as e:
        print(f"Gmail: {e}", file=sys.stderr)
        return 1
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1
    except OSError as e:
        print(f"Network or IO error: {e}", file=sys.stderr)
        return 1

    repo_root = Path(__file__).resolve().parent.parent
    out_path = repo_root / _OUTPUT_REL
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(email.html, encoding="utf-8")

    print("Gmail OK — latest Netflix email with HTML body:")
    print(f"  message_id:   {email.message_id}")
    print(f"  internalDate: {email.internal_date.isoformat()}")
    print(f"  html_chars:   {len(email.html)}")
    print(f"  saved:        {out_path}")
    if email.snippet:
        print(f"  snippet:      {email.snippet!r}")
    return 0


def main() -> int:
    return asyncio.run(_run())


if __name__ == "__main__":
    raise SystemExit(main())
