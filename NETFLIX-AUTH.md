# Netflix Browser Auth — Design Proposal (v2: automated login + email 2FA)

## Problem

When the bot's headless Chromium opens a Netflix verification link
(`/account/travel/verify?nftoken=...` or
`/account/update-primary-location?nftoken=...`), Netflix may require
an authenticated browser session in addition to the `nftoken` in the
URL. A fresh anonymous Chromium context hits a login wall and the code
never renders.

We need the bot's browser to present itself as an already-logged-in
Netflix user — and do so **without** a manual headful login step, so
the bot can recover autonomously on the VPS when the session expires.

## Known constraints (from user)

1. The Netflix account **has 2FA enabled** and Netflix delivers the
   2FA code **via email** to the same mailbox the bot already reads.
2. `login / password` for Netflix will be provided as **env vars**.
3. `artifacts/last_netflix_email2.html` is a real example of the 2FA
   email: a Ukrainian `Netflix: код для входу` message whose body
   contains the literal 4-digit code inside a
   `<td class="copy lrg-number regular content-padding"> 8628 </td>`
   cell. No link to follow — just the digits.
4. The bot's `GmailClient` already has a helper
   (`fetch_last_netflix_email`) that filters by the Ukrainian
   sign-in-code subject. That's the hook the login flow polls.

## Architecture

```
┌────────────────────────────────────────────────────────────┐
│ NetflixBrowser                                             │
│                                                            │
│  1. new_context(storage_state=netflix_state.json if exists)│
│  2. goto(verify_url)                                       │
│  3. if page.url contains "/login":                         │
│        └──▶ _login_and_retry()                             │
│                                                            │
│     _login_and_retry():                                    │
│       a. goto /login                                       │
│       b. fill email + password (from env)                  │
│       c. submit                                            │
│       d. if 2FA page detected:                             │
│            t0 = now()                                      │
│            poll GmailClient.fetch_latest_login_code(       │
│                after=t0, timeout=60s)                      │
│            fill 4-digit code into OTP input                │
│            submit                                          │
│       e. wait for /browse                                  │
│       f. context.storage_state(path=...)  ← persist        │
│       g. goto(verify_url) again                            │
│                                                            │
│  4. extract code or confirm as before                      │
└────────────────────────────────────────────────────────────┘
```

Storage state is still cached between requests (avoids login on every
`/getcode`). The bot only performs a full login when the cached state
is missing, expired, or rejected.

## Options considered

### A. Manual headful `authorize_netflix.py` (previous proposal) — REJECTED
Required the operator to re-run a headful script every time Netflix
invalidated the cookie, then SFTP the new `netflix_state.json` to the
Fly volume. Fine for v0, but leaves a recurring manual chore.

### B. Fully automated login on every request — REJECTED
Burns an OTP email per `/getcode`. Netflix rate-limits OTPs and will
eventually start issuing captchas. Slow and hostile.

### C. Automated login on demand + persistent `storage_state` — RECOMMENDED
Login runs at most once per Netflix-session lifetime. `storage_state`
is reused between requests; a login-redirect detector triggers a
fresh login only when Netflix has actually invalidated the cookie.
The 2FA code is pulled from Gmail, so the bot never needs human input.

## Concrete implementation plan

### 1. New config fields

`src/tg_netflix/config.py`:

```python
netflix_email: str | None = None            # NETFLIX_EMAIL
netflix_password: SecretStr | None = None   # NETFLIX_PASSWORD
netflix_state_path: Path = Path("credentials/netflix_state.json")
netflix_login_otp_wait_seconds: int = 60    # how long to poll Gmail for OTP
```

`.env.example`:

```
NETFLIX_EMAIL=you@example.com
NETFLIX_PASSWORD=...
# NETFLIX_STATE_PATH=credentials/netflix_state.json
# NETFLIX_LOGIN_OTP_WAIT_SECONDS=60
```

Fail fast in `load_settings()` only if both are missing AND no
`netflix_state.json` exists — otherwise let the bot bootstrap on a
pre-seeded state file.

### 2. New error classes

`src/tg_netflix/errors.py`:

```python
class NetflixLoginError(CodeFetchError):
    """Automated Netflix login failed (wrong creds, unexpected challenge)."""

class NetflixAuthExpiredError(CodeFetchError):
    """Session expired and automated relogin was not possible."""
```

### 3. Gmail helper for OTPs

`GmailClient` already has `fetch_last_netflix_email()` filtered by
the Ukrainian sign-in-code subject. Add one new method on top of it:

```python
async def fetch_login_code(
    self,
    *,
    not_before: datetime,
    timeout_seconds: int,
    poll_interval_seconds: float = 2.0,
) -> str:
    """Poll Gmail until a sign-in-code email newer than ``not_before``
    arrives, then return the 4-digit code parsed from its body.
    Raises NoEmailError on timeout."""
```

Internals:
1. Loop with `asyncio.sleep(poll_interval_seconds)` until
   `now - not_before > timeout_seconds`.
