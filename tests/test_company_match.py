"""Whether a site is the company's. The leads are the ones Beakon got wrong or right on 24 December 2026; the page texts are
shortened from what research read there. The model is a stand-in here: these tests hold what is done with its verdict."""

import asyncio
import json

import pytest
from sqlalchemy import select

from app.core.filters import host_matches_company
from app.db.models import Lead
from app.services import enrichment
from app.services.company_match import SiteMatch, article_says
from app.services.enrichment import research_lead_website
from app.services.providers.base import MAX_ANSWER_BYTES, ProviderError, read_limited_body

CASES = {
    "cape": ({"company_name": "Cape", "title": "Cape", "source": "Product Hunt", "raw_context": "An infinite canvas for designing with AI agents"},
             "https://cape.co", "Cape: privacy-first mobile carrier. Secure cell phone service."),
    "zouk": ({"company_name": "Zouk", "title": "Exclusive: Zouk raises Rs 75 Cr from Tata Capital", "source": "VC Funding", "raw_context": "Zouk has raised Rs 75 crore"},
             "https://zouk.com", "Zouk Capital is a private equity fund manager for infrastructure."),
    "tracex": ({"company_name": "TraceX", "title": "TraceX", "source": "Product Hunt", "raw_context": "Record a bug, get the root cause and the fix"},
               "https://tracex.dev", "TraceX: crash monitoring for Flutter apps, a student project."),
    "plutas": ({"company_name": "Plutas.ai", "title": "Plutas.ai raises Rs 12.5 Cr in seed round", "source": "VC Funding", "raw_context": "Climate risk insurance startup"},
               "https://plutas.ai", "Plutas.ai turns live weather signals into parametric insurance."),
    "petrichor": ({"company_name": "Petrichor", "title": "AI startup Petrichor raises 2.6 million", "source": "VC Funding", "raw_context": "Revenue memory for sales teams"},
                  "https://trypetrichor.com", "Petrichor connects marketing and sales data into one revenue memory."),
}


@pytest.fixture
def web(monkeypatch):
    """`pages` by address and the model's verdict by site; returns the prompts the model was asked."""
    def run(pages, verdicts):
        asked = []

        async def fetch(session, url, *, trace=None, **kwargs):
            if "dns" in url:
                return json.dumps({"Status": 0, "Answer": [{"type": 15, "data": "10 mx.example.org."}]}).encode()
            if url in pages and trace is not None:
                trace.append(url)
            return pages[url].encode() if url in pages else None

        async def ask(*, prompt, schema, **kwargs):
            if schema is not SiteMatch:
                return None
            asked.append(prompt)
            verdict = next((v for site, v in verdicts.items() if f"Address: {site}\n" in prompt), None)
            return SiteMatch(lead_makes="a", page_makes="b", agrees="z", only_for="none", verdict=verdict) if verdict else None

        monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fetch)
        monkeypatch.setattr("app.services.enrichment.generate_structured_json", ask)
        monkeypatch.setattr("app.services.enrichment._last_web_search_at", 0.0)
        return asked
    return run


def make(case, **changes):
    fields, site, text = CASES[case]
    host = site.split("//")[1]
    page = f'<title>{fields["company_name"]}</title><p>{text}</p><a href="mailto:info@{host}">Mail</a>'
    values = {"url": f"https://www.producthunt.com/products/{case}", "website_url": site, "tech_stack": [], "status": "new", **fields, **changes}
    return Lead(**values), site, {site: page}


@pytest.mark.parametrize("case", ["cape", "zouk", "tracex"])
def test_a_namesakes_site_and_all_that_was_read_there_goes(web, case):
    lead, site, pages = make(case, email_source="mailto", contact_social_url="https://www.linkedin.com/company/namesake")
    lead.contact_email = f"info@{site[8:]}"
    web(pages, {site: "different"})
    result = asyncio.run(research_lead_website(lead))
    assert (result["website_url"], result["contact_email"], result["contact_emails"], result["contact_social_url"]) == (None, None, [], None)
    assert (result["company_match"], result["pages_checked"], result["people"]) == ("different", [], [])
    assert result["sites_rejected"][0]["url"] == site


@pytest.mark.parametrize("case", ["plutas", "petrichor"])
def test_the_companys_own_site_stays(web, case):
    lead, site, pages = make(case)
    web(pages, {site: "same"})
    result = asyncio.run(research_lead_website(lead))
    assert (result["website_url"], result["company_match"], result["site_check"]) == (site, "same", "ok")
    assert result["contact_emails"][0]["page"] == site


def test_the_model_sees_the_lead_and_the_page(web):
    lead, site, pages = make("cape")
    asked = web(pages, {site: "different"})
    asyncio.run(research_lead_website(lead))
    assert "infinite canvas" in asked[0] and "mobile carrier" in asked[0] and "links to this page: no" in asked[0]


