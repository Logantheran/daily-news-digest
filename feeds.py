"""Outlet registry for the daily news digest.

Each section maps to a list of (source_name, feed_url, weight) tuples.
`weight` only decides which outlet becomes the "lead" (linked) source when
several outlets report the same story — it has nothing to do with story
selection or ranking of distinct stories.

Reuters, Bloomberg and AP have retired or firewalled their public RSS feeds,
so they're routed through Google News RSS search instead. That's free, needs
no API key, and the resulting links still redirect to the publisher's page.
"""

STORIES_PER_SECTION = 5

SECTION_EMOJI = {
    "World & Geopolitics": "\U0001F30D",       # 🌍
    "Malaysia & ASEAN": "\U0001F1F2\U0001F1FE",  # 🇲🇾
    "Business, Markets & Economy": "\U0001F4C8",  # 📈
    "Tech & AI": "\U0001F916",                  # 🤖
}

_GNEWS = "https://news.google.com/rss/search?q={query}+when:1d&hl=en-MY&gl=MY&ceid=MY:en"


def _gnews(query: str) -> str:
    return _GNEWS.format(query=query)


FEEDS = {
    "World & Geopolitics": [
        ("BBC World", "http://feeds.bbci.co.uk/news/world/rss.xml", 9),
        ("The Guardian", "https://www.theguardian.com/world/rss", 9),
        ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml", 8),
        # rss.cnn.com is defunct (SSL broken / stale feed); routed via Google News.
        ("CNN", _gnews("site:cnn.com+world"), 8),
        ("NPR", "https://feeds.npr.org/1004/rss.xml", 7),
        ("Reuters", _gnews("site:reuters.com/world"), 10),
        ("AP", _gnews("site:apnews.com+world+-stock+-quote"), 10),
    ],
    "Malaysia & ASEAN": [
        ("Malay Mail", "https://www.malaymail.com/feed/rss/malaysia", 7),
        # The Star retired its direct /rss/News/* endpoints; routed via Google News.
        ("The Star (Nation)", _gnews("site:thestar.com.my+nation"), 8),
        ("The Star (Regional)", _gnews("site:thestar.com.my+asean"), 7),
        ("Free Malaysia Today", "https://www.freemalaysiatoday.com/feed/", 7),
        ("Straits Times Asia", "https://www.straitstimes.com/news/asia/rss.xml", 8),
        # The Edge Malaysia has no stable public RSS endpoint; routed via Google News.
        ("The Edge Malaysia", _gnews("site:theedgemalaysia.com"), 7),
        # bernama.com/en/rssfeed.php has no publish dates and mislabels its
        # encoding (mojibake); routed via Google News instead.
        ("Bernama", _gnews("site:bernama.com"), 9),
    ],
    "Business, Markets & Economy": [
        ("CNBC", "https://www.cnbc.com/id/100003114/device/rss/rss.html", 8),
        ("FT", "https://www.ft.com/world?format=rss", 8),
        ("WSJ Markets", "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain", 8),
        ("BBC Business", "http://feeds.bbci.co.uk/news/business/rss.xml", 8),
        ("Bloomberg", _gnews("site:bloomberg.com/news"), 10),
        ("Reuters Business", _gnews("site:reuters.com/business"), 10),
    ],
    "Tech & AI": [
        ("The Verge", "https://www.theverge.com/rss/index.xml", 7),
        ("TechCrunch", "https://techcrunch.com/feed/", 8),
        ("Ars Technica", "https://feeds.arstechnica.com/arstechnica/index", 7),
        ("MIT Tech Review", "https://www.technologyreview.com/feed/", 7),
        ("Hacker News", "https://hnrss.org/frontpage?points=250", 6),
        ("Reuters Tech", _gnews("site:reuters.com+technology+-stock+-quote"), 10),
    ],
}
