"""Finding who runs a company and how to reach them, from the public pages of its own website.

Everything here is pure: it reads HTML and text that were already fetched (through the public-only session) and
returns plain data. Nothing here fetches, so nothing here can be pointed at a private address. Every input is
untrusted page content: sizes are capped before any regex runs, and patterns avoid nested repetition."""

import html as html_lib
import json
import re
from urllib.parse import urljoin, urlsplit

from app.core.filters import ASSET_EXTENSIONS, host_matches_company
from app.core.url_security import is_public_https_url

MAX_HTML_CHARS = 1_000_000
MAX_JSON_LD_BLOCKS = 8
MAX_JSON_LD_CHARS = 100_000
MAX_JSON_NODES = 300
MAX_PEOPLE = 6
MAX_DISCOVERED_PAGES = 4
NAME_MAX_LENGTH = 60
ROLE_MAX_LENGTH = 80

# ---------------------------------------------------------------------------------------------------------------
# Emails hidden from plain scrapers.

CFEMAIL_RE = re.compile(r"""data-cfemail=["']([0-9a-fA-F]{4,200})["']""")
CF_LINK_RE = re.compile(r"""/cdn-cgi/l/email-protection#([0-9a-fA-F]{4,200})""")
# "jane [at] acme [dot] com", "jane(at)acme(dot)com", "jane {at} acme {dot} co {dot} uk". Bracketed forms only:
# a bare " at " / " dot " matches ordinary sentences.
OBFUSCATED_EMAIL_RE = re.compile(
    r"\b([A-Za-z0-9._%+-]{1,64})\s{0,3}[\[\(\{]\s{0,2}at\s{0,2}[\]\)\}]\s{0,3}"
    r"([A-Za-z0-9-]{1,63}(?:\s{0,3}[\[\(\{]\s{0,2}dot\s{0,2}[\]\)\}]\s{0,3}[A-Za-z0-9-]{1,63}){1,4})",
    re.IGNORECASE,
)
DOT_TOKEN_RE = re.compile(r"\s{0,3}[\[\(\{]\s{0,2}dot\s{0,2}[\]\)\}]\s{0,3}", re.IGNORECASE)
PLAIN_EMAIL_RE = re.compile(r"^[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63}){1,4}$")


def decode_cfemail(hex_value: str) -> str | None:
    """Cloudflare's email obfuscation: the first byte is a key XORed into every following byte."""
    try:
        data = bytes.fromhex(hex_value)
    except ValueError:
        return None
    if len(data) < 2:
        return None
    key = data[0]
    try:
        decoded = bytes(b ^ key for b in data[1:]).decode("ascii").strip().lower()
    except UnicodeDecodeError:
        return None
    return decoded if PLAIN_EMAIL_RE.fullmatch(decoded) else None


def hidden_emails(html: str, text: str) -> list[str]:
    """Emails a page hides from plain scrapers: Cloudflare-protected ones and `[at]`/`[dot]` spellings."""
    html = (html or "")[:MAX_HTML_CHARS]
    found: list[str] = []
    for hex_value in CFEMAIL_RE.findall(html) + CF_LINK_RE.findall(html):
        email = decode_cfemail(hex_value)
        if email:
            found.append(email)
    for local, domain in OBFUSCATED_EMAIL_RE.findall((text or "")[:MAX_HTML_CHARS]):
        email = f"{local}@{DOT_TOKEN_RE.sub('.', domain)}".lower()
        if PLAIN_EMAIL_RE.fullmatch(email):
            found.append(email)
    return list(dict.fromkeys(found))


# ---------------------------------------------------------------------------------------------------------------
# Which pages of a site are worth reading for people and contacts.

PAGE_KEYWORDS: tuple[tuple[str, int], ...] = (
    ("team", 6), ("founder", 6), ("leadership", 6), ("people", 5), ("management", 5),
    ("about", 4), ("company", 3), ("story", 3), ("who-we-are", 4),
    ("contact", 4), ("impressum", 5), ("imprint", 5), ("legal-notice", 4),
)
PAGE_EXTENSIONS = (".html", ".htm", ".php", ".aspx")
ANCHOR_RE = re.compile(r"""<a\b[^>]{0,500}?\bhref=["']([^"'#\s]{1,300})["'][^>]{0,500}>(.{0,300}?)</a>""", re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]{0,2000}>")


