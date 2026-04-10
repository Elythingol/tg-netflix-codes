from __future__ import annotations

import logging
from html import escape

from telegram import BotCommand, Update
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

from .config import Settings, load_settings
from .email_parser import VerifyFlow, extract_verify_link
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
_CONFIRM_FAILED = "Could not confirm household/location."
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
        state_path=settings.netflix_state_path,
        gmail=gmail,
        netflix_email=settings.netflix_email,
        netflix_password=(
            settings.netflix_password.get_secret_value()
            if settings.netflix_password is not None
            else None
        ),
        otp_wait_seconds=settings.netflix_login_otp_wait_seconds,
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

    return app


async def _start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message is None or update.effective_user is None:
        return

    settings: Settings = context.bot_data["settings"]
    username = update.effective_user.username
    allowed = settings.is_allowed(username)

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
        except (NoCodeError, CodeFetchError):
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
    except (NoCodeError, CodeFetchError):
        await status.edit_text(_CONFIRM_FAILED)
        return
    except Exception:
        logger.exception("Browser confirm visit failed")
        await status.edit_text(_CONFIRM_FAILED)
        return

    await status.edit_text("Confirmed. Try your Netflix device again.")
