import pytest
from datetime import datetime, timedelta, timezone

from app.db.models import Lead, RadarConfig
from app.services.radar import apply_radar_scoring, calculate_radar_score
from app.services.scorer import ProgressionEngine, detect_intent_cues


def _make_lead(**overrides) -> Lead:
    defaults = {
        "title": "Acme SaaS launches new workflow",
        "url": "https://example.com/acme",
        "source": "Reddit",
        "author": "founder_jane",
        "tech_stack": ["b2b saas"],
        "comfort_score": 0,
        "confidence_tier": "medium_fit",
        "score_rationale": [],
        "created_at": datetime.now(timezone.utc),
    }
    defaults.update(overrides)
    return Lead(**defaults)


def _make_config(**overrides) -> RadarConfig:
    defaults = {
        "industry": "B2B SaaS, AI tools",
        "company_size": "2-50 employees",
        "offer": "Product videos & creative strategy",
        "target_location": "India",
        "weight_gap": 40,
        "weight_recency": 30,
        "weight_fit": 20,
        "weight_contact": 10,
    }
    defaults.update(overrides)
    return RadarConfig(**defaults)


def test_intent_phrases_boost_gap_score_and_rationale():
    cues = detect_intent_cues("Looking for an agency to build product videos", "Reddit", ["reddit"])
    assert "Intent phrase: looking for" in cues

    cfg = _make_config(weight_gap=100, weight_recency=0, weight_fit=0, weight_contact=0)
    engine = ProgressionEngine()

    high_intent = _make_lead(title="Looking for product video help", tech_stack=["needs_demo"])
    low_intent = _make_lead(title="Weekly engineering update", tech_stack=["misc"])

    high_score, high_rat = calculate_radar_score(high_intent, cfg, engine)
    low_score, _ = calculate_radar_score(low_intent, cfg, engine)

    assert high_score > low_score
    assert any("Intent phrase: looking for" in r for r in high_rat)
    assert any("Demo/content gap" in r for r in high_rat)


def test_slider_weights_shift_rankings_and_handle_zero_sum():
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    engine = ProgressionEngine()

    # Recency is judged by when the signal was posted (`published_at`), not when it was stored (`created_at`).
    fresh_unverified = _make_lead(
        title="New launch",
        raw_context="A B2B SaaS for invoices",
        published_at=now - timedelta(hours=6),
        contact_email=None,
        mx_verified=False,
    )
    old_verified = _make_lead(
        title="Old post",
        raw_context="A B2B SaaS for invoices",
        published_at=now - timedelta(days=14),
        contact_email="hi@acme.com",
        mx_verified=True,
    )

    recency_heavy = _make_config(weight_gap=0, weight_recency=100, weight_fit=0, weight_contact=0)
    contact_heavy = _make_config(weight_gap=0, weight_recency=0, weight_fit=0, weight_contact=100)

    s_fresh_rec, _ = calculate_radar_score(fresh_unverified, recency_heavy, engine, now=now)
    s_old_rec, _ = calculate_radar_score(old_verified, recency_heavy, engine, now=now)
    assert s_fresh_rec > s_old_rec

    s_fresh_con, _ = calculate_radar_score(fresh_unverified, contact_heavy, engine, now=now)
    s_old_con, _ = calculate_radar_score(old_verified, contact_heavy, engine, now=now)
    assert s_old_con > s_fresh_con

    # Zero-sum weights must not raise ZeroDivisionError
    zero_cfg = _make_config(weight_gap=0, weight_recency=0, weight_fit=0, weight_contact=0)
    zero_score, zero_rat = calculate_radar_score(old_verified, zero_cfg, engine, now=now)
    assert 0 <= zero_score <= 100
    assert zero_rat[0].startswith("Radar score:")


