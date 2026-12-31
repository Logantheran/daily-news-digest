"""Offline test suite for the digest pipeline. No network access: requests.get
is monkeypatched to serve canned RSS 2.0 / Atom XML."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import digest


NOW = datetime(2026, 8, 24, 0, 30, tzinfo=timezone.utc)


RSS_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Sample RSS Feed</title>
    <item>
      <title>Canada walks away from trade talks over new tariffs</title>
      <link>https://example.com/news/tariffs-fresh?a=1&amp;b=2</link>
      <description>&lt;p&gt;Ottawa said the &lt;b&gt;new duties&lt;/b&gt; on steel and autos were a miscalculation.&lt;/p&gt;</description>
      <pubDate>Mon, 24 Aug 2026 00:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Old story that should be filtered out</title>
      <link>https://example.com/news/old-story</link>
      <description>This item is too old to appear in the digest.</description>
      <pubDate>Fri, 21 Aug 2026 00:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>
"""

ATOM_SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Sample Atom Feed</title>
  <entry>
    <title>Trade talks collapse as Canada rejects fresh tariffs</title>
    <link rel="alternate" href="https://example.org/atom/tariffs-collapse"/>
    <summary>Canada's government called the new steel and auto duties a miscalculation.</summary>
    <published>2026-08-24T00:15:00Z</published>
  </entry>
