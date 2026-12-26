"""Dashboard checks: what the page may load and run, that its pieces fit together, and a few behaviours run in Node.

The page is served under a strict security policy (no inline script or style, nothing from another host), so most
checks here are about keeping it that way. Node checks are skipped where Node is not installed. No browser is launched.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from app.services.pitch_rules import _SOURCE_TERMS, reveals_source

from app.core.asset_cache import file_version

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
HTML = (FRONTEND / "index.html").read_text(encoding="utf-8")
JS = (FRONTEND / "app.js").read_text(encoding="utf-8")
THEME_JS = (FRONTEND / "theme.js").read_text(encoding="utf-8")
CSS = (FRONTEND / "styles.css").read_text(encoding="utf-8")
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node is not installed")


def run_node(script: str) -> str:
    done = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def extract(name: str) -> str:
    """The source of one top-level helper in app.js, `function name(...) {...}` or `const name = ...;`."""
    m = re.search(rf"^    function {name}\(.*?^    }}\n", JS, re.S | re.M) or re.search(rf"^    const {name} = .*?;\n", JS, re.S | re.M)
    assert m, f"{name} not found in app.js"
    return m.group(0)


# ---------- nothing from elsewhere, nothing inline ----------

def versioned(name):
    return f"./{name}?v={file_version(FRONTEND / name)}"


def test_page_loads_only_its_own_files():
    assert re.findall(r'<link[^>]+href="([^"]+)"', HTML) == [versioned("styles.css"), versioned("beakon.svg")]
    assert re.findall(r'<script[^>]*src="([^"]+)"', HTML) == [versioned("theme.js"), versioned("app.js")]
    for text in (HTML, CSS):
        # The one link outside is the credit GDELT asks for. A link loads nothing.
        text = text.replace('<a href="https://www.gdeltproject.org/"', "<a")
        assert not re.search(r"(?:src|href)=\"(?:https?:)?//", text)
        assert not re.search(r"url\(\s*['\"]?(?:https?:)?//", text)
        assert "@import" not in text


def test_no_inline_script_style_or_handlers():
    assert re.findall(r"<script(?![^>]*\bsrc=)[^>]*>", HTML) == []
    assert "<style" not in HTML
    assert not re.search(r"\sstyle=", HTML)
    assert not re.search(r"\son[a-z]+=", HTML, re.I)
    # the script builds markup too: no inline style or handler there either
    assert not re.search(r"style=\\?\"", JS)
    assert not re.search(r"\son[a-z]+=\\?\"", JS, re.I)


def test_fonts_are_served_from_the_app_with_their_licences():
    faces = re.findall(r'url\("\./fonts/([^"?]+)\?v=\w+"\)', CSS)
    assert len(faces) == 2 and all((FRONTEND / "fonts" / face).is_file() for face in faces)
    assert (FRONTEND / "fonts" / "OFL-Bricolage.txt").is_file()
    assert (FRONTEND / "fonts" / "OFL-Instrument.txt").is_file()


def test_script_runs_no_strings_as_code_and_talks_only_through_fetch():
    for banned in ("eval(", "new Function", "XMLHttpRequest", "WebSocket", "sendBeacon", "importScripts", "document.write",
                   "setTimeout('", 'setTimeout("', ".outerHTML ="):
        assert banned not in JS, banned
    # every request goes to the API address, never a host the page was told about
    for call in re.findall(r"(?:apiFetch|fetch)\(([^,)]+)", JS):
        assert call.strip() in {"url", "`${API_BASE}${path}`"} or call.strip().startswith("`${API_BASE}/"), call


def test_api_key_lives_only_in_this_browser_and_goes_in_a_header():
    assert "localStorage.setItem(API_KEY_STORAGE" in JS
    assert "headers.set('X-API-Key', key)" in JS
    assert not re.search(r"[?&](?:api_?key|key)=", JS, re.I)
    assert 'type="password"' in re.search(r'<input[^>]+id="key-input"[^>]*>', HTML).group(0)


# ---------- the pieces fit ----------

def test_every_id_the_script_uses_is_on_the_page():
    ids = set(re.findall(r'\bid="([^"]+)"', HTML))
    # ids the script makes itself, inside markup it renders
    made = set(re.findall(r'\bid="([^"$]+)"', JS))
    used = set(re.findall(r"\$\('([a-z0-9-]+)'\)", JS)) | set(re.findall(r"\$\(`([a-z0-9-]+)`\)", JS))
    used |= {f"weight-{w}" for w in ("gap", "recency", "fit", "contact")} | {f"weight-{w}-val" for w in ("gap", "recency", "fit", "contact")}
    missing = sorted(i for i in used if i not in ids | made and "${" not in i)
    assert missing == []


def test_every_screen_has_a_route_and_a_way_there():
    screens = set(re.findall(r'data-screen="([a-z]+)"', HTML))
    assert screens == {"leads", "today", "dossier", "outreach", "sources", "stats", "settings", "plans"}
    routes = set(json.loads(re.search(r"const SCREENS = (\[.*?\]);", JS).group(1).replace("'", '"')))
    assert routes == screens
    targets = set(re.findall(r'data-go="([a-z]+)"', HTML))
    assert screens - {"dossier"} <= targets  # the lead page opens from a lead, not from the menu


def test_theme_has_a_light_and_a_dark_set_with_the_same_core_tokens():
    light = re.search(r":root \{(.*?)\n\}", CSS, re.S).group(1)
    chosen = re.search(r':root\[data-theme="dark"\] \{(.*?)\}', CSS, re.S).group(1)
    device = re.search(r'@media \(prefers-color-scheme: dark\) \{\s*:root:not\(\[data-theme="light"\]\) \{(.*?)\}', CSS, re.S).group(1)
    names = lambda block: set(re.findall(r"(--[a-z-]+):", block))  # noqa: E731
    assert chosen.replace("color-scheme: dark; ", "").strip() == device.strip()  # one dark theme, two ways to turn it on
    dark = chosen
    core = {"--paper", "--surface", "--raised", "--ink", "--slate", "--rule", "--accent", "--accent-ink",
            "--hot", "--hot-soft", "--hot-ink", "--ok", "--ok-soft", "--warn", "--warn-soft", "--bad", "--feature-bg", "--scrim"}
    assert core <= names(light)
    assert core <= names(dark)
    assert re.search(r'theme-color" content="#[0-9A-F]{6}" media="\(prefers-color-scheme: dark\)', HTML)


def test_motion_is_reduced_on_request():
    block = CSS[CSS.index("@media (prefers-reduced-motion: reduce)"):]
    assert ".dial .f" in block and "transition: none" in block
    assert "reduceMotion()" in JS


# ---------- pitches never say where a lead was found ----------

def test_dashboard_source_terms_are_the_servers():
    js_terms = run_node_terms() if NODE else None
    if js_terms is None:
        pytest.skip("Node is not installed")
    assert js_terms == list(_SOURCE_TERMS)


def run_node_terms():
    block = re.search(r"const SOURCE_TERMS = (\[.*?\]);", JS, re.S).group(1)
    return json.loads(run_node(f"process.stdout.write(JSON.stringify({block}))"))


@needs_node
@pytest.mark.parametrize("text", [
    "Hey Marius, saw your HN hiring post for AREO.",
    "congrats on the seed round",
    "Loved your Product Hunt launch",
    "quick idea for your launch video",
    "hi there, came across AREO and had a quick idea",
    "we audited your site",
])
def test_dashboard_and_server_agree_on_what_reveals_the_source(text):
    script = extract("SOURCE_TERMS").replace("const SOURCE_TERMS", "const SOURCE_TERMS") + extract("SOURCE_TERM_RE") + extract("revealsSource")
    got = run_node(script + f"process.stdout.write(String(revealsSource({json.dumps(text)})))")
    assert got == str(reveals_source(text)).lower()


@needs_node
def test_a_saved_pitch_that_names_the_source_is_not_shown():
    helpers = "".join(extract(n) for n in ("SOURCE_TERMS", "SOURCE_TERM_RE", "revealsSource", "NON_COMPANY_HOSTS", "SOURCE_LABELS",
                                           "SOURCE_KIND", "STATUS_LABELS", "PINNED"))
    helpers += "".join(extract(n) for n in ("safeUrl", "hostLabel", "normalizeSourceSlug", "isCaution", "kindFromTags", "withAddedPerson", "mapBackendLead"))
    row = {"id": 1, "title": "Hiring: AREO", "url": "https://news.ycombinator.com/item?id=1", "source": "hn_hiring",
           "company_name": "AREO", "score_rationale": ["Radar score: 71/100", "Old signal (>30d)", "Demo/content gap"],
           "enrichment_json": json.dumps({"outreach_pitch": "Hey, saw your HN hiring post for AREO."})}
    out = json.loads(run_node(helpers + f"const l = mapBackendLead({json.dumps(row)}); "
                              "process.stdout.write(JSON.stringify([l.emailPitch, l.aiPitch, l.score, l.reasons, l.cautions]))"))
    pitch, ai, score, reasons, cautions = out
    assert ai is None and "HN" not in pitch and not reveals_source(pitch)
    assert score == 71
    assert reasons == ["Demo/content gap"] and cautions == ["Old signal (>30d)"]


# ---------- output is escaped and links are checked ----------

@needs_node
def test_escape_and_safe_url():
    script = extract("escapeHtml") + extract("safeUrl") + """
