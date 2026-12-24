import json

import pytest


def test_research_lead_extracts_email_checks_mx_and_detects_gaps(client, monkeypatch):
    lead_resp = client.post(
        "/leads/",
        json={"title": "Acme AI Launch", "url": "https://acme.example.com", "source": "manual"},
    )
    assert lead_resp.status_code == 200
    lead_id = lead_resp.json()["id"]

    async def fake_fetch(session, url, **kwargs):
        if "dns.google" in url:
            return json.dumps({"Status": 0, "Answer": [{"type": 15, "data": "10 mx.acme.example.com."}]}).encode()
        if url.rstrip("/") == "https://acme.example.com":
            return b"<html><head><title>Acme AI - Workflow Automation</title></head><body><h1>Hello</h1></body></html>"
        if url.endswith("/contact"):
            return b'<html><body><a href="mailto:founders@acme.example.com">Email us</a></body></html>'
        return None

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)

    resp = client.post(f"/leads/{lead_id}/research")
    assert resp.status_code == 200
    data = resp.json()

    assert data["lead"]["contact_email"] == "founders@acme.example.com"
    assert data["lead"]["email_source"] == "mailto"
    assert data["lead"]["mx_verified"] is True
    assert data["mx_label"] == "Domain accepts email (MX)"
    assert "No hero product video detected" in data["detected_gaps"]


def test_research_lead_rejects_private_url(client, monkeypatch):
    lead_resp = client.post(
        "/leads/",
        json={"title": "Public Lead", "url": "https://example.org/app", "source": "manual"},
    )
    lead_id = lead_resp.json()["id"]

    monkeypatch.setattr("app.services.enrichment.is_public_https_url", lambda url: False)
    resp = client.post(f"/leads/{lead_id}/research")
    assert resp.status_code == 400


def test_research_lead_falls_back_to_jina_reader_for_thin_spa(client, monkeypatch):
    lead_resp = client.post(
        "/leads/",
        json={"title": "SPA Startup", "url": "https://spa.example.com", "source": "manual"},
    )
    assert lead_resp.status_code == 200
    lead_id = lead_resp.json()["id"]

    async def fake_fetch(session, url, **kwargs):
        if "dns.google" in url:
            return json.dumps({"Status": 0, "Answer": [{"type": 15, "data": "10 mx.spa.example.com."}]}).encode()
        if url == "https://spa.example.com":
            return b'<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
        if url == "https://r.jina.ai/https://spa.example.com":
            return b"SPA Startup builds AI product demo videos for B2B SaaS teams. Reach us at hello@spa.example.com."
        return None

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    resp = client.post(f"/leads/{lead_id}/research")
    assert resp.status_code == 200
    data = resp.json()
    assert data["lead"]["contact_email"] == "hello@spa.example.com"
    assert "SPA Startup builds AI product demo videos" in data["company_summary"]


