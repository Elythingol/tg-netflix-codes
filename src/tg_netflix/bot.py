from __future__ import annotations

import logging
from datetime import datetime, timezone
from html import escape

from telegram import BotCommand, BotCommandScopeChat, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
)

_BOT_COMMANDS: tuple[BotCommand, ...] = (
    BotCommand("start", "Show welcome message and allowlist status"),
    BotCommand("getcode", "Fetch the latest Netflix verification code"),
    BotCommand("help", "Show available commands"),
)

# Admin sees everything in _BOT_COMMANDS plus the diagnostic /test entry,
# registered per-chat via BotCommandScopeChat so non-admin users never
# see it in their "/" menu.
_ADMIN_BOT_COMMANDS: tuple[BotCommand, ...] = _BOT_COMMANDS + (
    BotCommand("test", "Admin diagnostic: fetch + follow latest Netflix link"),
)

from .config import Settings, load_settings
from .email_parser import VerifyFlow, extract_login_code, extract_verify_link
from .errors import (
    CodeFetchError,
    NetflixAuthExpiredError,
    NetflixLoginError,
    NoCodeError,
    NoEmailError,
    NoLinkError,
)
from .gmail_client import GmailClient
from .netflix_browser import NetflixBrowser

logger = logging.getLogger(__name__)

_NOT_AUTHORIZED = "Not authorized."
_NO_CODE = "No code found."
_CODE_TIMEOUT = "Timed out fetching code from Netflix. Try again."
_CONFIRM_FAILED = "Could not confirm household/location."
_CONFIRM_TIMEOUT = "Timed out confirming on Netflix. Try again."
_LOGIN_FAILED = "Netflix login failed. Check credentials."
_AUTH_EXPIRED = "Netflix session expired; automated relogin failed."


def build_application(settings: Settings | None = None) -> Application:
    settings = settings or load_settings()

    gmail = GmailClient(
        token_path=settings.gmail_token_path,
        max_age_minutes=settings.email_max_age_minutes,
    )
    browser = NetflixBrowser(
        timeout_seconds=settings.browser_timeout_seconds,
        gmail=gmail,
        netflix_email=settings.netflix_email,
        netflix_password=(
            settings.netflix_password.get_secret_value()
            if settings.netflix_password is not None
            else None
        ),
    )

    async def post_init(app: Application) -> None:
        await browser.start()
        await app.bot.set_my_commands(_BOT_COMMANDS)
        logger.info(
            "Bot initialised; allowlist size=%d, commands=%d",
            len(settings.allowed_telegram_user_ids),
            len(_BOT_COMMANDS),
        )

    async def post_shutdown(app: Application) -> None:
        await browser.close()

    app = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )

    app.bot_data["settings"] = settings
    app.bot_data["gmail"] = gmail
    app.bot_data["browser"] = browser

    app.add_handler(CommandHandler("start", _start))
    app.add_handler(CommandHandler("help", _help))
    app.add_handler(CommandHandler("getcode", _getcode))
    # /test is deliberately absent from _BOT_COMMANDS (the "/" menu) so it
    # does not show up for non-admin users. It still works when typed.
    app.add_handler(CommandHandler("test", _test))

    return app


async def _start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.effective_user is None:
        return

    settings: Settings = context.bot_data["settings"]
    username = update.effective_user.username
    allowed = settings.is_allowed(username)

    # First time an admin hits /start, register the extended command list
    # scoped to their chat so /test shows up in their "/" menu. Idempotent:
    # Telegram just overwrites the per-chat scope each time.
    if settings.is_admin(username) and update.effective_chat is not None:
        try:
            await context.bot.set_my_commands(
                _ADMIN_BOT_COMMANDS,
                scope=BotCommandScopeChat(chat_id=update.effective_chat.id),
            )
        except Exception:
            logger.exception("Failed to set admin-scoped commands")

    if allowed:
        text = (
            "Hi! Send /getcode and I'll fetch the latest Netflix verification code "
            "from the mailbox."
        )
    elif username:
        text = (
            f"Hi @{escape(username)}. You're not on the allowlist, so /getcode "
            "won't work for you."
        )
    else:
        text = (
            "Hi. You don't have a public Telegram username set, so the bot can't "
            "identify you. Set one in Telegram → Settings → Username, then try "
            "/start again."
        )

    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def _help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None:
        return
    lines = ["Available commands:"]
    lines.extend(f"/{cmd.command} — {cmd.description}" for cmd in _BOT_COMMANDS)
    await update.message.reply_text("\n".join(lines))


