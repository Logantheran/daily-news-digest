#!/usr/bin/env python3
"""Daily news digest: harvest RSS, cluster duplicates, rank, summarise with
Claude, deliver to Telegram and/or email.

Usage:
    python digest.py              # build and send
    python digest.py --dry-run    # print to stdout, send nothing
    python digest.py --check      # feed health: which feeds are alive and how fresh
    python digest.py --hours 36   # widen the lookback window
"""

from __future__ import annotations

import argparse
import email.utils
import html
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import requests

from feeds import FEEDS, SECTION_EMOJI, STORIES_PER_SECTION

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": USER_AGENT}

FETCH_TIMEOUT = 15
MAX_WORKERS = 12

DEFAULT_LOOKBACK_HOURS = 24
SIMILARITY_THRESHOLD = 0.45
MESSAGE_LIMIT = 4096
ORPHAN_GUARD = 400

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
DEFAULT_MODEL = "claude-haiku-4-5-20251001"

RESEND_URL = "https://api.resend.com/emails"

STOPWORDS = {
    "with", "from", "this", "that", "have", "has", "had", "will", "would",
    "could", "should", "after", "before", "over", "under", "into", "onto",
    "than", "then", "says", "said", "about", "amid", "while", "where",
    "when", "what", "which", "who", "whom", "their", "them", "they", "its",
    "are", "was", "were", "been", "being", "not", "but", "you", "your",
    "our", "out", "new", "how", "why", "all", "any", "can", "may", "might",
    "must", "one", "two", "three", "first", "second", "also", "more",
    "most", "some", "such", "only", "just", "still", "yet", "get", "gets",
    "got", "make", "makes", "made", "against", "between", "during", "each",
    "other", "these", "those", "there", "here", "will", "does", "did",
    "doing", "done", "being", "amid",
}

TAG_RE = re.compile(r"<[^>]+>")
WORD_RE = re.compile(r"[a-z0-9]+")
# Google News RSS appends " - Publisher Name" to titles; strip it so both the
# fallback path and the text sent to Claude are clean.
TRAILING_SOURCE_RE = re.compile(r"\s+-\s+[A-Z][A-Za-z0-9&.' ]{1,30}$")


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def strip_html(text: str) -> str:
    """Strip HTML tags and unescape entities from a description string."""
    if not text:
        return ""
    no_tags = TAG_RE.sub(" ", text)
    return html.unescape(no_tags).strip()


def parse_date(raw: str | None) -> datetime | None:
    """Parse an RFC-822 or ISO-8601 date string into a UTC-aware datetime."""
    if not raw:
        return None
    raw = raw.strip()
    if not raw:
        return None

    dt = None
    try:
        dt = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        dt = None

    if dt is None:
        try:
            iso = raw.replace("Z", "+00:00")
            dt = datetime.fromisoformat(iso)
        except ValueError:
            return None

    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt


def _strip_namespaces(root: ET.Element) -> None:
    for elem in root.iter():
        if "}" in elem.tag:
            elem.tag = elem.tag.split("}", 1)[1]


def parse_feed(xml_bytes: bytes, source_name: str) -> list[dict]:
    """Parse RSS 2.0 or Atom XML into a list of item dicts."""
    root = ET.fromstring(xml_bytes)
    _strip_namespaces(root)

    channel = root.find("channel")
    if channel is not None:
        entries = channel.findall("item")
        is_atom = False
    else:
        entries = root.findall("entry")
        is_atom = True

    items = []
    for entry in entries:
        title = (entry.findtext("title") or "").strip()

        if is_atom:
            link = ""
            link_elems = entry.findall("link")
            for le in link_elems:
                rel = le.get("rel")
                href = le.get("href")
                if href and rel in (None, "alternate"):
                    link = href
                    break
            if not link and link_elems:
                link = link_elems[0].get("href", "") or ""
            desc_raw = entry.findtext("summary") or entry.findtext("content") or ""
            date_raw = entry.findtext("published") or entry.findtext("updated") or ""
        else:
            link = (entry.findtext("link") or "").strip()
            desc_raw = entry.findtext("description") or ""
            date_raw = entry.findtext("pubDate") or entry.findtext("date") or ""

        title = html.unescape(title)
        title = TRAILING_SOURCE_RE.sub("", title).strip()
        link = link.strip()
        if not title or not link:
            continue

        items.append({
            "title": title,
            "link": link,
            "description": strip_html(desc_raw),
            "pub_date": parse_date(date_raw),
            "source": source_name,
        })
    return items


