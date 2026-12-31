# Daily News Digest

Fetches ~26 RSS feeds across four sections, collapses duplicate coverage of
the same story, has Claude rank and summarise the top stories, and sends one
formatted brief to Telegram every morning at 08:00 Malaysia time (UTC+8).

## How it works

1. **Harvest** — all feeds are fetched concurrently. A feed that times out,
   404s, or returns garbage is logged and skipped; it never breaks the run.
2. **Parse** — handles both RSS 2.0 and Atom, using only the Python standard
   library (no `feedparser` dependency).
3. **Filter** — drops anything outside the lookback window (24h by default).
4. **Cluster** — groups near-duplicate headlines from different outlets into
   one story, crediting all of them but linking to the highest-weighted
   source.
5. **Rank** — scores each story by source weight, how many outlets covered
   it, and recency; takes the top 5 per section.
6. **Summarise** — one Claude API call rewrites headlines and summaries, and
   drops anything that isn't real news (sports scores, stock-ticker stubs,
   listicles, etc). If the API key is missing or the call fails for any
   reason, the digest falls back to publisher-provided summaries and still
   sends — the AI step can never stop delivery.
7. **Deliver** — sends one or more Telegram messages (auto-paginated under
   Telegram's 4096-character limit) with real clickable links.

## Setup

### 1. Prerequisites

- **Python 3.12+** — [python.org/downloads](https://www.python.org/downloads/)
  or `winget install --id Python.Python.3.12 -e` on Windows.
- **git** — [git-scm.com](https://git-scm.com/) or `winget install --id Git.Git -e`.
- **GitHub CLI** (optional, only needed to create the repo from the command
  line) — `winget install --id GitHub.cli -e`.

Install dependencies locally:

```bash
pip install -r requirements.txt
```

### 2. Create a Telegram bot and get your chat ID

1. Open Telegram, message **@BotFather**, and send `/newbot`. Follow the
   prompts and copy the **bot token** it gives you (looks like
   `123456789:AAExampleTokenHere`).
2. Start a chat with your new bot and send it any message (e.g. "hi") — bots
   can't message you first, so this step is required.
3. In a browser, open:
   ```
   https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates
   ```
   (replace `<YOUR_BOT_TOKEN>` with your token).
4. Find `"chat":{"id":123456789,...}` in the JSON response — that number is
   your **chat ID**.

If you want the digest sent to a group instead of a DM, add the bot to the
group, send a message in the group, then repeat step 3 — the chat ID will be
negative for groups.

### 3. Get an Anthropic API key

Create one at [console.anthropic.com](https://console.anthropic.com/settings/keys).
This step is optional — without it, the digest still sends using publisher
summaries instead of AI-rewritten ones.

### 4. Add GitHub repository secrets

In your GitHub repo: **Settings → Secrets and variables → Actions → New
repository secret**. Add:

| Secret name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | the bot token from step 2 |
| `TELEGRAM_CHAT_ID` | the chat ID from step 2 |
| `ANTHROPIC_API_KEY` | the API key from step 3 (optional) |

See [Email delivery (optional)](#email-delivery-optional) below if you also
want the digest sent to an email address — it's an additional channel, not
a replacement, and Telegram keeps working with or without it.

### 5. Enable the workflow

The workflow at `.github/workflows/digest.yml` runs automatically once
pushed to GitHub — no extra setup needed. You can also trigger it manually
from the **Actions** tab (`workflow_dispatch`), optionally with `dry_run` or
a custom `hours` lookback window.

## Email delivery (optional)

The digest can also be emailed, on top of (not instead of) Telegram, via
[Resend](https://resend.com)'s HTTPS API. Set these secrets and it
activates automatically — leave them unset and nothing about the Telegram
path changes.

| Secret name | Value | Required? |
|---|---|---|
| `RESEND_API_KEY` | your Resend API key | yes, to enable email |
| `EMAIL_FROM` | the "From" address (see setup below) | yes, to enable email |
| `EMAIL_TO` | recipient address(es), comma-separated for multiple | yes, to enable email |

Email is considered "configured" only when all three are set — if any is
missing, that channel is silently skipped and Telegram (if configured)
still sends normally. A failure to send email is logged as a warning but
never blocks or fails the Telegram send, and vice versa.

Resend was chosen over raw SMTP (Gmail/Yahoo/etc.) deliberately: consumer
webmail providers frequently block or throttle SMTP-AUTH logins from
cloud/CI IP ranges as an anti-spam measure, which makes them unreliable
from a GitHub Actions runner specifically. Resend is an HTTPS API call —
the same kind of request this project already makes to Telegram and
Anthropic — so it doesn't hit that class of problem.

**Setup:**

1. Sign up at [resend.com](https://resend.com) (free tier: 3,000
   emails/month, 100/day — vastly more than the 1/day this project needs).
2. Create an API key: **[resend.com/api-keys](https://resend.com/api-keys)** →
   **Create API Key** → copy it (starts with `re_`).
3. Decide your `EMAIL_FROM` address:
   - **No domain to verify?** Use `onboarding@resend.dev` — Resend's
     built-in testing address. It only delivers to the email address you
     signed up to Resend with, which is fine for a personal digest where
     `EMAIL_TO` is that same address.
   - **Want to send from your own domain** (e.g. `digest@yourdomain.com`)?
     Verify it under **[resend.com/domains](https://resend.com/domains)**
     first (adds a few DNS records) — then any `EMAIL_FROM` on that domain
     works, and `EMAIL_TO` can be any address.
4. Set the secrets:
   - `RESEND_API_KEY` = the key from step 2
   - `EMAIL_FROM` = `onboarding@resend.dev` (or your verified domain address)
   - `EMAIL_TO` = where you want it delivered

Test it locally first with `python digest.py --dry-run` — it prints a note
if email would be sent, without actually sending anything.

## CLI usage

```bash
python digest.py              # build and send to Telegram
python digest.py --dry-run    # print the digest to stdout, send nothing
python digest.py --check      # feed health: which feeds are alive and how fresh
python digest.py --hours 36   # widen the lookback window to 36 hours
python digest.py --json-out latest.json  # also save headlines and links as JSON
```

The daily workflow saves that JSON to the `digest-data` branch, where the
iPhone widget reads it. A manual dry run refreshes it without sending anything.

`--dry-run` and `--check` work with no credentials set at all — useful for
testing locally before wiring up secrets.

## Cron schedule (UTC ↔ MYT)

GitHub Actions cron runs in UTC. Malaysia is UTC+8 year-round (no DST), so:

| Cron (UTC) | Malaysia time |
|---|---|
| `0 0 * * *` | 08:00 MYT (used by `digest.yml`) |
| `0 22 * * *` | 06:00 MYT (next day) |
| `0 2 * * *` | 10:00 MYT |
| `0 12 * * *` | 20:00 MYT |

To change delivery time, edit the `cron` line in
`.github/workflows/digest.yml` — subtract 8 hours from your desired MYT time
to get the UTC value.

GitHub Actions cron jobs can run a few minutes late during periods of high
platform load; this is a GitHub limitation, not something this project
controls.

## Adding or removing outlets

Edit `feeds.py`. Each section is a list of `(source_name, feed_url, weight)`
tuples:

```python
"Tech & AI": [
    ("The Verge", "https://www.theverge.com/rss/index.xml", 7),
    ...
],
```

- **weight** only decides which outlet becomes the clickable "lead" link
  when multiple outlets cover the same story (higher wins) — it has no
  effect on which stories get selected.
- To add an outlet, add a tuple to the relevant section's list.
- To remove one, delete its tuple.
- If a publisher doesn't offer a working RSS feed, route it through Google
  News search instead:
  ```
  https://news.google.com/rss/search?q=site:example.com+when:1d&hl=en-MY&gl=MY&ceid=MY:en
  ```
  (see the `_gnews()` helper in `feeds.py`).

Run `python digest.py --check` after any change to confirm the new feed is
alive and returning fresh items.

## Troubleshooting

**"400: chat not found"** — you haven't messaged the bot yet. Open Telegram,
find your bot, and send it any message, then try again. (Telegram bots can't
initiate a conversation.)

**"401: Unauthorized"** — the bot token is wrong or was regenerated. Get a
fresh one from @BotFather with `/token`, and update the
`TELEGRAM_BOT_TOKEN` secret.

**Email: Resend API 401** — `RESEND_API_KEY` is wrong, expired, or was
deleted. Generate a fresh one at [resend.com/api-keys](https://resend.com/api-keys)
and update the secret.

**Email: Resend API 403, "You can only send testing emails to your own
email address"** — you're using `EMAIL_FROM=onboarding@resend.dev` but
`EMAIL_TO` doesn't match the address you signed up to Resend with. Either
change `EMAIL_TO` to that address, or verify your own domain (see setup
above) to send anywhere.

**Email: Resend API 403, domain not verified** — `EMAIL_FROM` uses a
domain you haven't verified in Resend yet. Verify it under
[resend.com/domains](https://resend.com/domains), or switch `EMAIL_FROM`
back to `onboarding@resend.dev`.

**Digest sends to Telegram but the email never arrives** — check the
Actions log for a `[warn] email delivery failed (Resend)` line, which
includes the actual API error. Also check spam/junk folders, and confirm
`EMAIL_TO` has no typos.

**A feed keeps failing in the weekly health check** — publishers frequently
retire or firewall RSS endpoints, and some block by IP or user agent, so a
feed alive on your laptop may be dead from a GitHub-hosted runner (and vice
versa). Run `python digest.py --check` to see current status, then update or
remove that outlet in `feeds.py`. `.github/workflows/feed-health.yml` runs
this automatically every Sunday and will show failures in the Actions tab
even if nobody's watching.

**Digest arrives but stories look thin or off-topic** — this usually means
`ANTHROPIC_API_KEY` isn't set or the API call failed, so the digest fell
back to raw publisher summaries. Check the Actions log for a `[warn] Claude
summarisation failed` line, which now includes the actual API error text.

**Claude error: "anthropic-workspace-id is required when authenticating
with an identity-linked API key"** — your API key is a personal/service
account key that spans multiple workspaces, so every request has to say
which workspace it should run in. Two ways to fix it:

- **Simplest:** create a new key at
  [platform.claude.com/settings/keys](https://platform.claude.com/settings/keys)
  and, when creating it, scope it to one specific workspace instead of "All
  workspaces." A single-workspace key never needs this header. Update the
  `ANTHROPIC_API_KEY` secret with the new key.
- **Or:** keep the existing key and add its workspace's ID. Find it at
  [platform.claude.com/settings/workspaces](https://platform.claude.com/settings/workspaces)
  (click into the workspace — the ID is in the URL, formatted like
  `wrkspc_01JwQvzr7rXLA5AGx3HKfFUJ`), then add a new repository secret
  `ANTHROPIC_WORKSPACE_ID` with that value.

## Cost

At one run per day: one Claude Haiku call (~5-10K input tokens, ~1-2K output
tokens) costs a fraction of a cent. GitHub Actions minutes are free for
public repos and included in the free tier for private ones at this
frequency. Expect well under US$1/month total.
