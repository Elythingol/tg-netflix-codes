#!/usr/bin/env -S uv run python
"""Smoke test: verify the Gmail inbox contains a recent Netflix email.

Exits 0 + prints the email snippet if a recent Netflix message is found.
Exits 1 if no matching email exists (within EMAIL_MAX_AGE_MINUTES).

Usage:
    uv run python scripts/test_gmail_fetch.py [--confirm-flow]
"""

from __future__ import annotations

import argparse
import logging
import sys

from tg_netflix.config import load_gmail_smoke_settings
from tg_netflix.email_parser import VerifyFlow, extract_verify_link
from tg_netflix.errors import NoCodeError, NoEmailError, NoLinkError
from tg_netflix.gmail_client import GmailClient


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    settings = load_gmail_smoke_settings()
    gmail = GmailClient(
        token_path=settings.gmail_token_path,
        max_age_minutes=settings.email_max_age_minutes,
        no_time_limit=True,
    )

    parser = argparse.ArgumentParser(description="Gmail Netflix email smoke test")
    parser.add_argument(
        "--confirm-flow",
        action="store_true",
        help="Search for CONFIRM-flow emails instead of any Netflix email",
    )
    args = parser.parse_args()

    try:
        if args.confirm_flow:
            email = gmail._fetch_latest_verifiable_netflix_email_sync()
            link = extract_verify_link(email.html)
            print(
                f"CONFIRM-flow email found!\n"
                f"  ID:      {email.message_id}\n"
                f"  Age:     {email.internal_date}\n"
                f"  Flow:    {link.flow.value}\n"
                f"  URL:     {link.url}\n"
                f"  Snippet: {email.snippet[:120]}"
            )
        else:
            # "any Netflix email" — the standard /getcode path
            email = gmail._fetch_latest_netflix_email_sync()
            print(
                f"Netflix email found!\n"
                f"  ID:      {email.message_id}\n"
                f"  Age:     {email.internal_date}\n"
                f"  Snippet: {email.snippet[:120]}"
            )
    except NoEmailError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    except NoLinkError as exc:
        # For --confirm-flow: email exists but no CONFIRM link
        print(f"FAIL: email found but no CONFIRM link ({exc})", file=sys.stderr)
        return 1
    except NoCodeError as exc:
        print(f"FAIL: could not extract code from email ({exc})", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
