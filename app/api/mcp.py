"""Beakon as a connector for Claude (Claude Duet, claude.ai, Claude Code): a remote MCP server at /mcp.

Off unless MCP_ACCESS_KEY is set. A caller sends that key as "Authorization: Bearer <key>"; it is a key of its own,
so Claude can be cut off without changing the dashboard's. Each tool is one call to Beakon's own routes, made
inside the app with the dashboard's rights, so every rule those routes keep (validation, the daily send cap, the
opt-out list, the mailbox check, the repeat-send guards) holds for Claude too. Sending is marked destructive, so
Claude asks the owner before each send.

Plain JSON-RPC over one POST, as MCP's Streamable HTTP transport allows: no sessions, no event stream."""

import hmac
import json
import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from app.core.config import settings

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_REQUEST_BYTES = 256 * 1024
MAX_TOOL_TEXT = 60_000
LEAD_FIELDS = (
    "id", "title", "company_name", "source", "status", "radar_score", "website_url", "url", "contact_email",
    "email_status", "contact_social_url", "next_follow_up_at", "created_at", "tech_stack", "score_rationale", "notes", "added_details", "news",
)
CHANNELS = ["email", "linkedin", "x_dm", "instagram", "whatsapp", "phone", "in_person", "other"]
STATUSES = ["new", "qualified", "contacted", "replied", "booked", "proposal", "won", "lost", "archived"]
SOURCES = [
    "creative_jobs", "hn_freelance", "reddit", "launch_hn", "yc_directory", "vc_funding", "show_hn", "product_hunt",
    "github_launches", "hn_hiring", "youtube", "github",
]

INSTRUCTIONS = (
    "Beakon finds startups that just launched, raised or are hiring, researches them, and sends outreach for "
    "the owner's agency. Typical loop: find_leads or scan_for_leads (or add_lead for one you found yourself), research_lead, write a short email with "
    "draft_email, check_inbox, then send_email once the owner approves. Log replies you see in the owner's mail with "
    "log_reply, and contact made elsewhere (LinkedIn, X) with log_contact. Asked to find new leads on the web, call "
    "plan_lead_search first: it holds what the owner sells, to whom, and the rules of the search. Never say in a message where a lead was "
    "found. get_sender_profile gives the owner's name, signature and outreach style."
)


def _int(n: int = 1, maximum: int = 10_000_000) -> dict:
    return {"type": "integer", "minimum": n, "maximum": maximum}


# One lead as add_lead and add_leads_bulk take it. The route behind them (app/api/added.py) checks every value.
ADD_LEAD_FIELDS: dict[str, dict] = {
    "company_name": {"type": "string", "maxLength": 255},
    "website_url": {"type": "string", "maxLength": 512},
    "contact_email": {"type": "string", "maxLength": 255},
    "contact_social_url": {"type": "string", "maxLength": 512, "description": "A person's or the company's profile: LinkedIn, X, Instagram."},
    "contact_name": {"type": "string", "maxLength": 120},
    "contact_role": {"type": "string", "maxLength": 120},
    "signal_type": {"type": "string", "enum": ["funding", "launch", "hiring", "accelerator", "press", "other"]},
    "signal_summary": {"type": "string", "maxLength": 500, "description": "What happened and what they make, in one sentence, without the company's name: 'raised $4M seed for its B2B invoicing app'. The score matches these words with the owner's ideal customer."},
    "signal_date": {"type": "string", "maxLength": 40, "description": "When it happened, YYYY-MM-DD. A dated signal scores as fresh or old; an undated one in between."},
    "source_url": {"type": "string", "maxLength": 512, "description": "The page you read it on."},
    "source": {"type": "string", "maxLength": 64, "description": "Where leads like this come from. Left out: Manual research."},
    "country": {"type": "string", "maxLength": 120},
    "city": {"type": "string", "maxLength": 120},
    "gap": {"type": "string", "maxLength": 500, "description": "What they lack that the owner could make for them."},
    "pitch_opener": {"type": "string", "maxLength": 1000, "description": "A first line for the email. Never says where the lead was found."},
    "dm_drafts": {"type": "array", "maxItems": 5, "description": "Messages for the owner to send themselves. Only stored.", "items": {
        "type": "object", "additionalProperties": False, "required": ["channel", "text"], "properties": {
            "channel": {"type": "string", "enum": CHANNELS}, "text": {"type": "string", "maxLength": 2000},
        }}},
    "notes": {"type": "string", "maxLength": 2000},
    "status": {"type": "string", "enum": STATUSES},
    "tags": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 50}, "description": (
        "needs_film, needs_web or needs_software for work they need, no_video when their homepage has none, "
        "paid_request only when they are asking to pay for it now. These raise the score, so only when you saw it.")},
    "research": {"type": "boolean", "description": "true also queues research_lead for it: find people, emails and gaps in the background."},
    "merge": {"type": "boolean", "description": "true fills the empty fields of a lead already stored and appends notes and DM drafts."},
}
ADD_LEAD_SCHEMA: dict = {"type": "object", "additionalProperties": False, "required": ["company_name"], "properties": ADD_LEAD_FIELDS}


