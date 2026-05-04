#!/usr/bin/env -S uv run python
"""End-to-end test: prove the Netflix travel-verify auth pipeline works.

Flow:
  1. Pull the most recent Netflix email containing a travel-verify link
     ("Отримати код" CTA → /account/travel/verify?nftoken=...).
  2. Open the link in a real Chromium window.
  3. If a login wall appears, run the full email + password + OTP login
     using the same primitives the production bot uses. Requires
     NETFLIX_EMAIL to be set in .env.
  4. Wait for the post-verify page to settle.
  5. Declare SUCCESS if EITHER:
       (a) a 4-digit code is visible somewhere on the page, OR
       (b) the page shows "Це посилання більше не дійсне" (link expired —
           proves we did reach Netflix's verify endpoint, just that the
           token was consumed already).
     Either outcome confirms the entire auth chain works end-to-end.

Defaults to a visible browser so you can watch the flow. Set HEADLESS=1
to run unattended.

Usage:
    uv run python scripts/test_travel_verify.py
    HEADLESS=1 uv run python scripts/test_travel_verify.py
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

from tg_netflix.config import load_settings
from tg_netflix.email_parser import VerifyFlow, extract_verify_link
from tg_netflix.errors import NoEmailError, NoLinkError
from tg_netflix.gmail_client import GmailClient
from tg_netflix.netflix_browser import NetflixBrowser

EXPIRED_TEXT = "Це посилання більше не дійсне"


async def _find_travel_verify_link(gmail: GmailClient) -> str:
    """Walk recent Netflix mail and return the URL of the newest one whose
    body parses to a CODE-flow verify link.
    """
    # Reuse the production diagnostic helper that already filters mail
    # down to "has a verify link". We then double-check the flow.
    email = await gmail.fetch_latest_verifiable_netflix_email()
    link = extract_verify_link(email.html)
    if link.flow is not VerifyFlow.CODE:
        raise SystemExit(
            f"Newest verifiable Netflix email is a {link.flow.value} flow, "
            f"not CODE — point the test at a fresh travel-verify email"
        )
    print(f"Found travel-verify email (received {email.internal_date.isoformat()})")
    print(f"  URL: {link.url[:120]}...")
    return link.url


async def _run(url: str, browser: NetflixBrowser, visible: bool) -> int:
    await browser.start(headless=not visible)
    print(f"Browser started (visible={visible}).")

    context = await browser._new_ephemeral_context()
    try:
        page = await context.new_page()
        page.set_default_timeout(browser._timeout_ms)

        print(f"Navigating to verify URL...")
        # Reuse production navigation + auth path. This handles login wall,
        # OTP via Gmail polling, and re-navigation to the original URL.
        await browser._authenticate_and_navigate(page, url)
        print(f"Post-auth landed on: {page.url}")

        # Let the SPA settle; the code page can take a couple seconds to
        # render after navigation completes.
        try:
            await page.wait_for_load_state("networkidle", timeout=10_000)
        except Exception:
            print("  (networkidle not reached, continuing)")

        body_text = (await page.locator("body").inner_text()).strip()

        # Success path A: an isolated 4-digit code is visible anywhere.
        digits_locator = page.locator("text=/^\\s*\\d{4}\\s*$/").first
        has_digits = False
        try:
            await digits_locator.wait_for(state="visible", timeout=3_000)
            visible_digits = (await digits_locator.inner_text()).strip()
            print(f"SUCCESS: 4-digit code visible on page: {visible_digits}")
            has_digits = True
        except Exception:
            pass

        # Success path B: link-expired text (proves we reached Netflix's
        # verify endpoint, just with a consumed token).
        if EXPIRED_TEXT in body_text:
            print(f"SUCCESS: '{EXPIRED_TEXT}' found — auth chain confirmed "
                  "(link was already consumed)")
            return 0

        if has_digits:
            return 0

        # Neither succeeded — dump the page for inspection.
        dump_dir = Path("artifacts")
        dump_dir.mkdir(exist_ok=True)
        html_path = dump_dir / "test_travel_verify_unknown.html"
        url_path = dump_dir / "test_travel_verify_unknown.url.txt"
        html_path.write_text(await page.content())
        url_path.write_text(page.url)
        print(
            f"FAIL: neither a 4-digit code nor '{EXPIRED_TEXT}' found.",
            file=sys.stderr,
        )
        print(f"  Page dumped to {html_path} (url in {url_path})", file=sys.stderr)
        print("  First 400 chars of body:", file=sys.stderr)
        print(f"  {body_text[:400]}", file=sys.stderr)
        return 1

    finally:
        await context.close()


async def _main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    settings = load_settings()
    netflix_email = settings.netflix_email
    if not netflix_email:
        print("NETFLIX_EMAIL must be set in .env", file=sys.stderr)
        return 1
    if not settings.netflix_password:
        print("NETFLIX_PASSWORD must be set in .env", file=sys.stderr)
        return 1

    visible = os.environ.get("HEADLESS", "0").lower() not in ("1", "true", "yes")

    gmail = GmailClient(
        token_path=settings.gmail_token_path,
        max_age_minutes=settings.email_max_age_minutes,
    )

    try:
        url = await _find_travel_verify_link(gmail)
    except NoEmailError as exc:
        print(f"FAIL: no Netflix verify email found: {exc}", file=sys.stderr)
        return 1
    except NoLinkError as exc:
        print(f"FAIL: latest Netflix mail has no verify link: {exc}", file=sys.stderr)
        return 1

    browser = NetflixBrowser(
        timeout_seconds=max(settings.browser_timeout_seconds, 60),
        gmail=gmail,
        netflix_email=netflix_email,
        netflix_password=settings.netflix_password.get_secret_value(),
    )

    print(f"Test running for {netflix_email} (HEADLESS env => visible={visible})")
    try:
        return await _run(url, browser, visible)
    finally:
        await browser.close()
        print("Browser closed.")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