2. Each iteration calls the existing `fetch_last_netflix_email`
   (subject-filtered) and checks `internal_date > not_before`.
3. On a match, call `email_parser.extract_login_code(html)`.
4. Return the code string.

Why `not_before` instead of `newer_than:1m` in the Gmail query?
Gmail's `newer_than` granularity is minutes — racing against a
1-minute window can return the *previous* 2FA code from an earlier
login attempt. Absolute timestamp comparison on `internalDate` is
race-free.

### 4. New parser function

`src/tg_netflix/email_parser.py`:

```python
_LRG_NUMBER_SELECTOR = "td.lrg-number, td[class*='lrg-number']"
_CODE_RE = re.compile(r"\b(\d{4})\b")

def extract_login_code(html: str) -> str:
    """Extract a 4-digit Netflix sign-in code from an OTP email body.

    Fixture: tests/fixtures/netflix_login_code.html (copied from
    artifacts/last_netflix_email2.html). The code lives inside a
    td whose class contains 'lrg-number'. Falls back to a regex over
    the full decoded text as a safety net."""
    soup = BeautifulSoup(html, "html.parser")
    for td in soup.select(_LRG_NUMBER_SELECTOR):
        text = td.get_text(strip=True)
        m = _CODE_RE.search(text)
        if m:
            return m.group(1)
    # Safety net: full-text regex on the plain-text projection.
    m = _CODE_RE.search(soup.get_text(" ", strip=True))
    if m:
        return m.group(1)
    raise NoCodeError("Could not find 4-digit sign-in code in email body")
```

Tests to add:
- `test_extract_login_code_from_artifact` — loads the real file,
  asserts `"8628"`.
- `test_extract_login_code_no_digits_raises`.
- `test_extract_login_code_prefers_lrg_number_cell` — HTML with a
  decoy 4-digit number in the footer but the real code in
  `td.lrg-number`; must return the lrg-number one.

### 5. `NetflixBrowser` login orchestration

```python
class NetflixBrowser:
    def __init__(
        self,
        timeout_seconds: int,
        state_path: Path,
        gmail: "GmailClient",
        netflix_email: str | None,
        netflix_password: str | None,
        otp_wait_seconds: int,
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

    async def _new_context(self) -> BrowserContext:
        kwargs: dict[str, Any] = {
            "viewport": {"width": 1280, "height": 800},
            "user_agent": _UA,
        }
        if self._state_path.exists():
            kwargs["storage_state"] = str(self._state_path)
        return await self._browser.new_context(**kwargs)

    async def _ensure_authenticated(self, context: BrowserContext) -> None:
        """Login into Netflix inside this context if /login is reachable.
        Persists fresh state to ``self._state_path`` on success."""
        if not self._netflix_email or not self._netflix_password:
            raise NetflixLoginError(
                "Netflix credentials not set; cannot perform automated login"
            )
        page = await context.new_page()
        try:
            await page.goto("https://www.netflix.com/login",
                            wait_until="domcontentloaded")
            # Form fields: Netflix uses input[name="userLoginId"] and
            # input[name="password"]. Pin during dev against the real page.
            await page.locator('input[name="userLoginId"]').fill(self._netflix_email)
            await page.locator('input[name="password"]').fill(self._netflix_password)

            # Record the cutoff BEFORE submitting so the OTP we pull from
            # Gmail must be strictly newer than this moment.
            not_before = datetime.now(timezone.utc)
            await page.locator('button[type="submit"]').click()

            # Wait for either /browse (no OTP required) or the OTP input.
            try:
                await page.wait_for_url(
                    lambda url: "/browse" in url or "/login/help" in url
                                 or "otp" in url.lower(),
                    timeout=self._timeout_ms,
                )
            except PlaywrightTimeoutError as exc:
                raise NetflixLoginError("Login submit did not navigate") from exc

            if "/browse" not in page.url:
                # OTP challenge. Poll Gmail for the fresh code.
                code = await self._gmail.fetch_login_code(
                    not_before=not_before,
                    timeout_seconds=self._otp_wait_seconds,
                )
                # Netflix OTP inputs vary: 1x <input> or 4x digit boxes.
                # Try the single-input form first, fall back to per-digit.
                single = page.locator('input[name="challenge"]').first
                if await single.count():
                    await single.fill(code)
                else:
                    for i, digit in enumerate(code):
                        await page.locator(
                            f'input[data-uia="otp-input-{i}"]'
                        ).fill(digit)

                submit = page.locator('button[type="submit"]').first
                if await submit.count():
                    await submit.click()

                try:
                    await page.wait_for_url(
                        lambda url: "/browse" in url,
                        timeout=self._timeout_ms,
                    )
                except PlaywrightTimeoutError as exc:
                    raise NetflixLoginError("OTP not accepted") from exc

            # Successful login — persist the state for future contexts.
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            await context.storage_state(path=str(self._state_path))
            logger.info("Netflix login complete; storage state saved")
        finally:
            await page.close()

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

                    if _is_login_wall(page.url) and attempt == 1:
                        logger.info("Verify link hit login wall, authenticating")
                        await self._ensure_authenticated(context)
                        # loop once with the same context (now authed)
                        await page.goto(url, wait_until="domcontentloaded")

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
```