def test_apply_radar_scoring_sets_comfort_score_and_confidence_tier():
    cfg = _make_config()
    engine = ProgressionEngine()

    strong = _make_lead(
        title="Looking for product videos for B2B SaaS in Bengaluru",
        tech_stack=["b2b saas", "needs_demo", "launch"],
        contact_email="founder@acme.in",
        mx_verified=True,
    )
    weak = _make_lead(
        title="Random note",
        author="Unknown",
        tech_stack=[],
        created_at=datetime.now(timezone.utc) - timedelta(days=30),
    )

    apply_radar_scoring([strong, weak], cfg, engine)

    assert strong.confidence_tier == "high_fit"
    assert strong.comfort_score >= 4
    assert len(strong.score_rationale) <= 8
    assert weak.confidence_tier == "low_fit"
    assert weak.comfort_score <= 2

@pytest.mark.parametrize("title,expected", [
    ("Show HN: My coding agents launch from tasks", ["agents"]),
    ("An AI agent for Shopify stores", ["agents", "ai", "ecommerce"]),
    ("Open-source router for LLM traces, in Rust", ["ai", "open_source"]),
    ("Automate your Zapier workflows with an SDK", ["automation", "devtools"]),
    ("A good gopher tool, maintained and caring", []),               # no "go", "ai" or "api" inside words
    ("Rapid prototyping, paid upfront", []),                         # "api" inside "rapid", "ai" inside "paid"
    ("MCP server for video editing", ["mcp", "video"]),
])
def test_title_tags_are_whole_words_only(title, expected):
    from app.services.scorer import extract_skill_tags

    assert extract_skill_tags(title, []) == expected


def test_title_tags_keep_the_existing_ones_first_and_cap_the_total():
    from app.services.scorer import extract_skill_tags

    assert extract_skill_tags("AI agent SaaS", ["saas", "show_hn"]) == ["saas", "show_hn", "agents", "ai"]
    assert len(extract_skill_tags("AI agent automation MCP SDK video", [f"t{i}" for i in range(19)])) == 20


def test_a_stored_lead_carries_its_title_tags(client):
    resp = client.post("/leads/", json={"title": "Show HN: AI agents that automate onboarding", "url": "https://agentco.io/x",
                                        "source": "manual", "tech_stack": ["show_hn"]})
    assert resp.status_code == 200
    assert resp.json()["tech_stack"][:1] == ["show_hn"] and {"agents", "ai", "automation"} <= set(resp.json()["tech_stack"])


RADAR = {"industry": "B2B SaaS, AI tools", "offer": "Launch videos", "company_size": "2-50 employees", "target_location": "India"}


def test_saving_the_icp_asks_an_ai_for_search_phrases_and_scans_use_them_first(client, monkeypatch):
    from app.services import icp
    from app.services.icp import IcpKeywords
    from app.services.radar import build_radar_search_keywords

    asked = []

    async def fake_llm(prompt, schema, **kw):
        asked.append(prompt)
        return IcpKeywords(keywords=["AI Agent", "developer tool", "drop table; --", "a b c d e", "ai agent", "launch video"])

    monkeypatch.setattr(icp, "generate_structured_json", fake_llm)
    saved = client.put("/leads/radar", json=RADAR).json()
    assert saved["expanded_keywords"] == ["ai agent", "developer tool", "launch video"]
    assert "Launch videos" in asked[0]

    class Cfg:
        industry = "B2B SaaS, AI tools"
        expanded_keywords = saved["expanded_keywords"]
    assert build_radar_search_keywords(Cfg()) == ["ai agent", "developer tool", "launch video"]

    client.put("/leads/radar", json={**RADAR, "weight_gap": 50})   # nothing about the customer changed
    assert len(asked) == 1


def test_a_failed_expansion_keeps_the_literal_terms(client, monkeypatch):
    from app.services import icp
    from app.services.radar import build_radar_search_keywords

    async def boom(*a, **kw):
        raise TimeoutError

    monkeypatch.setattr(icp, "generate_structured_json", boom)
    saved = client.put("/leads/radar", json=RADAR).json()
    assert saved["expanded_keywords"] == []

    class Cfg:
        industry = "B2B SaaS, AI tools"
        expanded_keywords = None
    assert build_radar_search_keywords(Cfg()) == ["b2b saas", "ai tools"]