def test_step_c_uses_jina_search_and_falls_back_to_duckduckgo_lite(client, monkeypatch):
    async def same_company(**kwargs):
        from app.services.company_match import SiteMatch
        return SiteMatch(lead_makes="x", page_makes="x", agrees="z", only_for="none", verdict="same") if kwargs["schema"] is SiteMatch else None

    monkeypatch.setattr("app.services.enrichment.generate_structured_json", same_company)
    monkeypatch.setattr("app.services.enrichment._last_web_search_at", 0.0)
    lead_resp = client.post(
        "/leads/",
        json={
            "title": "LaunchStory raises seed round",
            "url": "https://techcrunch.com/2026/01/01/launchstory-seed",
            "source": "manual",
            "author": "LaunchStory",
            "raw_context": "LaunchStory writes release notes for product teams.",
        },
    )
    assert lead_resp.status_code == 200
    lead_id = lead_resp.json()["id"]

    async def fake_fetch_jina(session, url, **kwargs):
        if "s.jina.ai/" in url:
            return b"[1] Title: LaunchStory\nURL Source: https://launchstory.io/about\n"
        if "dns.google" in url:
            return json.dumps({"Status": 0, "Answer": [{"type": 15, "data": "10 mx.launchstory.io."}]}).encode()
        if url == "https://launchstory.io":
            return b"<html><body><h1>LaunchStory</h1><p>Release notes for product teams. Contact hi@launchstory.io</p></body></html>"
        return None

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch_jina)
    resp = client.post(f"/leads/{lead_id}/research")
    assert resp.status_code == 200
    data = resp.json()
    assert data["lead"]["website_url"] == "https://launchstory.io"
    assert data["lead"]["contact_email"] == "hi@launchstory.io"

    # Now verify DuckDuckGo Lite fallback when Jina Search returns None
    monkeypatch.setattr("app.services.enrichment._last_web_search_at", 0.0)
    lead_resp_2 = client.post(
        "/leads/",
        json={
            "title": "ClipFlow launches v2",
            "company_name": "ClipFlow",
            "url": "https://www.producthunt.com/posts/clipflow",
            "source": "manual",
            "author": "ClipFlow",
            "raw_context": "ClipFlow cuts podcasts into short vertical clips.",
        },
    )
    assert lead_resp_2.status_code == 200
    lead_id_2 = lead_resp_2.json()["id"]

    async def fake_fetch_ddg(session, url, **kwargs):
        if "s.jina.ai/" in url:
            return None
        if "lite.duckduckgo.com/lite/" in url:
            return b'<a href="https://lite.duckduckgo.com/l/?uddg=https%3A%2F%2Fclipflow.ai%2Fpricing">ClipFlow</a>'
        if "dns.google" in url:
            return json.dumps({"Status": 0, "Answer": [{"type": 15, "data": "10 mx.clipflow.ai."}]}).encode()
        if url == "https://clipflow.ai":
            return b"<html><body><h1>ClipFlow</h1><p>Turn podcasts into vertical clips. Reach team@clipflow.ai</p></body></html>"
        return None

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch_ddg)
    resp_2 = client.post(f"/leads/{lead_id_2}/research")
    assert resp_2.status_code == 200
    data_2 = resp_2.json()
    assert data_2["lead"]["website_url"] == "https://clipflow.ai"
    assert data_2["lead"]["contact_email"] == "team@clipflow.ai"