def _same_site(host: str, site_host: str) -> bool:
    return host.removeprefix("www.") == site_host.removeprefix("www.")


def discover_pages(html: str, root: str, limit: int = MAX_DISCOVERED_PAGES) -> list[str]:
    """Links on the homepage to the site's own about/team/contact/legal pages, best first. Same site, HTTPS, public,
    no assets, no query; at most `limit`."""
    site_host = (urlsplit(root).hostname or "").lower()
    if not site_host:
        return []
    scored: dict[str, int] = {}
    for href, inner in ANCHOR_RE.findall((html or "")[:MAX_HTML_CHARS]):
        url = urljoin(root, href.strip())
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        path = (parts.path or "/").lower()
        if parts.scheme != "https" or not _same_site(host, site_host) or path in ("", "/"):
            continue
        last = path.rsplit("/", 1)[-1]
        if path.count("/") > 3 or any(path.endswith(ext) for ext in ASSET_EXTENSIONS):
            continue
        if "." in last and not last.endswith(PAGE_EXTENSIONS):
            continue
        label = f"{path} {TAG_RE.sub(' ', inner).lower()}"
        score = sum(weight for word, weight in PAGE_KEYWORDS if word in label)
        if score <= 0:
            continue
        clean = f"https://{parts.netloc}{parts.path}".rstrip("/")
        if not is_public_https_url(clean):
            continue
        scored[clean] = max(score, scored.get(clean, 0))
    ranked = sorted(scored, key=lambda u: (-scored[u], len(u)))
    return ranked[:limit]


# ---------------------------------------------------------------------------------------------------------------
# Structured data (schema.org JSON-LD) that sites publish for search engines.

JSON_LD_RE = re.compile(
    r"""<script\b[^>]{0,200}type=["']application/ld\+json["'][^>]{0,200}>(.{0,200000}?)</script>""",
    re.IGNORECASE | re.DOTALL,
)
PERSON_TYPES = frozenset({"person"})
ORG_TYPES = frozenset({"organization", "corporation", "localbusiness", "softwareapplication", "website", "brand"})


def _types(node: dict) -> set[str]:
    raw = node.get("@type")
    values = raw if isinstance(raw, list) else [raw]
    return {str(v).lower() for v in values if isinstance(v, str)}


def _strings(value: object) -> list[str]:
    values = value if isinstance(value, list) else [value]
    return [v.strip() for v in values if isinstance(v, str) and v.strip()][:20]


def _walk(value: object, out: list[dict], depth: int = 0) -> None:
    if depth > 6 or len(out) >= MAX_JSON_NODES:
        return
    if isinstance(value, list):
        for item in value[:50]:
            _walk(item, out, depth + 1)
    elif isinstance(value, dict):
        out.append(value)
        for key in ("@graph", "founder", "founders", "employee", "employees", "member", "members", "author"):
            if key in value:
                _walk(value[key], out, depth + 1)


def json_ld_facts(html: str) -> dict:
    """People, emails and profile links a page states in its JSON-LD."""
    nodes: list[dict] = []
    for block in JSON_LD_RE.findall((html or "")[:MAX_HTML_CHARS])[:MAX_JSON_LD_BLOCKS]:
        if len(block) > MAX_JSON_LD_CHARS:
            continue
        try:
            _walk(json.loads(block), nodes)
        except (ValueError, RecursionError):
            continue

    people: list[dict] = []
    emails: list[str] = []
    links: list[str] = []
    for node in nodes:
        types = _types(node)
        node_emails = [e.removeprefix("mailto:").lower() for e in _strings(node.get("email"))]
        emails.extend(e for e in node_emails if PLAIN_EMAIL_RE.fullmatch(e))
        same_as = [u for u in _strings(node.get("sameAs")) + _strings(node.get("url")) if u.startswith("https://")]
        if types & PERSON_TYPES:
            name = clean_name(_strings(node.get("name"))[0] if _strings(node.get("name")) else "")
            if name:
                role = (_strings(node.get("jobTitle")) or [""])[0][:ROLE_MAX_LENGTH]
                people.append({
                    "name": name,
                    "role": role or None,
                    "email": next((e for e in node_emails if PLAIN_EMAIL_RE.fullmatch(e)), None),
                    "links": same_as,
                    "source": "structured data",
                })
        elif types & ORG_TYPES:
            links.extend(same_as)
    return {"people": people, "emails": list(dict.fromkeys(emails)), "links": list(dict.fromkeys(links))}