# ---------------------------------------------------------------------------
# Harvest
# ---------------------------------------------------------------------------

def fetch_feed(name: str, url: str, timeout: int = FETCH_TIMEOUT):
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout)
        resp.raise_for_status()
        return name, resp.content, None
    except Exception as exc:  # noqa: BLE001 - any feed failure must be caught
        return name, None, str(exc)


def harvest_all(flat_feeds: list[tuple[str, str, int]]) -> dict[str, dict]:
    """Fetch every feed concurrently. Returns {name: {content, error}}."""
    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {
            pool.submit(fetch_feed, name, url): (name, url)
            for name, url, _weight in flat_feeds
        }
        for fut in as_completed(futures):
            name, url = futures[fut]
            fname, content, err = fut.result()
            if err:
                print(f"[warn] feed failed: {name} ({url}): {err}", file=sys.stderr)
                results[name] = {"content": None, "error": err}
            else:
                results[name] = {"content": content, "error": None}
    return results


def flatten_feeds() -> list[tuple[str, str, str, int]]:
    """Return (section, name, url, weight) for every configured feed."""
    flat = []
    for section, outlets in FEEDS.items():
        for name, url, weight in outlets:
            flat.append((section, name, url, weight))
    return flat


# ---------------------------------------------------------------------------
# Filter
# ---------------------------------------------------------------------------

def filter_window(items: list[dict], hours: int, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=hours)
    fresh = []
    for item in items:
        pub_date = item.get("pub_date")
        if pub_date is None:
            continue
        if pub_date >= cutoff:
            fresh.append(item)
    return fresh


# ---------------------------------------------------------------------------
# Cluster
# ---------------------------------------------------------------------------

def significant_words(title: str) -> set[str]:
    words = WORD_RE.findall(title.lower())
    return {w for w in words if len(w) > 3 and w not in STOPWORDS}


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def cluster_items(items: list[dict]) -> list[dict]:
    """Cluster near-duplicate stories. `items` must already be sorted by
    weight descending, so the first item to form a cluster is the
    highest-weighted outlet and becomes the lead."""
    clusters: list[dict] = []
    for item in items:
        words = significant_words(item["title"])
        placed = False
        for cluster in clusters:
            if jaccard(words, cluster["words"]) >= SIMILARITY_THRESHOLD:
                cluster["sources"].add(item["source"])
                cluster["members"].append(item)
                placed = True
                break
        if not placed:
            clusters.append({
                "lead": item,
                "words": words,
                "sources": {item["source"]},
                "members": [item],
            })
    return clusters


# ---------------------------------------------------------------------------
# Rank
# ---------------------------------------------------------------------------

def recency_bonus(pub_date: datetime | None, now: datetime, window_hours: int) -> float:
    if pub_date is None:
        return 0.0
    age_hours = (now - pub_date).total_seconds() / 3600
    age_hours = max(0.0, min(age_hours, window_hours))
    if window_hours <= 0:
        return 0.0
    return 6.0 * (window_hours - age_hours) / window_hours


def score_cluster(cluster: dict, now: datetime, window_hours: int) -> float:
    lead = cluster["lead"]
    freshest = None
    for member in cluster["members"]:
        if member["pub_date"] and (freshest is None or member["pub_date"] > freshest):
            freshest = member["pub_date"]
    return lead["weight"] + 3 * len(cluster["sources"]) + recency_bonus(freshest, now, window_hours)


def rank_and_select(clusters: list[dict], now: datetime, window_hours: int, top_n: int) -> list[dict]:
    scored = [(score_cluster(c, now, window_hours), c) for c in clusters]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [c for _score, c in scored[:top_n]]


