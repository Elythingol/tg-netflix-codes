"""One-shot Netflix login smoke test.

Runs the full NetflixBrowser._ensure_authenticated flow end to end:
open /login, fill credentials from .env, wait for /browse or an OTP
challenge, poll Gmail for the sign-in-code email, submit, persist
storage state.

Usage:
    uv run python scripts/login_smoke.py             # headful (default)
    HEADLESS=1 uv run python scripts/login_smoke.py  # headless

On success it prints the path to the persisted netflix_state.json.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

from tg_netflix.config import load_settings
from tg_netflix.errors import NetflixLoginError
from tg_netflix.gmail_client import GmailClient
from tg_netflix.netflix_browser import NetflixBrowser


async def _main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    settings = load_settings()
    if not settings.netflix_email or not settings.netflix_password:
        print(
            "NETFLIX_EMAIL / NETFLIX_PASSWORD missing in .env",
            file=sys.stderr,
        )
        return 2

    headless = os.environ.get("HEADLESS", "").lower() in ("1", "true", "yes")

    gmail = GmailClient(
        token_path=settings.gmail_token_path,
        max_age_minutes=settings.email_max_age_minutes,
    )
    browser = NetflixBrowser(
        timeout_seconds=settings.browser_timeout_seconds,
        state_path=settings.netflix_state_path,
        gmail=gmail,
        netflix_email=settings.netflix_email,
        netflix_password=settings.netflix_password.get_secret_value(),
        otp_wait_seconds=settings.netflix_login_otp_wait_seconds,
    )

    print(
        f"Logging in as {settings.netflix_email} "
        f"(headless={headless}, otp_wait={settings.netflix_login_otp_wait_seconds}s)"
    )

    try:
        await browser.start(headless=headless)
        await browser.login()
    except NetflixLoginError as exc:
        print(f"LOGIN FAILED: {exc}", file=sys.stderr)
        cause = exc.__cause__
        if cause is not None:
            print(f"  caused by: {type(cause).__name__}: {cause}", file=sys.stderr)
        return 1
    finally:
        await browser.close()

    print(f"OK. Netflix state persisted to: {settings.netflix_state_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