</feed>
"""

BAD_XML = "this is not valid xml at all <<<"


class ParsingTests(unittest.TestCase):
    def test_rss_parses(self):
        items = digest.parse_feed(RSS_SAMPLE.encode(), "Test RSS")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["source"], "Test RSS")

    def test_rss_link_from_text(self):
        items = digest.parse_feed(RSS_SAMPLE.encode(), "Test RSS")
        self.assertEqual(items[0]["link"], "https://example.com/news/tariffs-fresh?a=1&b=2")

    def test_atom_parses(self):
        items = digest.parse_feed(ATOM_SAMPLE.encode(), "Test Atom")
        self.assertEqual(len(items), 1)

    def test_atom_href_link_extracted(self):
        items = digest.parse_feed(ATOM_SAMPLE.encode(), "Test Atom")
        self.assertEqual(items[0]["link"], "https://example.org/atom/tariffs-collapse")

    def test_html_stripped_from_description(self):
        items = digest.parse_feed(RSS_SAMPLE.encode(), "Test RSS")
        desc = items[0]["description"]
        self.assertNotIn("<", desc)
        self.assertNotIn(">", desc)
        self.assertIn("new duties", desc)

    def test_dates_parsed_and_utc_aware(self):
        items = digest.parse_feed(RSS_SAMPLE.encode(), "Test RSS")
        pub = items[0]["pub_date"]
        self.assertIsNotNone(pub)
        self.assertEqual(pub.tzinfo, timezone.utc)

        atom_items = digest.parse_feed(ATOM_SAMPLE.encode(), "Test Atom")
        atom_pub = atom_items[0]["pub_date"]
        self.assertIsNotNone(atom_pub)
        self.assertEqual(atom_pub.tzinfo, timezone.utc)


class FetchFailureTests(unittest.TestCase):
    def test_fetch_feed_returns_error_without_raising(self):
        def boom(*args, **kwargs):
            raise ConnectionError("simulated network failure")

        with mock.patch("digest.requests.get", side_effect=boom):
            name, content, err = digest.fetch_feed("Broken Feed", "https://example.com/dead")

        self.assertIsNone(content)
        self.assertIsNotNone(err)
        self.assertEqual(name, "Broken Feed")

    def test_harvest_all_skips_failed_feed(self):
        def fake_get(url, headers=None, timeout=None):
            if "dead" in url:
                raise ConnectionError("simulated failure")
            resp = mock.Mock()
            resp.content = RSS_SAMPLE.encode()
            resp.raise_for_status = mock.Mock()
            return resp

        feeds = [("Good Feed", "https://example.com/good", 5), ("Dead Feed", "https://example.com/dead", 5)]
        with mock.patch("digest.requests.get", side_effect=fake_get):
            results = digest.harvest_all(feeds)

        self.assertIsNotNone(results["Good Feed"]["content"])
        self.assertIsNone(results["Dead Feed"]["content"])
        self.assertIsNotNone(results["Dead Feed"]["error"])


class WindowFilterTests(unittest.TestCase):
    def test_old_items_filtered_out(self):
        items = digest.parse_feed(RSS_SAMPLE.encode(), "Test RSS")
        fresh = digest.filter_window(items, hours=24, now=NOW)
        self.assertEqual(len(fresh), 1)
        self.assertIn("Canada walks away", fresh[0]["title"])


class ClusteringTests(unittest.TestCase):
    def test_near_duplicate_titles_collapse_and_credit_both(self):
        item_a = {
            "title": "Canada walks away from trade talks over new tariffs",
            "link": "https://a.example.com/story",
            "description": "desc a",
            "pub_date": NOW,
            "source": "Reuters",
            "weight": 10,
        }
        item_b = {
            "title": "Canada trade talks collapse over new tariffs dispute",
            "link": "https://b.example.com/story",
            "description": "desc b",
            "pub_date": NOW,
            "source": "BBC World",
            "weight": 9,
        }
        items = sorted([item_a, item_b], key=lambda it: it["weight"], reverse=True)
        clusters = digest.cluster_items(items)

        self.assertEqual(len(clusters), 1)
        cluster = clusters[0]
        self.assertEqual(cluster["lead"]["source"], "Reuters")
        self.assertEqual(cluster["sources"], {"Reuters", "BBC World"})

    def test_unrelated_titles_do_not_cluster(self):
        item_a = {
            "title": "Canada walks away from trade talks over new tariffs",
            "link": "https://a.example.com/story",
            "description": "desc a",
            "pub_date": NOW,
            "source": "Reuters",
            "weight": 10,
        }
        item_b = {
            "title": "New smartphone chip promises longer battery life",
            "link": "https://b.example.com/story",
            "description": "desc b",
            "pub_date": NOW,
            "source": "The Verge",
            "weight": 7,
        }
        clusters = digest.cluster_items([item_a, item_b])
        self.assertEqual(len(clusters), 2)


class RenderTests(unittest.TestCase):
    def _make_cluster(self, i, section):
        return {
            "id": i,
            "lead": {
                "title": f"Story number {i}",
                "link": f"https://example.com/story-{i}?x=1&y=2",
                "description": "x" * 150,
                "source": "Reuters & Friends",
            },
            "sources": {"Reuters & Friends", "BBC World"},
            "headline": ("Very long headline about important events " * 3)[:180],
            "summary": ("This is a detailed one sentence summary of the story with many concrete facts. " * 3)[:280],
        }

    def test_no_message_exceeds_limit_with_heavy_load(self):
        shortlists = {}
        for section in digest.FEEDS.keys():
            shortlists[section] = [self._make_cluster(i, section) for i in range(12)]
        stats = {"sources_scanned": 24}
        messages = digest.render_messages(shortlists, stats, NOW)
        self.assertGreater(len(messages), 1)
        for msg in messages:
            self.assertLessEqual(len(msg), digest.MESSAGE_LIMIT)

    def test_html_special_chars_escaped(self):
        shortlists = {
            "World & Geopolitics": [
                {
                    "id": 1,
                    "lead": {
                        "title": "t",
                        "link": "https://example.com/a?x=1&y=2",
                        "description": "d",
                        "source": "R&B News <Live>",
                    },
                    "sources": {"R&B News <Live>"},
                    "headline": "Headline with <script> & ampersand",
                    "summary": "Summary with <b>tags</b> & entities > here",
                }
            ]
        }
        stats = {"sources_scanned": 1}
        messages = digest.render_messages(shortlists, stats, NOW)
        combined = "\n".join(messages)

        self.assertNotIn("<script>", combined)
        self.assertNotIn("R&B", combined)
        self.assertIn("R&amp;B", combined)
        self.assertIn("&amp;", combined)
        self.assertIn("&lt;", combined)
        # the href attribute itself must not contain a raw unescaped &
        self.assertNotIn('href="https://example.com/a?x=1&y=2"', combined)
        self.assertIn("&amp;y=2", combined)


class EmailDeliveryTests(unittest.TestCase):
    def test_email_config_from_env_none_when_unset(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(digest.email_config_from_env())

    def test_email_config_from_env_parses_recipients(self):
        env = {
            "RESEND_API_KEY": "re_testkey",
            "EMAIL_FROM": "digest@example.com",
            "EMAIL_TO": "a@example.com, b@example.com",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            config = digest.email_config_from_env()
        self.assertEqual(config["api_key"], "re_testkey")
        self.assertEqual(config["from_addr"], "digest@example.com")
        self.assertEqual(config["to_addrs"], ["a@example.com", "b@example.com"])

    def test_build_email_html_wraps_atoms_and_preserves_links(self):
        atoms = [
            ("header", "MORNING BRIEF"),
            ("story", '1. Headline\nSummary text\n<a href="https://example.com">Source →</a>'),
        ]
        html_body = digest.build_email_html(atoms)
        self.assertTrue(html_body.startswith("<html>"))
        self.assertIn("MORNING BRIEF", html_body)
        self.assertIn('<a href="https://example.com">Source →</a>', html_body)
        self.assertIn("<br>", html_body)

    def test_attempt_email_returns_false_when_unconfigured(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            result = digest.attempt_email([("header", "x")], NOW)
        self.assertFalse(result)

    def test_attempt_email_failure_does_not_raise(self):
        env = {
            "RESEND_API_KEY": "re_testkey",
            "EMAIL_FROM": "digest@example.com",
            "EMAIL_TO": "a@example.com",
        }

        def boom(*args, **kwargs):
            raise ConnectionError("simulated resend api failure")

        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch("digest.send_resend_email", side_effect=boom):
                result = digest.attempt_email([("header", "x")], NOW)
        self.assertFalse(result)

    def test_attempt_email_success_calls_resend_with_html_body(self):
        env = {
            "RESEND_API_KEY": "re_testkey",
            "EMAIL_FROM": "digest@example.com",
            "EMAIL_TO": "a@example.com",
        }
        with mock.patch.dict("os.environ", env, clear=True):
            with mock.patch("digest.send_resend_email") as mock_send:
                result = digest.attempt_email([("header", "MORNING BRIEF")], NOW)
        self.assertTrue(result)
        mock_send.assert_called_once()
        args, _kwargs = mock_send.call_args
        self.assertEqual(args[0], "re_testkey")
        self.assertEqual(args[1], "digest@example.com")
        self.assertEqual(args[2], ["a@example.com"])
        self.assertIn("MORNING BRIEF", args[4])


class JsonOutTests(unittest.TestCase):
    def test_write_json_keeps_headline_source_and_link(self):
        cluster = {"headline": "A & B", "summary": "x", "lead": {"source": "BBC", "link": "https://example.com/a?b=1&c=2"}}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "latest.json")
            digest.write_json(path, {"Tech & AI": [cluster]}, NOW)
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        self.assertEqual(data["at"], "2026-08-24T00:30:00Z")
        self.assertEqual(data["stories"], [{"section": "Tech & AI", "headline": "A & B", "source": "BBC", "url": "https://example.com/a?b=1&c=2"}])

    def test_write_json_bad_path_does_not_raise(self):
        cluster = {"headline": "A", "summary": "x", "lead": {"source": "BBC", "link": "https://example.com"}}
        digest.write_json("/no/such/folder/latest.json", {"Tech & AI": [cluster]}, NOW)


if __name__ == "__main__":
    unittest.main()
