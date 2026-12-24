"""Decision makers, hidden emails, structured data and socials: offline, from page text only."""

import json

import pytest

from app.services.company_match import SiteMatch
from app.services import contacts as c
from app.services.enrichment import _extract_socials


def cf_hex(email: str, key: int = 0x42) -> str:
    return f"{key:02x}" + bytes(b ^ key for b in email.encode()).hex()


# --- hidden emails -------------------------------------------------------------------------------------------


def test_decode_cfemail_round_trips():
    assert c.decode_cfemail(cf_hex("jane@acme.io")) == "jane@acme.io"
    assert c.decode_cfemail(cf_hex("Jane@Acme.io", key=0x9F)) == "jane@acme.io"


@pytest.mark.parametrize("bad", ["", "zz", "42", cf_hex("not-an-email"), "4" * 7])
def test_decode_cfemail_rejects_garbage(bad):
    assert c.decode_cfemail(bad) is None


def test_hidden_emails_reads_cloudflare_span_and_link():
    html = (
        f'<span class="__cf_email__" data-cfemail="{cf_hex("ceo@acme.io")}">[email protected]</span>'
        f'<a href="/cdn-cgi/l/email-protection#{cf_hex("hi@acme.io")}">mail</a>'
    )
    assert c.hidden_emails(html, "") == ["ceo@acme.io", "hi@acme.io"]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("write to jane [at] acme [dot] io", ["jane@acme.io"]),
        ("jane(at)acme(dot)co(dot)uk", ["jane@acme.co.uk"]),
        ("Jane {AT} Acme {DOT} IO", ["jane@acme.io"]),
    ],
)
def test_hidden_emails_reads_bracketed_spellings(text, expected):
    assert c.hidden_emails("", text) == expected


@pytest.mark.parametrize("text", ["meet us at the office dot com", "look at acme.io", "jane at acme dot io"])
def test_hidden_emails_ignores_ordinary_sentences(text):
    assert c.hidden_emails("", text) == []


# --- page discovery -----------------------------------------------------------------------------------------


def test_discover_pages_ranks_same_site_people_pages():
    html = (
        '<a href="/pricing">Pricing</a><a href="/about-us">About</a><a href="/company/team">Meet the team</a>'
        '<a href="https://www.acme.io/impressum">Impressum</a><a href="https://evil.example/team">Team</a>'
        '<a href="http://acme.io/founders">Founders</a><a href="/team.pdf">Team</a>'
        '<a href="/blog/2024/01/02/our-team">old post</a>'
    )
    pages = c.discover_pages(html, "https://acme.io")
    assert pages[0] == "https://acme.io/company/team"
    assert set(pages) == {"https://acme.io/company/team", "https://www.acme.io/impressum", "https://acme.io/about-us"}


def test_discover_pages_drops_queries_fragments_and_respects_limit():
    html = "".join(f'<a href="/team-{i}?ref=nav">Team {i}</a>' for i in range(10))
    pages = c.discover_pages(html, "https://acme.io", limit=3)
    assert len(pages) == 3
    assert all("?" not in p for p in pages)


def test_discover_pages_refuses_private_hosts(monkeypatch):
    monkeypatch.setattr(c, "is_public_https_url", lambda url: False)
    assert c.discover_pages('<a href="/team">Team</a>', "https://acme.io") == []


# --- structured data ----------------------------------------------------------------------------------------


def test_json_ld_reads_founder_people_emails_and_sameas():
    block = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "email": "mailto:hello@acme.io",
                "sameAs": ["https://www.linkedin.com/company/acme", "https://x.com/acmehq"],
                "founder": [{"@type": "Person", "name": "Jane Doe", "jobTitle": "CEO", "email": "jane@acme.io",
                             "sameAs": "https://www.linkedin.com/in/jane-doe"}],
            }
        ],
    }
    facts = c.json_ld_facts(f'<script type="application/ld+json">{json.dumps(block)}</script>')
    assert facts["emails"] == ["hello@acme.io", "jane@acme.io"]
    assert "https://x.com/acmehq" in facts["links"]
    assert facts["people"] == [{"name": "Jane Doe", "role": "CEO", "email": "jane@acme.io",
                                "links": ["https://www.linkedin.com/in/jane-doe"], "source": "structured data"}]


def test_json_ld_survives_broken_and_hostile_blocks():
    deep = {"@type": "Person"}
    for _ in range(50):
        deep = {"@type": "Organization", "founder": deep}
    html = (
        '<script type="application/ld+json">{not json</script>'
        f'<script type="application/ld+json">{json.dumps(deep)}</script>'
        '<script type="application/ld+json">[1, "x", null]</script>'
        '<script type="application/ld+json">{"@type": "Person", "name": "<b>Click here</b>"}</script>'
    )
    assert c.json_ld_facts(html) == {"people": [], "emails": [], "links": []}