# ---------------------------------------------------------------------------
# Summarise with Claude
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """You are editing a concise morning news brief. You will \
receive a JSON object with a "stories" array. Each story has an id, a \
title, a description, and a source.

For each story, produce a rewritten headline and a one-sentence summary:
- headline: at most 12 words, sentence case, no publisher branding, no \
clickbait, no ending punctuation.
- summary: one sentence, 15-30 words, concrete facts only. Never invent \
facts not present in the title or description.

Drop (omit from your output) any story that is celebrity gossip, a sports \
score or match report, a listicle, a rewritten press release, a stock/fund \
ticker or price-quote stub with no real headline, a company directory or \
executive-profile listing, or a story that is clearly unrelated to the \
section it was filed under.

Respond with ONLY a JSON object of the exact shape:
{"stories": [{"id": 1, "headline": "...", "summary": "..."}, ...]}

No markdown, no commentary, no code fences."""


def summarize_with_claude(shortlist: list[dict], api_key: str, model: str) -> dict[int, dict] | None:
    if not api_key:
        return None

    payload_stories = [
        {
            "id": story["id"],
            "section": story["section"],
            "title": story["lead"]["title"],
            "description": story["lead"]["description"],
            "source": story["lead"]["source"],
        }
        for story in shortlist
    ]

    body = {
        "model": model,
        "max_tokens": 4096,
        "system": SYSTEM_PROMPT,
        "messages": [
            {"role": "user", "content": json.dumps({"stories": payload_stories})},
            {"role": "assistant", "content": "{"},
        ],
    }

    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    # Identity-linked API keys (e.g. issued to a personal account inside an
    # org with multiple workspaces) require this header to say which
    # workspace the request acts in. Plain workspace API keys don't need it.
    workspace_id = os.environ.get("ANTHROPIC_WORKSPACE_ID")
    if workspace_id:
        headers["anthropic-workspace-id"] = workspace_id

    try:
        resp = requests.post(ANTHROPIC_URL, headers=headers, json=body, timeout=60)
        if resp.status_code != 200:
            raise RuntimeError(f"Anthropic API {resp.status_code}: {resp.text[:500]}")
        data = resp.json()
        text = "".join(
            block.get("text", "")
            for block in data.get("content", [])
            if block.get("type") == "text"
        )
        full_text = "{" + text
        parsed = json.loads(full_text)

        result: dict[int, dict] = {}
        for entry in parsed.get("stories", []):
            try:
                sid = int(entry["id"])
            except (KeyError, TypeError, ValueError):
                continue
            result[sid] = {
                "headline": (entry.get("headline") or "").strip(),
                "summary": (entry.get("summary") or "").strip(),
            }
        return result
    except Exception as exc:  # noqa: BLE001 - never let the AI step break delivery
        print(f"[warn] Claude summarisation failed, falling back: {exc}", file=sys.stderr)
        return None


def fallback_summary(story: dict) -> dict:
    lead = story["lead"]
    title = lead["title"]
    desc = lead["description"]
    # Google News RSS descriptions often just repeat the title verbatim.
    if desc.lower().startswith(title.lower()[:30]):
        desc = ""
    if len(desc) > 220:
        truncated = desc[:220].rsplit(" ", 1)[0]
        desc = truncated + "..."
    if not desc:
        desc = "Read more at the source."
    return {"headline": title, "summary": desc}


# ---------------------------------------------------------------------------
# Pipeline orchestration
# ---------------------------------------------------------------------------