# ---------------------------------------------------------------------------------------------------------------
# People named on team/about/legal pages.

ROLE_PATTERN = (
    r"(?i:co-?\s?founder(?:\s?(?:&|and|/|,)\s?(?:ceo|cto|coo|cpo|president))?"
    r"|founder(?:\s?(?:&|and|/|,)\s?(?:ceo|cto|coo|cpo|president))?"
    r"|chief\s[a-z]{2,20}\sofficer|ceo|cto|coo|cmo|cpo|cro"
    r"|president|managing\sdirector|general\smanager|owner"
    r"|head\sof\s[a-z]{3,20}|vp(?:\sof)?\s[a-z]{3,20}|vice\spresident(?:\sof)?\s[a-z]{3,20}"
    r"|director\sof\s[a-z]{3,20}|(?:marketing|growth|brand|content|creative)\sdirector)"
)
ROLE_RE = re.compile(rf"^\s?{ROLE_PATTERN}\b")
NAME_TOKEN = r"(?:[A-Z]')?[A-Z][^\W\d_]{1,20}"
NAME_PATTERN = rf"{NAME_TOKEN}(?:[ '-]{NAME_TOKEN}){{1,3}}"
NAME_THEN_ROLE_RE = re.compile(rf"\b({NAME_PATTERN})\s?[,\-|:\u2013\u2014]\s?({ROLE_PATTERN})\b")
FOUNDED_BY_RE = re.compile(rf"\b(?i:founded|started|created|co-founded)\s(?i:by)\s({NAME_PATTERN})(?:\s(?:and|&)\s({NAME_PATTERN}))?")
LEGAL_ROLE_RE = re.compile(
    rf"\b(Gesch\u00e4ftsf\u00fchrer(?:in)?|Geschaeftsfuehrer(?:in)?|Vertreten durch|Managing Director|Represented by|"
    rf"Director|CEO|Founder)\s?:\s?({NAME_PATTERN})"
)
NOT_NAME_WORDS = frozenset({
    "about", "all", "and", "app", "blog", "book", "careers", "ceo", "co", "company", "contact", "cto", "demo", "for",
    "founder", "founders", "free", "get", "head", "home", "join", "learn", "log", "meet", "more", "news", "our",
    "platform", "pricing", "privacy", "product", "read", "see", "sign", "started", "team", "terms", "the", "trial",
    "view", "we", "with", "your", "us", "inc", "ltd", "llc", "gmbh", "ai", "labs", "studio", "agency", "director",
    "engineers", "customer", "customers", "managing", "chief", "officer", "president", "vp", "manager", "marketing", "growth", "sales", "engineering",
    # Departments and other companies, which team pages print under a title.
    "operations", "factory", "finance", "procurement", "logistics", "restaurants", "industries", "foods", "holdings",
    "capital", "ventures", "partners", "group", "technologies", "technology", "solutions", "systems", "services", "limited",
    "iit", "iim", "nit", "bits", "university", "institute", "college", "school", "academy", "alumni", "alumnus",
    "corp", "europe", "asia", "america", "global",
})
SENIORITY: tuple[tuple[str, int], ...] = (
    ("founder", 6), ("ceo", 6), ("owner", 6), ("president", 5), ("managing director", 5), ("gesch", 5),
    ("vertreten", 5), ("represented", 5), ("chief", 4), ("cto", 4), ("coo", 4), ("cmo", 5), ("cpo", 4), ("cro", 4),
    ("marketing", 4), ("growth", 4), ("brand", 4), ("content", 3), ("creative", 3), ("product", 3),
    ("head of", 2), ("vp", 2), ("vice president", 2), ("director", 2), ("general manager", 3),
)


