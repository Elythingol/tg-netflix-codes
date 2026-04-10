# Deployment plan: Fly.io

This deploys the bot as a single always-on Fly machine, using the existing
`Dockerfile` at the repo root. No changes to application code are needed —
only a new `fly.toml`, a persistent volume for OAuth credentials, and a
handful of `fly` CLI commands. Assumes you're already authenticated
(`fly auth whoami` works).

## Constraints this plan respects

1. **Long-polling, not webhook.** The bot has no inbound HTTP. That means:
   - No `[[services]]` block in `fly.toml`.
   - `auto_stop_machines` must be **off** (auto-stop only wakes on HTTP).
   - `min_machines_running = 1` so Fly keeps it up.
2. **Playwright + Chromium needs memory.** The 256 MB shared VM OOMs
   during a page render. Use **512 MB minimum**; 1 GB is the comfortable
   default.
3. **Credentials are files, not env vars.** `client_secret.json` is static
   but `token.json` is rewritten on refresh. Persistence is mandatory,
   otherwise every Fly redeploy throws away the refreshed token. Solution:
   a small Fly volume mounted at `/app/credentials`.
4. **Secrets stay out of the image.** `TELEGRAM_BOT_TOKEN` and
   `ALLOWED_TELEGRAM_USER_IDS` go in via `fly secrets`, not baked in.

## Cost note (important)

Fly's always-free tier was removed in late 2024. You now get a small
monthly credit on the pay-as-you-go plan. This deployment will cost roughly:

| Resource | Spec | ~Cost/month |
|---|---|---|
| 1 × shared-cpu-1x machine, always on | 512 MB RAM | ~$3.90 |
| 1 × volume | 1 GB | ~$0.15 |
| Egress (Telegram + Gmail + Netflix) | negligible | ~$0 |
| **Total** | | **~$4/month** |

If you only have the $5 monthly credit, this fits — but barely. If you
bump memory to 1 GB it's ~$5.70 and will exceed the credit. Watch billing.

## Step-by-step

Run everything from the repo root (`/Users/serhii/Work/tg-netflix`).

### 0. Sanity-check prerequisites

```bash
fly version
fly auth whoami
docker --version        # fly uses local docker or its remote builder
```

### 1. Pick a region and app name

