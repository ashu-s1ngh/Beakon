import asyncio

from app.core.config import settings
from app.services.providers import launches, reddit, rss
from app.services.providers.launches import ProductHuntProvider, VCFundingProvider
from app.services.providers.reddit import RedditProvider
from app.services.providers.rss import RSSProvider

RSS_FIXTURE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test Feed</title>
    <item>
      <title>Acme Studio Launches V2</title>
      <description><![CDATA[<p>A new fintech workflow for agencies. <a href="https://www.producthunt.com/r/123">Discussion</a> | <a href="https://acmestudio.io">Visit</a></p>]]></description>
      <link>https://www.producthunt.com/posts/acme-v2</link>
      <author>Jane</author>
    </item>
    <item>
      <title>Localhost Leak</title>
      <description>Should be rejected by URL guard</description>
      <link>https://127.0.0.1/private</link>
    </item>
  </channel>
</rss>
"""

ATOM_FIXTURE = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Venture Feed</title>
  <entry>
    <title>BetaCorp Raises $4M Seed</title>
    <summary><![CDATA[Building automated supply chain tools at <a href="https://betacorp.ai">BetaCorp</a>]]></summary>
    <link href="https://techcrunch.com/2026/01/01/betacorp-seed" />
    <author><name>TechCrunch</name></author>
  </entry>
</feed>
"""

REDDIT_RSS_FIXTURE = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Reddit Search</title>
  <entry>
    <title>Launched our SaaS demo tool today</title>
    <link href="https://www.reddit.com/r/SaaS/comments/abc123/launched_our_saas/" />
    <author><name>/u/founder_alex</name></author>
    <content type="html">&lt;p&gt;Check out &lt;a href="https://demoforge.io"&gt;DemoForge&lt;/a&gt; for product videos.&lt;/p&gt;</content>
  </entry>
</feed>
"""

XXE_FIXTURE = b"""<?xml version="1.0"?>
<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
<rss><channel><item><title>&xxe;</title><link>https://example.com/a</link></item></channel></rss>
"""


def test_product_hunt_and_vc_funding_keep_non_matching_titles(monkeypatch):
    async def fake_fetch(session, url, **kwargs):
        if "producthunt.com" in url:
            return RSS_FIXTURE
        if "techcrunch.com" in url:
            return ATOM_FIXTURE
        return None

    monkeypatch.setattr(launches, "fetch_with_safe_redirects", fake_fetch)

    ph_leads = asyncio.run(ProductHuntProvider().fetch_leads("india"))
    vc_leads = asyncio.run(VCFundingProvider().fetch_leads("saas, ai"))

    assert [lead.title for lead in ph_leads] == ["Acme Studio Launches V2"]
    assert ph_leads[0].website_url == "https://acmestudio.io"
    assert [lead.title for lead in vc_leads] == ["BetaCorp Raises $4M Seed"]
    assert vc_leads[0].website_url == "https://betacorp.ai"


def test_reddit_falls_back_to_rss_when_json_blocked(monkeypatch):
    async def fake_fetch(session, url, **kwargs):
        if url.endswith(".json"):
            return None
        if url.endswith(".rss") and "/r/SaaS/" in url:
            return REDDIT_RSS_FIXTURE
        return None

    monkeypatch.setattr(reddit, "fetch_with_safe_redirects", fake_fetch)

    leads = asyncio.run(RedditProvider().fetch_leads("saas"))
    assert len(leads) == 1
    assert leads[0].author == "founder_alex"
    assert leads[0].website_url == "https://demoforge.io"
    assert "DemoForge" in (leads[0].raw_context or "")


def test_rss_matches_expanded_keywords_in_description_and_supports_all(monkeypatch):
    async def fake_fetch(session, url, **kwargs):
        return RSS_FIXTURE

    monkeypatch.setattr(rss, "fetch_with_safe_redirects", fake_fetch)
    monkeypatch.setattr(settings, "RSS_FEED_URLS", ["https://example.com/feed.xml"])

    matched = asyncio.run(RSSProvider().fetch_leads("ai, fintech"))
    assert len(matched) == 1
    assert matched[0].title == "Acme Studio Launches V2"
    assert "fintech" in matched[0].tech_stack

    no_match = asyncio.run(RSSProvider().fetch_leads("blockchain"))
    assert no_match == []

    keep_all = asyncio.run(RSSProvider().fetch_leads("radar"))
    assert len(keep_all) == 1


def test_launches_and_rss_reject_xxe_and_private_urls(monkeypatch):
    async def fake_xxe(session, url, **kwargs):
        return XXE_FIXTURE

    monkeypatch.setattr(launches, "fetch_with_safe_redirects", fake_xxe)
    monkeypatch.setattr(rss, "fetch_with_safe_redirects", fake_xxe)
    monkeypatch.setattr(settings, "RSS_FEED_URLS", ["https://example.com/feed.xml"])

    assert asyncio.run(ProductHuntProvider().fetch_leads("all")) == []
    assert asyncio.run(RSSProvider().fetch_leads("all")) == []