# What may follow a role without naming an employer: "CEO, Product", "VP of Sales, Europe".
ROLE_DETAIL_WORDS = frozenset(
    "ai americas and apac brand business chairman chief commercial content creative customer data design development emea "
    "engineer engineering europe finance founding global growth india interim marketing member of operations partner "
    "partnerships people product research revenue sales science scientist security strategy success technology the uk us".split()
)


def works_elsewhere(role: str | None, company: str | None, site_host: str) -> bool:
    """Whether a role names another employer: "CEO, Rewardful" on Petrichor's site is a customer giving a quote, and
    must not be greeted, or shown, as Petrichor's founder."""
    for part in re.split(r"\s*[,|@\u00b7\u2022]\s*|\s+at\s+|(?i:(?<=founder)|(?<=ceo)|(?<=owner))\s+of\s+|\s+[-\u2013\u2014]\s+", role or "")[1:]:
        words = re.findall(r"[a-z0-9]+", part.lower())
        if not words or not part[:1].isupper() or ROLE_RE.match(part) or all(w in ROLE_DETAIL_WORDS for w in words):
            continue
        own = set(re.findall(r"[a-z0-9]+", (company or "").lower()))
        if not (own & set(words)) and not host_matches_company(site_host, part):
            return True
    return False


def clean_name(raw: str) -> str | None:
    """A person's name or None: two to four capitalised words of letters, none of them a common site word."""
    name = " ".join((raw or "").split())[:NAME_MAX_LENGTH + 1]
    if not name or len(name) > NAME_MAX_LENGTH or not re.fullmatch(NAME_PATTERN, name):
        return None
    if any(token.lower() in NOT_NAME_WORDS for token in re.split(r"[ '-]", name)):
        return None
    return name


def seniority(role: str | None) -> int:
    text = (role or "").lower()
    return max((weight for word, weight in SENIORITY if word in text), default=0)


# A line that is a job title of any kind, also one too junior or too vague for ROLE_PATTERN ("Director", "Head Family Office").
TITLE_LINE_RE = re.compile(
    r"\b(?:director|head|hod|chairman|chairwoman|chair|president|officer|manager|lead|executive|partner|founder|ceo|cto|coo|cmo|cfo)\b",
    re.IGNORECASE,
)


def _is_title_line(text: str) -> bool:
    return len(text.split()) <= 7 and bool(TITLE_LINE_RE.search(text))


def _text_nodes(html: str) -> list[str]:
    body = re.sub(r"(?is)<(script|style|noscript)\b[^>]{0,500}>.{0,200000}?</\1>", " ", (html or "")[:MAX_HTML_CHARS])
    return [" ".join(html_lib.unescape(part).split()) for part in TAG_RE.split(body) if part.strip()][:5000]


def people_from_page(html: str, text: str) -> list[dict]:
    """Name-and-role pairs a page shows: team cards (a name, then a role in the next text), "Jane Doe, CEO",
    "founded by Jane Doe and John Roe", and the managing director line of a legal notice (Impressum)."""
    found: list[dict] = []

    nodes = _text_nodes(html)
    for index, node in enumerate(nodes):
        name = clean_name(node)
        if not name:
            continue
        for following in nodes[index + 1:index + 3]:
            # "Nitesh Mathur, Director, Factory Operations, Anuj Shah, CEO": after a title comes its department, and the
            # next title belongs to the next name.
            if index and _is_title_line(nodes[index - 1]) and clean_name(following):
                break
            if ROLE_RE.match(following) and len(following) <= ROLE_MAX_LENGTH and len(following.split()) <= 7:
                found.append({"name": name, "role": following[:ROLE_MAX_LENGTH], "source": "team page"})
                break

    flat = " ".join((text or "").split())[:MAX_HTML_CHARS]
    for raw_name, role in NAME_THEN_ROLE_RE.findall(flat):
        name = clean_name(raw_name)
        if name:
            found.append({"name": name, "role": role, "source": "website"})
    for first, second in FOUNDED_BY_RE.findall(flat):
        for raw_name in (first, second):
            name = clean_name(raw_name)
            if name:
                found.append({"name": name, "role": "Founder", "source": "website"})
    for role, raw_name in LEGAL_ROLE_RE.findall(flat):
        name = clean_name(raw_name)
        if name:
            found.append({"name": name, "role": role, "source": "legal notice"})
    return found


