from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from playwright.async_api import (
    Browser,
    BrowserContext,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)
from playwright_stealth import Stealth

from .errors import (
    CodeFetchError,
    NetflixAuthExpiredError,
    NetflixLoginError,
    NoCodeError,
    NoEmailError,
)

# Hard ceiling for any single browser operation. Generous enough to cover
# login + 60s OTP wait + retried navigation; tight enough that a wedged
# Playwright call surfaces back to the user as a clear timeout, not a hang.
_OPERATION_TIMEOUT_SECONDS = 120

# Per-selector wait when extracting the code. Five candidate selectors are
# tried in sequence, so this multiplies. Kept short so the regex fallback
# runs quickly when none of the pinned selectors match the current Netflix
# DOM.
_CODE_SELECTOR_WAIT_MS = 4_000

if TYPE_CHECKING:
    from playwright.async_api import Page

    from .gmail_client import GmailClient

logger = logging.getLogger(__name__)

_CODE_SELECTORS = (
    '[data-uia="travel-verification-otp"]',
    '[data-uia="otp-code"]',
    '[data-uia*="challenge-code"]',
    'div.challenge-code',
    'div[class*="otp"]',
)

_CODE_REGEX = re.compile(r"\b(\d{4})\b")

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/127.0.0.0 Safari/537.36"
)

_LOGIN_URL = "https://www.netflix.com/login"


def _is_login_wall(url: str) -> bool:
    lowered = url.lower()
    if "/login" not in lowered:
        return False
    return "/login/help" not in lowered