Regions near you (EU): `fra` (Frankfurt), `waw` (Warsaw), `ams` (Amsterdam).
App name must be globally unique and will become `https://<name>.fly.dev`
(even though we don't expose HTTP).

```bash
export FLY_APP=tg-netflix-serhii        # change if taken
export FLY_REGION=fra
```

### 2. Create the app (no deploy yet)

```bash
fly apps create "$FLY_APP" --org personal
```

### 3. Create `fly.toml`

Create it by hand (not via `fly launch`) to avoid `launch` injecting an
HTTP service block. Contents:

```toml
app = "tg-netflix-serhii"        # match $FLY_APP
primary_region = "fra"           # match $FLY_REGION

[build]
  dockerfile = "Dockerfile"

[env]
  LOG_LEVEL = "INFO"
  GMAIL_CLIENT_SECRET_PATH = "/app/credentials/client_secret.json"
  GMAIL_TOKEN_PATH = "/app/credentials/token.json"

[mounts]
  source = "credentials"
  destination = "/app/credentials"

[[vm]]
  size = "shared-cpu-1x"
  memory = "512mb"
  cpus = 1

# No [[services]] block - this is an outbound long-poller.
# No auto_stop / auto_start - machine must stay running.
```

Commit this file.

### 4. Create the persistent volume

```bash
fly volumes create credentials \
  --app "$FLY_APP" \
  --region "$FLY_REGION" \
  --size 1 \
  --yes
```

### 5. Set runtime secrets

```bash
fly secrets set \
  TELEGRAM_BOT_TOKEN="123456:AAF-your-real-token" \
  ALLOWED_TELEGRAM_USER_IDS="@your_handle,@family_member" \
  NETFLIX_EMAIL="you@example.com" \
  NETFLIX_PASSWORD="your-netflix-password" \
  --app "$FLY_APP" \
  --stage                         # --stage = don't trigger a deploy yet
```

`NETFLIX_EMAIL` / `NETFLIX_PASSWORD` are needed so the browser can run the
automated login flow when the Netflix session expires or the first
`/getcode` call on an empty volume hits the login wall.

(The `--stage` flag batches secrets so they take effect on the next
`fly deploy` instead of bouncing a not-yet-existing machine.)

### 6. First deploy (builds the image, starts the machine empty-volumed)

```bash
fly deploy --app "$FLY_APP" --ha=false
```

`--ha=false` stops Fly from spinning up a second standby machine (the
default for apps with services). We only want one.

Expected outcome: the machine boots, the bot starts, **but** `/getcode`
will fail because the volume is empty — there's no `token.json` yet. That
is fine. `/start` should already work.

Verify:
```bash
fly logs --app "$FLY_APP"
fly status --app "$FLY_APP"
```

Look for `Bot initialised; allowlist size=N` and no tracebacks.

### 7. Upload Gmail credentials into the volume

The volume is now mounted at `/app/credentials` inside the running machine.
Push the two JSON files via Fly's built-in SFTP:

```bash
fly ssh sftp shell --app "$FLY_APP"
```

Inside the SFTP shell:
```
put credentials/client_secret.json /app/credentials/client_secret.json
put credentials/token.json         /app/credentials/token.json
put credentials/netflix_state.json /app/credentials/netflix_state.json
exit
```

> You must have generated `credentials/token.json` **locally first** by
> running `uv run python scripts/authorize_gmail.py`. That script needs a
> browser and cannot run on Fly.
>
> `credentials/netflix_state.json` is optional but recommended — it is the
> persisted Playwright storage state from a successful local login
> (`uv run python scripts/login_smoke.py`). Uploading it lets the Fly VM
> skip the full OTP round-trip on the very first `/getcode`. If it is
> missing, the bot will simply re-run the login flow on demand.

### 8. Restart to pick up the new files

```bash
fly machine restart --app "$FLY_APP"
```

(Or `fly apps restart "$FLY_APP"`.)

### 9. Smoke test

From Telegram, DM your bot:
- `/start` → friendly reply.
- `/getcode` → `Checking mail...` → `Opening Netflix link...` → `Code: 1234`.

Tail logs in another terminal:
```bash
fly logs --app "$FLY_APP"
```

## Day-2 operations

| Task | Command |
|---|---|
| View live logs | `fly logs --app $FLY_APP` |
| Shell into the VM | `fly ssh console --app $FLY_APP` |
| Inspect the volume | `fly ssh console --app $FLY_APP -C "ls -la /app/credentials"` |
| Update code | `git push` (if using GH Actions) or `fly deploy` |
| Rotate bot token | `fly secrets set TELEGRAM_BOT_TOKEN=... --app $FLY_APP` |
| Change allowlist | `fly secrets set ALLOWED_TELEGRAM_USER_IDS=... --app $FLY_APP` |
| Re-upload token after local re-auth | `fly ssh sftp shell` then `put` |
| Pause to save credit | `fly scale count 0 --app $FLY_APP` |
| Resume | `fly scale count 1 --app $FLY_APP` |
| Destroy everything | `fly apps destroy $FLY_APP` |

## Things likely to bite you

1. **OOM kill during `/getcode`**. Symptom: bot replies with
   `No code found.`, logs show `Killed` or `SIGKILL`. Fix:
   `fly scale memory 1024 --app $FLY_APP`. Note the cost goes up.
2. **Docker build too slow locally**. Use Fly's remote builder with
   `fly deploy --remote-only` — no local Docker needed.
3. **Playwright browser missing at runtime.** Would mean the image build
   skipped `playwright install`. The current `Dockerfile` runs
   `uv run playwright install --with-deps chromium` during build; verify
   the layer is present in the build logs. If you ever cache-bust it
   wrong, symptom is `Executable doesn't exist at .../chromium/chrome`.
4. **Refresh token dies after 7 days of inactivity** (Google OAuth in
   Testing mode). Symptom: bot logs `invalid_grant` from Gmail. Fix:
   re-run `authorize_gmail.py` locally, `put` the new `token.json` via
   SFTP, `fly machine restart`. Or publish the OAuth consent screen to
   avoid the 7-day rule entirely (no Google verification needed for
   single-user read-only Gmail).
5. **Two long-pollers on the same bot token.** If you also run the bot
   locally while the Fly machine is up, Telegram rejects one of them with
   `Conflict: terminated by other getUpdates request`. Pick one host at
   a time (`fly scale count 0` to free the token).
6. **Region matters for Gmail/Netflix latency** more than for Telegram.
   `fra`/`ams` are fine for EU; avoid `syd`/`sin` unless you're there.

## Rollback

If a deploy breaks the bot:
```bash
fly releases --app "$FLY_APP"
fly releases rollback <version> --app "$FLY_APP"
```

The volume (and therefore `token.json`) is untouched by rollbacks.

## Out of scope for this plan

- GitHub Actions auto-deploy on push (easy to add later with
  `superfly/flyctl-actions` and a `FLY_API_TOKEN` repo secret).
- Multi-region HA — pointless for a single-mailbox personal bot.
- Webhook-based Telegram — would let the machine auto-stop and save
  money, but requires a public HTTPS endpoint and a refactor away from
  `run_polling`. Not worth it at this scale.