# People who introduce themselves in a launch post: "Hi HN, we're Jane and Tom, the founders of Acme", "I'm Ben,
# founder of Fold", or on Launch HN, where the posters are the founders, "we're Jane and Tom from Acme". Posts often
# give first names only; those are kept, since a first name is what a greeting needs.

INTRO_NAME = rf"({NAME_TOKEN})(?:\s({NAME_TOKEN}))?"
INTRO_RE = re.compile(
    rf"\b(?i:I'm|I am|we're|we are|this is)\s{INTRO_NAME}"
    rf"(?:\s?,?\s(?i:and|&)\s{INTRO_NAME})?"
    r"(?P<tail>\s?,?\s(?i:the\s)?(?i:co-?founders?|founders?|ceo|cto|creators?|makers?)\b|\s(?i:from|at)\s)"
)


def _single_or_full(first: str, last: str | None) -> str | None:
    if last:
        return clean_name(f"{first} {last}") or (first if first.lower() not in NOT_NAME_WORDS else None)
    return first if first.lower() not in NOT_NAME_WORDS and len(first) <= 20 else None


def people_from_post(text: str, *, founders_post: bool = False) -> list[dict]:
    """Founders introducing themselves in a launch post. "from"/"at" counts only where the posters are known to be
    founders (Launch HN); elsewhere the intro has to say founder, CEO, CTO or maker."""
    found: list[dict] = []
    for match in INTRO_RE.finditer(" ".join((text or "").split())[:5000]):
        if not founders_post and re.match(r"\s(?i:from|at)\s", match.group("tail")):
            continue
        for first, last in ((match.group(1), match.group(2)), (match.group(3), match.group(4))):
            name = _single_or_full(first, last) if first else None
            if name:
                found.append({"name": name, "role": "Founder", "source": "launch post", "single_ok": True})
    return found


# ---------------------------------------------------------------------------------------------------------------
# Joining people with emails and profiles.

LINKEDIN_PERSON_RE = re.compile(r"https://(?:[a-z]{2,3}\.)?linkedin\.com/in/([A-Za-z0-9_%-]{2,100})", re.IGNORECASE)
X_LINK_RE = re.compile(r"https://(?:www\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})(?![A-Za-z0-9_/])", re.IGNORECASE)


def _name_parts(name: str) -> tuple[str, str]:
    tokens = [re.sub(r"[^a-z]", "", t.lower()) for t in name.split()]
    tokens = [t for t in tokens if t]
    if len(tokens) >= 2:
        return tokens[0], tokens[-1]
    return (tokens[0], "") if tokens else ("", "")


def email_patterns(first: str, last: str) -> dict[str, str]:
    """The usual company formats of an address's local part, by name."""
    if not first:
        return {}
    if not last:
        return {"first": first}
    return {
        "first.last": f"{first}.{last}",
        "firstlast": f"{first}{last}",
        "first_last": f"{first}_{last}",
        "flast": f"{first[0]}{last}",
        "f.last": f"{first[0]}.{last}",
        "firstl": f"{first}{last[0]}",
        "first": first,
        "last.first": f"{last}.{first}",
    }


def linkedin_matches(name: str, url: str) -> bool:
    first, last = _name_parts(name)
    match = LINKEDIN_PERSON_RE.match(url)
    if not first or not last or not match:
        return False
    slug = re.sub(r"[^a-z]", " ", match.group(1).lower()).split()
    return first in slug and last in slug or (f"{first}{last}" in "".join(slug))