@pytest.mark.parametrize(("verdict", "match"), [(None, "unanswered"), ("unclear", "unclear")])
def test_without_a_clear_yes_a_stored_site_stays_and_a_found_one_is_not_taken(web, verdict, match):
    lead, site, pages = make("petrichor")
    web(pages, {site: verdict})
    result = asyncio.run(research_lead_website(lead))
    assert (result["website_url"], result["company_match"]) == (site, match)

    lead, site, pages = make("plutas", website_url=None, raw_context="Parametric insurance from live weather signals")
    asked = web(pages, {site: verdict})
    result = asyncio.run(research_lead_website(lead))
    assert (result["website_url"], result["company_match"], result["sites_rejected"][0]["why"]) == (None, match, "unconfirmed")
    assert len(asked) == 1


def test_a_product_hunt_site_was_looked_up_so_it_goes_unless_no_model_answered(web):
    for verdict, kept in (("unclear", False), (None, True)):
        lead, site, pages = make("tracex")
        web(pages, {site: verdict})
        assert (asyncio.run(research_lead_website(lead))["website_url"] == site) is kept


def test_after_a_namesake_the_next_address_is_tried(web):
    lead, site, pages = make("cape")
    own = "https://cape.ai"
    pages[own] = "<title>Cape</title> The infinite canvas for designing with agents"
    web(pages, {site: "different", own: "same"})
    result = asyncio.run(research_lead_website(lead))
    assert (result["website_url"], result["company_match"], len(result["sites_rejected"])) == (own, "same", 1)


def test_a_name_alone_is_never_put_to_the_model(web):
    lead, site, pages = make("cape", raw_context=None)
    asked = web(pages, {site: "same"})
    assert asyncio.run(research_lead_website(lead))["company_match"] == "unclear" and asked == []


@pytest.mark.parametrize(("agrees", "only_for", "context", "match"), [
    ("finds the cause of a bug", "Flutter apps", "Record a bug, get the root cause and the fix", "unclear"),
    ("finds the cause of a bug", "None.", "Record a bug, get the root cause and the fix", "same"),
    ("finds the cause of a bug", "Flutter apps", "Record a bug, get the root cause and the fix https://tracex.dev", "same"),
    ("none", "none", "Record a bug, get the root cause and the fix", "unclear"),
])
def test_a_yes_needs_a_detail_that_agrees_and_no_limit_the_tagline_leaves_out(web, monkeypatch, agrees, only_for, context, match):
    lead, site, pages = make("tracex", raw_context=context)
    web(pages, {})

    async def ask(*, schema, **kwargs):
        return SiteMatch(lead_makes="a", page_makes="b", agrees=agrees, only_for=only_for, verdict="same") if schema is SiteMatch else None

    monkeypatch.setattr("app.services.enrichment.generate_structured_json", ask)
    assert asyncio.run(research_lead_website(lead))["company_match"] == match


def test_the_posts_own_link_is_kept_but_not_pitched_from(web):
    lead, site, pages = make("cape", raw_context="An infinite canvas for designers https://cape.co")
    web(pages, {site: "different"})
    result = asyncio.run(research_lead_website(lead))
    assert (result["website_url"], result["company_match"]) == (site, "unclear")


def test_a_site_somebody_gave_is_not_questioned(web):
    lead, site, pages = make("cape", added_details={"gap": "x"})
    asked = web(pages, {site: "different"})
    assert asyncio.run(research_lead_website(lead))["website_url"] == site and asked == []


def test_a_page_drawn_by_scripts_is_compared_as_the_reader_shows_it(web):
    lead, site, pages = make("cape")
    pages[site] = '<title>Cape</title><div id="root"></div>'
    pages[f"https://r.jina.ai/{site}"] = "Cape is a privacy-first mobile carrier"
    asked = web(pages, {site: "different"})
    asyncio.run(research_lead_website(lead))
    assert "mobile carrier" in asked[0]


def test_a_funding_article_says_what_the_headline_does_not(web):
    article = ("<p>Subscribe to our newsletter for more startup news every single morning of the week.</p>"
               "<p><b>Zouk</b> has raised Rs 75 crore in its Series C round led by Tata Capital, filings show.</p>"
               "<p>The Mumbai-based brand sells vegan handbags, wallets and travel bags with Indian prints.</p>")
    assert article_says(article, "Zouk").startswith("Zouk has raised") and "vegan handbags" in article_says(article, "Zouk")
    assert article_says(article, "Cape") == "" == article_says(article, None)
    lead, site, pages = make("zouk")
    pages[lead.url] = article
    asked = web(pages, {site: "different"})
    asyncio.run(research_lead_website(lead))
    assert "vegan handbags" in asked[0]


@pytest.mark.parametrize(("match", "read_again"), [(None, True), ("unanswered", True), ("same", False), ("unclear", False)])
def test_research_from_before_the_check_is_not_served_again(web, match, read_again):
    old = {"website_url": "https://cape.co", "pages_checked": ["https://cape.co"], **({"company_match": match} if match else {})}
    lead, site, pages = make("cape", enrichment_json=json.dumps(old))
    asked = web(pages, {site: "different"})
    result = asyncio.run(research_lead_website(lead))
    assert (result.get("cached") is not True, bool(asked)) == (read_again, read_again)