async def _getcode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.effective_user is None:
        return

    settings: Settings = context.bot_data["settings"]
    if not settings.is_allowed(update.effective_user.username):
        await update.message.reply_text(_NOT_AUTHORIZED)
        return

    gmail: GmailClient = context.bot_data["gmail"]
    browser: NetflixBrowser = context.bot_data["browser"]

    status = await update.message.reply_text("Checking mail...")

    try:
        email = await gmail.fetch_latest_netflix_email()
    except NoEmailError:
        await status.edit_text(_NO_CODE)
        return
    except Exception:
        logger.exception("Gmail fetch failed")
        await status.edit_text(_NO_CODE)
        return

    # Sign-in code emails embed the 4-digit code directly in the body
    # (Netflix's "enter this code on your TV" flow). When that's the case
    # we can answer in <1s without spinning up Playwright at all. Only
    # fall through to the verify-link/browser flow if no embedded code
    # is present.
    try:
        embedded = extract_login_code(email.html)
    except NoCodeError:
        embedded = None
    if embedded is not None:
        safe = escape(embedded)
        await status.edit_text(
            f"Code: <code>{safe}</code>", parse_mode=ParseMode.HTML
        )
        return

    try:
        link = extract_verify_link(email.html)
    except NoLinkError:
        await status.edit_text(_NO_CODE)
        return

    if link.flow is VerifyFlow.CODE:
        try:
            await status.edit_text("Opening Netflix code link...")
        except Exception:
            logger.debug("Status edit failed, continuing", exc_info=True)

        try:
            code = await browser.fetch_code(link.url)
        except NetflixLoginError:
            logger.exception("Netflix login failed during fetch_code")
            await status.edit_text(_LOGIN_FAILED)
            return
        except NetflixAuthExpiredError:
            logger.exception("Netflix session expired during fetch_code")
            await status.edit_text(_AUTH_EXPIRED)
            return
        except CodeFetchError:
            logger.exception("fetch_code timed out or browser failure")
            await status.edit_text(_CODE_TIMEOUT)
            return
        except NoCodeError:
            await status.edit_text(_NO_CODE)
            return
        except Exception:
            logger.exception("Browser fetch failed")
            await status.edit_text(_NO_CODE)
            return

        safe = escape(code)
        await status.edit_text(
            f"Code: <code>{safe}</code>", parse_mode=ParseMode.HTML
        )
        return

    # VerifyFlow.CONFIRM: household / primary-location update.
    try:
        await status.edit_text("Confirming household on Netflix...")
    except Exception:
        logger.debug("Status edit failed, continuing", exc_info=True)

    try:
        await browser.visit_confirm(link.url)
    except NetflixLoginError:
        logger.exception("Netflix login failed during visit_confirm")
        await status.edit_text(_LOGIN_FAILED)
        return
    except NetflixAuthExpiredError:
        logger.exception("Netflix session expired during visit_confirm")
        await status.edit_text(_AUTH_EXPIRED)
        return
    except CodeFetchError:
        logger.exception("visit_confirm timed out or browser failure")
        await status.edit_text(_CONFIRM_TIMEOUT)
        return
    except NoCodeError:
        await status.edit_text(_CONFIRM_FAILED)
        return
    except Exception:
        logger.exception("Browser confirm visit failed")
        await status.edit_text(_CONFIRM_FAILED)
        return

    await status.edit_text("Confirmed. Try your Netflix device again.")


async def _test(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only diagnostic: fetch latest Netflix email, follow the link,
    report everything (URL, flow, outcome, exception detail) back to the
    caller. Useful for sanity-checking when a real /getcode just says
    'No code found.' — /test shows *why*.
    """
    if update.message is None or update.effective_user is None:
        return

    settings: Settings = context.bot_data["settings"]
    username = update.effective_user.username
    if not settings.is_admin(username):
        await update.message.reply_text(_NOT_AUTHORIZED)
        return

    gmail: GmailClient = context.bot_data["gmail"]
    browser: NetflixBrowser = context.bot_data["browser"]

    status = await update.message.reply_text("Running /test diagnostic...")

    def render(lines: list[str]) -> str:
        # Telegram HTML; individual parts are pre-escaped where user data
        # would appear so we can safely include URLs/exception messages.
        return "\n".join(lines)

    lines: list[str] = []

    try:
        email = await gmail.fetch_latest_verifiable_netflix_email()
    except NoEmailError as exc:
        await status.edit_text(
            render(["<b>Gmail:</b> no Netflix email found at all.",
                    f"<code>{escape(str(exc))}</code>"]),
            parse_mode=ParseMode.HTML,
        )
        return
    except Exception as exc:
        logger.exception("/test: gmail fetch failed")
        await status.edit_text(
            render(["<b>Gmail:</b> fetch crashed.",
                    f"<code>{escape(type(exc).__name__)}: {escape(str(exc))}</code>"]),
            parse_mode=ParseMode.HTML,
        )
        return

    age = (datetime.now(timezone.utc) - email.internal_date).total_seconds() / 60
    lines.append(f"<b>Email received:</b> {email.internal_date.isoformat()} "
                 f"({age:.1f} min ago)")
    lines.append(f"<b>Snippet:</b> {escape((email.snippet or '')[:120])}")

    try:
        link = extract_verify_link(email.html)
    except NoLinkError as exc:
        lines.append("<b>Parse:</b> no verify link in body.")
        lines.append(f"<code>{escape(str(exc))}</code>")
        await status.edit_text(render(lines), parse_mode=ParseMode.HTML)
        return

    lines.append(f"<b>Flow:</b> {escape(link.flow.value)}")
    lines.append(f"<b>URL:</b> <code>{escape(link.url)}</code>")

    try:
        if link.flow is VerifyFlow.CODE:
            await status.edit_text(
                render(lines + ["<b>Status:</b> fetching code from link..."]),
                parse_mode=ParseMode.HTML,
            )
            code = await browser.fetch_code(link.url)
            lines.append(f"<b>Result:</b> code = <code>{escape(code)}</code>")
        else:
            await status.edit_text(
                render(lines + ["<b>Status:</b> visiting confirm link..."]),
                parse_mode=ParseMode.HTML,
            )
            await browser.visit_confirm(link.url)
            lines.append("<b>Result:</b> confirm navigation completed.")
    except Exception as exc:
        logger.exception("/test: browser step failed")
        lines.append(
            f"<b>Result:</b> <code>{escape(type(exc).__name__)}: "
            f"{escape(str(exc)) or '(no message)'}</code>"
        )
        cause = exc.__cause__
        if cause is not None:
            lines.append(
                f"<b>Caused by:</b> <code>{escape(type(cause).__name__)}: "
                f"{escape(str(cause)) or '(no message)'}</code>"
            )

    await status.edit_text(render(lines), parse_mode=ParseMode.HTML)
