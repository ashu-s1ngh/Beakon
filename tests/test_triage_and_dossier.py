import json
from app.schemas.lead import LeadCreate


def test_enrichment_json_exposed_in_get_leads_and_patch_updates_pitch(client, monkeypatch):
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
            return b"<html><head><title>Acme AI</title></head><body><h1>Launch</h1></body></html>"
        return None

    monkeypatch.setattr("app.services.enrichment.fetch_with_safe_redirects", fake_fetch)
    res = client.post(f"/leads/{lead_id}/research")
    assert res.status_code == 200

    listed = client.get("/leads/").json()
    assert len(listed) == 1
    raw_enrichment = listed[0]["enrichment_json"]
    assert raw_enrichment is not None
    parsed = json.loads(raw_enrichment)
    assert parsed["company_summary"] == "Acme AI"
    assert "No hero product video detected" in parsed["detected_gaps"]
    assert parsed["outreach_pitch"]

    patch_resp = client.patch(
        f"/leads/{lead_id}",
        json={"outreach_pitch": "Custom edited pitch for Acme AI."},
    )
    assert patch_resp.status_code == 200
    updated_parsed = json.loads(patch_resp.json()["enrichment_json"])
    assert updated_parsed["outreach_pitch"] == "Custom edited pitch for Acme AI."
    assert updated_parsed["company_summary"] == "Acme AI"

    outreach_resp = client.post(
        f"/leads/{lead_id}/outreach",
        json={"step_number": 1, "channel": "email"},
    )
    assert outreach_resp.status_code == 200
    assert outreach_resp.json()["body"] == "Custom edited pitch for Acme AI."


def test_multi_source_discovery_triage_runs_once_for_all_sources(client, fake_github, monkeypatch):
    from app.services import triage as triage_svc
    from app.services.triage import BatchTriageResponse, TriagedLeadItem

    monkeypatch.setattr(triage_svc, "_last_triage_at", 0.0)

    class FakeProvider:
        def __init__(self, items):
            self._items = items

        async def fetch_leads(self, kw):
            return self._items

    providers = {
        "show_hn": FakeProvider([
            LeadCreate(
                title="Show HN: VideoTool",
                url="https://news.ycombinator.com/item?id=101",
                website_url="https://videotool.example.com",
                source="Show HN",
                author="founder1",
            )
        ]),
        "reddit": FakeProvider([
            LeadCreate(
                title="Reddit SaaS Rant",
                url="https://www.reddit.com/r/SaaS/comments/abc/rant/",
                source="Reddit",
                author="ranter",
            )
        ]),
    }

    monkeypatch.setattr("app.api.leads.get_provider", lambda src: providers[src])

    llm_calls = []

    async def fake_llm(prompt, schema, *, system_instruction, use_research_model=False, timeout=20.0):
        llm_calls.append(prompt)
        rows = client.get("/leads/").json()
        by_source = {r["source"]: r["id"] for r in rows}
        return BatchTriageResponse(
            items=[
                TriagedLeadItem(
                    id=by_source["Show HN"],
                    is_buyer_signal=True,
                    icp_fit=9,
                    company_name="VideoTool",
                    domain_hint="videotool.example.com",
                ),
                TriagedLeadItem(
                    id=by_source["Reddit"],
                    is_buyer_signal=False,
                    icp_fit=2,
                    company_name=None,
                    domain_hint=None,
                ),
            ]
        )

    monkeypatch.setattr(triage_svc, "generate_structured_json", fake_llm)

    r1 = client.post("/leads/sync?source=show_hn&keyword=saas&triage=false")
    r2 = client.post("/leads/sync?source=reddit&keyword=saas&triage=false")
    assert r1.status_code == 200 and len(r1.json()) == 1
    assert r2.status_code == 200 and len(r2.json()) == 1
    assert len(llm_calls) == 0

    resp = client.post("/leads/triage")
    assert resp.status_code == 200
    assert resp.json() == {"triaged": 2}
    assert len(llm_calls) == 1

    leads = {item["source"]: item for item in client.get("/leads/").json()}
    assert leads["Show HN"]["company_name"] == "VideoTool"
    assert any("AI fit: 9/10" in r for r in leads["Show HN"]["score_rationale"])
    assert any("AI triage: low buyer intent" in r for r in leads["Reddit"]["score_rationale"])