def test_regenerate_pitch_updates_only_pitch_without_rescrape(client, monkeypatch):
    lead_resp = client.post(
        "/leads/",
        json={"title": "Acme AI Launch", "url": "https://acme.example.com", "source": "manual"},
    )
    assert lead_resp.status_code == 200
    lead_id = lead_resp.json()["id"]

    patch_resp = client.patch(
        f"/leads/{lead_id}",
        json={"outreach_pitch": "Old pitch text"},
    )
    assert patch_resp.status_code == 200

    async def fail_if_called(*args, **kwargs):
        raise AssertionError("fetch_with_safe_redirects must not be called on regenerate-pitch")

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fail_if_called)

    async def fake_llm(prompt, schema, **kwargs):
        return schema(outreach_pitch="Fresh hook: saw Acme AI launch and noticed no hero video on the landing page.")

    monkeypatch.setattr("app.services.enrichment.generate_structured_json", fake_llm)

    resp = client.post(
        f"/leads/{lead_id}/regenerate-pitch",
        json={"previous_pitch": "Old pitch text"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["outreach_pitch"].startswith("Fresh hook:")
    saved_enrichment = json.loads(data["lead"]["enrichment_json"])
    assert saved_enrichment["outreach_pitch"] == data["outreach_pitch"]

def test_llm_research_model_falls_back_to_triage_model(monkeypatch):
    import asyncio
    from pydantic import BaseModel
    from app.core.config import settings
    from app.services import llm

    class DemoSchema(BaseModel):
        answer: str

    called_models = []

    async def fake_call_gemini(*, model, **kwargs):
        called_models.append(model)
        if model == "gemini-3.8-flash":
            return None
        return DemoSchema(answer="personalized ok")

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(settings, "GEMINI_RESEARCH_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr(settings, "GEMINI_TRIAGE_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setattr(llm, "_call_gemini", fake_call_gemini)

    res = asyncio.run(
        llm.generate_structured_json(
            "hello",
            DemoSchema,
            system_instruction="test",
            use_research_model=True,
        )
    )
    assert res is not None and res.answer == "personalized ok"
    assert called_models == ["gemini-3.8-flash", "gemini-3.5-flash-lite"]


def test_llm_tries_backup_models_when_the_configured_ones_are_down(monkeypatch):
    """Gemini overloaded (503) on its configured models and Groq's configured model retired (404): the chain goes on
    to the backups, and each name is tried once."""
    import asyncio
    from pydantic import BaseModel
    from app.core.config import settings
    from app.services import llm

    class DemoSchema(BaseModel):
        answer: str

    gemini_tried, groq_tried = [], []

    async def gemini_down(*, model, **kwargs):
        gemini_tried.append(model)
        return None

    async def groq(*, model=None, **kwargs):
        groq_tried.append(model)
        return DemoSchema(answer="from backup") if model == "qwen/qwen3.8-27b" else None

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake-key")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "fake-key")
    monkeypatch.setattr(settings, "GEMINI_RESEARCH_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr(settings, "GEMINI_TRIAGE_MODEL", "gemini-flash-lite-latest")
    monkeypatch.setattr(settings, "GROQ_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setattr(llm, "_call_gemini", gemini_down)
    monkeypatch.setattr(llm, "_call_groq", groq)

    res = asyncio.run(llm.generate_structured_json("hello", DemoSchema, system_instruction="t", use_research_model=True))
    assert res.answer == "from backup"
    assert gemini_tried == ["gemini-3.8-flash", "gemini-flash-lite-latest", "gemini-flash-latest"]
    assert groq_tried == ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "qwen/qwen3.8-27b"]

def test_show_hn_with_arxiv_url_resolves_real_company_from_raw_context(client, monkeypatch):
    lead_resp = client.post(
        "/leads/",
        json={
            "title": "Show HN: Training a model to identify AI web content",
            "url": "https://news.ycombinator.com/item?id=99999",
            "source": "manual",
            "website_url": "https://arxiv.org/abs/2609.15369",
            "raw_context": "Hey HN! We are Vincent and Jochen from Sitefire (https://sitefire.ai).",
        },
    )
    assert lead_resp.status_code == 200
    lead_id = lead_resp.json()["id"]

    async def fake_fetch(session, url, **kwargs):
        assert "arxiv.org" not in url, "Must never scrape arxiv.org as company website"
        if "dns.google" in url:
            return json.dumps({"Status": 0, "Answer": [{"type": 15, "data": "10 mx.sitefire.ai."}]}).encode()
        if url.rstrip("/") == "https://sitefire.ai":
            return b"<html><body><h1>Sitefire</h1><p>Email jochen@sitefire.ai</p></body></html>"
        return None

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    resp = client.post(f"/leads/{lead_id}/research")
    assert resp.status_code == 200
    data = resp.json()
    assert data["lead"]["website_url"] == "https://sitefire.ai"
    assert data["lead"]["contact_email"] == "jochen@sitefire.ai"

def _mx_answer(*records, status=0):
    return json.dumps({"Status": status, "Answer": [{"type": 15, "data": r} for r in records]}).encode()


@pytest.mark.parametrize("google,cloudflare,expected,asked", [
    (_mx_answer("10 mx.acme.io."), None, True, ["dns.google"]),
    (None, _mx_answer("10 mx.acme.io."), True, ["dns.google", "cloudflare"]),           # Google down: Cloudflare answers
    (b"<html>503</html>", _mx_answer("10 mx.acme.io."), True, ["dns.google", "cloudflare"]),
    (_mx_answer(status=2), _mx_answer("5 mx.acme.io."), True, ["dns.google", "cloudflare"]),  # SERVFAIL is no answer
    (_mx_answer(status=3), _mx_answer("10 mx.acme.io."), False, ["dns.google"]),       # NXDOMAIN is an answer
    (_mx_answer("0 ."), None, False, ["dns.google"]),                                   # RFC 7505 null MX
    (_mx_answer(), None, False, ["dns.google"]),                                        # no MX at all
    (None, None, False, ["dns.google", "cloudflare"]),                                 # both down: refuse
])
def test_mx_check_falls_back_to_a_second_resolver_only_when_the_first_gives_no_answer(monkeypatch, google, cloudflare, expected, asked):
    import asyncio
    from app.services import enrichment

    calls = []

    async def fake_fetch(session, url, **kwargs):
        calls.append((url, kwargs.get("params"), kwargs.get("headers")))
        return google if "dns.google" in url else cloudflare

    monkeypatch.setattr(enrichment, "fetch_with_safe_redirects", fake_fetch)
    assert asyncio.run(enrichment.check_domain_mx(None, "Acme.io")) is expected
    assert [("dns.google" if "dns.google" in u else "cloudflare") for u, _, _ in calls] == asked
    assert all(params == {"name": "acme.io", "type": "MX"} for _, params, _ in calls)
    if len(calls) > 1:
        assert calls[1][2] == {"Accept": "application/dns-json"}


@pytest.mark.parametrize("bad", ["x.com&type=A", "acme.io/../x", "a b.io", "localhost", "1.2.3.4", "-acme.io", "", "acme"])
def test_mx_check_never_puts_an_odd_domain_in_a_query(monkeypatch, bad):
    import asyncio
    from app.services import enrichment

    async def fake_fetch(session, url, **kwargs):
        raise AssertionError("no lookup for an odd domain")

    monkeypatch.setattr(enrichment, "fetch_with_safe_redirects", fake_fetch)
    assert asyncio.run(enrichment.check_domain_mx(None, bad)) is False


@pytest.mark.parametrize("html,found", [
    ('<video src="/hero.mp4">', True),
    ('<script>player.load("https://cdn.site.io/clips/demo.webm")</script>', True),
    ('<meta property="og:video" content="https://x.io/a.mp4">', True),
    ('<source src="https://customer-1.cloudflarestream.com/abc/default.mp4">', True),
    ('<link rel="manifest" href="/site.webmanifest">', False),
    ('<img src="/hero.png">', False),
])
def test_a_product_video_is_seen_however_the_page_loads_it(html, found):
    from app.services.enrichment import VIDEO_RE
    assert bool(VIDEO_RE.search(html)) is found


def test_a_gap_about_a_missing_video_is_dropped_when_the_page_has_one():
    from app.services.enrichment import MISSING_VIDEO_GAP_RE
    assert MISSING_VIDEO_GAP_RE.search("Lack of a prominent hero product video showing agents")
    assert MISSING_VIDEO_GAP_RE.search("No product demo or hero video explaining polls")
    assert not MISSING_VIDEO_GAP_RE.search("No public changelog link on homepage")


@pytest.mark.parametrize("address,placeholder", [
    ("jane@acme.io", True), ("user@company.com", True), ("maria@acme.example", True), ("john.doe@startup.io", True),
    ("hello@example.org", True), ("founders@alterauth.com", False), ("vincent.voyer@gmail.com", False),
    ("support@eventsend.io", False),
])
def test_sample_addresses_from_mockups_are_not_contacts(address, placeholder):
    from app.core.filters import is_placeholder_email
    from app.services.enrichment import _rank_emails
    assert is_placeholder_email(address) is placeholder
    ranked = [e["email"] for e in _rank_emails([(address, "website")], "eventsend.io")]
    assert (ranked == []) is placeholder


def test_an_address_on_the_companys_own_domain_is_kept_even_if_it_looks_like_a_sample():
    from app.services.enrichment import _rank_emails
    assert [e["email"] for e in _rank_emails([("jane@acme.io", "website")], "acme.io")] == ["jane@acme.io"]