process.stdout.write(JSON.stringify([
  escapeHtml(`<img src=x onerror="a('b')">&`),
  safeUrl('javascript:alert(1)'), safeUrl('data:text/html,x'), safeUrl(' https://a.b'), safeUrl('HTTPS://a.b/c'), safeUrl(null),
]));"""
    esc, *urls = json.loads(run_node(script))
    assert esc == "&lt;img src=x onerror=&quot;a(&#39;b&#39;)&quot;&gt;&amp;"
    assert urls == ["#", "#", "#", "HTTPS://a.b/c", "#"]


def test_text_from_the_api_is_escaped_where_it_is_drawn():
    # every ${l.<field>} the script puts into markup goes through escapeHtml, apart from numbers it made itself
    # Only lines that build markup count: titles, toasts and dialogs are set as text. A reason list is escaped item by
    # item where it is drawn, so its fallback text is allowed here by name.
    numeric = {"score", "id"}
    escaped_later = {"`Seen on ${l.source}`"}
    for line in JS.splitlines():
        if "<" not in line:
            continue
        for m in re.finditer(r"\$\{(?:l|x|lead)\.([a-zA-Z]+)\}", line):
            literal = re.search(r"`[^`]*" + re.escape(m.group(0)) + r"[^`]*`", line)
            assert m.group(1) in numeric or (literal and literal.group(0) in escaped_later), f"{m.group(0)} is drawn without escapeHtml"
    for href in re.findall(r'href="\$\{([^}]+)\}"', JS):
        assert href.startswith("escapeHtml(safeUrl("), href


@needs_node
def test_api_address_rule():
    rule = re.search(r"const API_BASE = .*?\);\n", JS, re.S).group(0)

    def base(protocol, path, override="undefined"):
        return run_node(f"const window={{LEADSENSE_API_URL:{override}}}; const location={{protocol:'{protocol}',pathname:'{path}',origin:'{protocol}//h.example'}};"
                        f"{rule} process.stdout.write(API_BASE)")

    assert base("https:", "/dashboard/") == "https://h.example"
    assert base("http:", "/elsewhere/") == "http://127.0.0.1:8000"
    assert base("file:", "/dashboard/") == "http://127.0.0.1:8000"
    assert base("https:", "/dashboard/", "'https://api.example'") == "https://api.example"


@needs_node
def test_script_parses():
    done = subprocess.run([NODE, "--check", str(FRONTEND / "app.js")], capture_output=True, text=True, timeout=30, check=False)
    assert done.returncode == 0, done.stderr


# ---------- light and dark ----------

def test_every_dark_rule_applies_both_when_chosen_and_when_the_device_is_dark():
    chosen = re.findall(r'^:root\[data-theme="dark"\] (\.[^{]+)\{', CSS, re.M)
    device = re.findall(r'^  :root:not\(\[data-theme="light"\]\) (\.[^{]+)\{', CSS, re.M)
    assert chosen and len(chosen) == len(device)


def test_theme_choice_is_read_before_the_page_draws_and_only_light_or_dark_is_taken():
    head = HTML[: HTML.index("</head>")]
    assert head.index("./theme.js") < head.index("./styles.css")
    assert "theme === 'light' || theme === 'dark'" in THEME_JS
    for banned in ("eval(", "innerHTML", "fetch(", "document.write"):
        assert banned not in THEME_JS


def test_theme_button_is_in_the_menu_and_the_phone_bar():
    assert HTML.count("data-theme-toggle") == 2
    assert all('aria-label="Switch to dark mode"' in b for b in re.findall(r"<button[^>]+data-theme-toggle[^>]*>", HTML))


@needs_node
def test_theme_js_applies_only_a_known_choice():
    def theme(stored):
        return run_node(
            "const store = {get: " + json.dumps(stored) + "}; const document = {documentElement: {dataset: {}}};"
            "const localStorage = {getItem: () => store.get};" + THEME_JS +
            "process.stdout.write(String(document.documentElement.dataset.theme))"
        )
    assert theme("dark") == "dark"
    assert theme("light") == "light"
    assert theme("<script>") == "undefined"
    assert theme(None) == "undefined"


def test_a_toggles_highlight_follows_its_button_when_the_count_or_font_arrives():
    # "Active" became "Active 512" after the first paint and the highlight kept the old width until a click.
    assert "qsa('.seg button').forEach((button) => segSizes.observe(button))" in JS


@needs_node
def test_csv_import_reads_quotes_headers_and_splits_into_requests_the_server_takes():
    names = ["BULK_ROWS", "BULK_BYTES", "parseCsv", "csvLeads", "bulkBatches"]
    columns = re.search(r"^    const CSV_COLUMNS = \{.*?^    \};\n", JS, re.S | re.M).group(0)
    script = columns + "".join(extract(n) for n in names) + r"""