def build_shortlists(hours: int, now: datetime | None = None):
    """Harvest, parse, filter, cluster and rank every section.

    Returns (shortlists, stats) where shortlists is
    {section: [cluster, ...]} (clusters carry a "lead" item and "sources"
    set, top `STORIES_PER_SECTION` by score) and stats has
    total_sources_scanned / total_feeds / failed_feeds.
    """
    now = now or datetime.now(timezone.utc)
    flat = [(name, url, weight) for outlets in FEEDS.values() for name, url, weight in outlets]
    harvested = harvest_all(flat)

    sources_scanned = sum(1 for v in harvested.values() if v["content"] is not None)

    shortlists: dict[str, list[dict]] = {}
    global_id = 1
    all_stories: list[dict] = []

    for section, outlets in FEEDS.items():
        section_items: list[dict] = []
        for name, url, weight in outlets:
            fetched = harvested.get(name, {})
            content = fetched.get("content")
            if content is None:
                continue
            try:
                items = parse_feed(content, name)
            except Exception as exc:  # noqa: BLE001 - one bad feed must not break the run
                print(f"[warn] feed failed to parse: {name} ({url}): {exc}", file=sys.stderr)
                continue
            for item in items:
                item["weight"] = weight
            section_items.extend(items)

        section_items = filter_window(section_items, hours, now)
        section_items.sort(key=lambda it: it["weight"], reverse=True)
        clusters = cluster_items(section_items)
        top = rank_and_select(clusters, now, hours, STORIES_PER_SECTION)

        for cluster in top:
            cluster["id"] = global_id
            cluster["section"] = section
            global_id += 1
            all_stories.append(cluster)
        shortlists[section] = top

    stats = {
        "sources_scanned": sources_scanned,
        "total_feeds": len(flat),
    }
    return shortlists, stats, all_stories


def summarise_shortlists(all_stories: list[dict], api_key: str | None, model: str) -> None:
    """Attach 'headline' and 'summary' to each cluster in-place."""
    ai_result = summarize_with_claude(all_stories, api_key, model) if api_key else None

    for story in all_stories:
        picked = ai_result.get(story["id"]) if ai_result else None
        if picked and picked.get("headline") and picked.get("summary"):
            story["headline"] = picked["headline"]
            story["summary"] = picked["summary"]
        else:
            fb = fallback_summary(story)
            story["headline"] = fb["headline"]
            story["summary"] = fb["summary"]


# ---------------------------------------------------------------------------
# Render
# ---------------------------------------------------------------------------