def build_people(
    candidates: list[dict],
    emails: list[str],
    links: list[str],
    site_domain: str,
    *,
    extra_names: list[tuple[str, str | None, str]] | None = None,
) -> list[dict]:
    """Merge the people found, attach their own emails and profiles, guess addresses from a proven pattern,
    and rank by how much say each likely has over buying.

    An email is "found" when it was on the site and its local part fits the person's name. One found pair shows the
    company's pattern (say `first.last`); only then are other people's addresses guessed with it, marked "guessed",
    never used to send without a person choosing to."""
    merged: dict[str, dict] = {}
    for person in list(candidates) + [
        {"name": n, "role": r, "source": s} for n, r, s in (extra_names or [])
    ]:
        name = clean_name(person.get("name") or "")
        if not name and person.get("single_ok"):
            raw = " ".join((person.get("name") or "").split())
            name = raw if re.fullmatch(NAME_TOKEN, raw) and raw.lower() not in NOT_NAME_WORDS else None
        if not name:
            continue
        key = name.lower()
        entry = merged.setdefault(key, {"name": name, "role": None, "email": None, "email_status": None,
                                        "linkedin": None, "x": None, "sources": []})
        role = (person.get("role") or "").strip()[:ROLE_MAX_LENGTH] or None
        if role and (seniority(role), len(role)) > (seniority(entry["role"]), len(entry["role"] or "")):
            entry["role"] = role
        if person.get("source") and person["source"] not in entry["sources"]:
            entry["sources"].append(person["source"])
        own_email = (person.get("email") or "").lower()
        if own_email and PLAIN_EMAIL_RE.fullmatch(own_email):
            entry["email"], entry["email_status"] = own_email, "found"
        for link in person.get("links") or []:
            if not entry["linkedin"] and LINKEDIN_PERSON_RE.match(link):
                entry["linkedin"] = link.split("?")[0].rstrip("/")
            elif not entry["x"] and X_LINK_RE.match(link):
                entry["x"] = link.split("?")[0].rstrip("/")

    # "... in Europe Nima Salami, CEO": a word before the name in running text, when the name itself was found as well.
    for key in [k for k in merged if any(k != other and " " in other and k.endswith(f" {other}") for other in merged)]:
        del merged[key]

    domain = (site_domain or "").lower().removeprefix("www.")
    site_emails = [e for e in emails if domain and e.split("@", 1)[-1] == domain]
    proven_pattern: str | None = None
    for entry in merged.values():
        first, last = _name_parts(entry["name"])
        patterns = email_patterns(first, last)
        if not entry["email"]:
            for label, local in patterns.items():
                if f"{local}@{domain}" in site_emails:
                    entry["email"], entry["email_status"] = f"{local}@{domain}", "found"
                    proven_pattern = proven_pattern or (label if label != "first" or len(first) > 2 else None)
                    break
        elif entry["email"].split("@", 1)[-1] == domain:
            local = entry["email"].split("@", 1)[0]
            proven_pattern = proven_pattern or next((lbl for lbl, loc in patterns.items() if loc == local), None)
        for link in links:
            if not entry["linkedin"] and linkedin_matches(entry["name"], link):
                entry["linkedin"] = link.split("?")[0].rstrip("/")

    if proven_pattern and domain:
        for entry in merged.values():
            if entry["email"]:
                continue
            local = email_patterns(*_name_parts(entry["name"])).get(proven_pattern)
            if local:
                entry["email"], entry["email_status"] = f"{local}@{domain}", "guessed"

    ranked = sorted(
        merged.values(),
        key=lambda p: (seniority(p["role"]), p["email_status"] == "found", bool(p["linkedin"]), len(p["sources"])),
        reverse=True,
    )
    return ranked[:MAX_PEOPLE]


def name_is_grounded(name: str | None, *texts: str) -> bool:
    """Whether a name an AI model gave appears in the text it was given. A model can invent a plausible founder;
    a name nobody wrote is dropped rather than shown as a contact."""
    raw = " ".join((name or "").split())
    clean = clean_name(raw)
    if not clean and re.fullmatch(NAME_TOKEN, raw) and raw.lower() not in NOT_NAME_WORDS:
        clean = raw  # a first name alone ("Ben") is enough to greet someone, if it was written
    if not clean:
        return False
    pattern = re.compile(rf"(?<![A-Za-z]){re.escape(clean)}(?![A-Za-z])", re.IGNORECASE)
    return any(pattern.search(t or "") for t in texts)
