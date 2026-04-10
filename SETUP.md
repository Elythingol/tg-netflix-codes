# Account & Credentials Setup

Before the bot can run you need to set up three external accounts and collect
four pieces of information. Everything below is free; no billing is required.

At the end you should have:

| What | Where it goes |
|---|---|
| Telegram bot token | `.env` → `TELEGRAM_BOT_TOKEN` |
| Your Telegram @username (+ family @usernames) | `.env` → `ALLOWED_TELEGRAM_USER_IDS` |
| Google OAuth client JSON | `credentials/client_secret.json` |
| Gmail refresh token | `credentials/token.json` (generated automatically) |

---

## 1. Telegram bot account (≈ 3 min)

You need a dedicated Telegram bot. Bots are Telegram accounts with a name
ending in `bot` and are created via a built-in "bot of bots" called
**@BotFather**.

1. Open Telegram on any device and search for **@BotFather** → **Start**.
2. Send `/newbot`.
3. Choose a **display name**, e.g. `Netflix Code Helper`.
4. Choose a **username** — must end in `bot`, e.g. `my_netflix_code_bot`. It
   must be globally unique; BotFather will say so if it's taken.
5. BotFather replies with a line like:
   ```
   Use this token to access the HTTP API:
   7712345678:AAF-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
   ```
   **Copy this token.** This is your `TELEGRAM_BOT_TOKEN`. Treat it like a
   password — anyone with it can impersonate your bot.
6. *(Optional but recommended)* Still in the BotFather chat:
   - `/setprivacy` → select your bot → **Enable**. Stops the bot from reading
     group messages it isn't addressed in. Not strictly needed for DMs.
   - `/setcommands` → select your bot → paste:
     ```
     start - Check if you're authorized
     getcode - Fetch the latest Netflix code
     ```
     This makes the "/" menu show your commands inside Telegram.

**Never share the token or commit it to git.**

---

## 2. Telegram @usernames (you + family)

The bot's allowlist uses **public Telegram @usernames**. Every account that
should be able to run `/getcode` must have a username set:

1. On each phone, open Telegram → **Settings → Username** and set one
   (e.g. `elythingol`). It can be anything not already taken.
2. Collect the usernames into `ALLOWED_TELEGRAM_USER_IDS` as a
   comma-separated list, with or without the leading `@`:
   ```
   ALLOWED_TELEGRAM_USER_IDS=@elythingol,@family_member,@another_one
   ```
3. No need to DM the bot first, and no need for numeric IDs — Telegram
   sends the username on every message, and the bot matches on it
   case-insensitively.

> Caveat: Telegram lets users change their username. If someone changes
> theirs, update `.env` / the Fly secret to match. Users with no username
> set at all cannot be allowlisted by this method.

---

## 3. Google Cloud project + Gmail API OAuth client (≈ 10 min)

The bot reads your Gmail using the **Gmail API**, authenticated with an
**OAuth 2.0 Desktop client**. The scope is read-only — the bot cannot
modify or delete mail. No Google Cloud billing is needed.

Use the Google account whose inbox receives the Netflix emails.

### 3.1 Create a Google Cloud project

1. Go to <https://console.cloud.google.com/>.
2. Top-left, click the project selector → **New Project**.
3. Name: `tg-netflix` (any name is fine). Location: leave default.
4. Click **Create**, then make sure this new project is selected in the top
   bar before continuing.

### 3.2 Enable the Gmail API

1. Go to **APIs & Services → Library**
   (<https://console.cloud.google.com/apis/library>).
2. Search for **Gmail API** → click it → **Enable**.

### 3.3 Configure the OAuth consent screen

1. Go to **APIs & Services → OAuth consent screen**.
2. **User Type**: choose **External**. (Internal is only for Workspace orgs.)
   Click **Create**.
3. **App information**:
   - App name: `tg-netflix`
   - User support email: your Gmail address
   - Developer contact email: your Gmail address
   - Leave everything else blank. **Save and Continue**.
4. **Scopes**: click **Save and Continue** (we add the scope in code, not
   here — the prompt still works).
5. **Test users**: click **Add Users** and add the Gmail address you'll be
   reading mail from. **Save and Continue**. (While the app is in "Testing"
   mode only these users can authorize it, which is exactly what you want.)
6. **Summary** → **Back to dashboard**.

> You do **not** need to click "Publish app" or go through verification.
> Keeping it in Testing mode is intentional: only your listed test users
> can ever sign in, and that's the whole family on one mailbox.

**Important:** OAuth refresh tokens for apps in Testing mode expire after
**7 days of inactivity**. Since the bot refreshes on every `/getcode`, this
is fine in practice — but if nobody uses the bot for a week you may need to
re-run the authorize script. If you want to avoid that entirely, you can
publish the app (no verification needed for read-only Gmail scope used by a
single user).

### 3.4 Create the OAuth client credential

1. Go to **APIs & Services → Credentials**.
2. **Create Credentials → OAuth client ID**.
3. **Application type: Desktop app**. (This is critical — do not pick Web.)
4. Name: `tg-netflix-desktop`. Click **Create**.
5. A dialog shows the client ID. Click **Download JSON**.
6. Rename the downloaded file to `client_secret.json` and move it to the
   project's `credentials/` directory:
   ```bash
   mv ~/Downloads/client_secret_*.json credentials/client_secret.json
   ```

### 3.5 Mint the refresh token (one-time)

Run the authorize script on your machine (it needs a local browser):

```bash
uv run python scripts/authorize_gmail.py
```

- A browser window opens.
- Sign in as the **same Gmail test user** you added in step 3.3.
- You'll see a scary "Google hasn't verified this app" screen — this is
  expected because the app is in Testing mode. Click **Advanced → Go to
  tg-netflix (unsafe)**.
- Grant the **Read your email** permission.
- The browser shows "The authentication flow has completed."
- The script writes `credentials/token.json`. **Done.**

That token file contains the refresh token. Keep it secret; it's the only
thing protecting the mailbox from anyone with filesystem access.

---

## Checklist before the first `/getcode`

- [ ] `.env` contains a real `TELEGRAM_BOT_TOKEN` from @BotFather.
- [ ] `.env` contains `ALLOWED_TELEGRAM_USER_IDS` with your @handle(s).
- [ ] `credentials/client_secret.json` exists (from Google Cloud Console).
- [ ] `credentials/token.json` exists (from `authorize_gmail.py`).
- [ ] In Telegram, you've sent `/start` to your bot at least once so the
      chat exists.
- [ ] Gmail test user matches the mailbox that receives Netflix emails.
- [ ] The bot process is running (`uv run python -m tg_netflix` or your
      chosen deploy target). Only one active long-poller per bot token
      (Telegram does not allow two at once).