# --- people on pages ----------------------------------------------------------------------------------------


def test_people_from_team_cards_name_role_lines_founded_by_and_impressum():
    html = "<div><h3>Jane Doe</h3><p>Co-founder &amp; CEO</p></div><div><h3>Raj Patel</h3><p>Head of Growth</p></div>"
    text = (
        "Our story: Acme was founded by Ana Silva and Tom Berg. Priya Raman, CMO, leads brand. "
        "Geschäftsführer: Max Mustermann"
    )
    found = {(p["name"], p["role"]) for p in c.people_from_page(html, text)}
    assert {
        ("Jane Doe", "Co-founder & CEO"),
        ("Raj Patel", "Head of Growth"),
        ("Ana Silva", "Founder"),
        ("Tom Berg", "Founder"),
        ("Priya Raman", "CMO"),
        ("Max Mustermann", "Geschäftsführer"),
    } <= found


@pytest.mark.parametrize(
    "html,text",
    [
        ("<h3>Request a Demo</h3><p>CEO dashboard</p>", ""),
        ("<h3>Book Now</h3><p>Founder pricing</p>", ""),
        ("<h3>Smart Invoicing</h3><p>CEO dashboards for teams that want every number on one single page</p>", ""),
        ("", "meet our founder jane, she is great"),
        ("", "Learn More - CEO"),
    ],
)
def test_people_from_page_skips_site_copy(html, text):
    assert c.people_from_page(html, text) == []


@pytest.mark.parametrize("raw", ["", "Jane", "jane doe", "Jane Doe Smith Brown Extra", "Our Team", "Acme Labs", "J4ne Doe"])
def test_clean_name_rejects_non_names(raw):
    assert c.clean_name(raw) is None


def test_clean_name_accepts_accented_and_hyphenated_names():
    assert c.clean_name("Zoë O'Neil") == "Zoë O'Neil"
    assert c.clean_name("Anne-Marie  Durand") == "Anne-Marie Durand"


# --- joining people with emails -----------------------------------------------------------------------------


def test_build_people_proves_pattern_then_guesses_and_ranks_by_seniority():
    people = c.build_people(
        [
            {"name": "Raj Patel", "role": "Head of Growth", "source": "team page"},
            {"name": "Jane Doe", "role": "Co-founder & CEO", "source": "team page",
             "links": ["https://www.linkedin.com/in/jane-doe-12ab"]},
            {"name": "Raj Patel", "role": "Engineer", "source": "website"},
        ],
        ["hello@acme.io", "raj.patel@acme.io", "jane@gmail.com"],
        ["https://www.linkedin.com/in/raj-patel", "https://www.linkedin.com/in/someone-else"],
        "acme.io",
    )
    assert [p["name"] for p in people] == ["Jane Doe", "Raj Patel"]
    jane, raj = people
    assert (raj["email"], raj["email_status"], raj["role"]) == ("raj.patel@acme.io", "found", "Head of Growth")
    assert (jane["email"], jane["email_status"]) == ("jane.doe@acme.io", "guessed")
    assert jane["linkedin"] == "https://www.linkedin.com/in/jane-doe-12ab"
    assert raj["linkedin"] == "https://www.linkedin.com/in/raj-patel"


def test_build_people_never_guesses_without_a_proven_pattern():
    people = c.build_people([{"name": "Jane Doe", "role": "CEO", "source": "x"}], ["hello@acme.io"], [], "acme.io")
    assert people[0]["email"] is None and people[0]["email_status"] is None


def test_build_people_ignores_other_domains_for_patterns():
    people = c.build_people(
        [{"name": "Jane Doe", "role": "CEO", "source": "x"}, {"name": "Tom Berg", "role": "CTO", "source": "x"}],
        ["tom.berg@gmail.com"],
        [],
        "acme.io",
    )
    assert all(p["email"] is None for p in people)


def test_build_people_keeps_own_structured_email_and_caps_count():
    many = [{"name": f"Person {chr(65 + i)}bc", "role": "VP Sales", "source": "x"} for i in range(10)]
    many.append({"name": "Jane Doe", "role": "Founder", "email": "jane@acme.io", "source": "structured data"})
    people = c.build_people(many, [], [], "acme.io")
    assert len(people) == c.MAX_PEOPLE
    assert people[0]["name"] == "Jane Doe" and people[0]["email_status"] == "found"


