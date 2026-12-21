"""LeadSense as a Claude connector (app/api/mcp.py): off without a key, its own key, and every tool going through
the app's own routes and their rules."""

import pytest
from pydantic import SecretStr

from app.core.config import settings
from app.services.mailer import SendResult

KEY = "k" * 40


@pytest.fixture
def mcp(client, monkeypatch):
    monkeypatch.setattr(settings, "MCP_ACCESS_KEY", SecretStr(KEY))

    def rpc(method, params=None, id_=1, key=KEY, **headers):
        body = {"jsonrpc": "2.0", "method": method}
        if id_ is not None:
            body["id"] = id_
        if params is not None:
            body["params"] = params
        return client.post("/mcp", json=body, headers={"Authorization": f"Bearer {key}", **headers})

    def tool(name, **args):
        resp = rpc("tools/call", {"name": name, "arguments": args})
        assert resp.status_code == 200, resp.text
        return resp.json()["result"]

    rpc.tool = tool
    return rpc


def test_the_connector_is_off_without_a_key(client, monkeypatch):
    monkeypatch.setattr(settings, "MCP_ACCESS_KEY", SecretStr(""))
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 404


def test_a_wrong_or_missing_key_is_refused(mcp, client):
    assert mcp("ping", key="x" * 40).status_code == 401
    assert client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401


def test_a_browser_page_on_another_site_is_refused(mcp):
    assert mcp("ping", Origin="https://evil.example").status_code == 403


def test_handshake_and_tool_list(mcp):
    init = mcp("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}).json()
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert mcp("notifications/initialized", id_=None).status_code == 202
    tools = {t["name"]: t for t in mcp("tools/list").json()["result"]["tools"]}
    assert {"find_leads", "research_lead", "draft_email", "send_email", "log_reply", "log_contact"} <= set(tools)
    assert tools["send_email"]["annotations"]["destructiveHint"] is True
    assert tools["find_leads"]["annotations"]["readOnlyHint"] is True
    assert mcp("nope").json()["error"]["code"] == -32601


def test_bad_arguments_are_refused_before_anything_runs(mcp):
    assert mcp.tool("get_lead", lead_id="1; drop")["isError"]
    assert mcp.tool("find_leads", status="hacked")["isError"]
    assert mcp.tool("draft_email", lead_id=1, subject="x", body="y", extra=1)["isError"]
    assert mcp("tools/call", {"name": "rm_rf", "arguments": {}}).json()["error"]["code"] == -32602


def test_find_draft_and_send_go_through_the_apps_own_rules(mcp, client, monkeypatch):
    sent = []

    async def fake_send(*, to_email, **kw):
        sent.append(to_email)
        return SendResult(provider="gmail", message_id="m1", from_email="ashu@gmail.com")

    async def mx_ok(session, domain):
        return True

    monkeypatch.setattr("app.api.agency.send_outreach_email", fake_send)
    monkeypatch.setattr("app.api.agency.check_domain_mx", mx_ok)
    lead = client.post("/leads/", json={"title": "Nimbus launch", "url": "https://nimbus.io/x", "source": "manual"}).json()
    client.patch(f"/leads/{lead['id']}", json={"contact_email": "maya@nimbus.io"})

    found = mcp.tool("find_leads", search="nimbus")
    assert not found["isError"] and "maya@nimbus.io" in found["content"][0]["text"]
    draft = mcp.tool("draft_email", lead_id=lead["id"], subject="nimbus demo", body="Hi Maya")
    assert not draft["isError"]
    import json
    outreach_id = json.loads(draft["content"][0]["text"])["id"]
    assert not mcp.tool("send_email", outreach_id=outreach_id)["isError"]
    assert sent == ["maya@nimbus.io"]
    again = mcp.tool("send_email", outreach_id=outreach_id)           # the route's repeat-send rule holds
    assert again["isError"] and "already" in again["content"][0]["text"]

    blocked = mcp.tool("log_reply", lead_id=lead["id"], outcome="unsubscribe")
    assert not blocked["isError"]
    second = mcp.tool("draft_email", lead_id=lead["id"], step_number=2, subject="bump", body="Hi again")
    follow = json.loads(second["content"][0]["text"])["id"] if not second["isError"] else None
    if follow:
        assert mcp.tool("send_email", outreach_id=follow)["isError"]  # opted out: never sent
    assert sent == ["maya@nimbus.io"]

    lead_view = mcp.tool("get_lead", lead_id=lead["id"])
    assert not lead_view["isError"] and "messages" in lead_view["content"][0]["text"]
    assert not mcp.tool("pipeline_stats")["isError"]


@pytest.mark.parametrize("value,ok", [("", True), ("short", False), ("a" * 40, True), ("a b" * 20, False)])
def test_the_connector_key_must_be_long(value, ok):
    from app.core.config import Settings
    if ok:
        Settings(_env_file=None, MCP_ACCESS_KEY=value)
    else:
        with pytest.raises(Exception, match="MCP_ACCESS_KEY"):
            Settings(_env_file=None, MCP_ACCESS_KEY=value)