const text = '\uFEFFCompany,Website,Email,Tags,Notes,Ignored\r\n"Foo, Inc",foo.ai,,"needs_film;no_video","He said ""hi""\nthen left",x\r\n\r\nBar,,jo@bar.ai,,,\r\n';
const many = Array.from({ length: 120 }, (_, i) => ({ company_name: 'Co ' + i }));
const big = Array.from({ length: 40 }, (_, i) => ({ company_name: 'Co ' + i, notes: '\u20ac'.repeat(2000) }));
console.log(JSON.stringify({ leads: csvLeads(text), semi: csvLeads('name;site\nFoo;foo.ai'), none: csvLeads('Title,Score\na,1'), empty: csvLeads(''),
  many: bulkBatches(many).map((b) => b.length), big: bulkBatches(big).map((b) => new TextEncoder().encode(JSON.stringify({ leads: b })).length), kept: bulkBatches(big).flat().length }));
"""
    out = json.loads(run_node(script))
    assert out["leads"] == [
        {"company_name": "Foo, Inc", "website_url": "foo.ai", "tags": ["needs_film", "no_video"], "notes": 'He said "hi"\nthen left'},
        {"company_name": "Bar", "contact_email": "jo@bar.ai"},
    ]
    assert out["semi"] == [{"company_name": "Foo", "website_url": "foo.ai"}]
    assert out["none"] is None and out["empty"] is None
    assert out["many"] == [50, 50, 20] and out["kept"] == 40 and max(out["big"]) < 65536


def test_every_csv_column_is_a_field_the_server_takes():
    from app.schemas.lead import AddedLeadCreate

    block = re.search(r"const CSV_COLUMNS = \{(.*?)^    \};", JS, re.S | re.M).group(1)
    assert set(re.findall(r"^        ([a-z_]+): \[", block, re.M)) <= set(AddedLeadCreate.model_fields)


@needs_node
def test_the_shortlist_note_says_where_the_work_stands():
    missed = re.search(r"^    const MISSED = .*?;\n", JS, re.M).group(0)
    base = {"leads": [], "size": 5, "checked_today": 0, "working": False, "ai_ready": True, "missed": {}}
    cases = [
        base, {**base, "ai_ready": False}, {**base, "working": True, "checked_today": 1, "missed": {"site": 1}},
        {**base, "checked_today": 4, "missed": {"site": 1, "contact": 3}},
        {**base, "leads": [1], "checked_today": 4, "missed": {"pitch": 3}},
    ]
    notes = json.loads(run_node(missed + extract("shortlistNote") + f"console.log(JSON.stringify({json.dumps(cases)}.map(shortlistNote)))"))
    assert notes[0] == ""
    assert "key" in notes[1]
    assert "researching" in notes[2] and "checked" not in notes[2]
    assert notes[3].endswith("Of 4 checked in the last day, 3 had no contact we could prove, 1 had no working site of its own.")
    assert notes[4].startswith("1 lead with a contact we can prove")
