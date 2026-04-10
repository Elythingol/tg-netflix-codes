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

from .errors import (
    NetflixAuthExpiredError,
    NetflixLoginError,
    NoCodeError,
    NoEmailError,
)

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
    # /login/help is a help page, not an auth wall.
    return "/login/help" not in lowered


class NetflixBrowser:
    def __init__(
        self,
        timeout_seconds: int,
        state_path: Path,
        gmail: "GmailClient | None" = None,
        netflix_email: str | None = None,
        netflix_password: str | None = None,
        otp_wait_seconds: int = 60,
    ) -> None:
        self._timeout_ms = timeout_seconds * 1000
        self._lock = asyncio.Lock()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._state_path = state_path
        self._gmail = gmail
        self._netflix_email = netflix_email
        self._netflix_password = netflix_password
        self._otp_wait_seconds = otp_wait_seconds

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

    async def login(self) -> None:
        """Run the Netflix login flow once and persist storage state.

        Intended for one-shot smoke-tests / bootstrapping the session file.
        Raises NetflixLoginError on failure.
        """
        async with self._lock:
            await self._ensure_started()
            assert self._browser is not None
            context = await self._new_context()
            try:
                await self._ensure_authenticated(context)
            finally:
                await context.close()

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None

    async def fetch_code(self, url: str) -> str:
        async with self._lock:
            await self._ensure_started()
            assert self._browser is not None

            for attempt in (1, 2):
                context = await self._new_context()
                try:
                    page = await context.new_page()
                    page.set_default_timeout(self._timeout_ms)
                    try:
                        await page.goto(url, wait_until="domcontentloaded")
                    except PlaywrightTimeoutError as exc:
                        raise NoCodeError("Netflix page did not load") from exc

                    if _is_login_wall(page.url):
                        if attempt == 2:
                            raise NetflixAuthExpiredError(
                                "Netflix bounced to /login after relogin"
                            )
                        logger.info("Verify link hit login wall, authenticating")
                        await self._ensure_authenticated(context)
                        try:
                            await page.goto(url, wait_until="domcontentloaded")
                        except PlaywrightTimeoutError as exc:
                            raise NoCodeError(
                                "Netflix page did not load after relogin"
                            ) from exc
                        if _is_login_wall(page.url):
                            raise NetflixAuthExpiredError(
                                "Still at /login after automated login"
                            )

                    code = await self._extract_code(page)
                    if code is None:
                        raise NoCodeError("Could not find code on Netflix page")
                    return code
                finally:
                    await context.close()

            raise NetflixAuthExpiredError("exhausted login retries")

    async def visit_confirm(self, url: str) -> None:
        """Navigate to a one-click confirmation URL (update-primary-location etc.).

        Netflix validates the nftoken server-side on page load. Success is
        defined as a successful navigation; we deliberately do not try to
        verify the resulting page text because locales vary wildly.
        """
        async with self._lock:
            await self._ensure_started()
            assert self._browser is not None

            for attempt in (1, 2):
                context = await self._new_context()
                try:
                    page = await context.new_page()
                    page.set_default_timeout(self._timeout_ms)
                    try:
                        await page.goto(url, wait_until="domcontentloaded")
                    except PlaywrightTimeoutError as exc:
                        raise NoCodeError("Netflix page did not load") from exc

                    if _is_login_wall(page.url):
                        if attempt == 2:
                            raise NetflixAuthExpiredError(
                                "Netflix bounced to /login after relogin"
                            )
                        logger.info("Confirm link hit login wall, authenticating")
                        await self._ensure_authenticated(context)
                        try:
                            await page.goto(url, wait_until="domcontentloaded")
                        except PlaywrightTimeoutError as exc:
                            raise NoCodeError(
                                "Netflix page did not load after relogin"
                            ) from exc
                        if _is_login_wall(page.url):
                            raise NetflixAuthExpiredError(
                                "Still at /login after automated login"
                            )

                    # Best-effort settle wait so Netflix has time to process
                    # the token; ignore if analytics keeps the page busy.
                    try:
                        await page.wait_for_load_state(
                            "networkidle", timeout=self._timeout_ms // 2
                        )
                    except PlaywrightTimeoutError:
                        logger.debug("networkidle not reached, accepting anyway")
                    return
                finally:
                    await context.close()

    async def _ensure_started(self) -> None:
        if self._browser is None:
            await self.start()

    async def _new_context(self) -> BrowserContext:
        assert self._browser is not None
        kwargs: dict[str, Any] = {
            "viewport": {"width": 1280, "height": 800},
            "user_agent": _UA,
            "locale": "en-US",
        }
        if self._state_path.exists():
            kwargs["storage_state"] = str(self._state_path)
        context = await self._browser.new_context(**kwargs)
        # Strip Playwright's automation fingerprint: navigator.webdriver
        # defaults to true under CDP, which Netflix reads via reCAPTCHA v3.
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        return context

    async def _ensure_authenticated(self, context: BrowserContext) -> None:
        """Run the Netflix login flow inside ``context`` and persist state.

        Netflix's current login is a single-page form with both the email
        (``input[name="userLoginId"]``) and password
        (``input[name="password"]``) fields visible at once. The submit
        button is ``button[data-uia="continue-button"][type="submit"]``.
        A OneTrust cookie banner is rendered on first visit and can
        intercept clicks; we dismiss it best-effort before interacting
        with the form.

        Raises NetflixLoginError if credentials are missing or the login
        does not reach /browse within the configured timeout.
        """
        if (
            not self._netflix_email
            or not self._netflix_password
            or self._gmail is None
        ):
            raise NetflixLoginError(
                "Netflix credentials or Gmail handle not configured"
            )

        page = await context.new_page()
        page.set_default_timeout(self._timeout_ms)
        try:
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

            # Record OTP cutoff BEFORE clicking submit so any OTP we pull
            # from Gmail must be strictly newer than this moment (avoids
            # replaying a stale OTP from a previous login attempt).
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
                # OTP challenge - poll Gmail for the freshly-sent code.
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

            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            await context.storage_state(path=str(self._state_path))
            logger.info("Netflix login complete; storage state saved")
        finally:
            await page.close()

    async def _dismiss_cookie_banner(self, page: "Page") -> None:
        """Click the OneTrust "Accept All" button if the banner is visible."""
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
                logger.debug("Cookie banner dismiss click timed out for %s", selector)
            except Exception:
                logger.debug("Cookie banner dismiss failed for %s", selector, exc_info=True)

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
        # Submitting via Enter on the password field triggers the same React
        # onSubmit path a human would use, and avoids any overlay/coverage
        # issues with the continue button.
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
            dump_dir = self._state_path.parent / "debug"
            dump_dir.mkdir(parents=True, exist_ok=True)
            html_path = dump_dir / f"login_{stage}.html"
            url_path = dump_dir / f"login_{stage}.url.txt"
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
                timeout_seconds=self._otp_wait_seconds,
            )
        except (NoEmailError, NoCodeError) as exc:
            raise NetflixLoginError(
                "Did not receive Netflix sign-in OTP email in time"
            ) from exc

        logger.info("Pulled Netflix OTP from Gmail; submitting")

        # Real Netflix MFA page: single <input name="challengeOtp"
        # data-uia="pin-entry"> for the whole code. The 4 boxes you see
        # are decorative disabled inputs.
        otp_input = page.locator(
            'input[name="challengeOtp"], input[data-uia="pin-entry"]'
        ).first
        try:
            await otp_input.wait_for(state="visible", timeout=self._timeout_ms)
        except PlaywrightTimeoutError as exc:
            raise NetflixLoginError("OTP input not found") from exc
        await otp_input.focus()
        await otp_input.press_sequentially(code, delay=40)

        # Submit via Enter (same trick as main login form) and fall back
        # to clicking the continue button if Enter doesn't navigate.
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
        for selector in _CODE_SELECTORS:
            locator = page.locator(selector).first
            try:
                await locator.wait_for(state="visible", timeout=self._timeout_ms // 2)
            except PlaywrightTimeoutError:
                continue

            text = (await locator.inner_text()).strip()
            match = _CODE_REGEX.search(text)
            if match:
                return match.group(1)

        try:
            content = await page.content()
        except Exception:
            logger.exception("Failed to read page content during regex fallback")
            return None

        match = _CODE_REGEX.search(_strip_tags(content))
        return match.group(1) if match else None


def _strip_tags(html: str) -> str:
    return re.sub(r"<[^>]+>", " ", html)