`visit_confirm` gets the same login-wall guard. Helper:

```python
def _is_login_wall(url: str) -> bool:
    lowered = url.lower()
    return "/login" in lowered and "/login/help" not in lowered
```

### 6. `bot.py` — distinct user-facing messages

```python
from .errors import NetflixAuthExpiredError, NetflixLoginError
...
except NetflixAuthExpiredError:
    await status.edit_text(
        "Netflix session expired and relogin failed. Check logs."
    )
    return
except NetflixLoginError:
    await status.edit_text(
        "Netflix login failed. Verify NETFLIX_EMAIL / NETFLIX_PASSWORD."
    )
    return
```
Apply symmetrically to both CODE and CONFIRM branches.

### 7. Deployment

- Add Fly secrets:
  `fly secrets set NETFLIX_EMAIL=... NETFLIX_PASSWORD=...`
- `credentials/netflix_state.json` is **optional** at first boot — the
  bot will create it on its first successful login.
- Continue mounting the `credentials` volume so the state file
  survives restarts.
- Keep `.gitignore` coverage for `credentials/*` (already done).

### 8. Anti-detection baseline (unchanged, do it)

- Realistic `user_agent`.
- `viewport = 1280x800`.
- Skip `playwright-stealth` until Netflix hard-blocks.
- Accept `navigator.webdriver` leaking — with real cookies the code
  page usually renders regardless.

### 9. Optional v2 polish

- After every successful `fetch_code` / `visit_confirm`, persist
  `context.storage_state` again to capture cookie rotation. Skip in v1
  to avoid file-write races on the Fly volume.
- On `NetflixLoginError`, send a Telegram DM to the bot owner with the
  reason (structured escalation instead of a silent log).

## Known consistency issue in current code

`GmailClient._fetch_latest_netflix_email_sync` is currently filtered
by the Ukrainian sign-in-code subject. That matches the 2FA polling
helper's needs but **breaks the `/getcode` verify-link flow** — the
travel/verify emails do not carry that subject. Two options to
reconcile:

1. **Rename** the subject-filtered method to `fetch_login_code_email`
   (used only by the login automation) and restore
   `fetch_latest_netflix_email` to the unfiltered behaviour used by
   `bot.py`.
2. Or, if `/getcode` is intentionally pivoting to return the OTP
   email's 4-digit code directly (skipping the browser entirely),
   strip the browser pathway from `bot.py` and the plan.

Pick (1) if we still want the travel/verify and household flows.
Pick (2) if the ONLY thing `/getcode` should do is return the latest
Netflix sign-in OTP from email. Needs user confirmation before I
touch the code.

## Open questions (need user decision before coding)

1. **`/getcode` scope**: do you still want the travel/verify browser
   flow and household confirm flow, or is the bot now just "return
   the latest Netflix sign-in code from email"? (See consistency
   issue above — affects whether `NetflixBrowser` stays at all.)
2. **OTP input selector**: Netflix's OTP form varies by locale and
   A/B test. Can you grab a screenshot / HTML of the OTP page from
   your account (log in with the Netflix app and trigger
   "Sign in on browser" once) so I can pin the selector instead of
   guessing between single-input and per-digit-box variants?
3. **Fly region vs physical location**: cookies minted when the bot
   logs in from `fra`. Netflix may flag a fresh login from Frankfurt
   if your account historically signs in from elsewhere. Where do
   you normally use Netflix?
4. **Fallback when login fails on Fly**: on `NetflixLoginError`,
   should the bot (a) reply to the requesting user only, (b) DM the
   admin, or (c) both? Default: (a).

## Migration checklist

- [ ] Add `NETFLIX_EMAIL`, `NETFLIX_PASSWORD`, `NETFLIX_STATE_PATH`,
      `NETFLIX_LOGIN_OTP_WAIT_SECONDS` to `Settings`.
- [ ] Add `NetflixLoginError` and `NetflixAuthExpiredError` to
      `errors.py`.
- [ ] Resolve the Gmail consistency issue (decision 1 above).
- [ ] Add `GmailClient.fetch_login_code(not_before, timeout_seconds)`.
- [ ] Add `email_parser.extract_login_code(html)` + tests using
      `last_netflix_email2.html` as a fixture.
- [ ] Wire `state_path` + credentials + Gmail handle into
      `NetflixBrowser.__init__`.
- [ ] Implement `_new_context`, `_ensure_authenticated`, login-wall
      retry loop in `fetch_code` and `visit_confirm`.
- [ ] Handle new errors in `bot.py`.
- [ ] `fly secrets set NETFLIX_EMAIL=... NETFLIX_PASSWORD=...`.
- [ ] Smoke-test login locally (headful mode first to debug
      selectors, then headless).
- [ ] Deploy, let the bot create `netflix_state.json` on first
      `/getcode`, verify subsequent calls reuse the cached state.