class NetflixBrowser:
    """Headless Chromium browser for Netflix verification flows.

    Each action (fetch_code / visit_confirm) runs in a fresh, isolated
    BrowserContext — login, verification, and logout all happen inside that
    context which is destroyed immediately after.  No session state is
    persisted between calls.
    """

    def __init__(
        self,
        timeout_seconds: int,
        gmail: "GmailClient | None" = None,
        netflix_email: str | None = None,
        netflix_password: str | None = None,
    ) -> None:
        self._timeout_ms = timeout_seconds * 1000
        self._lock = asyncio.Lock()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._gmail = gmail
        self._netflix_email = netflix_email
        self._netflix_password = netflix_password

    async def start(self, *, headless: bool = True) -> None:
        if self._browser is not None:
            return
        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=headless,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-features=IsolateOrigins,site-per-process",
            ],
        )
        logger.info("Playwright Chromium started (headless=%s)", headless)

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None

    async def login_for_test(self) -> BrowserContext:
        """Run the full Netflix login flow and return the authenticated context.

        The caller is responsible for closing the context when done.
        This exists solely for smoke-testing that credentials + 2FA work.
        Usage::

            context = await browser.login_for_test()
            try:
                # ... do actions in the logged-in context ...
            finally:
                await context.close()
                await browser.close()

        Raises NetflixLoginError if login fails at any step.
        """
        async with self._lock:
            await self._ensure_started()
            assert self._browser is not None

            context = await self._new_ephemeral_context()
            try:
                page = await context.new_page()
                page.set_default_timeout(self._timeout_ms)
                await self._run_login(page)
                return context
            except Exception:
                await context.close()
                raise

    async def logout(self, context: BrowserContext) -> None:
        """Navigate to Netflix's logout endpoint inside ``context`` and
        wait for the signed-out page to confirm session is cleared.

        This should be called while the context is still open, before
        ``context.close()``.
        """
        page = await context.new_page()
        page.set_default_timeout(self._timeout_ms)
        try:
            await page.goto("https://www.netflix.com/logout", wait_until="domcontentloaded")
            # Confirm we're on the login page (Netflix redirects to /login after logout).
            if "/login" not in page.url.lower():
                logger.warning("Logout may not have succeeded; url=%s", page.url)
        except PlaywrightTimeoutError:
            logger.warning("Logout page timed out; ignoring")
        finally:
            await page.close()

    async def fetch_code(self, url: str) -> str:
        async with self._lock:
            return await self._guarded(self._fetch_code_unlocked(url))

    async def visit_confirm(self, url: str) -> None:
        async with self._lock:
            await self._guarded(self._visit_confirm_unlocked(url))

    async def _guarded(self, coro: "Any") -> "Any":
        """Run ``coro`` with a hard timeout; on hang, recycle the browser
        so the next caller starts clean instead of inheriting a wedged
        Chromium tree.
        """
        try:
            return await asyncio.wait_for(coro, timeout=_OPERATION_TIMEOUT_SECONDS)
        except asyncio.TimeoutError as exc:
            logger.exception(
                "Browser operation exceeded %ds, recycling Chromium",
                _OPERATION_TIMEOUT_SECONDS,
            )
            await self._recycle()
            raise CodeFetchError("Browser operation timed out") from exc

    async def _recycle(self) -> None:
        """Tear down and restart the Playwright browser. Best-effort — any
        exception here is swallowed so we don't mask the original failure.
        """
        try:
            await self.close()
        except Exception:
            logger.exception("Browser close during recycle failed")
        try:
            await self.start()
        except Exception:
            logger.exception("Browser restart during recycle failed")

    async def _fetch_code_unlocked(self, url: str) -> str:
        await self._ensure_started()
        assert self._browser is not None

        # Cutoff for the email fallback: only emails that arrive AFTER we
        # start opening the link can be the response to clicking it.
        not_before = datetime.now(timezone.utc)

        context = await self._new_ephemeral_context()
        try:
            page = await context.new_page()
            page.set_default_timeout(self._timeout_ms)

            logger.info("fetch_code: navigating to verify URL")
            await self._authenticate_and_navigate(page, url)
            logger.info(
                "fetch_code: post-auth landed on %s, attempting page extract",
                page.url,
            )

            code = await self._extract_code(page)
            if code is not None:
                logger.info("fetch_code: extracted code from page")
                return code

            logger.info(
                "fetch_code: page extract failed, dumping and falling back to Gmail poll"
            )
            await self._dump_page(page, "travel_verify_no_code")

            if self._gmail is None:
                raise NoCodeError("Could not find code on Netflix page")

            try:
                code = await self._gmail.poll_for_embedded_code(
                    not_before=not_before,
                    timeout_seconds=45,
                )
            except (NoEmailError, NoCodeError) as exc:
                raise NoCodeError(
                    "No code on page and no follow-up Netflix email arrived"
                ) from exc
            logger.info("fetch_code: extracted code from follow-up email")
            return code
        finally:
            await context.close()

    async def _visit_confirm_unlocked(self, url: str) -> None:
        await self._ensure_started()
        assert self._browser is not None

        context = await self._new_ephemeral_context()
        try:
            page = await context.new_page()
            page.set_default_timeout(self._timeout_ms)

            await self._authenticate_and_navigate(page, url)

            try:
                await page.wait_for_load_state(
                    "networkidle", timeout=self._timeout_ms // 2
                )
            except PlaywrightTimeoutError:
                logger.debug("networkidle not reached, accepting anyway")
        finally:
            await context.close()

    # -------------------------------------------------------------------------
    # Private helpers
    # -------------------------------------------------------------------------

    async def _ensure_started(self) -> None:
        if self._browser is None:
            await self.start()

    async def _new_ephemeral_context(self) -> BrowserContext:
        """Create a brand-new context with no persisted session state."""
        assert self._browser is not None
        context = await self._browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=_UA,
            locale="en-US",
        )
        # Apply playwright-stealth evasions (replaces the manual
        # navigator.webdriver patch and adds ~20 more fingerprint fixes).
        await Stealth().apply_stealth_async(context)
        return context

    async def _authenticate_and_navigate(self, page: "Page", url: str) -> None:
        """Navigate to ``url``, hit the login wall if present, and wait for
        the final page to settle.  All login/OTP work happens inside the
        caller's context (which is closed immediately after).
        """
        try:
            await page.goto(url, wait_until="domcontentloaded")
        except PlaywrightTimeoutError as exc:
            raise NoCodeError("Netflix page did not load") from exc

        if not _is_login_wall(page.url):
            return

        # Login required — run the full interactive login flow.
        logger.info("Verify link hit login wall, running authentication")
        await self._run_login(page)
        if _is_login_wall(page.url):
            raise NetflixAuthExpiredError(
                "Still at /login after automated login"
            )

        # Retry the original navigation now that we're authenticated.
        try:
            await page.goto(url, wait_until="domcontentloaded")
        except PlaywrightTimeoutError as exc:
            raise NoCodeError(
                "Netflix page did not load after relogin"
            ) from exc

        if _is_login_wall(page.url):
            raise NetflixAuthExpiredError(
                "Still at /login after relogin on second attempt"
            )

    async def _run_login(self, page: "Page") -> None:
        """Run the Netflix interactive login + OTP flow inside ``page``.
        Raises NetflixLoginError on failure.  The caller's context remains
        open and is closed by the caller after this returns (or raises).
        """
        if not self._netflix_email or not self._netflix_password:
            raise NetflixLoginError(
                "Netflix credentials not configured "
                "(set NETFLIX_EMAIL and NETFLIX_PASSWORD)"
            )
        if self._gmail is None:
            raise NetflixLoginError("Gmail client not configured")

        page.set_default_timeout(self._timeout_ms)

        try:
            await page.goto(_LOGIN_URL, wait_until="domcontentloaded")
        except PlaywrightTimeoutError as exc:
            raise NetflixLoginError("Could not open Netflix login page") from exc

        await self._dismiss_cookie_banner(page)

        try:
            await self._fill_login_form(page)
        except PlaywrightTimeoutError as exc:
            await self._dump_page(page, "fill_form")
            raise NetflixLoginError("Login form inputs not found") from exc

        # OTP cutoff: any Gmail fetch for OTP must be strictly newer than this.
        not_before = datetime.now(timezone.utc)

        try:
            await self._click_submit(page)
        except PlaywrightTimeoutError as exc:
            await self._dump_page(page, "submit_click")
            raise NetflixLoginError("Login submit button not clickable") from exc

        try:
            await self._wait_for_post_submit(page)
        except NetflixLoginError:
            await self._dump_page(page, "post_submit")
            raise

        if "/browse" not in page.url:
            # OTP challenge — poll Gmail for the freshly-sent code.
            try:
                await self._complete_otp_challenge(page, not_before=not_before)
            except NetflixLoginError:
                await self._dump_page(page, "otp_step")
                raise

        if "/browse" not in page.url:
            await self._dump_page(page, "final")
            raise NetflixLoginError(
                f"Login did not reach /browse (url={page.url!r})"
            )

        logger.info("Netflix login complete in ephemeral context")

    async def _dismiss_cookie_banner(self, page: "Page") -> None:
        """Click the OneTrust 'Accept All' button if the banner is visible."""
        selectors = (
            "#onetrust-accept-btn-handler",
            'button[aria-label="Accept"]',
            'button[aria-label="Accept All"]',
        )
        for selector in selectors:
            locator = page.locator(selector).first
            try:
                if await locator.count() and await locator.is_visible():
                    logger.info("Dismissing cookie banner via %s", selector)
                    await locator.click(timeout=5_000)
                    await page.wait_for_timeout(300)
                    return
            except PlaywrightTimeoutError:
                logger.debug(
                    "Cookie banner dismiss timed out for %s", selector
                )
            except Exception:
                logger.debug(
                    "Cookie banner dismiss failed for %s", selector, exc_info=True
                )

    async def _fill_login_form(self, page: "Page") -> None:
        email_input = page.locator(
            'input[name="userLoginId"], '
            'input[data-uia="field-userLoginId"], '
            'input[type="email"]'
        ).first
        await email_input.wait_for(state="visible", timeout=self._timeout_ms)
        await email_input.focus()
        await email_input.press_sequentially(self._netflix_email or "", delay=40)

        pw_input = page.locator(
            'input[name="password"], '
            'input[data-uia="field-password"], '
            'input[type="password"]'
        ).first
        await pw_input.wait_for(state="visible", timeout=self._timeout_ms)
        await pw_input.focus()
        await pw_input.press_sequentially(self._netflix_password or "", delay=40)

    async def _click_submit(self, page: "Page") -> None:
        # Enter on the password field triggers the same React onSubmit path
        # a human would use, avoiding overlay/coverage issues with the
        # continue button.
        pw_input = page.locator(
            'input[name="password"], '
            'input[data-uia="field-password"], '
            'input[type="password"]'
        ).first
        try:
            await pw_input.press("Enter", timeout=self._timeout_ms)
            return
        except PlaywrightTimeoutError:
            logger.debug("Enter-key submit timed out, falling back to click")

        submit = page.locator(
            'button[data-uia="continue-button"], '
            'button[data-uia="login-submit-button"], '
            'button[type="submit"]'
        ).first
        await submit.wait_for(state="visible", timeout=self._timeout_ms)
        await submit.click()

    async def _wait_for_post_submit(self, page: "Page") -> None:
        """Wait until we reach /browse OR what looks like an OTP page."""
        try:
            await page.wait_for_url(
                lambda url: (
                    "/browse" in url
                    or "otp" in url.lower()
                    or "challenge" in url.lower()
                    or "verify" in url.lower()
                    or "name%3d%22otp" in url.lower()
                    or "name%3d%22challenge" in url.lower()
                ),
                timeout=self._timeout_ms,
            )
        except PlaywrightTimeoutError as exc:
            raise NetflixLoginError(
                f"Login submit did not navigate (url={page.url!r})"
            ) from exc

    async def _dump_page(self, page: "Page", stage: str) -> None:
        """Best-effort DOM/URL snapshot for failed login stages."""
        try:
            dump_dir = Path("artifacts")
            dump_dir.mkdir(parents=True, exist_ok=True)
            html_path = dump_dir / f"netflix_login_{stage}.html"
            url_path = dump_dir / f"netflix_login_{stage}.url.txt"
            html = await page.content()
            html_path.write_text(html)
            url_path.write_text(page.url)
            logger.warning(
                "Dumped %s stage to %s (url in %s)",
                stage,
                html_path,
                url_path,
            )
        except Exception:
            logger.exception("Failed to dump page for stage %s", stage)

    async def _complete_otp_challenge(
        self, page: "Page", *, not_before: datetime
    ) -> None:
        assert self._gmail is not None
        try:
            code = await self._gmail.fetch_login_code(
                not_before=not_before,
                timeout_seconds=60,
            )
        except Exception as exc:
            raise NetflixLoginError(
                "Did not receive Netflix sign-in OTP email in time"
            ) from exc

        logger.info("Pulled Netflix OTP from Gmail; submitting")

        otp_input = page.locator(
            'input[name="challengeOtp"], input[data-uia="pin-entry"]'
        ).first
        try:
            await otp_input.wait_for(state="visible", timeout=self._timeout_ms)
        except PlaywrightTimeoutError as exc:
            raise NetflixLoginError("OTP input not found") from exc
        await otp_input.focus()
        await otp_input.press_sequentially(code, delay=40)

        try:
            await otp_input.press("Enter", timeout=self._timeout_ms)
        except PlaywrightTimeoutError:
            logger.debug("OTP Enter-key submit timed out, clicking continue")
            submit = page.locator(
                'button[data-uia="continue-button"], '
                'button[type="submit"]'
            ).first
            if await submit.count():
                try:
                    await submit.click()
                except PlaywrightTimeoutError as exc:
                    raise NetflixLoginError(
                        "OTP submit button not clickable"
                    ) from exc

        try:
            await page.wait_for_url(
                lambda url: "/browse" in url, timeout=self._timeout_ms
            )
        except PlaywrightTimeoutError as exc:
            raise NetflixLoginError(
                f"OTP was not accepted (url={page.url!r})"
            ) from exc

    async def _extract_code(self, page: "Page") -> str | None:
        # Best-effort settle so SPA-rendered code has time to mount.
        try:
            await page.wait_for_load_state(
                "networkidle", timeout=_CODE_SELECTOR_WAIT_MS * 2
            )
        except PlaywrightTimeoutError:
            logger.debug("networkidle not reached during _extract_code")

        for selector in _CODE_SELECTORS:
            locator = page.locator(selector).first
            try:
                await locator.wait_for(
                    state="visible", timeout=_CODE_SELECTOR_WAIT_MS
                )
            except PlaywrightTimeoutError:
                continue

            text = (await locator.inner_text()).strip()
            match = _CODE_REGEX.search(text)
            if match:
                logger.info("_extract_code matched via selector %r", selector)
                return match.group(1)

        # Text-matches fallback: any element whose text is exactly four
        # digits (typical Netflix code rendering — large isolated number).
        try:
            isolated = page.locator("text=/^\\s*\\d{4}\\s*$/").first
            await isolated.wait_for(
                state="visible", timeout=_CODE_SELECTOR_WAIT_MS
            )
            text = (await isolated.inner_text()).strip()
            match = _CODE_REGEX.search(text)
            if match:
                logger.info("_extract_code matched via isolated-4-digit text")
                return match.group(1)
        except PlaywrightTimeoutError:
            pass
        except Exception:
            logger.debug("isolated-4-digit search failed", exc_info=True)

        try:
            content = await page.content()
        except Exception:
            logger.exception(
                "Failed to read page content during regex fallback"
            )
            return None

        match = _CODE_REGEX.search(_strip_tags(content))
        if match:
            logger.info("_extract_code matched via raw-content regex")
            return match.group(1)
        return None


def _strip_tags(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", html)