BUSINESS_FIELDS: dict[str, dict] = {
    "business_name": {"type": "string", "maxLength": 120},
    "website_url": {"type": "string", "maxLength": 512},
    "what_we_sell": {"type": "string", "maxLength": 800, "description": "The services or products, and roughly what they cost."},
    "who_we_help": {"type": "string", "maxLength": 800, "description": "The kinds of company that buy, by trade, size and stage."},
    "why_they_buy": {"type": "string", "maxLength": 800, "description": "What happens at a company that makes it need this now."},
    "proof": {"type": "string", "maxLength": 800, "description": "Real past work and results. Never invented."},
    "avoid": {"type": "string", "maxLength": 400, "description": "Companies or work the owner doesn't want."},
    "places": {"type": "string", "maxLength": 200, "description": "Countries or cities to look in."},
}


TOOLS: list[dict] = [
    {
        "name": "find_leads",
        "description": "List leads, newest first, narrowed by stage, source, lowest score or words in the title or company.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
            "status": {"type": "string", "enum": STATUSES},
            "source": {"type": "string", "maxLength": 64},
            "min_score": _int(0, 100),
            "search": {"type": "string", "minLength": 2, "maxLength": 80},
            "limit": _int(1, 100),
        }},
        "annotations": {"title": "Find leads", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "get_lead",
        "description": "One lead in full: research results (summary, people, emails, gaps), the pitch, and every message so far.",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["lead_id"],
                        "properties": {"lead_id": _int()}},
        "annotations": {"title": "Get lead", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "research_lead",
        "description": "Read the lead's website and public profiles: finds the decision makers, emails, gaps, and writes a pitch. Takes up to a minute.",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["lead_id"],
                        "properties": {"lead_id": _int()}},
        "annotations": {"title": "Research lead", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "plan_lead_search",
        "description": (
            "Call this before searching the web for new leads. Gives what the owner's business sells, whom it helps, why "
            "they buy, what to avoid, the steps of a good search and its rules. You then search with your own web search "
            "and save what you find with add_lead or add_leads_bulk."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
        "annotations": {"title": "Plan a lead search", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "save_business_profile",
        "description": (
            "Store what the owner's business sells and to whom. Read their website and ask them first, show them the text, "
            "and save it once they agree. Only the fields you send change."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": BUSINESS_FIELDS},
        "annotations": {"title": "Save business profile", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "scan_for_leads",
        "description": (
            "Search one source for new leads matching the saved ideal customer. People asking to pay for work now: "
            "creative_jobs (remote contract posts for video, design and web), hn_freelance, reddit. Funded companies: "
            "yc_directory, launch_hn, vc_funding. New products: show_hn, product_hunt, github_launches. Also: hn_hiring, "
            "youtube, and github (issues, rarely a buyer). The tag paid_request marks a paid request, and pitch_film, "
            "pitch_web or pitch_software the service to offer first."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["source"],
                        "properties": {"source": {"type": "string", "enum": SOURCES}}},
        "annotations": {"title": "Scan for leads", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "add_lead",
        "description": (
            "Add a lead you found yourself. Needs company_name and one of website_url, contact_email or contact_social_url. "
            "Dedupes by domain, email, social link and name: if it is already stored you get that lead back with matched_on, "
            "unchanged unless merge is true. Nothing is sent."
        ),
        "inputSchema": ADD_LEAD_SCHEMA,
        "annotations": {"title": "Add lead", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "add_leads_bulk",
        "description": (
            "Add up to 50 leads you found yourself, each with the fields of add_lead. Dedupes by domain, email, social link and "
            "name, also within the list. One result per lead, in order; a lead that can't be read is reported and the rest are "
            "stored. Keep one call under 60 KB. Nothing is sent."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["leads"], "properties": {
            "leads": {"type": "array", "minItems": 1, "maxItems": 50, "items": ADD_LEAD_SCHEMA},
        }},
        "annotations": {"title": "Add leads in bulk", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "outreach_due",
        "description": (
            "Drafts waiting to be sent, by planned date, undated ones last. when=today gives only those planned for today or "
            "earlier, each with its exact final text and what would stop it. A long list comes in parts: ask again with next_offset."
        ),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
            "when": {"type": "string", "enum": ["all", "today"]},
            "offset": _int(0),
        }},
        "annotations": {"title": "Outreach due", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "draft_email",
        "description": "Save an email to a lead as a draft (nothing is sent). step_number 1 is the first email, 2 to 4 are follow-ups, which go out as replies in the same thread. An older draft of the same step is kept as replaced and can't be sent; its planned date moves to the new one unless you give another. The postal address US law asks for comes from the owner's settings and is added when it is sent.",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["lead_id", "subject", "body"], "properties": {
            "lead_id": _int(),
            "step_number": _int(1, 4),
            "subject": {"type": "string", "minLength": 1, "maxLength": 255},
            "body": {"type": "string", "minLength": 1, "maxLength": 2000},
            "planned_at": {"type": "string", "maxLength": 40, "description": "When the owner wants to send it, in India time: 2026-12-28T10:30. Beakon never sends it by itself."},
        }},
        "annotations": {"title": "Draft email", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "update_draft",
        "description": "Change the subject, text or planned date of a waiting draft. Only what you give changes. An email that was sent can't be edited.",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["outreach_id"], "properties": {
            "outreach_id": _int(),
            "subject": {"type": "string", "minLength": 1, "maxLength": 255},
            "body": {"type": "string", "minLength": 1, "maxLength": 2000},
            "planned_at": {"type": "string", "maxLength": 40, "description": "When the owner wants to send it, in India time: 2026-12-28T10:30. Beakon never sends it by itself. Empty text takes the date away."},
        }},
        "annotations": {"title": "Update draft", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "delete_draft",
        "description": "Delete a draft that hasn't been sent.",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["outreach_id"],
                        "properties": {"outreach_id": _int()}},
        "annotations": {"title": "Delete draft", "readOnlyHint": False, "destructiveHint": True, "openWorldHint": False},
    },
    {
        "name": "check_inbox",
        "description": "Check that the lead's email address exists before sending (bounce, shared inbox, catch-all).",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["lead_id"],
                        "properties": {"lead_id": _int()}},
        "annotations": {"title": "Check inbox", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "send_email",
        "description": "Send a draft from the owner's Gmail. Ask the owner first. from_email picks one of the owner's send-as addresses (see get_sender_profile); left out, a follow-up keeps the first email's address and a first email uses the owner's default one.",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["outreach_id"], "properties": {
            "outreach_id": _int(),
            "from_email": {"type": "string", "maxLength": 254},
        }},
        "annotations": {"title": "Send email", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True},
    },
    {
        "name": "update_lead",
        "description": "Change a lead's stage, contact email, profile link, country, notes or estimated deal value.",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["lead_id"], "properties": {
            "lead_id": _int(),
            "status": {"type": "string", "enum": STATUSES},
            "contact_email": {"type": "string", "maxLength": 255},
            "contact_social_url": {"type": "string", "maxLength": 512},
            "country": {"type": "string", "maxLength": 120, "description": "Where the company is. Emails to US companies carry the owner's postal address."},
            "notes": {"type": "string", "maxLength": 5000},
            "estimated_value": _int(0),
        }},
        "annotations": {"title": "Update lead", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "log_contact",
        "description": "Record contact the owner made outside Beakon (a LinkedIn or X message, a call, an email from their own inbox). Nothing is sent. "
                       "An email closes the lead's waiting draft of that step, so it can't go out twice. If it is recorded already, nothing is added (already_recorded).",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["lead_id", "channel"], "properties": {
            "lead_id": _int(),
            "channel": {"type": "string", "enum": CHANNELS},
            "contact_detail": {"type": "string", "maxLength": 255, "description": "The address, profile or number it went to."},
            "subject": {"type": "string", "maxLength": 255, "description": "The email's subject. Give it, with sent_at: that is how an email recorded before is recognised."},
            "sent_at": {"type": "string", "maxLength": 40, "description": "When it was sent, with its zone: 2026-12-26T21:30+05:30. Left out: now."},
            "step_number": _int(1, 4),
            "from_email": {"type": "string", "maxLength": 254, "description": "The owner's address it was sent from. A follow-up keeps it."},
            "note": {"type": "string", "maxLength": 2000},
            "follow_up_days": _int(0, 60),
        }},
        "annotations": {"title": "Log contact", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "log_reply",
        "description": "A lead answered: interested, booked a call, not interested, or asked to unsubscribe (which blocks their address for good).",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["lead_id", "outcome"], "properties": {
            "lead_id": _int(),
            "outcome": {"type": "string", "enum": ["interested", "booked", "not_interested", "unsubscribe"]},
            "note": {"type": "string", "maxLength": 5000},
        }},
        "annotations": {"title": "Log reply", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "log_bounce",
        "description": "An email came back undelivered. Marks that message as bounced and blocks its address. outreach_id is the message's id in get_lead.",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["outreach_id"],
                        "properties": {"outreach_id": _int()}},
        "annotations": {"title": "Log bounce", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "block_email",
        "description": "Never email this address again (an opt-out that came in some other way).",
        "inputSchema": {"type": "object", "additionalProperties": False, "required": ["email"], "properties": {
            "email": {"type": "string", "maxLength": 254},
            "reason": {"type": "string", "maxLength": 200},
        }},
        "annotations": {"title": "Block email", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    {
        "name": "pipeline_stats",
        "description": "Leads found this month, reply and booked rates by source and by channel, sent, bounced, replied, booked and won per day and in total, and how sending is set up.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
        "annotations": {"title": "Pipeline stats", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "get_sender_profile",
        "description": "The owner's name, title, signature, portfolio, From addresses and pitch length: what every email is signed with.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
        "annotations": {"title": "Sender profile", "readOnlyHint": True, "openWorldHint": False},
    },
]
TOOL_NAMES = {tool["name"] for tool in TOOLS}


class ToolInputError(ValueError):
    pass


def _check_args(name: str, args: dict) -> dict:
    """The schema above, enforced: known keys only, right types and ranges. The routes check the rest."""
    schema = next(tool["inputSchema"] for tool in TOOLS if tool["name"] == name)
    props = schema.get("properties", {})
    if not isinstance(args, dict):
        raise ToolInputError("arguments must be an object")
    for key in schema.get("required", []):
        if key not in args or args[key] in (None, ""):
            raise ToolInputError(f"{key} is required")
    clean: dict = {}
    for key, value in args.items():
        spec = props.get(key)
        if spec is None:
            raise ToolInputError(f"unknown argument: {key}")
        if value is None:
            continue
        if spec["type"] == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ToolInputError(f"{key} must be a whole number")
            if not spec["minimum"] <= value <= spec["maximum"]:
                raise ToolInputError(f"{key} must be between {spec['minimum']} and {spec['maximum']}")
        elif spec["type"] == "boolean":
            if not isinstance(value, bool):
                raise ToolInputError(f"{key} must be true or false")
        elif spec["type"] == "array":
            kind = dict if spec["items"]["type"] == "object" else str
            if not isinstance(value, list) or not all(isinstance(item, kind) for item in value):
                raise ToolInputError(f"{key} must be a list of {'objects' if kind is dict else 'texts'}")
            if not spec.get("minItems", 0) <= len(value) <= spec["maxItems"]:
                raise ToolInputError(f"{key} takes {spec.get('minItems', 0)} to {spec['maxItems']} items")
        else:
            if not isinstance(value, str):
                raise ToolInputError(f"{key} must be text")
            if len(value) > spec.get("maxLength", 200) or len(value) < spec.get("minLength", 0):
                raise ToolInputError(f"{key} is too long or too short")
            if "enum" in spec and value not in spec["enum"]:
                raise ToolInputError(f"{key} must be one of: {', '.join(spec['enum'])}")
        clean[key] = value
    return clean


async def _call_app(request: Request, method: str, path: str, query: dict | None = None, body: dict | None = None) -> tuple[int, object]:
    """One request to Beakon's own routes, inside this process, with the dashboard's key."""
    from app.main import app  # the app object exists only once main has imported this module

    raw = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = [(b"host", (request.headers.get("host") or "localhost").encode("latin-1"))]
    key = settings.API_WRITE_KEY.get_secret_value().strip()
    if key:
        headers.append((b"authorization", f"Bearer {key}".encode("latin-1")))
    if body is not None:
        headers += [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode())]
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "https",
        "path": path, "raw_path": path.encode(), "root_path": "",
        "query_string": urlencode({k: v for k, v in (query or {}).items() if v is not None}).encode(),
        "headers": headers, "client": ("mcp", 0), "server": ("localhost", 443),
    }
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": raw, "more_body": False}

    status = 500
    chunks: list[bytes] = []

    async def send(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    data = b"".join(chunks)
    try:
        return status, json.loads(data) if data else None
    except ValueError:
        return status, data.decode("utf-8", errors="replace")[:500]


def _slim(lead: dict) -> dict:
    return {key: lead.get(key) for key in LEAD_FIELDS if key in lead}


def _part(drafts: list[dict], offset: int) -> dict:
    """As many whole drafts as fit in one answer: a cut text could be taken for the full one."""
    kept, size = [], 0
    for draft in drafts[offset:]:
        size += len(json.dumps(draft, ensure_ascii=False)) + 2
        if kept and size > MAX_TOOL_TEXT - 1000:
            break
        kept.append(draft)
    end = offset + len(kept)
    return {"total": len(drafts), "drafts": kept, "next_offset": end if end < len(drafts) else None}


def _added_row(row: dict) -> dict:
    """One line of a bulk answer: fifty full leads would not fit in one reply."""
    lead = row.pop("lead", None) or {}
    row |= {"lead_id": lead.get("id"), "company_name": lead.get("company_name"), "status": lead.get("status"), "radar_score": lead.get("radar_score")}
    return {key: value for key, value in row.items() if value not in (None, [], False)}


async def _run_tool(request: Request, name: str, args: dict) -> tuple[bool, object]:
    """(ok, result) for one tool call."""
    a = _check_args(name, args)
    call = lambda *x, **k: _call_app(request, *x, **k)  # noqa: E731

    if name == "find_leads":
        status, data = await call("GET", "/leads/", {
            "status": a.get("status"), "source": a.get("source"), "min_score": a.get("min_score"),
            "q": a.get("search"), "limit": a.get("limit", 25),
        })
        return status == 200, [_slim(x) for x in data] if status == 200 else data
    if name == "get_lead":
        lead_id = a["lead_id"]
        status, lead = await call("GET", f"/leads/{lead_id}")
        if status != 200 or not isinstance(lead, dict):
            return False, "No lead with that id." if status == 404 else lead
        enrichment = lead.get("enrichment_json")
        try:
            lead["enrichment"] = json.loads(enrichment) if enrichment else None
        except ValueError:
            lead["enrichment"] = None
        lead.pop("enrichment_json", None)
        _, lead["email_footer"] = await call("GET", f"/leads/{lead_id}/email-footer")
        _, lead["messages"] = await call("GET", f"/leads/{lead_id}/outreach")
        return True, lead
    if name == "research_lead":
        status, data = await call("POST", f"/leads/{a['lead_id']}/research")
        return status == 200, data
    if name == "plan_lead_search":
        status, data = await call("GET", "/business-profile/search-plan")
        return status == 200, data
    if name == "save_business_profile":
        if not a:
            raise ToolInputError("nothing to change")
        status, data = await call("PATCH", "/business-profile", body=a)
        return status == 200, data
    if name == "scan_for_leads":
        status, data = await call("POST", "/leads/sync", {"keyword": "radar", "source": a["source"], "triage": "true"})
        return status == 200, ({"new_leads": [_slim(x) for x in data]} if status == 200 else data)
    if name == "add_lead":
        status, data = await call("POST", "/api/leads", body=a)
        return status == 200, {**data, "lead": _slim(data["lead"])} if status == 200 else data
    if name == "add_leads_bulk":
        status, data = await call("POST", "/api/leads/bulk", body={"leads": a["leads"]})
        return status == 200, [_added_row(row) for row in data] if status == 200 else data
    if name == "outreach_due":
        today = a.get("when") == "today"
        status, data = await call("GET", "/outreach/today" if today else "/outreach/due")
        if status != 200:
            return False, data
        about = {key: data[key] for key in ("day", "sent_today", "daily_cap")} if today else {}
        return True, {**about, **_part(data["emails"] if today else data, a.get("offset", 0))}
    if name == "draft_email":
        status, data = await call("POST", f"/leads/{a['lead_id']}/outreach", body={
            "step_number": a.get("step_number", 1), "channel": "email", "subject": a["subject"], "body": a["body"],
            **({"planned_at": a["planned_at"]} if "planned_at" in a else {}),
        })
        return status == 200, data
    if name == "update_draft":
        changes = {k: v for k, v in a.items() if k != "outreach_id"}
        if not changes:
            raise ToolInputError("nothing to change")
        status, data = await call("PATCH", f"/outreach/{a['outreach_id']}", body=changes)
        return status == 200, data
    if name == "log_bounce":
        status, data = await call("PATCH", f"/outreach/{a['outreach_id']}", body={"status": "bounced"})
        return status == 200, data
    if name == "delete_draft":
        status, data = await call("DELETE", f"/outreach/{a['outreach_id']}")
        return status == 204, data or "Deleted."
    if name == "check_inbox":
        status, data = await call("POST", f"/outreach/email-check/{a['lead_id']}", body={})
        return status == 200, data
    if name == "send_email":
        body = {"provider": "auto"}
        if a.get("from_email"):
            body["from_email"] = a["from_email"]
        status, data = await call("POST", f"/outreach/{a['outreach_id']}/send", body=body)
        return status == 200, data
    if name == "update_lead":
        changes = {k: v for k, v in a.items() if k != "lead_id"}
        if not changes:
            raise ToolInputError("nothing to change")
        status, data = await call("PATCH", f"/leads/{a['lead_id']}", body=changes)
        return status == 200, _slim(data) if status == 200 else data
    if name == "log_contact":
        body = {k: v for k, v in a.items() if k != "lead_id"}
        status, data = await call("POST", f"/leads/{a['lead_id']}/touches", body=body)
        return status == 200, data
    if name == "log_reply":
        status, data = await call("POST", f"/leads/{a['lead_id']}/reply", body={k: v for k, v in a.items() if k != "lead_id"})
        return status == 200, data
    if name == "block_email":
        status, data = await call("POST", "/outreach/suppressions", body={"email": a["email"], "reason": a.get("reason") or "Blocked via Claude"})
        return status == 200, data
    if name == "pipeline_stats":
        _, usage = await call("GET", "/leads/usage")
        _, conversion = await call("GET", "/outreach/conversion")
        _, outcomes = await call("GET", "/outreach/status")
        _, providers = await call("GET", "/outreach/providers")
        return True, {"usage": usage, "conversion": conversion, "status": outcomes, "sending": providers}
    if name == "get_sender_profile":
        _, profile = await call("GET", "/outreach/profile")
        _, providers = await call("GET", "/outreach/providers")
        senders = providers.get("senders", []) if isinstance(providers, dict) else []
        return True, {"profile": profile, "from_addresses": senders}
    raise ToolInputError("unknown tool")


def _result(id_, result: dict) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": id_, "result": result})


def _error(id_, code: int, message: str, status: int = 200) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}, status_code=status)


def _authorized(request: Request) -> bool:
    expected = settings.MCP_ACCESS_KEY.get_secret_value().strip()
    auth = request.headers.get("authorization", "")
    supplied = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    return bool(expected) and bool(supplied) and hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


@router.get("/mcp")
async def mcp_get():
    # No server-to-client stream: everything is answered on the POST.
    return Response(status_code=405, headers={"Allow": "POST"})


@router.post("/mcp")
async def mcp_post(request: Request):
    if not settings.MCP_ACCESS_KEY.get_secret_value().strip():
        return Response(status_code=404)
    origin = request.headers.get("origin")
    if origin and origin not in settings.CORS_ORIGINS:
        return Response(status_code=403)
    if not _authorized(request):
        return JSONResponse({"detail": "Unauthorized"}, status_code=401, headers={"WWW-Authenticate": "Bearer"})

    raw = await request.body()
    if len(raw) > MAX_REQUEST_BYTES:
        return _error(None, -32600, "Request too large", 413)
    try:
        message = json.loads(raw)
    except ValueError:
        return _error(None, -32700, "Parse error", 400)
    if isinstance(message, list):
        return _error(None, -32600, "Batches are not supported", 400)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _error(None, -32600, "Invalid request", 400)

    method = message["method"]
    if "id" not in message:  # a notification: nothing to answer
        return Response(status_code=202)
    id_ = message["id"]
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _error(id_, -32602, "params must be an object")

    if method == "initialize":
        asked = params.get("protocolVersion")
        return _result(id_, {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            # `name` stays from before the rename to Beakon: connected clients know the server by it.
            "serverInfo": {"name": "leadsense", "title": "Beakon", "version": "1.0"},
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return _result(id_, {})
    if method == "tools/list":
        return _result(id_, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if name not in TOOL_NAMES:
            return _error(id_, -32602, "Unknown tool")
        try:
            ok, data = await _run_tool(request, name, params.get("arguments") or {})
        except ToolInputError as err:
            ok, data = False, str(err)
        except Exception as exc:
            logger.warning("MCP tool %s failed: %s", name, type(exc).__name__)
            ok, data = False, f"Beakon hit an error ({type(exc).__name__})."
        text = data if isinstance(data, str) else json.dumps(data, default=str, ensure_ascii=False)
        if len(text) > MAX_TOOL_TEXT:
            text = text[:MAX_TOOL_TEXT] + " ...(cut)"
        return _result(id_, {"content": [{"type": "text", "text": text}], "isError": not ok})
    return _error(id_, -32601, "Method not found")