def _now_myt(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.astimezone(timezone(timedelta(hours=8)))


def _format_myt_time(myt: datetime) -> str:
    formatted = myt.strftime("%I:%M %p").lstrip("0")
    return f"{formatted} MYT"


def build_atoms(shortlists: dict[str, list[dict]], stats: dict, now: datetime | None = None):
    now = now or datetime.now(timezone.utc)
    myt = _now_myt(now)
    divider = "━" * 18

    atoms: list[tuple[str, str]] = []

    date_line = myt.strftime("%A, %d %B %Y")
    header_text = f"\U0001F5DE️ MORNING BRIEF\n{date_line}\n{divider}"
    atoms.append(("header", header_text))

    total_stories = 0
    for section, clusters in shortlists.items():
        if not clusters:
            continue
        emoji = SECTION_EMOJI.get(section, "")
        section_header = f"{emoji} {section.upper()}"
        atoms.append(("section_header", section_header))

        for idx, cluster in enumerate(clusters, start=1):
            total_stories += 1
            headline = html.escape(cluster["headline"], quote=False)
            summary = html.escape(cluster["summary"], quote=False)
            lead_source = html.escape(cluster["lead"]["source"], quote=False)
            link = html.escape(cluster["lead"]["link"], quote=True)
            extra = len(cluster["sources"]) - 1
            tag = f" +{extra} more" if extra > 0 else ""
            story_text = (
                f"{idx}. {headline}\n"
                f"{summary}\n"
                f'<a href="{link}">{lead_source}{tag} →</a>'
            )
            atoms.append(("story", story_text))

    footer_text = (
        f"{divider}\n"
        f"{total_stories} stories · {stats['sources_scanned']} sources scanned · "
        f"{_format_myt_time(myt)}"
    )
    atoms.append(("footer", footer_text))
    return atoms


def pack_atoms(atoms: list[tuple[str, str]], limit: int = MESSAGE_LIMIT, orphan_guard: int = ORPHAN_GUARD) -> list[str]:
    messages: list[str] = []
    current = ""

    def flush():
        nonlocal current
        if current:
            messages.append(current)
            current = ""

    for atom_type, text in atoms:
        if atom_type == "section_header" and current:
            projected = current + "\n\n" + text
            if limit - len(projected) < orphan_guard:
                flush()

        sep = "\n\n" if current else ""
        candidate = current + sep + text
        if len(candidate) > limit:
            flush()
            candidate = text
            while len(candidate) > limit:
                messages.append(candidate[:limit])
                candidate = candidate[limit:]
        current = candidate

    flush()
    return messages


def render_messages(shortlists: dict[str, list[dict]], stats: dict, now: datetime | None = None) -> list[str]:
    atoms = build_atoms(shortlists, stats, now)
    return pack_atoms(atoms)


# ---------------------------------------------------------------------------
# Deliver
# ---------------------------------------------------------------------------

def send_telegram(token: str, chat_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(
        url,
        json={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=30,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"Telegram send failed ({resp.status_code}): {resp.text}")


def build_email_html(atoms: list[tuple[str, str]]) -> str:
    """Reuse the same atoms built for Telegram to render one HTML email.
    Unlike Telegram, email has no 4096-char limit, so everything goes into
    a single document instead of being paginated."""
    parts = [text.replace("\n", "<br>\n") for _atom_type, text in atoms]
    body = "<br><br>\n".join(parts)
    return (
        '<html><body style="font-family: -apple-system, Segoe UI, Roboto, '
        'Helvetica, Arial, sans-serif; font-size: 15px; line-height: 1.6; '
        f'color: #111;">{body}</body></html>'
    )


def send_resend_email(api_key: str, from_addr: str, to_addrs: list[str], subject: str, html_body: str) -> None:
    """Send via Resend's HTTPS API. Unlike raw SMTP, this isn't subject to
    providers blocking SMTP-AUTH from cloud/CI IP ranges - it's just a
    normal API call, same as the Telegram and Anthropic calls."""
    resp = requests.post(
        RESEND_URL,
        headers={"Authorization": f"Bearer {api_key}", "content-type": "application/json"},
        json={"from": from_addr, "to": to_addrs, "subject": subject, "html": html_body},
        timeout=30,
    )
    if resp.status_code >= 300:
        raise RuntimeError(f"Resend API {resp.status_code}: {resp.text[:500]}")


def email_config_from_env() -> dict | None:
    """Read RESEND_API_KEY/EMAIL_FROM/EMAIL_TO. Returns None if email isn't
    configured (this channel is fully optional and additive to Telegram)."""
    api_key = os.environ.get("RESEND_API_KEY")
    from_addr = os.environ.get("EMAIL_FROM")
    to_raw = os.environ.get("EMAIL_TO")
    if not (api_key and from_addr and to_raw):
        return None
    return {
        "api_key": api_key,
        "from_addr": from_addr,
        "to_addrs": [addr.strip() for addr in to_raw.split(",") if addr.strip()],
    }


def attempt_email(atoms: list[tuple[str, str]], now: datetime) -> bool:
    """Send the digest by email via Resend if configured. Returns True on
    success, False if unconfigured or if it failed (failure is logged but
    never raised - email is a secondary channel and must never take
    Telegram delivery down with it)."""
    config = email_config_from_env()
    if config is None:
        return False
    myt = _now_myt(now)
    subject = f"\U0001F5DE️ Morning Brief - {myt.strftime('%A, %d %B %Y')}"
    html_body = build_email_html(atoms)
    try:
        send_resend_email(config["api_key"], config["from_addr"], config["to_addrs"], subject, html_body)
        print(f"Emailed digest via Resend to {', '.join(config['to_addrs'])}")
        return True
    except Exception as exc:  # noqa: BLE001 - email failure must not break Telegram delivery
        print(f"[warn] email delivery failed (Resend): {exc}", file=sys.stderr)
        return False


# ---------------------------------------------------------------------------
# --check mode
# ---------------------------------------------------------------------------

def run_check(hours: int) -> int:
    flat = [(name, url, weight) for outlets in FEEDS.values() for name, url, weight in outlets]
    harvested = harvest_all(flat)
    now = datetime.now(timezone.utc)

    print(f"{'SOURCE':<24}{'STATUS':<10}{'ITEMS':<8}{'FRESHEST':<12}ERROR")
    alive = 0
    for section, outlets in FEEDS.items():
        for name, url, weight in outlets:
            fetched = harvested.get(name, {})
            content = fetched.get("content")
            error = fetched.get("error")
            if content is None:
                print(f"{name:<24}{'DEAD':<10}{'-':<8}{'-':<12}{error or ''}")
                continue
            try:
                items = parse_feed(content, name)
            except Exception as exc:  # noqa: BLE001
                print(f"{name:<24}{'DEAD':<10}{'-':<8}{'-':<12}parse error: {exc}")
                continue
            alive += 1
            freshest = None
            for item in items:
                if item["pub_date"] and (freshest is None or item["pub_date"] > freshest):
                    freshest = item["pub_date"]
            if freshest:
                age_hours = (now - freshest).total_seconds() / 3600
                freshest_str = f"{age_hours:.1f}h ago"
            else:
                freshest_str = "unknown"
            print(f"{name:<24}{'ALIVE':<10}{len(items):<8}{freshest_str:<12}")

    print(f"\n{alive}/{len(flat)} feeds alive.")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def write_json(path: str, shortlists: dict[str, list[dict]], now: datetime) -> None:
    """Save the digest's headlines and links for other readers (the iPhone
    widget). Never raises: this must not stop the delivery."""
    stories = [
        {
            "section": section,
            "headline": cluster["headline"],
            "source": cluster["lead"]["source"],
            "url": cluster["lead"]["link"],
        }
        for section, clusters in shortlists.items()
        for cluster in clusters
    ]
    if not stories:
        return
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "stories": stories}, fh, ensure_ascii=False, indent=1)
    except OSError as exc:
        print(f"[warn] could not write {path}: {exc}", file=sys.stderr)


def run_digest(hours: int, dry_run: bool, json_out: str | None = None) -> int:
    now = datetime.now(timezone.utc)
    shortlists, stats, all_stories = build_shortlists(hours, now)

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    model = os.environ.get("CLAUDE_MODEL", DEFAULT_MODEL)
    summarise_shortlists(all_stories, api_key, model)
    if json_out:
        write_json(json_out, shortlists, now)

    atoms = build_atoms(shortlists, stats, now)
    messages = pack_atoms(atoms)

    if dry_run:
        for i, msg in enumerate(messages, 1):
            print(f"--- message {i}/{len(messages)} ({len(msg)} chars) ---")
            print(msg)
            print()
        if email_config_from_env():
            print("--- would also email this digest (EMAIL_* configured) ---")
        return 0

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    telegram_configured = bool(token and chat_id)
    email_configured = email_config_from_env() is not None

    if not telegram_configured and not email_configured:
        print(
            "No delivery channel configured: set TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID "
            "and/or RESEND_API_KEY/EMAIL_FROM/EMAIL_TO.",
            file=sys.stderr,
        )
        return 1

    telegram_sent = False
    if telegram_configured:
        try:
            for msg in messages:
                send_telegram(token, chat_id, msg)
            telegram_sent = True
            print(f"Sent {len(messages)} Telegram message(s), {sum(len(v) for v in shortlists.values())} stories.")
        except Exception as exc:  # noqa: BLE001 - one channel failing must not block the other
            print(f"[warn] Telegram delivery failed: {exc}", file=sys.stderr)

    email_sent = attempt_email(atoms, now) if email_configured else False

    if not telegram_sent and not email_sent:
        return 1
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Daily news digest")
    parser.add_argument("--dry-run", action="store_true", help="print to stdout, send nothing")
    parser.add_argument("--check", action="store_true", help="feed health check")
    parser.add_argument("--hours", type=int, default=DEFAULT_LOOKBACK_HOURS, help="lookback window in hours")
    parser.add_argument("--json-out", metavar="PATH", help="also save the headlines and links as JSON")
    args = parser.parse_args(argv)

    if args.check:
        return run_check(args.hours)
    return run_digest(args.hours, args.dry_run, args.json_out)


if __name__ == "__main__":
    sys.exit(main())
