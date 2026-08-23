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

### 5. Enable the workflow

The workflow at `.github/workflows/digest.yml` runs automatically once
pushed to GitHub — no extra setup needed. You can also trigger it manually
from the **Actions** tab (`workflow_dispatch`), optionally with `dry_run` or
a custom `hours` lookback window.

## CLI usage

```bash
python digest.py              # build and send to Telegram
python digest.py --dry-run    # print the digest to stdout, send nothing
python digest.py --check      # feed health: which feeds are alive and how fresh
python digest.py --hours 36   # widen the lookback window to 36 hours
```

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
summarisation failed` line.

## Cost

At one run per day: one Claude Haiku call (~5-10K input tokens, ~1-2K output
tokens) costs a fraction of a cent. GitHub Actions minutes are free for
public repos and included in the free tier for private ones at this
frequency. Expect well under US$1/month total.
