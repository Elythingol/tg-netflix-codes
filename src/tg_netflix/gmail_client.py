from __future__ import annotations

import asyncio
import base64
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .email_parser import extract_login_code, extract_verify_link
from .errors import NoCodeError, NoEmailError, NoLinkError

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

_NETFLIX_FROM_QUERY = "from:netflix.com"

_NETFLIX_QUERY = f"{_NETFLIX_FROM_QUERY} newer_than:1d"

# Ukrainian Netflix sign-in code email subject (title), e.g. "Netflix: код для входу".
_LOGIN_CODE_UK_SUBJECT_MARK = "Netflix: код для входу"


def _payload_subject_contains_mark(payload: dict[str, Any], mark: str) -> bool:
    """True if any Subject header in the MIME tree contains `mark`."""
    stack: list[dict[str, Any]] = [payload]
    while stack:
        part = stack.pop()
        for h in part.get("headers") or []:
            if (h.get("name") or "").lower() != "subject":
                continue
            value = h.get("value") or ""
            if mark in value:
                return True
        for child in part.get("parts") or []:
            stack.append(child)
    return False


@dataclass(frozen=True)
class NetflixEmail:
    message_id: str
    internal_date: datetime
    html: str
    snippet: str = ""


class GmailClient:
    def __init__(
        self, token_path: Path, max_age_minutes: int, no_time_limit: bool = False
    ) -> None:
        self._token_path = token_path
        self._max_age = timedelta(minutes=max_age_minutes)
        self._no_time_limit = no_time_limit
        self._service: Any | None = None

    def _load_service(self) -> Any:
        if self._service is not None:
            return self._service

        if not self._token_path.exists():
            raise FileNotFoundError(
                f"Gmail token not found at {self._token_path}. "
                "Run scripts/authorize_gmail.py first."
            )

        creds = Credentials.from_authorized_user_file(str(self._token_path), SCOPES)

        if not creds.valid:
            if creds.expired and creds.refresh_token:
                logger.info("Refreshing expired Gmail credentials")
                creds.refresh(Request())
                self._token_path.write_text(creds.to_json())
            else:
                raise RuntimeError(
                    "Gmail credentials invalid and cannot be refreshed; "
                    "re-run scripts/authorize_gmail.py"
                )

        self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        return self._service

    async def fetch_latest_netflix_email(self) -> NetflixEmail:
        """Newest Netflix email within the age window (any subject)."""
        return await asyncio.to_thread(self._fetch_latest_netflix_email_sync)

    async def poll_for_embedded_code(
        self,
        *,
        not_before: datetime,
        timeout_seconds: int,
        poll_interval_seconds: float = 3.0,
    ) -> str:
        """Poll Gmail for any Netflix email arriving strictly after
        ``not_before`` whose body parses to a 4-digit code via
        ``extract_login_code``.

        Used as a fallback when clicking a travel-verify link triggers
        Netflix to email the code instead of (or in addition to) showing
        it on the page. Subject-agnostic — accepts both "Netflix: код для
        входу" and "Ваш тимчасовий код доступу" style mails.

        Raises NoEmailError on timeout, NoCodeError if no embedded code
        could be parsed.
        """
        deadline = datetime.now(timezone.utc) + timedelta(seconds=timeout_seconds)
        last_err: Exception | None = None
        while datetime.now(timezone.utc) < deadline:
            try:
                email = await asyncio.to_thread(
                    self._fetch_newest_netflix_email_after_sync, not_before
                )
            except NoEmailError as exc:
                last_err = exc
                await asyncio.sleep(poll_interval_seconds)
                continue
            try:
                return extract_login_code(email.html)
            except NoCodeError:
                last_err = NoCodeError(
                    f"Email {email.message_id} arrived but no code parseable"
                )
                await asyncio.sleep(poll_interval_seconds)
                continue
        raise NoEmailError(
            f"No Netflix email with embedded code arrived within {timeout_seconds}s"
        ) from last_err

    def _fetch_newest_netflix_email_after_sync(
        self, not_before: datetime
    ) -> NetflixEmail:
        service = self._load_service()
        try:
            listing = (
                service.users()
                .messages()
                .list(userId="me", q=_NETFLIX_FROM_QUERY, maxResults=10)
                .execute()
            )
        except HttpError as exc:
            logger.exception("Gmail list failed")
            raise NoEmailError("Gmail search failed") from exc
        messages = listing.get("messages", [])
        if not messages:
            raise NoEmailError("No Netflix emails in mailbox")
        for ref in messages:
            try:
                msg = (
                    service.users()
                    .messages()
                    .get(userId="me", id=ref["id"], format="full")
                    .execute()
                )
            except HttpError:
                logger.exception("Gmail get failed for %s", ref["id"])
                continue
            internal_ms = int(msg.get("internalDate", 0))
            received = datetime.fromtimestamp(internal_ms / 1000, tz=timezone.utc)
            if received <= not_before:
                # Newest-first listing: once we hit an old one, stop scanning.
                break
            payload = msg.get("payload", {})
            html = _extract_html_body(payload)
            if not html:
                continue
            return NetflixEmail(
                message_id=msg["id"],
                internal_date=received,
                html=html,
                snippet=msg.get("snippet", "") or "",
            )
        raise NoEmailError(
            "No fresh Netflix email after cutoff"
        )

    async def fetch_latest_verifiable_netflix_email(self) -> NetflixEmail:
        """Newest Netflix email (any age) that contains a verify link
        (CODE or CONFIRM flow). Skips promos, renewals, and other
        non-actionable Netflix mail. Diagnostic helper for /test.
        """
        return await asyncio.to_thread(
            self._fetch_latest_verifiable_netflix_email_sync
        )

    def _fetch_latest_verifiable_netflix_email_sync(self) -> NetflixEmail:
        service = self._load_service()
        try:
            listing = (
                service.users()
                .messages()
                .list(userId="me", q=_NETFLIX_FROM_QUERY, maxResults=20)
                .execute()
            )
        except HttpError as exc:
            logger.exception("Gmail list failed")
            raise NoEmailError("Gmail search failed") from exc

        messages = listing.get("messages", [])
        if not messages:
            raise NoEmailError("No Netflix emails in mailbox")

        for ref in messages:
            try:
                msg = (
                    service.users()
                    .messages()
                    .get(userId="me", id=ref["id"], format="full")
                    .execute()
                )
            except HttpError:
                logger.exception("Gmail get failed for %s", ref["id"])
                continue
            payload = msg.get("payload", {})
            html = _extract_html_body(payload)
            if not html:
                continue
            try:
                extract_verify_link(html)
            except NoLinkError:
                continue
            internal_ms = int(msg.get("internalDate", 0))
            received = datetime.fromtimestamp(internal_ms / 1000, tz=timezone.utc)
            return NetflixEmail(
                message_id=msg["id"],
                internal_date=received,
                html=html,
                snippet=msg.get("snippet", "") or "",
            )
        raise NoEmailError(
            "No Netflix email with a verify link in recent mailbox window"
        )

    async def fetch_login_code(
        self,
        *,
        not_before: datetime,
        timeout_seconds: int,
        poll_interval_seconds: float = 2.0,
    ) -> str:
        """Poll Gmail until a Netflix sign-in-code email strictly newer than
        ``not_before`` arrives, then return its parsed 4-digit code.

        Raises NoEmailError on timeout, NoCodeError if the email body does
        not contain a parseable code.
        """
        deadline = datetime.now(timezone.utc) + timedelta(seconds=timeout_seconds)
        last_err: Exception | None = None
        while datetime.now(timezone.utc) < deadline:
            try:
                email = await asyncio.to_thread(
                    self._fetch_login_code_email_sync, not_before
                )
            except NoEmailError as exc:
                last_err = exc
                await asyncio.sleep(poll_interval_seconds)
                continue
            return extract_login_code(email.html)
        raise NoEmailError(
            f"No Netflix sign-in-code email arrived within {timeout_seconds}s"
        ) from last_err

    def _fetch_login_code_email_sync(
        self, not_before: datetime
    ) -> NetflixEmail:
        """Return the newest sign-in-code email strictly after ``not_before``.

        Subject-filtered on the Ukrainian sign-in-code title.
        """
        service = self._load_service()
        try:
            listing = (
                service.users()
                .messages()
                .list(userId="me", q=_NETFLIX_FROM_QUERY, maxResults=20)
                .execute()
            )
        except HttpError as exc:
            logger.exception("Gmail list failed")
            raise NoEmailError("Gmail search failed") from exc

        messages = listing.get("messages", [])
        if not messages:
            raise NoEmailError("No Netflix emails in mailbox")

        for ref in messages:
            try:
                msg = (
                    service.users()
                    .messages()
                    .get(userId="me", id=ref["id"], format="full")
                    .execute()
                )
            except HttpError:
                logger.exception("Gmail get failed for %s", ref["id"])
                continue

            internal_ms = int(msg.get("internalDate", 0))
            received = datetime.fromtimestamp(internal_ms / 1000, tz=timezone.utc)
            if received <= not_before:
                # Gmail returns newest-first; once we hit an older message we
                # can stop scanning.
                break

            payload = msg.get("payload", {})
            if not _payload_subject_contains_mark(
                payload, _LOGIN_CODE_UK_SUBJECT_MARK
            ):
                continue

            html = _extract_html_body(payload)
            if not html:
                continue

            return NetflixEmail(
                message_id=msg["id"],
                internal_date=received,
                html=html,
                snippet=msg.get("snippet", "") or "",
            )

        raise NoEmailError(
            "No fresh Netflix sign-in-code email newer than cutoff"
        )

    def _fetch_latest_netflix_email_sync(self) -> NetflixEmail:
        service = self._load_service()

        try:
            listing = (
                service.users()
                .messages()
                .list(userId="me", q=_NETFLIX_QUERY, maxResults=5)
                .execute()
            )
        except HttpError as exc:
            logger.exception("Gmail list failed")
            raise NoEmailError("Gmail search failed") from exc

        messages = listing.get("messages", [])
        if not messages:
            raise NoEmailError("No recent Netflix emails")

        for ref in messages:
            try:
                msg = (
                    service.users()
                    .messages()
                    .get(userId="me", id=ref["id"], format="full")
                    .execute()
                )
            except HttpError:
                logger.exception("Gmail get failed for %s", ref["id"])
                continue

            internal_ms = int(msg.get("internalDate", 0))
            received = datetime.fromtimestamp(internal_ms / 1000, tz=timezone.utc)
            if not self._no_time_limit:
                cutoff = datetime.now(timezone.utc) - self._max_age
                if received < cutoff:
                    continue

            payload = msg.get("payload", {})
            html = _extract_html_body(payload)
            if html:
                return NetflixEmail(
                    message_id=msg["id"],
                    internal_date=received,
                    html=html,
                    snippet=msg.get("snippet", "") or "",
                )

        raise NoEmailError("No fresh Netflix email with an HTML body")


def _extract_html_body(payload: dict[str, Any]) -> str | None:
    return _extract_first_mime_part(payload, "text/html")


def _extract_first_mime_part(payload: dict[str, Any], mime_want: str) -> str | None:
    stack = [payload]
    while stack:
        part = stack.pop()
        mime = part.get("mimeType", "")
        body = part.get("body", {})
        data = body.get("data")

        if mime == mime_want and data:
            return _decode(data)

        for child in part.get("parts", []) or []:
            stack.append(child)

    return None


def _decode(data: str) -> str:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding).decode("utf-8", errors="replace")