def test_linkedin_match_needs_both_names():
    assert c.linkedin_matches("Jane Doe", "https://www.linkedin.com/in/janedoe")
    assert c.linkedin_matches("Jane Doe", "https://uk.linkedin.com/in/jane-doe-9a8b7c")
    assert not c.linkedin_matches("Jane Doe", "https://www.linkedin.com/in/jane-smith")
    assert not c.linkedin_matches("Jane Doe", "https://www.linkedin.com/company/jane-doe")


@pytest.mark.parametrize(
    "name,texts,expected",
    [
        ("Jane Doe", ["Founded by Jane Doe in 2021"], True),
        ("Ben", ["hi, I'm Ben, I built this"], True),
        ("Sarah Connor", ["Founded by Jane Doe"], False),
        ("Ben", ["Benchmark results"], False),
        ("Founder", ["Founder"], False),
        (None, ["x"], False),
        ("", ["x"], False),
    ],
)
def test_name_is_grounded(name, texts, expected):
    assert c.name_is_grounded(name, *texts) is expected


# --- socials ------------------------------------------------------------------------------------------------


def test_extract_socials_matches_youtube_handles_and_new_platforms():
    text = (
        "https://www.youtube.com/@acmehq https://www.tiktok.com/@acme.app "
        "https://www.crunchbase.com/organization/acme-ai https://www.facebook.com/acmehq "
        "https://twitter.com/intent/tweet?text=hi https://www.facebook.com/sharer.php https://x.com/i "
        "https://www.linkedin.com/company/acme https://uk.linkedin.com/in/jane-doe"
    )
    platforms = {s["platform"]: s["url"] for s in _extract_socials(text, [])}
    assert platforms["youtube"] == "https://www.youtube.com/@acmehq"
    assert platforms["tiktok"] == "https://www.tiktok.com/@acme.app"
    assert platforms["crunchbase"] == "https://www.crunchbase.com/organization/acme-ai"
    assert "x" not in platforms
    assert platforms["linkedin"].startswith("https://")


# --- the research flow, end to end --------------------------------------------------------------------------


def test_research_finds_decision_maker_from_team_page_and_prefers_their_email(client, monkeypatch):
    lead_id = client.post(
        "/leads/", json={"title": "Acme launch", "url": "https://acme.io", "source": "manual"}
    ).json()["id"]

    home = (
        '<html><head><title>Acme</title><script type="application/ld+json">'
        '{"@type":"Organization","sameAs":["https://www.youtube.com/@acmehq"]}</script></head>'
        '<body><a href="/company/people">Our people</a><a href="/pricing">Pricing</a>'
        '<a href="mailto:hello@acme.io">hello</a></body></html>'
    )
    team = (
        f'<html><body><div><h3>Jane Doe</h3><p>Founder &amp; CEO</p>'
        f'<a href="https://www.linkedin.com/in/jane-doe">in</a></div>'
        f'<div><h3>Raj Patel</h3><p>Head of Growth</p>'
        f'<span data-cfemail="{cf_hex("raj.patel@acme.io")}">[email protected]</span></div></body></html>'
    )
    fetched: list[str] = []

    async def fake_fetch(session, url, **kwargs):
        fetched.append(url)
        if "dns.google" in url:
            return json.dumps({"Status": 0, "Answer": [{"type": 15, "data": "10 mx.acme.io."}]}).encode()
        if url.rstrip("/") == "https://acme.io":
            return home.encode()
        if url == "https://acme.io/company/people":
            return team.encode()
        return None

    async def fake_llm(prompt, schema, **kwargs):
        if schema is SiteMatch:
            return schema(lead_makes="x", page_makes="x", agrees="z", only_for="none", verdict="same")
        assert "Jane Doe" in prompt  # the model sees the people found
        return schema(company_summary="Acme", founder_name="Jane Doe", founder_role="CEO",
                      best_contact_email="hello@acme.io", detected_gaps=[], outreach_pitch="Hi Jane")

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    monkeypatch.setattr("app.services.enrichment.generate_structured_json", fake_llm)

    data = client.post(f"/leads/{lead_id}/research").json()
    assert "https://acme.io/company/people" in fetched
    assert "https://acme.io/pricing" not in fetched
    people = {p["name"]: p for p in data["people"]}
    assert people["Jane Doe"]["email"] == "jane.doe@acme.io"
    assert people["Jane Doe"]["email_status"] == "guessed"
    assert people["Jane Doe"]["linkedin"] == "https://www.linkedin.com/in/jane-doe"
    assert people["Raj Patel"]["email_status"] == "found"
    # A decision maker's own published address beats the shared inbox, even over the model's pick; a guess never does.
    assert data["lead"]["contact_email"] == "raj.patel@acme.io"
    assert data["lead"]["email_source"] == "decision maker"
    assert data["founder_name"] == "Jane Doe"
    assert any(s["platform"] == "youtube" for s in data["socials"])