def test_research_clears_the_namesake_from_the_stored_lead(client, session_factory, web):
    profile = "https://www.linkedin.com/company/capecellular"
    lead, site, pages = make("cape", contact_email="info@cape.co", email_source="mailto", contact_social_url=profile,
                             enrichment_json=json.dumps({"socials": [{"platform": "linkedin", "url": profile}], "pages_checked": ["x"]}))
    web(pages, {site: "different"})

    async def store():
        async with session_factory() as db:
            db.add(lead)
            await db.commit()

    async def read():
        async with session_factory() as db:
            row = (await db.execute(select(Lead))).scalar_one()
            return row.website_url, row.contact_email, row.contact_social_url

    asyncio.run(store())
    assert client.post("/leads/1/research?force=true").status_code == 200
    assert asyncio.run(read()) == (None, None, None)


ZOUK_ARTICLE = ("<p><b>Zouk</b> has raised Rs 75 crore in its Series C round led by Tata Capital, filings show.</p>"
                "<p>The Mumbai-based brand sells vegan handbags, wallets and travel bags with Indian prints.</p>")


def test_the_articles_words_find_the_site_and_each_likely_address_gets_its_turn(web):
    lead, wrong, pages = make("zouk", website_url=None, raw_context=None)
    own, other = "https://zouk.co.in", "https://zouk.io"
    pages |= {lead.url: ZOUK_ARTICLE, own: "<title>Zouk</title> Vegan handbags and wallets",
              other: "<title>Zouk</title> Vegan handbags, wallets, travel and Indian prints of another shop"}
    web(pages, {other: "different", own: "same"})
    result = asyncio.run(research_lead_website(lead))
    assert (result["website_url"], [r["url"] for r in result["sites_rejected"]]) == (own, [other])


def test_an_address_with_a_word_added_to_the_name_is_tried(web):
    lead, wrong, pages = make("tracex")
    own = "https://tracexpro.com"
    pages[own] = "<title>TraceX</title> Record a bug and get the root cause"
    web(pages, {wrong: "different", own: "same"})
    assert asyncio.run(research_lead_website(lead))["website_url"] == own


def test_only_a_few_looked_up_sites_are_put_to_the_model(web):
    lead, wrong, pages = make("tracex", website_url=None)
    sites = [f"https://tracex.{end}" for end in ("com", "ai", "io", "app", "dev")]
    pages = {site: "<title>TraceX</title> Record a bug and get the root cause" for site in sites}
    asked = web(pages, {site: "different" for site in sites})
    result = asyncio.run(research_lead_website(lead))
    assert (result["website_url"], len(asked)) == (None, 3)


def test_no_email_means_no_email_source(web):
    lead, site, pages = make("cape", contact_email="info@cape.co", email_source="mailto")
    web(pages, {site: "different"})
    result = asyncio.run(research_lead_website(lead))
    assert (result["contact_email"], result["email_source"]) == (None, None)


@pytest.mark.parametrize(("host", "company", "theirs"), [
    ("zouk.co.in", "Zouk", True), ("www.tryacme.co.uk", "Acme", True), ("shop.zouk.co.in", "Zouk", True),
    ("zouk.co.in", "Co", False), ("cape.co", "Cape", True), ("plutas.ai", "Plutas.ai", True), ("trek.co.uk", "Bicycle", False),
])
def test_an_ending_in_two_parts_is_not_the_companys_name(host, company, theirs):
    assert host_matches_company(host, company) is theirs


class Body:
    """An answer of `size` bytes, as aiohttp gives it."""

    def __init__(self, size, declared=True):
        self.left, self.content = size, self
        self.headers = {"Content-Length": str(size)} if declared else {}

    async def read(self, n):
        n = min(n, self.left)
        self.left -= n
        return b"x" * n


@pytest.mark.parametrize("declared", [True, False])
def test_a_big_page_is_read_from_its_start_only_when_asked(declared):
    assert len(asyncio.run(read_limited_body(Body(5000, declared), 1000, clip=True))) == 1000
    assert len(asyncio.run(read_limited_body(Body(900, declared), 1000, clip=True))) == 900
    with pytest.raises(ProviderError):
        asyncio.run(read_limited_body(Body(5000, declared), 1000))


def test_a_script_cut_in_half_is_dropped(monkeypatch):
    page = (b"<p>Bags</p><script>a()</script><p>Wallets</p><script>" + b"b" * MAX_ANSWER_BYTES)[:MAX_ANSWER_BYTES]

    async def fetch(session, url, *, trace=None, clip=False):
        assert clip
        return page

    monkeypatch.setattr(enrichment, "fetch_with_safe_redirects", fetch)
    assert asyncio.run(enrichment._fetch_page(None, "https://zouk.co.in")) == b"<p>Bags</p><script>a()</script><p>Wallets</p>"
