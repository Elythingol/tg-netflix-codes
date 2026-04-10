from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .errors import NoCodeError, NoLinkError


class VerifyFlow(str, Enum):
    CODE = "code"
    CONFIRM = "confirm"


@dataclass(frozen=True)
class VerifyLink:
    url: str
    flow: VerifyFlow


# Path prefix -> flow. Order matters: first match wins on a given anchor,
# and anchors are inspected in document order so the first real CTA wins.
_FLOW_BY_PATH_PREFIX: tuple[tuple[str, VerifyFlow], ...] = (
    ("/account/travel/verify", VerifyFlow.CODE),
    ("/account/update-primary-location", VerifyFlow.CONFIRM),
)


def extract_verify_link(html: str) -> VerifyLink:
    soup = BeautifulSoup(html, "html.parser")
    for anchor in soup.find_all("a", href=True):
        matched = _classify(anchor["href"].strip())
        if matched is not None:
            return matched
    raise NoLinkError("No Netflix verification link found in email body")


def _classify(href: str) -> VerifyLink | None:
    if not href:
        return None
    parsed = urlparse(href)
    host = (parsed.hostname or "").lower()
    if not host.endswith("netflix.com"):
        return None
    path = parsed.path or ""
    for prefix, flow in _FLOW_BY_PATH_PREFIX:
        if path.startswith(prefix):
            return VerifyLink(url=href, flow=flow)
    return None


# Netflix sign-in-code ("2FA") email: the code lives in a td whose class
# contains "lrg-number". Regex fallback scans the plain-text projection.
_LOGIN_CODE_SELECTOR = "td.lrg-number, td[class*='lrg-number']"
_LOGIN_CODE_RE = re.compile(r"\b(\d{4})\b")


def extract_login_code(html: str) -> str:
    """Extract a 4-digit Netflix sign-in code from an OTP email body.

    Raises NoCodeError if no code can be found.
    """
    soup = BeautifulSoup(html, "html.parser")
    for td in soup.select(_LOGIN_CODE_SELECTOR):
        match = _LOGIN_CODE_RE.search(td.get_text(" ", strip=True))
        if match:
            return match.group(1)

    match = _LOGIN_CODE_RE.search(soup.get_text(" ", strip=True))
    if match:
        return match.group(1)

    raise NoCodeError("Could not find 4-digit sign-in code in email body")