def test_research_drops_a_founder_the_model_invented(client, monkeypatch):
    lead_id = client.post(
        "/leads/", json={"title": "Beta launch", "url": "https://beta.io", "source": "manual"}
    ).json()["id"]

    async def fake_fetch(session, url, **kwargs):
        if url.rstrip("/") == "https://beta.io":
            return b"<html><body><h1>Beta</h1><p>Email hello@beta.io</p></body></html>"
        return None

    async def fake_llm(prompt, schema, **kwargs):
        if schema is SiteMatch:
            return schema(lead_makes="x", page_makes="x", agrees="z", only_for="none", verdict="same")
        return schema(company_summary="Beta", founder_name="Sarah Connor", founder_role="CEO",
                      best_contact_email=None, detected_gaps=[], outreach_pitch="Hi")

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    monkeypatch.setattr("app.services.enrichment.generate_structured_json", fake_llm)

    data = client.post(f"/leads/{lead_id}/research").json()
    assert data["founder_name"] is None
    assert data["people"] == []
    assert data["lead"]["contact_email"] == "hello@beta.io"


def test_extract_socials_keeps_one_per_platform_preferring_company_pages():
    text = (
        "https://www.linkedin.com/in/jane-doe https://www.linkedin.com/company/acme https://www.linkedin.com/in/tom-roe "
        "https://x.com/acmehq https://x.com/janedoe"
    )
    socials = _extract_socials(text, [])
    assert [s["platform"] for s in socials] == ["linkedin", "x"]
    assert socials[0]["url"] == "https://www.linkedin.com/company/acme"
    # Accumulating across pages keeps the rule.
    again = _extract_socials("https://www.linkedin.com/in/someone-else", socials)
    assert [s["url"] for s in again if s["platform"] == "linkedin"] == ["https://www.linkedin.com/company/acme"]


def test_a_department_under_a_title_is_not_the_next_person():
    """Hocco's team page, 24 December 2026: "Factory Operations" and "Chona Capital" were shown as CEO and CMO."""
    lines = ["Ankit Chona", "Managing Director", "Management Team", "Japesh Jayadhevan", "CEO", "Hocco Ice Cream", "Nitesh Mathur",
             "Director", "Cold Storage", "Anuj Shah", "CEO", "Hocco Restaurants", "Nirali Solani", "Head Family Office", "Chona Capital",
             "Roli Shrivastava", "Chief Marketing Officer"]
    people = c.people_from_page("".join(f"<p>{line}</p>" for line in lines), "")
    assert [(p["name"], p["role"]) for p in people] == [
        ("Ankit Chona", "Managing Director"), ("Japesh Jayadhevan", "CEO"), ("Anuj Shah", "CEO"),
        ("Roli Shrivastava", "Chief Marketing Officer"),
    ]


def test_a_line_between_a_name_and_its_title_is_still_stepped_over():
    people = c.people_from_page("<h2>Our story so far</h2><p>Jane Doe</p><p>Berlin</p><p>Co-founder</p>", "")
    assert [(p["name"], p["role"]) for p in people] == [("Jane Doe", "Co-founder")]


def test_a_word_before_a_known_name_makes_no_second_person():
    found = [{"name": "Nima Salami", "role": "Co-founder", "source": "team page"}, {"name": "Delft Nima Salami", "role": "CEO", "source": "website"}]
    assert [p["name"] for p in c.build_people(found, [], [], "oasysnow.com")] == ["Nima Salami"]


@pytest.mark.parametrize(("role", "elsewhere"), [
    ("Co-Founder of Crowdstrike", True), ("CEO of Rewardful", True), ("Founder of Cape", False), ("Head of Growth", False),
    ("VP of Sales, Europe", False), ("Co-founder & CEO", False),
])
def test_a_founder_of_another_company_works_elsewhere(role, elsewhere):
    assert c.works_elsewhere(role, "Cape", "cape.co") is elsewhere


@pytest.mark.parametrize("line", ["IIT Guwahati", "Stanford University", "London Business School"])
def test_a_university_in_a_bio_is_no_founder(line):
    people = c.people_from_page(f"<p>Anmol Sinha</p><p>Co-founder</p><div><p>{line}</p><p>Co-founder</p></div>", "")
    assert [p["name"] for p in people] == ["Anmol Sinha"]
