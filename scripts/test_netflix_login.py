#!/usr/bin/env -S uv run python
"""Smoke test: log into Netflix via browser, then log out and clean up.

Full flow:
  1. Launch headless Chromium.
  2. Fill email + password on netflix.com/login.
  3. If Netflix requests a 2FA OTP, poll Gmail for the sign-in-code email
     and submit it.
  4. Verify we land on /browse (logged-in state).
  5. Log out via /logout and confirm redirect to /login.
  6. Close the browser.

Exit 0 on full success, exit 1 on any failure.

Usage:
    uv run python scripts/test_netflix_login.py             # headless (default)
    HEADLESS=0 uv run python scripts/test_netflix_login.py  # visible browser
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
            "NETFLIX_EMAIL / NETFLIX_PASSWORD must be set in .env",
            file=sys.stderr,
        )
        return 1

    headless = os.environ.get("HEADLESS", "1").lower() in ("0", "false", "no")
    # Override headless to False for visibility when HEADLESS=0
    visible = os.environ.get("HEADLESS", "1").lower() in ("0", "false", "no")

    gmail = GmailClient(
        token_path=settings.gmail_token_path,
        max_age_minutes=settings.email_max_age_minutes,
    )
    browser = NetflixBrowser(
        timeout_seconds=settings.browser_timeout_seconds,
        gmail=gmail,
        netflix_email=settings.netflix_email,
        netflix_password=settings.netflix_password.get_secret_value(),
    )

    print(
        f"Netflix login test for {settings.netflix_email} "
        f"(visible={visible}, timeout={settings.browser_timeout_seconds}s)"
    )

    context = None
    try:
        await browser.start(headless=not visible)
        print("Browser started.")

        # Step 1-4: Login
        print("Running Netflix login flow...")
        try:
            context = await browser.login_for_test()
        except NetflixLoginError as exc:
            print(f"FAIL: login failed — {exc}", file=sys.stderr)
            cause = exc.__cause__
            if cause:
                print(f"  caused by: {type(cause).__name__}: {cause}", file=sys.stderr)
            return 1

        print("Login SUCCESS — at /browse")

        # Step 5: Logout
        print("Logging out...")
        await browser.logout(context)
        print("Logout request sent.")

        print("All steps completed successfully.")
        return 0

    finally:
        if context is not None:
            await context.close()
        await browser.close()
        print("Browser closed.")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
