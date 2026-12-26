(() => {
    'use strict';

    // ---------- where the API lives ----------
    // The address set by hand, else this page's own origin when it came over http(s) from below /dashboard/,
    // else the local development server.
    const API_BASE = window.LEADSENSE_API_URL || (
        ['http:', 'https:'].includes(location.protocol) && location.pathname.startsWith('/dashboard/')
            ? location.origin
            : 'http://127.0.0.1:8000'
    );

    const $ = (id) => document.getElementById(id);
    const qs = (sel, root = document) => root.querySelector(sel);
    const qsa = (sel, root = document) => Array.from(root.querySelectorAll(sel));
    const reduceMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const isPhone = () => window.matchMedia('(max-width: 760px)').matches;

    // ---------- API key (kept in this browser only) ----------
    // The 'leadsense_' storage names stay from before the rename to Beakon, so nobody is signed out by it.
    const API_KEY_STORAGE = 'leadsense_api_key';

    function getApiKey() {
        try {
            return (localStorage.getItem(API_KEY_STORAGE) || '').trim();
        } catch {
            return '';
        }
    }

    function setApiKey(value) {
        try {
            const clean = String(value || '').trim();
            if (clean) localStorage.setItem(API_KEY_STORAGE, clean);
            else localStorage.removeItem(API_KEY_STORAGE);
        } catch {
            // storage can be off in private windows; the key then lives for nothing
        }
        renderKeyState();
    }

    function renderKeyState() {
        const el = $('key-state');
        if (el) el.textContent = getApiKey() ? 'Set in this browser' : 'Not set in this browser';
    }

    // Opens the key dialog and resolves true when a key was saved.
    let keyDialogPromise = null;
    function askForKey() {
        if (keyDialogPromise) return keyDialogPromise;
        const dialog = $('key-dialog');
        const input = $('key-input');
        input.value = getApiKey();
        keyDialogPromise = new Promise((resolve) => {
            const done = () => {
                dialog.removeEventListener('close', done);
                keyDialogPromise = null;
                if (dialog.returnValue === 'ok') {
                    setApiKey(input.value);
                    showToast(input.value.trim() ? 'Key saved in this browser' : 'Key removed');
                    resolve(Boolean(input.value.trim()));
                } else {
                    resolve(false);
                }
                input.value = '';
            };
            dialog.addEventListener('close', done);
            dialog.returnValue = '';
            dialog.showModal();
        });
        return keyDialogPromise;
    }

    // Reads need the key too, so the first parallel loads can all get 401 together. Only the first one asks;
    // the others wait for the same answer and retry with it.
    async function apiFetch(url, options = {}) {
        const build = () => {
            const headers = new Headers(options.headers || {});
            const key = getApiKey();
            if (key && !headers.has('X-API-Key')) headers.set('X-API-Key', key);
            return { ...options, headers };
        };
        const sentKey = getApiKey();
        let resp = await fetch(url, build());
        if (resp.status === 401) {
            const changed = getApiKey() !== sentKey && Boolean(getApiKey());
            const retry = changed || await askForKey();
            if (retry) resp = await fetch(url, build());
        }
        return resp;
    }

    async function readError(resp, fallback) {
        const body = await resp.json().catch(() => ({}));
        return typeof body.detail === 'string' ? body.detail : fallback;
    }

    // ---------- small helpers ----------
    function escapeHtml(value) {
        return String(value ?? '').replace(/[&<>'"]/g, (ch) => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;',
        }[ch]));
    }

    function safeUrl(value) {
        return typeof value === 'string' && /^https?:\/\//i.test(value) ? value : '#';
    }

    function hostLabel(url) {
        try {
            return new URL(url).hostname.replace(/^www\./, '');
        } catch {
            return 'source';
        }
    }

    function initials(name) {
        const words = String(name || '?').replace(/[^\p{L}\p{N} ]/gu, ' ').trim().split(/\s+/).filter(Boolean);
        const letters = words.length > 1 ? words[0][0] + words[1][0] : (words[0] || '?').slice(0, 2);
        return letters.toUpperCase();
    }

    function tileClass(name) {
        let h = 0;
        for (const ch of String(name || '')) h = (h * 31 + ch.codePointAt(0)) >>> 0;
        return `t${h % 8}`;
    }

    function timeAgo(value) {
        if (!value) return 'recently';
        const t = new Date(value).getTime();
        if (Number.isNaN(t)) return 'recently';
        const mins = Math.max(0, Math.round((Date.now() - t) / 60000));
        if (mins < 60) return `${Math.max(1, mins)} min`;
        const hours = Math.round(mins / 60);
        if (hours < 24) return `${hours} h`;
        const days = Math.round(hours / 24);
        if (days < 14) return `${days} day${days === 1 ? '' : 's'}`;
        const weeks = Math.round(days / 7);
        if (weeks < 9) return `${weeks} weeks`;
        return `${Math.round(days / 30)} months`;
    }

    function shortDate(value) {
        const d = new Date(value);
        if (Number.isNaN(d.getTime())) return '';
        return new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }).format(d);
    }

    const tone = (s) => (s >= 70 ? 'hot' : s >= 50 ? '' : 'cool');

    // The dial's fill is set from script (the page's security policy allows no inline styles), so it can start at 0
    // and grow to the score.
    function dial(score, cls = '', start = null) {
        const s = Math.round(Number(score) || 0);
        return `<span class="dial ${cls} ${tone(s)}" role="img" aria-label="Score ${s} of 100" data-v="${start ?? s}" data-to="${s}"><svg viewBox="0 0 40 40" aria-hidden="true"><circle class="t" cx="20" cy="20" r="15.9"/><circle class="f" cx="20" cy="20" r="15.9" pathLength="100"/></svg><b>${s}</b></span>`;
    }

    function paint(root) {
        qsa('[data-v]', root).forEach((el) => qs('.f', el)?.style.setProperty('--v', el.dataset.v));
        qsa('[data-w]', root).forEach((el) => el.style.setProperty('--w', el.dataset.w));
    }

    // Dials drawn at 0 fill to their score on the next frames, so the change is animated.
    function fillDials(root) {
        paint(root);
        requestAnimationFrame(() => requestAnimationFrame(() => {
            qsa('.dial[data-to]', root).forEach((el) => qs('.f', el)?.style.setProperty('--v', el.dataset.to));
        }));
    }

    let toastTimer = 0;
    function showToast(message) {
        const toast = $('toast');
        toast.textContent = message;
        toast.classList.add('toast-shown');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => toast.classList.remove('toast-shown'), 2800);
    }

    // The Gmail From addresses (the account's own, then its send-as ones), from /outreach/providers.
    async function loadSenders() {
        try {
            const resp = await apiFetch(`${API_BASE}/outreach/providers`, { signal: AbortSignal.timeout(6000) });
            if (!resp.ok) return;
            const data = await resp.json();
            state.senders = Array.isArray(data.senders) ? data.senders.filter((s) => typeof s === 'string') : [];
            fillDefaultFrom();
        } catch {
            // the dialog shows no From choice
        }
    }
    // followUp: a follow-up may keep the first email's address, which the server knows.
    function fillFromChoice(followUp) {
        const senders = state.senders || [];
        const wrap = $('confirm-from-wrap');
        wrap.hidden = senders.length < 2;
        if (wrap.hidden) return;
        const keep = followUp ? '<option value="">Same address as the first email</option>' : '';
        $('confirm-from').innerHTML = keep + senders.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join('');
        const usual = state.profile?.default_from;
        $('confirm-from').value = followUp ? '' : (senders.includes(usual) ? usual : senders[0]);
    }
    // The address first emails go out from, picked in Settings.
    function fillDefaultFrom() {
        const saved = state.profile?.default_from || '';
        const all = [...new Set([...state.senders, saved].filter(Boolean))];
        $('pf-default-from').innerHTML = `<option value="">Main Gmail address${state.senders[0] ? `, ${escapeHtml(state.senders[0])}` : ''}</option>${all.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join('')}`;
        $('pf-default-from').value = saved;
    }

    function confirmAction({ title, body, ok = 'OK', provider = false, followUp = false }) {
        const dialog = $('confirm-dialog');
        $('confirm-title').textContent = title;
        $('confirm-body').textContent = body || '';
        $('confirm-ok').textContent = ok;
        $('confirm-provider-wrap').hidden = !provider;
        $('confirm-provider').value = 'auto';
        if (provider) fillFromChoice(followUp); else $('confirm-from-wrap').hidden = true;
        return new Promise((resolve) => {
            const done = () => {
                dialog.removeEventListener('close', done);
                if (dialog.returnValue !== 'ok') { resolve(null); return; }
                const from = $('confirm-from-wrap').hidden ? '' : $('confirm-from').value;
                resolve({ provider: $('confirm-provider').value, from });
            };
            dialog.addEventListener('close', done);
            dialog.returnValue = '';
            dialog.showModal();
        });
    }

    function busy(btn, on, label) {
        if (!btn) return;
        if (on) {
            btn.dataset.label = btn.textContent;
            btn.disabled = true;
            btn.innerHTML = `<span class="spin" aria-hidden="true"></span>${escapeHtml(label)}`;
        } else {
            btn.disabled = false;
            btn.textContent = label || btn.dataset.label || '';
        }
    }

    // ---------- tracking: contact made anywhere, and when to follow up ----------
    const CHANNEL_LABELS = {
        email: 'Email', linkedin: 'LinkedIn', x_dm: 'X', instagram: 'Instagram', whatsapp: 'WhatsApp',
        phone: 'Phone call', in_person: 'In person', other: 'Other',
    };
    const STAGES = ['new', 'qualified', 'contacted', 'replied', 'booked', 'proposal', 'won', 'lost', 'archived'];

    // The block the server adds under every email, as it gave it (the page never rebuilds it).
    function signature() {
        const p = state.profile;
        return p && p.include_in_emails && typeof p.signature === 'string' ? p.signature.trim() : '';
    }
    function withSignature(body, l) {
        const sig = signature();
        const text = String(body || '').trim();
        const signed = sig && !text.includes(sig) ? `${text}\n\n${sig}` : text;
        const postal = l ? state.footers[l.id]?.postal_address : '';
        return postal && !signed.includes(postal) ? `${signed}\n\n--\n${postal}` : signed;
    }

    // US law wants a postal address in a sales email. The server says which leads that is, and adds it when it sends.
    function footerNote(l) {
        const f = state.footers[l.id];
        if (!f) return '';
        if (f.missing) return '<p class="hint warn mt-s">US company: the email needs your postal address before it can go out. Add it in <a href="#settings">Settings</a>. <button class="btn quiet sm" type="button" data-country="other">Not a US company</button></p>';
        if (f.american) return `<p class="hint mt-s">US company: your postal address is added (${escapeHtml(f.postal_address)}). <button class="btn quiet sm" type="button" data-country="other">Not a US company</button></p>`;
        return `<p class="hint mt-s">${f.american === false ? 'Not a US company' : 'Country not known'}, so no postal address is added. <button class="btn quiet sm" type="button" data-country="us">It's a US company</button></p>`;
    }
    async function loadFooter(l) {
        try {
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(l.id)}/email-footer`, { signal: AbortSignal.timeout(6000) });
            if (!resp.ok) return;
            const f = await resp.json();
            if (!f || typeof f !== 'object') return;
            state.footers[l.id] = f;
            if (String(state.currentLeadId) !== String(l.id)) return;
            const box = $('footer-note');
            if (box) box.innerHTML = footerNote(l);
            updateComposerMeta(l);
        } catch {
            // the server still checks when it sends
        }
    }
    async function setCountry(l, us) {
        try {
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(l.id)}`, {
                method: 'PATCH', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ country: us ? 'United States' : 'Outside the US' }), signal: AbortSignal.timeout(6000),
            });
            if (!resp.ok) { showToast(await readError(resp, `Couldn't save (${resp.status})`)); return; }
            await loadFooter(l);
        } catch {
            showToast('Couldn\'t reach the server.');
        }
    }

    const followDue = (l) => Boolean(l.nextFollowUpAt) && new Date(l.nextFollowUpAt).getTime() <= Date.now();

    function dayLabel(value) {
        const d = new Date(value);
        if (Number.isNaN(d.getTime())) return '';
        const start = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
        const days = Math.round((start(d) - start(new Date())) / 86400000);
        if (days === 0) return 'today';
        if (days === 1) return 'tomorrow';
        if (days === -1) return 'yesterday';
        if (days > 1 && days < 7) return `in ${days} days`;
        if (days < -1 && days > -7) return `${-days} days ago`;
        return new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' }).format(d);
    }

    function dateInputValue(value) {
        const d = value ? new Date(value) : new Date();
        if (Number.isNaN(d.getTime())) return '';
        const pad = (n) => String(n).padStart(2, '0');
        return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    }

    // A day picked in a date box, as a time: today means now; another day means midday there.
    function fromDateInput(value) {
        const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || '');
        if (!m) return null;
        if (value === dateInputValue()) return new Date();
        return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12, 0, 0);
    }

    function guessChannel(l) {
        const host = l.contactSocialUrl ? hostLabel(l.contactSocialUrl).toLowerCase() : '';
        if (host.includes('linkedin')) return 'linkedin';
        if (host === 'x.com' || host.includes('twitter')) return 'x_dm';
        if (host.includes('instagram')) return 'instagram';
        return 'linkedin';
    }

    // ---------- a pitch never says where we found them ----------
    // The same words as app/services/pitch_rules.py: a pitch that names the platform, the funding or the job post
    // tells the reader how they were found. tests/test_dashboard.py checks both lists agree.
    const SOURCE_TERMS = [
        'hacker\\s?news', 'show\\s?hn', 'launch\\s?hn', 'ask\\s?hn', '\\bhn\\b', 'y\\s?combinator', '\\byc\\b',
        'product\\s?hunt', 'reddit', 'subreddit', 'remotive', 'remote\\s?ok', 'we\\s?work\\s?remotely', '\\br/[a-z0-9_]+', 'github', 'techcrunch',
        'who\\s?is\\s?hiring', 'job\\s?(?:post|posting|listing|ad|opening)s?', "you(?:'re| are)\\s?hiring",
        '\\bhiring\\b', 'open\\s?roles?',
        'trademark', 'uspto', '\\bfiling\\b', '\\bfiled\\b', '\\bsba\\b', '\\bloan\\b',
        '\\braised?\\b', '\\braising\\b', 'funding', 'funded', 'seed\\s?round', 'pre-seed', 'series\\s?[a-d]\\b',
        'investors?', '\\bvc\\b', '\\bbatch\\b',
        'scrap(?:e|ed|ing)', 'crawl(?:ed|ing)?', 'our\\s?(?:tool|software|system|radar|bot)', 'leadsense', 'beakon',
        '(?:we|i)\\s?(?:audited|analy[sz]ed|researched)', 'your\\s?(?:website|site)\\s?(?:lacks|is missing|has no)',
    ];
    const SOURCE_TERM_RE = new RegExp(SOURCE_TERMS.map((t) => `(?:${t})`).join('|'), 'i');
    const revealsSource = (text) => Boolean(text) && SOURCE_TERM_RE.test(text);

    // ---------- leads, as the API gives them ----------
    const NON_COMPANY_HOSTS = new Set([
        'arxiv.org', 'biorxiv.org', 'medrxiv.org', 'github.com', 'huggingface.co',
        'pypi.org', 'npmjs.com', 'crates.io', 'news.ycombinator.com', 'ycombinator.com',
        'reddit.com', 'old.reddit.com', 'redd.it', 'producthunt.com', 'techcrunch.com',
        'youtube.com', 'youtu.be', 'vimeo.com', 'loom.com', 'x.com', 'twitter.com',
        'linkedin.com', 'medium.com', 'substack.com', 'notion.site', 'notion.so', 'figma.com',
    ]);

    const SOURCE_LABELS = {
        github: 'GitHub', show_hn: 'Show HN', launch_hn: 'Launch HN', hn_hiring: 'HN Hiring',
        product_hunt: 'Product Hunt', vc_funding: 'Funding news', reddit: 'Reddit', youtube: 'YouTube',
        yc_directory: 'YC Directory', github_launches: 'GitHub Launches', creative_jobs: 'Paid projects', hn_freelance: 'HN Freelance',
        rss: 'RSS', greenhouse: 'Greenhouse', manual: 'Added by hand', manual_research: 'Manual research', csv_import: 'CSV import',
    };
    const SOURCE_KIND = {
        product_hunt: 'launch', show_hn: 'launch', launch_hn: 'launch',
        github_launches: 'launch', yc_directory: 'funding',
        vc_funding: 'funding', hn_hiring: 'hiring', creative_jobs: 'hiring', hn_freelance: 'hiring', greenhouse: 'hiring',
        reddit: 'talk', github: 'talk',
    };

    // A source somebody typed themselves has no kind of its own: the lead's tags say what happened.
    const kindFromTags = (tags) => (tags.includes('vc_funding') || tags.includes('accelerator') ? 'funding'
        : tags.includes('launch') ? 'launch' : tags.includes('hiring') || tags.includes('paid_request') ? 'hiring' : 'other');

    function normalizeSourceSlug(raw) {
        const key = String(raw || 'github').trim().toLowerCase().replace(/[\s-]+/g, '_');
        return SOURCE_LABELS[key] ? key : key || 'github';
    }

    const STATUS_LABELS = {
        new: 'New', qualified: 'Qualified', contacted: 'In outreach', replied: 'Replied', booked: 'Booked',
        proposal: 'Proposal', won: 'Won', lost: 'Not a fit', archived: 'Archived',
    };
    const PINNED = new Set(['contacted', 'replied', 'booked', 'proposal', 'won']);

    // The contact given with an added lead comes first, unless research found the same person.
    function withAddedPerson(people, added) {
        const name = typeof added?.contact_name === 'string' ? added.contact_name.trim() : '';
        if (!name || people.some((p) => p.name.trim().toLowerCase() === name.toLowerCase())) return people;
        return [{ name, role: added.contact_role || '' }, ...people];
    }

    function mapBackendLead(row, prev = null) {
        const comfort = Number(row.comfort_score ?? 0);
        const stack = Array.isArray(row.tech_stack) ? row.tech_stack.filter((t) => typeof t === 'string') : [];
        const rationale = Array.isArray(row.score_rationale) ? row.score_rationale.filter((t) => typeof t === 'string') : [];
        const radarEntry = rationale.find((item) => /^Radar score:\s*(\d+)\/100/i.test(item));
        const radarMatch = radarEntry ? radarEntry.match(/(\d+)\/100/) : null;
        const score = Math.min(100, Math.max(0, radarMatch ? Number(radarMatch[1]) : Math.round((comfort / 5) * 100)));
        const statusKey = String(row.status || 'new').toLowerCase();
        const companyName = row.company_name ? String(row.company_name).trim() : null;
        const author = row.author ? String(row.author).trim() : null;
        const sourceUrl = safeUrl(row.url);
        const websiteUrl = row.website_url ? safeUrl(row.website_url) : null;
        const resolvedSite = websiteUrl && websiteUrl !== '#' && !NON_COMPANY_HOSTS.has(hostLabel(websiteUrl).toLowerCase()) ? websiteUrl : null;
        const company = companyName || author || hostLabel(resolvedSite || row.url);
        const slug = normalizeSourceSlug(row.source);

        let enr = null;
        if (row.enrichment_json) {
            try {
                const raw = JSON.parse(row.enrichment_json);
                if (raw && typeof raw === 'object' && !Array.isArray(raw)) enr = raw;
            } catch {
                enr = null;
            }
        }
        // What came with a lead somebody added themselves; null for one a scan found.
        const added = row.added_details && typeof row.added_details === 'object' && !Array.isArray(row.added_details) ? row.added_details : null;
        const list = (v, fallback) => (Array.isArray(v) ? v : fallback || []);
        // A pitch saved before the source rule existed can still name the source: drop it, as the server does.
        const savedPitch = typeof enr?.outreach_pitch === 'string' ? enr.outreach_pitch.trim() : '';
        const pitch = savedPitch && !revealsSource(savedPitch) ? savedPitch : (prev?.aiPitch || null);
        const savedDm = typeof enr?.outreach_dm === 'string' ? enr.outreach_dm.trim() : '';
        const dm = savedDm && !revealsSource(savedDm) ? savedDm : null;
        const greetName = String(enr?.founder_name || added?.contact_name || '').trim().split(' ')[0] || 'there';
        const target = companyName || 'your product';

        return {
            id: String(row.id),
            company,
            companyName,
            author,
            signal: row.title || 'Untitled signal',
            sourceUrl,
            sourceHost: hostLabel(row.url),
            websiteUrl: resolvedSite,
            category: row.category || '',
            confidenceTier: row.confidence_tier || '',
            source: SOURCE_LABELS[slug] || String(row.source || slug),
            sourceSlug: slug,
            kind: SOURCE_KIND[slug] || kindFromTags(stack),
            added,
            comfortScore: comfort,
            score,
            statusKey,
            status: STATUS_LABELS[statusKey] || 'New',
            archived: statusKey === 'archived',
            pinned: PINNED.has(statusKey),
            contactName: author || company,
            contactEmail: row.contact_email || null,
            contactEmails: list(enr?.contact_emails, prev?.contactEmails).filter((e) => e && typeof e.email === 'string'),
            contactSocialUrl: row.contact_social_url ? safeUrl(row.contact_social_url) : null,
            socials: list(enr?.socials, prev?.socials).filter((s) => s && typeof s.url === 'string'),
            people: withAddedPerson(list(enr?.people, prev?.people).filter((p) => p && typeof p.name === 'string'), added),
            founderName: enr?.founder_name || prev?.founderName || null,
            founderRole: enr?.founder_role || prev?.founderRole || null,
            emailSource: row.email_source || null,
            mxVerified: Boolean(row.mx_verified),
            emailStatus: typeof row.email_status === 'string' ? row.email_status : null,
            emailCheckedFor: typeof row.email_checked_for === 'string' ? row.email_checked_for : null,
            techStack: stack.map((t) => t.replace(/_/g, ' ')),
            reasons: rationale.filter((r) => r !== radarEntry && !isCaution(r)),
            cautions: rationale.filter((r) => isCaution(r)),
            createdAt: row.created_at || null,
            // News about the company brings an old lead back: its days on the Active list count from then.
            activeSince: row.news_at || row.created_at || null,
            companySummary: (typeof enr?.company_summary === 'string' && enr.company_summary) || prev?.companySummary || null,
            companyMatch: enr ? enr.company_match : prev?.companyMatch,
            siteRejected: enr ? (Array.isArray(enr.sites_rejected) ? enr.sites_rejected : []).find((s) => s && typeof s.url === 'string') || null : prev?.siteRejected || null,
            detectedGaps: list(enr?.detected_gaps, prev?.detectedGaps).filter((g) => typeof g === 'string'),
            pagesChecked: list(enr?.pages_checked, prev?.pagesChecked),
            researched: Boolean(enr || prev?.researched),
            // Fallback text names no source: no post title, no username, no host. Only a real company name.
            emailSubject: prev?.emailSubject || (companyName ? `quick idea for ${companyName}` : 'quick idea'),
            emailPitch: pitch || prev?.emailPitch || `Hi ${greetName},\n\nI came across ${target} and liked what you're building. I had a quick idea for how it could come across in its first few seconds.\n\nMost visitors decide in a few seconds whether a product is for them, so a short, clear piece that shows the product doing its job tends to do more than another paragraph of copy. It also gives you something you can reuse on your site, in demos and on social.\n\nHappy to put together a rough example for you first, no strings attached. Would that be useful?`,
            dmPitch: dm || prev?.dmPitch || `Hi ${greetName}, came across ${target} and had a quick idea for how it comes across in its first few seconds. Happy to mock up a rough example first if that's useful?`,
            nextFollowUpAt: row.next_follow_up_at || null,
            aiPitch: pitch,
        };
    }

    // A score's reasons hold minuses too ("Old signal", a low AI verdict). Only pluses get a tick or a chip.
    function isCaution(reason) {
        return /^(old signal|ai triage: low|ai fit:\s*[0-4]\b|no contact|non-company)/i.test(reason);
    }

    // Days left before an untouched lead leaves Active: 14 days, 30 for YouTube. Leads in a conversation never expire.
    function daysLeft(lead) {
        if (lead.pinned || lead.archived || !lead.activeSince) return null;
        const age = (Date.now() - new Date(lead.activeSince).getTime()) / 86400000;
        if (Number.isNaN(age)) return null;
        return Math.max(0, Math.ceil((lead.sourceSlug === 'youtube' ? 30 : 14) - age));
    }

    function whyChips(lead) {
        const chips = lead.reasons.map((r) => r.replace(/^(Also (?:raised|hiring|launched)):.*$/, '$1').replace(/\s*\(.*\)\s*$/, '')).filter((r) => r.length <= 34).slice(0, 2);
        if (!chips.length) chips.push(`Seen on ${lead.source}`);
        return chips;
    }

    // ---------- state ----------
    const state = {
        route: 'leads',
        leadTab: 'active',
        kind: 'all',
        source: '',
        shortlist: null,
        cleanup: null,
        search: '',
        sort: 'score',
        shown: 20,
        leads: [],
        loaded: false,
        loadFailed: false,
        waking: false,
        due: [],
        today: null,
        todayErrors: new Map(),
        sending: new Set(),
        outcomes: null,
        team: [],
        conversion: null,
        conversionAt: 0,
        usage: null,
        senders: [],
        runs: [],
        suppressions: [],
        outreachTab: 'due',
        currentLeadId: null,
        pitchMode: 'email',
        researching: null,
        researchResult: null,
        similar: new Map(),
        agencyMode: 'video_creative',
        menuLeadId: null,
        profile: null,
        footers: {},
        history: new Map(),
        editContact: false,
    };
    const BEST = 3;
    const WAKING = 'Waking the server. This can take a minute.';
    const leadById = (id) => state.leads.find((l) => l.id === String(id));

    // ---------- routing: the address says where you are, so Back (and the iOS back swipe) work ----------
    const SCREENS = ['leads', 'today', 'dossier', 'outreach', 'sources', 'stats', 'settings', 'plans'];
    const TITLES = { leads: 'Leads', today: 'Today', dossier: 'Lead', outreach: 'Outreach', sources: 'Sources', stats: 'Stats', settings: 'Settings', plans: 'Plans' };

    function go(route, leadId) {
        const hash = route === 'dossier' && leadId ? `#lead/${encodeURIComponent(leadId)}` : `#${route}`;
        if (location.hash === hash) show();
        else location.hash = hash;
    }

    function parseHash() {
        const raw = location.hash.slice(1);
        const m = raw.match(/^lead\/(\d+)$/);
        if (m) return { route: 'dossier', leadId: m[1] };
        return { route: SCREENS.includes(raw) && raw !== 'dossier' ? raw : 'leads', leadId: null };
    }

    function show() {
        const { route, leadId } = parseHash();
        closePeek(false);
        closeMenus();
        if (leadId && leadId !== state.currentLeadId) {
            state.currentLeadId = leadId;
            state.researchResult = null;
            state.pitchMode = 'email';
            state.editContact = false;
        }
        state.route = route;
        qsa('.screen').forEach((s) => s.classList.toggle('on', s.dataset.screen === route));
        const navRoute = route === 'dossier' ? 'leads' : route;
        qsa('.rail [data-go], .tabbar [data-go]').forEach((b) => {
            if (b.dataset.go === navRoute) b.setAttribute('aria-current', 'page');
            else b.removeAttribute('aria-current');
        });
        const screen = qs(`.screen[data-screen="${route}"]`);
        screen.scrollTop = 0;
        updatePhoneTitle();
        renderRoute();
        if (route === 'today') loadToday();
        requestAnimationFrame(() => qsa('.seg', screen).forEach(placeInd));
        document.title = route === 'dossier' && leadById(state.currentLeadId)
            ? `${leadById(state.currentLeadId).company} · Beakon`
            : `${TITLES[route]} · Beakon`;
    }

    function renderRoute() {
        if (state.route === 'leads') renderLeads();
        if (state.route === 'dossier') renderDossier();
        if (state.route === 'today') renderToday();
        if (state.route === 'outreach') renderOutreach();
        if (state.route === 'stats') {
            renderStats();
            if (Date.now() - state.conversionAt > 30000) { state.conversionAt = Date.now(); loadConversion(); loadOutcomes(); }
        }
        if (state.route === 'settings') renderTeam();
        if (state.route === 'plans') renderPlans();
    }

    // On a phone the big title scrolls away and its name moves into the top bar, as in iOS.
    function updatePhoneTitle() {
        const screen = qs('.screen.on');
        const scrolled = screen && screen.scrollTop > 48;
        qs('.phone-top').classList.toggle('scrolled', Boolean(scrolled));
        const h = screen ? qs('h1', screen) : null;
        $('phone-title').textContent = scrolled && h ? h.textContent : 'Beakon';
    }
    qsa('.screen').forEach((s) => s.addEventListener('scroll', () => requestAnimationFrame(updatePhoneTitle), { passive: true }));

    // ---------- segmented controls ----------
    function placeInd(seg) {
        const on = qs('button[aria-pressed="true"]', seg);
        const ind = qs('.ind', seg);
        if (!on || !ind || !seg.offsetWidth) return;
        ind.style.width = `${on.offsetWidth}px`;
        ind.style.transform = `translateX(${on.offsetLeft}px)`;
    }
    function pressSeg(seg, btn) {
        qsa('button', seg).forEach((b) => b.setAttribute('aria-pressed', String(b === btn)));
        placeInd(seg);
    }
    new ResizeObserver(() => qsa('.screen.on .seg').forEach(placeInd)).observe($('main'));
    // A button also grows after the first paint, when its count arrives or the font loads; its highlight follows.
    const segSizes = new ResizeObserver((entries) => new Set(entries.map((e) => e.target.closest('.seg'))).forEach((seg) => seg && placeInd(seg)));
    qsa('.seg button').forEach((button) => segSizes.observe(button));

    // What the last mailbox check said about the address shown, if it was for that address.
    const INBOX_LABELS = {
        safe: ['ok', 'Inbox exists'], valid: ['ok', 'Domain takes mail'], role_account: ['warn', 'Shared inbox'],
        catch_all: ['warn', 'Can\'t confirm inbox'], inbox_full: ['warn', 'Inbox full'], unknown: ['warn', 'No clear answer'],
        invalid: ['warn', 'Would bounce'], disabled: ['warn', 'Would bounce'], disposable: ['warn', 'Throwaway inbox'],
        spamtrap: ['warn', 'Spam trap'],
    };
    function inboxPill(l) {
        if (!l.emailStatus || !l.contactEmail || l.emailCheckedFor !== l.contactEmail.trim().toLowerCase()) return '';
        const hit = INBOX_LABELS[l.emailStatus];
        return hit ? ` <span class="pill ${hit[0]}">${escapeHtml(hit[1])}</span>` : '';
    }

    // ---------- counts in the chrome ----------
    function renderCounts() {
        const active = state.leads.filter((l) => !l.archived);
        const total = state.leads.length;
        $('nav-leads-count').textContent = state.loaded ? String(active.length) : '';
        const due = state.due.length + active.filter((l) => l.statusKey === 'contacted' && followDue(l)).length;
        $('nav-outreach-count').textContent = due ? `${due}` : '';
        $('tab-badge').hidden = !due;
        $('tab-badge').textContent = String(due);
        const now = state.due.filter((o) => o.channel === 'email' && o.planned_india && o.planned_india.slice(0, 10) <= indiaToday()).length;
        $('nav-today-count').textContent = now ? String(now) : '';
        $('today-badge').hidden = !now;
        $('today-badge').textContent = String(now);
        // Found by scans this month, counted on the server; the bar compares it with last month. No cap exists.
        const usage = state.usage;
        const month = usage ? Number(usage.found_this_month) || 0 : 0;
        const last = usage ? Number(usage.found_last_month) || 0 : 0;
        $('quota-text').textContent = usage ? String(month) : '–';
        $('quota-bar').dataset.w = String(Math.min(1, month / Math.max(1, month, last)));
        $('active-n').textContent = String(active.length);
        $('archive-n').textContent = String(total - active.length);
        paint(qs('.rail'));
    }

    // ---------- Leads ----------
    function filteredLeads() {
        const pool = state.leads.filter((l) => (state.leadTab === 'archive' ? l.archived : !l.archived));
        const q = state.search.trim().toLowerCase();
        const out = pool.filter((l) => {
            if (state.kind !== 'all' && l.kind !== state.kind) return false;
            if (state.source && l.source !== state.source) return false;
            if (!q) return true;
            return [l.company, l.author, l.signal, l.source, l.websiteUrl, ...l.techStack, ...l.people.map((p) => p.name)]
                .some((f) => String(f ?? '').toLowerCase().includes(q));
        });
        out.sort((a, b) => (state.sort === 'newest'
            ? new Date(b.activeSince || 0) - new Date(a.activeSince || 0)
            : b.score - a.score));
        return out;
    }

    // Every source the stored leads came from, scans and people alike.
    function renderSourceFilter() {
        const names = [...new Set(state.leads.map((l) => l.source))].sort((a, b) => a.localeCompare(b));
        if (state.source && !names.includes(state.source)) state.source = '';
        const box = $('source-filter');
        const key = names.join('\n');
        if (box.dataset.names !== key) {
            box.dataset.names = key;
            box.innerHTML = '<option value="">All sources</option>' + names.map((n) => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join('');
        }
        box.value = state.source;
    }

    function renderLeads(fresh = new Set()) {
        renderCounts();
        renderSourceFilter();
        const active = state.leads.filter((l) => !l.archived);
        const newToday = active.filter((l) => l.createdAt && Date.now() - new Date(l.createdAt).getTime() < 86400000).length;
        const hour = new Date().getHours();
        const greet = hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';
        $('leads-title').textContent = !state.loaded ? 'Your leads'
            : newToday ? `${greet}. ${newToday} new lead${newToday === 1 ? '' : 's'}.` : `${greet}.`;
        $('leads-sub').textContent = state.leadTab === 'archive'
            ? 'Archived leads. Restore one to bring it back.'
            : 'Sorted by how ready they are to hear from you.';

        const all = filteredLeads();
        const browsing = state.leadTab === 'active' && state.kind === 'all' && !state.source && !state.search.trim() && state.sort === 'score';
        const ready = renderShortlist(browsing);
        const best = browsing && !ready ? all.slice(0, BEST) : [];
        renderBest(best);
        const rest = all.slice(best.length);
        const list = $('lead-list');

        if (!state.loaded) {
            list.innerHTML = '<li class="skeleton"></li><li class="skeleton"></li><li class="skeleton"></li>';
            $('list-info').textContent = state.waking ? WAKING : 'Loading';
            $('more-btn').hidden = true;
            return;
        }
        if (!rest.length) {
            const msg = state.loadFailed ? '<b>Can\'t reach the server</b>Start the API, then reload this page.'
                : !state.leads.length ? '<b>No leads yet</b>Press Find leads to run your first scan.'
                    : best.length || ready ? '<b>That\'s everyone</b>Your best leads are above.'
                        : '<b>Nothing matches</b>Try another filter or search.';
            list.innerHTML = `<li class="empty">${msg}</li>`;
        } else if (state.leadTab === 'archive') {
            list.innerHTML = rest.slice(0, state.shown).map((l) => `<li><div class="row static">
                <span class="tile ${tileClass(l.company)}" aria-hidden="true">${escapeHtml(initials(l.company))}</span>
                <span class="who"><b>${escapeHtml(l.company)}</b><p>${escapeHtml(l.signal)}</p></span>
                <span class="acts"><button class="btn quiet sm" type="button" data-open="${escapeHtml(l.id)}">View</button><button class="btn sm" type="button" data-restore="${escapeHtml(l.id)}">Restore</button></span>
            </div></li>`).join('');
        } else {
            let k = 0;
            list.innerHTML = rest.slice(0, state.shown).map((l) => {
                const left = daysLeft(l);
                const enter = fresh.has(l.id) ? ' enter' : '';
                const delay = fresh.has(l.id) ? k++ : 0;
                return `<li><button class="row${enter}" type="button" data-open="${escapeHtml(l.id)}" data-dl="${delay}" aria-current="${l.id === state.currentLeadId && $('peek').classList.contains('open')}">
                    <span class="tile ${tileClass(l.company)}" aria-hidden="true">${escapeHtml(initials(l.company))}</span>
                    <span class="who"><b>${escapeHtml(l.company)}</b><p>${escapeHtml(l.signal)}</p><span class="chips">${whyChips(l).map((w, j) => `<span class="${j === 0 && l.score >= 70 ? 'hot' : ''}">${escapeHtml(w)}</span>`).join('')}</span></span>
                    <span class="when">${escapeHtml(timeAgo(l.createdAt))}<small>${escapeHtml(l.source)}</small>${left !== null && left <= 3 ? `<small class="expires">Leaves Active in ${left} d</small>` : ''}${l.pinned ? `<small>${escapeHtml(l.status)}</small>` : ''}</span>
                    ${dial(l.score, 'sm')}</button></li>`;
            }).join('');
            qsa('.row.enter', list).forEach((r) => r.style.setProperty('--dl', `${Number(r.dataset.dl) * 55}ms`));
        }
        paint(list);
        const shown = Math.min(state.shown, rest.length);
        $('list-info').textContent = rest.length ? `${best.length + shown} of ${all.length}` : '';
        $('more-btn').hidden = rest.length <= state.shown;
        $('archive-note').hidden = state.leadTab === 'archive';
    }

    const MISSED = { company: ['had a site we couldn\'t match to the company', 'had a site we couldn\'t match to the company'], site: ['had no working site of its own', 'had no working site of their own'], contact: ['had no contact we could prove', 'had no contact we could prove'], pitch: ['got no pitch worth sending', 'got no pitch worth sending'], reason: ['had no fresh reason to write', 'had no fresh reason to write'], score: ['turned out a weak fit', 'turned out weak fits'] };
    // One or two sentences on where the list stands: what is ready, and what the others lacked.
    function shortlistNote(s) {
        const n = s.leads.length;
        const lead = (k) => `${k} lead${k === 1 ? '' : 's'}`;
        const said = [];
        if (n) said.push(`${lead(n)} with a contact we can prove and a pitch. Nothing is sent until you send it.`);
        else if (s.working) said.push('Beakon is researching your best leads. The first ones show up here within minutes.');
        else if (!s.ai_ready) said.push('Beakon needs a Gemini or Groq key to research leads by itself.');
        else if (s.checked_today) said.push('None of today\'s leads is ready to pitch yet.');
        if (n && s.working) said.push('Still looking for better ones.');
        const missed = Object.entries(s.missed || {}).filter(([k, v]) => MISSED[k] && v > 0).sort((a, b) => b[1] - a[1]);
        if (n < s.size && !s.working && missed.length) {
            said.push(`Of ${s.checked_today} checked in the last day, ${missed.map(([k, v]) => `${v} ${MISSED[k][v === 1 ? 0 : 1]}`).join(', ')}.`);
        }
        return said.join(' ');
    }

    // The leads Beakon found ready by itself. True when there are any: they take the place of "Best lead today".
    function renderShortlist(browsing) {
        const s = state.shortlist;
        // One that was contacted, archived or marked not a fit since the list was made is gone at once.
        const open = s ? s.leads.filter((x) => ['new', 'qualified'].includes(leadById(String(x.lead_id))?.statusKey)) : [];
        const note = s ? shortlistNote({ ...s, leads: open }) : '';
        $('shortlist').hidden = !browsing || !note;
        if ($('shortlist').hidden) return false;
        $('short-sub').textContent = note;
        $('short-list').innerHTML = open.map((x) => {
            const c = x.contact;
            const who = [c.name, c.role].filter(Boolean).join(', ');
            const where = c.kind === 'email' ? escapeHtml(c.value) : `<a href="${escapeHtml(safeUrl(c.value))}" target="_blank" rel="noopener noreferrer">${c.kind === 'x' ? 'X profile' : 'LinkedIn profile'}</a>`;
            const proof = c.proof_url ? `<a href="${escapeHtml(safeUrl(c.proof_url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(c.proof)}</a>` : escapeHtml(c.proof);
            const name = x.company_name || x.reason.signal;
            const age = `${x.reason.dated ? '' : 'found '}${timeAgo(x.reason.date)} ago`;
            return `<li><span class="tile ${tileClass(name)}" aria-hidden="true">${escapeHtml(initials(name))}</span>
                <div><b>${escapeHtml(name)}</b>
                <p><strong>${escapeHtml(x.reason.label)}</strong>, <a href="${escapeHtml(safeUrl(x.reason.url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(age)}</a>. ${escapeHtml(x.summary)}</p>
                <p><strong>${who ? `${escapeHtml(who)}: ` : ''}${where}</strong> (${proof})</p>
                <details><summary>${c.kind === 'email' ? 'Read the email' : 'Read the message'}</summary><p>${escapeHtml(x.pitch)}</p></details></div>
                <button class="btn sm" type="button" data-short-open="${escapeHtml(String(x.lead_id))}">Open lead</button></li>`;
        }).join('');
        return open.length > 0;
    }

    let shortlistTimer = 0;
    async function loadShortlist() {
        clearTimeout(shortlistTimer);
        try {
            const resp = await apiFetch(`${API_BASE}/api/leads/shortlist`, { signal: AbortSignal.timeout(10000) });
            if (!resp.ok) return;
            const body = await resp.json();
            if (!body || !Array.isArray(body.leads)) return;
            const before = state.shortlist ? state.shortlist.checked_today : null;
            state.shortlist = body;
            // Research changes the leads too: new contacts, pitches and scores.
            if (before !== null && before !== body.checked_today) await loadLeads(true);
        } catch {
            return;
        }
        if (state.route === 'leads' && !qs('#short-list details[open]')) renderLeads();
        // Only while Beakon is at work and the page is looked at: polling an idle app would keep a free host awake.
        if (state.shortlist.working && !document.hidden) shortlistTimer = setTimeout(loadShortlist, 20000);
    }

    function renderBest(best) {
        const wrap = $('best');
        wrap.hidden = !best.length;
        if (!best.length) return;
        const track = $('best-track');
        const ids = best.map((l) => l.id).join();
        if (track.dataset.ids !== ids) {
            track.dataset.ids = ids;
            track.innerHTML = best.map((l, i) => `<div class="feature" role="group" aria-roledescription="slide" aria-label="${i + 1} of ${best.length}">
                ${dial(l.score, '', 0)}
                <div><small>${i === 0 ? 'Best lead today' : `Also worth a look, #${i + 1}`}</small><h2>${escapeHtml(l.company)}</h2><p>${escapeHtml(l.signal)}</p><div class="chips">${whyChips(l).map((w) => `<span>${escapeHtml(w)}</span>`).join('')}</div></div>
                <button class="btn" type="button" data-open="${escapeHtml(l.id)}">See the pitch</button></div>`).join('');
            $('best-dots').innerHTML = best.map((_, i) => `<button type="button" aria-label="Show lead ${i + 1} of ${best.length}" data-best-go="${i}"></button>`).join('');
            track.scrollLeft = 0;
            fillDials(track);
        }
        syncBest();
    }

    function bestIndex() {
        const track = $('best-track');
        const slides = Array.from(track.children);
        let best = 0;
        let dist = Infinity;
        slides.forEach((el, i) => {
            const d = Math.abs(el.offsetLeft - track.offsetLeft - track.scrollLeft);
            if (d < dist) { dist = d; best = i; }
        });
        return best;
    }
    function syncBest() {
        const n = $('best-track').children.length;
        const i = bestIndex();
        qsa('#best-dots button').forEach((b, k) => b.setAttribute('aria-current', String(k === i)));
        $('best-count').textContent = n > 1 ? `${i + 1} of ${n}` : '';
        qs('[data-best-step="-1"]').disabled = i === 0;
        qs('[data-best-step="1"]').disabled = i >= n - 1;
        $('best-dots').hidden = n < 2;
    }
    function bestGo(i) {
        const track = $('best-track');
        const slides = track.children;
        const el = slides[Math.max(0, Math.min(slides.length - 1, i))];
        if (el) track.scrollTo({ left: el.offsetLeft - track.offsetLeft, behavior: reduceMotion() ? 'auto' : 'smooth' });
    }
    let bestRaf = 0;
    $('best-track').addEventListener('scroll', () => { cancelAnimationFrame(bestRaf); bestRaf = requestAnimationFrame(syncBest); }, { passive: true });

    // ---------- quick look ----------
    let peekOpener = null;
    function openPeek(id, opener) {
        const l = leadById(id);
        if (!l) return;
        // On a phone the full dossier is one tap away; the sheet is the quick look.
        state.currentLeadId = l.id;
        peekOpener = opener || null;
        const peek = $('peek');
        const person = l.people[0] || (l.founderName ? { name: l.founderName, role: l.founderRole } : null);
        peek.innerHTML = `<div class="handle" aria-hidden="true"></div>
            <div class="p-top"><span class="tile ${tileClass(l.company)}" aria-hidden="true">${escapeHtml(initials(l.company))}</span><div><h2>${escapeHtml(l.company)}</h2><p>${escapeHtml(l.signal)}</p></div>
            <button class="x" type="button" aria-label="Close" data-close><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div>
            <div class="score-row">${dial(l.score, '', 0)}<ul class="checks">${whyChips(l).map((w) => `<li>${escapeHtml(w)}</li>`).join('')}<li>Seen on ${escapeHtml(l.source)}, ${escapeHtml(timeAgo(l.createdAt))} ago</li></ul></div>
            <div class="blk"><h3>Who to talk to</h3>${person
                ? `<div class="person"><span class="av" aria-hidden="true">${escapeHtml(initials(person.name))}</span><span>${escapeHtml(person.name)}<small>${escapeHtml(person.role || 'Decision maker')}</small></span></div>`
                : `<p class="hint">${l.researched ? 'No one named on their site.' : 'Research finds the people in charge.'}</p>`}</div>
            <div class="blk"><h3>Suggested pitch</h3><div class="pitch">${escapeHtml(l.emailPitch)}</div></div>
            <div class="acts"><button class="btn" type="button" data-dossier="${escapeHtml(l.id)}">Open full dossier</button><button class="btn quiet" type="button" data-copy-pitch="${escapeHtml(l.id)}">Copy pitch</button></div>`;
        peek.classList.add('open');
        peek.setAttribute('aria-hidden', 'false');
        $('scrim').classList.add('on');
        qsa('#lead-list .row').forEach((r) => r.setAttribute('aria-current', String(r.dataset.open === l.id)));
        fillDials(peek);
        peek.scrollTop = 0;
        qs('[data-close]', peek).focus({ preventScroll: true });
    }

    function closePeek(returnFocus = true) {
        const peek = $('peek');
        if (!peek.classList.contains('open')) return;
        peek.style.transform = '';
        peek.classList.remove('open', 'dragging');
        peek.setAttribute('aria-hidden', 'true');
        $('scrim').classList.remove('on');
        qsa('#lead-list .row').forEach((r) => r.setAttribute('aria-current', 'false'));
        if (returnFocus && peekOpener && peekOpener.isConnected) peekOpener.focus({ preventScroll: true });
    }

    // Phone: flick the sheet down to close it. Speed counts as much as distance; dragging up meets friction.
    (() => {
        const peek = $('peek');
        let y0 = null;
        let t0 = 0;
        let pointer = null;
        peek.addEventListener('pointerdown', (e) => {
            if (!isPhone() || y0 !== null || peek.scrollTop > 0) return;
            if (e.target.closest('button, a, input, textarea, select')) return;
            y0 = e.clientY; t0 = performance.now(); pointer = e.pointerId;
            peek.setPointerCapture(pointer);
            peek.classList.add('dragging');
        });
        peek.addEventListener('pointermove', (e) => {
            if (y0 === null || e.pointerId !== pointer) return;
            const dy = e.clientY - y0;
            peek.style.transform = `translateY(${dy > 0 ? dy : -Math.sqrt(-dy) * 2}px)`;
        });
        const end = (e) => {
            if (y0 === null || e.pointerId !== pointer) return;
            const dy = e.clientY - y0;
            const v = Math.abs(dy) / Math.max(1, performance.now() - t0);
            y0 = null;
            peek.classList.remove('dragging');
            if (dy > peek.offsetHeight * 0.25 || (dy > 10 && v > 0.11)) closePeek();
            else peek.style.transform = '';
        };
        peek.addEventListener('pointerup', end);
        peek.addEventListener('pointercancel', end);
    })();

    // ---------- Dossier ----------
    const RESEARCH_STEPS = [
        ['home', 'Reading their homepage'],
        ['pages', 'Checking about, team and contact pages'],
        ['people', 'Finding the people in charge'],
        ['email', 'Checking which emails can receive mail'],
        ['pitch', 'Writing a fresh pitch'],
    ];

    function researchBox(lead) {
        const running = state.researching === lead.id;
        const result = state.researchResult && state.researchResult.id === lead.id ? state.researchResult : null;
        if (!running && !result) return '';
        const notes = result ? result.notes : {};
        return `<div class="research${running ? ' busy' : ''}" id="research-box" aria-live="polite"><b>${running ? `Researching ${escapeHtml(lead.company)}. This takes up to a minute.` : 'Research done'}</b>
            <ol>${RESEARCH_STEPS.map(([key, label]) => `<li data-step="${key}"><i aria-hidden="true"></i>${escapeHtml(label)}${notes[key] ? `<small>${escapeHtml(notes[key])}</small>` : ''}</li>`).join('')}</ol></div>`;
    }

    function renderDossier() {
        const el = $('dossier');
        const l = leadById(state.currentLeadId);
        const back = `<button class="back" type="button" data-go="leads"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 6l-6 6 6 6"/></svg>Leads</button>`;
        if (!l) {
            el.innerHTML = `${back}<div class="empty"><b>${state.loaded ? 'Lead not found' : 'Loading lead'}</b>${state.loaded ? 'It may have been deleted.' : ''}</div>`;
            return;
        }
        const people = l.people.length ? l.people
            : (l.founderName ? [{ name: l.founderName, role: l.founderRole }] : []);
        const altEmails = l.contactEmails.map((e) => e.email).filter((e, i, a) => a.indexOf(e) === i);
        const socials = l.socials.length ? l.socials
            : (l.contactSocialUrl && l.contactSocialUrl !== '#' ? [{ platform: hostLabel(l.contactSocialUrl), url: l.contactSocialUrl }] : []);
        const isEmail = state.pitchMode === 'email';
        const draft = showDraft(l);
        const booked = l.statusKey === 'booked';
        document.title = `${l.company} · Beakon`;

        el.innerHTML = `${back}
            <div class="d-head"><span class="tile ${tileClass(l.company)}" aria-hidden="true">${escapeHtml(initials(l.company))}</span>
                <div><h1>${escapeHtml(l.company)}</h1><p>${escapeHtml(l.signal)}</p></div>
                <div class="right">
                    <button class="btn quiet sm" type="button" data-research="${l.researched ? 'force' : 'first'}">${l.researched ? 'Research again' : 'Research'}</button>
                    ${l.archived
                        ? `<button class="btn quiet sm" type="button" data-restore="${escapeHtml(l.id)}">Restore</button>`
                        : `<button class="btn quiet sm" type="button" data-skip>Not a fit</button>`}
                    <button class="btn quiet sm" type="button" data-delete-lead>Delete</button>
                    <button class="btn quiet sm" type="button" data-log>Log contact</button>
                    <button class="btn sm${booked ? ' quiet' : ''}" type="button" data-book aria-pressed="${booked}">${booked ? '✓ Booked' : 'Mark booked'}</button>
                </div></div>
            ${researchBox(l)}
            <div class="facts">
                <div><small>Website</small>${l.websiteUrl ? `<a href="${escapeHtml(safeUrl(l.websiteUrl))}" target="_blank" rel="noopener noreferrer">${escapeHtml(hostLabel(l.websiteUrl))}</a>` : '<b>Not found yet</b>'}</div>
                <div><small>${l.added ? 'Added from' : 'Found on'}</small>${foundLink(l)}</div>
                <div><small>Fit</small><b>${escapeHtml((l.confidenceTier || 'unrated').replace(/_/g, ' '))}</b></div>
                <div><small>Stage</small><label class="select"><span class="visually-hidden">Stage</span><select id="stage-select">${STAGES.map((k) => `<option value="${k}"${k === l.statusKey ? ' selected' : ''}>${escapeHtml(STATUS_LABELS[k])}</option>`).join('')}</select></label></div>
            </div>
            <div class="grid2">
                <div class="stack">
                    <div class="card"><div class="score-row">${dial(l.score, '', 0)}<div><h2>Why now</h2><ul class="checks mt-s">${(l.reasons.length ? l.reasons : [`Seen on ${l.source}`]).slice(0, 6).map((r) => `<li>${escapeHtml(r)}</li>`).join('')}</ul></div></div>
                        ${l.cautions.length ? `<div class="blk"><h3>Holding it back</h3><ul class="checks minus">${l.cautions.slice(0, 4).map((r) => `<li>${escapeHtml(r)}</li>`).join('')}</ul></div>` : ''}</div>
                    <div class="card"><h2>What we noticed</h2>
                        ${siteDoubt(l) ? `<p class="hint">${escapeHtml(siteDoubt(l))}</p>` : ''}
                        ${l.researched
                            ? `${l.companySummary ? `<p class="hint">${escapeHtml(l.companySummary)}</p>` : ''}
                               ${l.detectedGaps.length ? `<div class="gaps">${l.detectedGaps.map((g) => `<div class="gap">${escapeHtml(g)}</div>`).join('')}</div>` : '<p class="hint">No obvious gaps on their site.</p>'}`
                            : '<p class="hint">Research reads their site and lists what\'s missing, like a demo video or a clear launch page.</p>'}
                        ${l.techStack.length ? `<div class="chips mt">${l.techStack.slice(0, 12).map((t) => `<span>${escapeHtml(t)}</span>`).join('')}</div>` : ''}
                    </div>
                    ${addedCard(l)}
                    <div class="card"><h2>Activity</h2>
                        <div class="track">
                            <label class="field">Next follow-up<input type="date" id="follow-date" value="${escapeHtml(l.nextFollowUpAt ? dateInputValue(l.nextFollowUpAt) : '')}"></label>
                            <p class="hint">${l.nextFollowUpAt ? `${followDue(l) ? 'Due' : 'Reminder'} ${escapeHtml(dayLabel(l.nextFollowUpAt))}.` : 'No reminder set. Logging a message sets one.'}</p>
                            <div class="acts"><button class="btn sm" type="button" data-log>Log contact</button><button class="btn quiet sm" type="button" data-menu="reply" data-lead="${escapeHtml(l.id)}" aria-haspopup="menu" aria-expanded="false">Log reply</button>${l.nextFollowUpAt ? '<button class="btn quiet sm" type="button" data-clear-follow>Clear reminder</button>' : ''}</div>
                        </div>
                        <ul class="history" id="history" aria-label="Messages and replies">${historyItems(l)}</ul>
                        <ul class="timeline">
                        <li>Found on ${escapeHtml(l.source)}<small>${escapeHtml(shortDate(l.createdAt) || 'Recently')}</small></li>
                        ${l.researched ? `<li>Researched: ${l.pagesChecked.length} page${l.pagesChecked.length === 1 ? '' : 's'} read, ${people.length} ${people.length === 1 ? 'person' : 'people'} found</li>` : ''}
                    </ul></div>
                </div>
                <div class="stack">
                    <div class="card"><h2>Who to talk to</h2>
                        <div class="people">${people.length ? people.map((p) => {
                            let badge = '';
                            if (p.email && p.email_status === 'found') {
                                badge = `<button type="button" class="pill" data-pick-email="${escapeHtml(p.email)}" aria-pressed="${p.email === l.contactEmail}">${escapeHtml(p.email)}</button><span class="pill ok">Email found</span>`;
                            } else if (p.email && p.email_status === 'guessed') {
                                badge = `<span class="pill warn" title="Not published: follows the address pattern of a colleague's published email. Check before sending.">${escapeHtml(p.email)}, guessed</span>`;
                            }
                            const links = [['LinkedIn', p.linkedin], ['X', p.x]].filter(([, u]) => typeof u === 'string' && safeUrl(u) !== '#');
                            return `<div class="person"><span class="av" aria-hidden="true">${escapeHtml(initials(p.name))}</span><span>${escapeHtml(p.name)}<small>${escapeHtml(p.role || 'Decision maker')}</small></span>
                                ${badge || links.length ? `<span class="chips">${badge}${links.map(([label, u]) => `<a class="pill acc" href="${escapeHtml(safeUrl(u))}" target="_blank" rel="noopener noreferrer">${label}</a>`).join('')}</span>` : ''}</div>`;
                        }).join('') : `<p class="hint">${l.researched ? 'No one named on their site yet.' : 'Run research to find the founders and decision makers.'}</p>`}</div>
                        <div class="blk"><h3>Send to <button class="btn quiet sm" type="button" data-edit-contact aria-expanded="${state.editContact}">${state.editContact ? 'Close' : 'Edit'}</button></h3>
                            ${state.editContact ? `<form class="contact-edit" id="contact-form"><label class="field">Email you found<input type="email" id="ct-email" maxlength="255" autocomplete="off" value="${escapeHtml(l.contactEmail || '')}" placeholder="name@company.com"></label><label class="field">Profile link<input type="url" id="ct-social" maxlength="512" autocomplete="off" value="${escapeHtml(l.contactSocialUrl && l.contactSocialUrl !== '#' ? l.contactSocialUrl : '')}" placeholder="https://www.linkedin.com/in/…"></label><div class="acts"><button class="btn sm" type="submit">Save contact</button></div></form>` : ''}
                            ${l.contactEmail
                            ? `<p class="mt-s"><b>${escapeHtml(l.contactEmail)}</b> <span class="pill ${l.mxVerified ? 'ok' : ''}">${l.mxVerified ? 'Receives mail' : 'Not checked'}</span>${inboxPill(l)} <button class="btn quiet sm" type="button" data-check-email>Check inbox</button></p>`
                            : `<p class="hint">${l.mxVerified ? 'Their domain receives mail, but no public address was found.' : 'No email found yet.'}</p>`}
                            ${altEmails.length > 1 ? `<div class="chips mt-s">${altEmails.map((e) => `<button type="button" class="pill" data-pick-email="${escapeHtml(e)}" aria-pressed="${e === l.contactEmail}">${escapeHtml(e)}</button>`).join('')}</div>` : ''}
                        </div>
                        ${socials.length ? `<div class="links">${socials.filter((s) => safeUrl(s.url) !== '#').slice(0, 6).map((s) => `<a href="${escapeHtml(safeUrl(s.url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(String(s.platform || 'Social'))}</a>`).join('')}</div>` : ''}
                    </div>
                    <div class="card composer"><div class="head"><h2>Your message</h2><div class="right"><div class="seg" id="pitch-seg" role="group" aria-label="Message type"><span class="ind"></span><button type="button" aria-pressed="${isEmail}" data-pitch="email">Email</button><button type="button" aria-pressed="${!isEmail}" data-pitch="dm">DM</button></div></div></div>
                        ${isEmail && draft ? `<p class="hint">This is the waiting draft (${escapeHtml(stepName(draft.step_number).toLowerCase())}, ${draft.planned_india ? `planned for ${escapeHtml(plannedLabel(draft.planned_india))}` : 'no date yet'}). <button class="btn quiet sm" type="button" data-edit-draft="${escapeHtml(draft.id)}">Change date</button></p>` : ''}
                        ${isEmail ? `<label class="field">Subject<input id="pitch-subject" maxlength="255" value="${escapeHtml(l.emailSubject)}"></label>` : ''}
                        <label class="field">Message<textarea id="pitch-body" rows="${isEmail ? 14 : 5}" maxlength="2000">${escapeHtml(isEmail ? l.emailPitch : l.dmPitch)}</textarea></label>
                        ${isEmail ? (signature() ? `<pre class="sig" aria-label="Added under the message">${escapeHtml(signature())}</pre>` : '<p class="hint mt-s">Add your name, portfolio and work in <a href="#settings">Settings</a> and they go out with every email.</p>') : ''}
                        ${isEmail ? `<div id="footer-note">${footerNote(l)}</div>` : ''}
                        <div class="meta" id="pitch-meta"></div>
                        <div class="acts">
                            ${isEmail ? '<button class="btn" type="button" data-send>Send</button><a class="btn quiet" id="gmail-link" target="_blank" rel="noopener noreferrer">Open in Gmail</a>' : ''}
                            <button class="btn quiet" type="button" data-copy>Copy</button>
                            <button class="btn quiet" type="button" data-log-composer>Log as sent</button>
                            <button class="btn quiet" type="button" data-regenerate>New version</button>
                        </div>
                    </div>
                    <div class="card"><h2>More like ${escapeHtml(l.company)}</h2><div class="similar" id="similar"><p class="hint">Looking…</p></div></div>
                </div>
            </div>`;
        updateComposerMeta(l);
        fillDials(el);
        requestAnimationFrame(() => qsa('.seg', el).forEach(placeInd));
        if (state.researchResult && state.researchResult.id === l.id) tickResearch();
        loadSimilar(l);
        loadHistory(l);
        loadFooter(l);
    }

    function foundLink(l) {
        const text = `${l.source}, ${timeAgo(l.createdAt)} ago`;
        const url = safeUrl(l.added?.source_url || l.sourceUrl);
        return url === '#' ? `<b>${escapeHtml(text)}</b>` : `<a href="${escapeHtml(safeUrl(url))}" target="_blank" rel="noopener noreferrer">${escapeHtml(text)}</a>`;
    }

    // What came with a lead somebody added: the reason, the gap, an opener and DM drafts to copy. Beakon never sends these.
    function addedCard(l) {
        const a = l.added;
        if (!a) return '';
        const place = [a.city, a.country].filter(Boolean).join(', ');
        const facts = [['What happened', a.signal_summary], ['What they\'re missing', a.gap], ['Where', place], ['Pitch opener', a.pitch_opener]].filter(([, v]) => v);
        const drafts = (Array.isArray(a.dm_drafts) ? a.dm_drafts : []).filter((d) => d && typeof d.text === 'string');
        if (!facts.length && !drafts.length) return '';
        return `<div class="card"><h2>Added with this lead</h2>
            ${facts.map(([k, v]) => `<div class="blk"><h3>${escapeHtml(k)}</h3><p class="hint">${escapeHtml(v)}</p></div>`).join('')}
            ${drafts.map((d, i) => `<div class="blk"><h3>${escapeHtml(CHANNEL_LABELS[d.channel] || 'Message')} draft <button class="btn quiet sm" type="button" data-copy-dm="${i}">Copy</button></h3><div class="pitch">${escapeHtml(d.text)}</div></div>`).join('')}</div>`;
    }

    function historyItems(l) {
        const rows = state.history.get(l.id);
        if (!rows) return '<li><small>Loading messages…</small></li>';
        if (!rows.length) return '<li><small>No messages yet. Send one here, or log one you sent elsewhere.</small></li>';
        return rows.slice(0, 30).map((o) => {
            const manual = o.provider === 'manual';
            const channel = CHANNEL_LABELS[o.channel] || 'Message';
            let what;
            if (o.status === 'draft') what = `Email draft, ${o.planned_india ? `planned for ${plannedLabel(o.planned_india)}` : 'no date yet'}`;
            else if (o.status === 'replaced') what = 'Older draft, replaced by a newer one';
            else if (o.status === 'closed') what = 'Draft closed, you sent this one yourself';
            else if (o.status === 'sending') what = 'Email sending';
            else if (o.status === 'bounced') what = 'Email bounced';
            else if (manual) what = `${channel}, logged by you`;
            else what = 'Email sent from Beakon';
            const replied = o.status === 'positive_reply' ? '<span class="pill ok">Interested</span>' : o.status === 'replied' ? '<span class="pill">Replied</span>' : '';
            const to = o.contact_detail || o.recipient_email || '';
            const when = shortDate(o.sent_at || o.created_at);
            const removable = manual || o.status === 'draft';
            const old = o.status === 'replaced' || o.status === 'closed';
            const acts = [
                o.status === 'draft' && o.channel === 'email' ? `<button class="btn quiet sm" type="button" data-edit-draft="${escapeHtml(o.id)}">Edit</button>` : '',
                o.status === 'sent' && o.channel === 'email' ? `<button class="btn quiet sm" type="button" data-bounce="${escapeHtml(o.id)}">Bounced</button>` : '',
                o.status === 'bounced' ? `<button class="btn quiet sm" type="button" data-unbounce="${escapeHtml(o.id)}">Not bounced</button>` : '',
                removable ? `<button class="btn quiet sm" type="button" data-del-log="${escapeHtml(o.id)}" aria-label="Remove this entry">Remove</button>` : '',
            ].join('');
            return `<li><span>${escapeHtml(what)} ${replied}<small>${escapeHtml([to, when].filter(Boolean).join(' · '))}</small></span>
                <span>${acts}</span>
                ${old ? `<details><summary>${escapeHtml(o.subject)}</summary><div class="pitch">${escapeHtml(o.body)}</div></details>` : ''}
                ${o.note ? `<p class="h-note">${escapeHtml(o.note)}</p>` : ''}</li>`;
        }).join('');
    }

    function siteDoubt(l) {
        if (l.siteRejected && !l.websiteUrl) {
            const why = { for_sale: 'the address is for sale', moved: 'it leads to another company', other_company: 'it belongs to another company' }[l.siteRejected.why] || 'we couldn\'t confirm it\'s theirs';
            return `We left out ${hostLabel(l.siteRejected.url)}: ${why}.`;
        }
        if (l.websiteUrl && ['unclear', 'unanswered'].includes(l.companyMatch)) return `We couldn't confirm that ${hostLabel(l.websiteUrl)} is this company's site. Check it before you write.`;
        return '';
    }

    async function loadHistory(l) {
        try {
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(l.id)}/outreach`, { signal: AbortSignal.timeout(6000) });
            if (!resp.ok) return;
            const rows = await resp.json();
            if (!Array.isArray(rows)) return;
            state.history.set(l.id, rows.filter((r) => r && typeof r === 'object'));
        } catch {
            return;
        }
        const box = $('history');
        if (box && state.currentLeadId === l.id) box.innerHTML = historyItems(l);
    }

    // After anything that changes what happened with a lead: its list row, its history and the Due list.
    async function refreshTracking(l) {
        state.history.delete(l.id);
        await Promise.all([loadLeads(true), loadDue()]);
        renderRoute();
    }

    // Record contact made outside Beakon. Nothing is sent from here.
    function openLogDialog(l, preset = {}) {
        const dialog = $('log-dialog');
        const channel = preset.channel || (l.contactEmail ? 'email' : guessChannel(l));
        $('log-title').textContent = preset.title || 'Log contact';
        $('log-sub').textContent = `${l.company}. Logged, not sent: this keeps your tracking right when you reach out elsewhere.`;
        $('log-channel').value = channel;
        $('log-contact').value = preset.contact ?? (channel === 'email' ? (l.contactEmail || '') : (l.contactSocialUrl && l.contactSocialUrl !== '#' ? l.contactSocialUrl : ''));
        $('log-date').value = dateInputValue();
        $('log-date').max = dateInputValue();
        $('log-follow').value = '4';
        $('log-body').value = preset.body || '';
        $('log-note').value = '';
        return new Promise((resolve) => {
            const done = async () => {
                dialog.removeEventListener('close', done);
                if (dialog.returnValue !== 'ok') { resolve(false); return; }
                const when = fromDateInput($('log-date').value);
                const payload = {
                    channel: $('log-channel').value,
                    contact_detail: $('log-contact').value.trim().slice(0, 255) || null,
                    subject: preset.subject ? String(preset.subject).slice(0, 255) : null,
                    body: $('log-body').value.trim().slice(0, 2000) || null,
                    note: $('log-note').value.trim().slice(0, 2000) || null,
                    follow_up_days: Number($('log-follow').value) || 0,
                };
                if (when && $('log-date').value !== dateInputValue()) payload.sent_at = when.toISOString();
                try {
                    const resp = await postJson(`/leads/${encodeURIComponent(l.id)}/touches`, payload);
                    if (!resp.ok) { showToast(await readError(resp, `Couldn't log it (${resp.status})`)); resolve(false); return; }
                    showToast(payload.follow_up_days ? `Logged. Follow up with ${l.company} ${dayLabel(Date.now() + payload.follow_up_days * 86400000)}.` : 'Logged');
                    await refreshTracking(l);
                    resolve(true);
                } catch {
                    showToast('Couldn\'t reach the server.');
                    resolve(false);
                }
            };
            dialog.addEventListener('close', done);
            dialog.returnValue = '';
            dialog.showModal();
        });
    }

    function composerPreset(l, title) {
        const isEmail = state.pitchMode === 'email';
        const body = $('pitch-body')?.value || (isEmail ? l.emailPitch : l.dmPitch);
        return isEmail
            ? { title, channel: 'email', contact: l.contactEmail || '', subject: l.emailSubject, body: withSignature(body, l) }
            : { title, channel: guessChannel(l), body };
    }

    function updateComposerMeta(l) {
        const body = $('pitch-body');
        if (!body) return;
        const words = body.value.trim().split(/\s+/).filter(Boolean).length;
        const leak = revealsSource(`${l.emailSubject}\n${body.value}`);
        const meta = $('pitch-meta');
        meta.classList.toggle('warn', leak);
        meta.textContent = leak
            ? `${words} words. This mentions where we found them (a platform, funding or hiring). Reads as tracking; consider cutting it.`
            : `${words} words. Plain text, no tracking.`;
        const gmail = $('gmail-link');
        if (gmail) {
            const to = l.contactEmail ? encodeURIComponent(l.contactEmail) : '';
            gmail.href = safeUrl(`https://mail.google.com/mail/?view=cm&fs=1&to=${to}&su=${encodeURIComponent(l.emailSubject)}&body=${encodeURIComponent(withSignature(l.emailPitch, l))}`);
        }
    }

    // After a research run, each step ticks off one after another with what it found.
    function tickResearch() {
        const box = $('research-box');
        if (!box || box.dataset.ticked) return;
        box.dataset.ticked = '1';
        const result = state.researchResult;
        const steps = qsa('li', box);
        steps.forEach((li, i) => {
            const key = li.dataset.step;
            const ok = result.done[key];
            const apply = () => {
                li.classList.add(ok ? 'done' : 'skip');
                qs('i', li).textContent = ok ? '✓' : '–';
            };
            if (reduceMotion()) apply();
            else setTimeout(apply, 120 + i * 140);
        });
    }

    async function loadSimilar(l) {
        const el = $('similar');
        if (!el) return;
        let rows = state.similar.get(l.id);
        if (!rows) {
            try {
                const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(l.id)}/similar`, { signal: AbortSignal.timeout(6000) });
                const data = resp.ok ? await resp.json() : [];
                rows = Array.isArray(data) ? data.map((r) => mapBackendLead(r)) : [];
            } catch {
                rows = [];
            }
            state.similar.set(l.id, rows);
        }
        const target = $('similar');
        if (!target || state.currentLeadId !== l.id) return;
        target.innerHTML = rows.length
            ? rows.slice(0, 4).map((x) => `<button type="button" data-dossier="${escapeHtml(x.id)}"><span class="tile ${tileClass(x.company)}" aria-hidden="true">${escapeHtml(initials(x.company))}</span><span>${escapeHtml(x.company)}</span><b>${x.score}</b></button>`).join('')
            : '<p class="hint">No similar leads yet.</p>';
    }

    async function runResearch(force) {
        const l = leadById(state.currentLeadId);
        if (!l || state.researching) return;
        state.researching = l.id;
        state.researchResult = null;
        renderDossier();
        qs('#dossier [data-research]').disabled = true;
        try {
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(l.id)}/research${force ? '?force=true' : ''}`, {
                method: 'POST', signal: AbortSignal.timeout(65000),
            });
            if (!resp.ok) {
                showToast(await readError(resp, `Research failed (${resp.status})`));
                return;
            }
            const data = await resp.json();
            if (!data || typeof data !== 'object' || !data.lead) throw new Error('bad answer');
            const idx = state.leads.findIndex((x) => x.id === String(data.lead.id));
            const mapped = mapBackendLead(data.lead, idx !== -1 ? state.leads[idx] : l);
            if (typeof data.company_summary === 'string') mapped.companySummary = data.company_summary;
            if (Array.isArray(data.detected_gaps)) mapped.detectedGaps = data.detected_gaps.filter((g) => typeof g === 'string');
            if (Array.isArray(data.contact_emails)) mapped.contactEmails = data.contact_emails.filter((e) => e && typeof e.email === 'string');
            if (Array.isArray(data.socials)) mapped.socials = data.socials.filter((s) => s && typeof s.url === 'string');
            if (Array.isArray(data.people)) mapped.people = data.people.filter((p) => p && typeof p.name === 'string');
            if (typeof data.founder_name === 'string') mapped.founderName = data.founder_name;
            if (typeof data.founder_role === 'string') mapped.founderRole = data.founder_role;
            if (Array.isArray(data.pages_checked)) mapped.pagesChecked = data.pages_checked;
            mapped.researched = true;
            if (typeof data.outreach_pitch === 'string' && data.outreach_pitch.trim()) {
                mapped.aiPitch = mapped.emailPitch = data.outreach_pitch.trim();
                if (typeof data.outreach_dm === 'string' && data.outreach_dm.trim()) mapped.dmPitch = data.outreach_dm.trim();
            }
            if (idx !== -1) state.leads[idx] = mapped;
            const pages = mapped.pagesChecked.length;
            const people = mapped.people.length;
            state.researchResult = {
                id: mapped.id,
                done: { home: pages > 0, pages: pages > 1, people: people > 0, email: Boolean(mapped.contactEmail || mapped.mxVerified), pitch: Boolean(mapped.aiPitch) },
                notes: {
                    home: pages ? '' : 'site did not answer',
                    pages: pages ? `${pages} read` : '',
                    people: people ? `${people} found` : 'none named',
                    email: typeof data.mx_label === 'string' ? data.mx_label : '',
                    pitch: data.cached ? 'kept from last time' : '',
                },
            };
            state.similar.delete(mapped.id);
            showToast(data.cached ? 'Showing the last research' : 'Research done');
        } catch (err) {
            showToast(err?.name === 'TimeoutError' || err?.name === 'AbortError'
                ? 'Their site took too long to answer. Try again.'
                : 'Couldn\'t reach the server.');
        } finally {
            state.researching = null;
            if (state.route === 'dossier') renderDossier();
        }
    }

    async function regeneratePitch(btn) {
        const l = leadById(state.currentLeadId);
        if (!l) return;
        busy(btn, true, 'Writing…');
        try {
            const previous = ($('pitch-body')?.value || l.aiPitch || '').trim();
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(l.id)}/regenerate-pitch`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ previous_pitch: previous || null }),
                signal: AbortSignal.timeout(45000),
            });
            if (!resp.ok) {
                showToast(await readError(resp, `Couldn't write a new version (${resp.status})`));
                return;
            }
            const data = await resp.json();
            if (typeof data?.outreach_pitch === 'string' && data.outreach_pitch.trim()) {
                l.aiPitch = l.emailPitch = data.outreach_pitch.trim();
                if (typeof data.outreach_dm === 'string' && data.outreach_dm.trim()) l.dmPitch = data.outreach_dm.trim();
            }
            renderDossier();
            const waiting = waitingDraft(l);
            if (waiting && data?.outreach_pitch) await saveDraft(waiting.id, { body: l.emailPitch.slice(0, 2000) });
            showToast('Wrote a new version');
        } catch {
            showToast('Couldn\'t reach the server.');
        } finally {
            busy(btn, false, 'New version');
        }
    }

    async function saveLead(id, patch) {
        try {
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(id)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(patch),
                signal: AbortSignal.timeout(6000),
            });
            if (!resp.ok) {
                showToast(await readError(resp, `Couldn't save (${resp.status})`));
                return null;
            }
            const row = await resp.json();
            if (!row || typeof row !== 'object' || row.id === undefined) return null;
            const idx = state.leads.findIndex((x) => x.id === String(row.id));
            const mapped = mapBackendLead(row, idx !== -1 ? state.leads[idx] : null);
            if (idx !== -1) state.leads[idx] = mapped;
            return mapped;
        } catch {
            showToast('Couldn\'t reach the server.');
            return null;
        }
    }

    // The change shows at once; if the server refuses it, the lead goes back as it was.
    async function setStatus(id, statusKey, message) {
        const l = leadById(id);
        if (!l) return null;
        const before = { statusKey: l.statusKey, status: l.status, archived: l.archived, pinned: l.pinned };
        Object.assign(l, { statusKey, status: STATUS_LABELS[statusKey] || 'New', archived: statusKey === 'archived', pinned: PINNED.has(statusKey) });
        renderRoute();
        renderCounts();
        const saved = await saveLead(id, { status: statusKey });
        if (!saved) {
            Object.assign(l, before);
            renderRoute();
            renderCounts();
            return null;
        }
        if (message) showToast(message.replace('{name}', saved.company));
        renderRoute();
        return saved;
    }

    // The email of this lead that is waiting: the newest draft of the next step. The box on the lead's page shows it, so
    // what is read there is what goes out.
    function waitingDraft(l) {
        return state.due
            .filter((o) => String(o.lead_id) === l.id && o.channel === 'email' && o.status === 'draft' && !o.already_sent)
            .sort((a, b) => a.step_number - b.step_number || b.id - a.id)[0] || null;
    }
    function showDraft(l) {
        const draft = waitingDraft(l);
        const key = draft ? `${draft.id}|${draft.subject}|${draft.body}` : '';
        if (draft && l.draftKey !== key) Object.assign(l, { emailSubject: draft.subject, emailPitch: draft.body });
        l.draftKey = key;
        return draft;
    }

    // Changes to a draft's text or date. The answer is the draft as it is stored now, or null.
    async function saveDraft(id, changes) {
        try {
            const resp = await apiFetch(`${API_BASE}/outreach/${encodeURIComponent(id)}`, {
                method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(changes), signal: AbortSignal.timeout(15000),
            });
            if (!resp.ok) { showToast(await readError(resp, `Couldn't save the draft (${resp.status})`)); return null; }
            const row = await resp.json();
            const kept = state.due.find((o) => o.id === row.id);
            if (kept) Object.assign(kept, row);
            const l = leadById(row.lead_id);
            if (l && l.draftKey && l.draftKey.startsWith(`${row.id}|`)) l.draftKey = `${row.id}|${row.subject}|${row.body}`;
            return row;
        } catch {
            showToast('Couldn\'t reach the server.');
            return null;
        }
    }

    function openDraftDialog(id) {
        const cards = state.today?.emails || [];
        const history = [...state.history.values()].flat();
        const o = [...state.due, ...cards, ...history].find((x) => String(x.id) === String(id));
        if (!o) return;
        const dialog = $('draft-dialog');
        $('draft-sub').textContent = `${o.company_name || leadById(o.lead_id)?.company || 'Draft'}, ${stepName(o.step_number).toLowerCase()}. Your signature is added under the message.`;
        $('draft-subject').value = o.subject;
        $('draft-body').value = o.body;
        $('draft-planned').value = o.planned_india || '';
        const done = async () => {
            dialog.removeEventListener('close', done);
            if (dialog.returnValue !== 'ok') return;
            const subject = $('draft-subject').value.trim();
            const body = $('draft-body').value.trim();
            if (!subject || !body) { showToast('A draft needs a subject and a message. Nothing was changed.'); return; }
            const row = await saveDraft(o.id, { subject, body, planned_at: $('draft-planned').value || null });
            if (!row) return;
            showToast(row.planned_india ? `Saved for ${plannedLabel(row.planned_india)}` : 'Saved, no date');
            const l = leadById(row.lead_id);
            if (l) { l.draftKey = null; state.history.delete(l.id); }
            await Promise.all([loadDue(), state.route === 'today' ? loadToday() : null]);
            renderRoute();
        };
        dialog.addEventListener('close', done);
        dialog.returnValue = '';
        dialog.showModal();
    }

    // ---------- Today ----------
    const indiaToday = () => new Date(Date.now() + 5.5 * 3600000).toISOString().slice(0, 10);
    const stepName = (n) => (Number(n) > 1 ? `Follow-up ${Number(n) - 1}` : 'First email');
    // "2026-12-28T10:30" is a time on an Indian clock; it is shown as it is, wherever the page is open.
    function plannedLabel(planned) {
        const [y, mo, d, h, mi] = String(planned).split(/\D/).map(Number);
        const at = new Date(y, mo - 1, d, h, mi);
        const time = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' }).format(at);
        if (String(planned).slice(0, 10) === indiaToday()) return `today, ${time}`;
        return `${new Intl.DateTimeFormat(undefined, { weekday: 'short', month: 'short', day: 'numeric' }).format(at)}, ${time}`;
    }

    async function loadToday() {
        try {
            const resp = await apiFetch(`${API_BASE}/outreach/today`, { signal: AbortSignal.timeout(60000) });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const data = await resp.json();
            if (!data || !Array.isArray(data.emails)) throw new Error('bad answer');
            state.today = data;
            state.todayFailed = false;
        } catch {
            state.todayFailed = true;
        }
        if (state.route === 'today') renderToday();
    }

    function renderToday() {
        const data = state.today;
        const note = $('today-note');
        const list = $('today-list');
        if (!data) {
            $('today-sub').textContent = state.todayFailed ? 'Couldn\'t load today\'s emails.' : 'Loading today\'s emails…';
            note.hidden = true;
            list.innerHTML = state.todayFailed ? '<li class="card empty"><button class="btn sm" type="button" data-today-again>Try again</button></li>' : '';
            return;
        }
        const n = data.emails.length;
        const full = data.sent_today >= data.daily_cap;
        $('today-sub').textContent = `${n ? `${n} email${n === 1 ? '' : 's'} to send` : 'Nothing to send'}. ${data.sent_today} of ${data.daily_cap} sent today. Each one goes only when you press Send on it.`;
        const say = full ? 'You reached today\'s limit. The rest wait here for tomorrow.'
            : data.choose_sender ? 'Choose the address your first emails go out from. Until then nothing can be sent from this page.'
                : state.todayFailed ? 'Couldn\'t refresh. This list may be out of date.' : '';
        note.hidden = !say;
        note.innerHTML = say ? `<span>${escapeHtml(say)}</span>${data.choose_sender && !full ? '<button class="btn sm" type="button" data-go="settings">Open Settings</button>' : ''}` : '';
        list.innerHTML = n ? data.emails.map((o) => {
            const id = escapeHtml(o.id);
            const busyNow = state.sending.has(o.id);
            const stop = state.todayErrors.get(o.id) || o.problem;
            const from = o.from_email || state.senders[0] || 'Your main address';
            return `<li class="card mail" id="mail-${id}">
                <div class="top"><h2>${escapeHtml(o.company_name)}</h2><span class="pill">${escapeHtml(stepName(o.step_number))}</span>${o.days_late ? `<span class="pill warn">${o.days_late} day${o.days_late === 1 ? '' : 's'} late</span>` : ''}<span class="pill acc">${escapeHtml(plannedLabel(o.planned_india))}</span></div>
                <dl><dt>To</dt><dd>${escapeHtml(o.contact_email || 'No address yet')}</dd><dt>From</dt><dd>${escapeHtml(from)}</dd><dt>Subject</dt><dd><b>${escapeHtml(o.final_subject)}</b></dd></dl>
                <div class="pitch">${escapeHtml(o.final_text)}</div>
                ${stop ? `<p class="stop" role="status">${escapeHtml(stop)}</p>` : ''}
                <div class="acts"><button class="btn" type="button" data-send-today="${id}"${o.problem || full || data.choose_sender || busyNow ? ' disabled' : ''}>${busyNow ? 'Sending…' : 'Send'}</button><button class="btn quiet" type="button" data-edit-draft="${id}"${busyNow ? ' disabled' : ''}>Edit</button><button class="btn quiet" type="button" data-dossier="${escapeHtml(o.lead_id)}">Open lead</button></div></li>`;
        }).join('') : '<li class="card empty"><b>Nothing to send today</b>Give a draft a date under Outreach, Drafts, and it shows here on that day.</li>';
    }

    // One press, one email. The server gets the mark of the text on this card and refuses if it changed since.
    async function sendToday(id) {
        const o = state.today?.emails.find((x) => String(x.id) === String(id));
        if (!o || state.sending.has(o.id)) return;
        state.sending.add(o.id);
        state.todayErrors.delete(o.id);
        renderToday();
        try {
            const resp = await postJson(`/outreach/${encodeURIComponent(o.id)}/send`, { provider: 'auto', version: o.version }, 60000);
            if (resp.ok) showToast(`Sent to ${o.contact_email}`);
            else state.todayErrors.set(o.id, await readError(resp, `Couldn't send (${resp.status})`));
        } catch {
            state.todayErrors.set(o.id, 'No answer from the server, so this email may have gone out. Check your Sent mail before you press Send again.');
        }
        state.history.delete(String(o.lead_id));
        await Promise.all([loadToday(), loadDue(), loadLeads(true)]);
        state.sending.delete(o.id);
        if (state.route === 'today') renderToday();
    }

    async function sendFromDossier(btn) {
        const l = leadById(state.currentLeadId);
        if (!l) return;
        if (!l.contactEmail) { showToast('No email for this lead yet. Run research first.'); return; }
        const subject = (l.emailSubject || 'quick idea').slice(0, 255);
        const body = (l.emailPitch || '').trim().slice(0, 2000);
        if (!body) { showToast('Write a message first.'); return; }
        const answer = await confirmAction({ title: `Send to ${l.contactEmail}?`, body: `Subject: ${subject}${signature() ? '\nYour signature and work are added under the message.' : ''}`, ok: 'Send', provider: true, followUp: Number(waitingDraft(l)?.step_number) > 1 });
        if (!answer) return;
        busy(btn, true, 'Sending…');
        try {
            let draft = waitingDraft(l);
            if (draft) {
                draft = await saveDraft(draft.id, { subject, body });
                if (!draft) return;
            } else {
                const made = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(l.id)}/outreach`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ step_number: 1, channel: 'email', subject, body }),
                    signal: AbortSignal.timeout(6000),
                });
                if (!made.ok) { showToast(await readError(made, `Couldn't queue the email (${made.status})`)); return; }
                draft = await made.json();
            }
            const sent = await apiFetch(`${API_BASE}/outreach/${encodeURIComponent(draft.id)}/send`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ provider: answer.provider, ...(answer.from ? { from_email: answer.from } : {}) }),
                signal: AbortSignal.timeout(35000),
            });
            if (!sent.ok) { showToast(await readError(sent, `Couldn't send (${sent.status})`)); return; }
            showToast(`Sent to ${l.contactEmail}. Follow-up reminder set.`);
            await refreshTracking(l);
        } catch {
            showToast('Couldn\'t reach the server.');
        } finally {
            busy(btn, false, 'Send');
        }
    }

    // ---------- Outreach ----------
    function outreachGroups() {
        const active = state.leads.filter((l) => !l.archived);
        const queued = new Set(state.due.map((o) => String(o.lead_id)));
        const reachable = (l) => Boolean(l.contactEmail || (l.contactSocialUrl && l.contactSocialUrl !== '#'));
        const contacted = active.filter((l) => l.statusKey === 'contacted');
        return {
            ready: active.filter((l) => !queued.has(l.id) && ['new', 'qualified'].includes(l.statusKey) && reachable(l)).sort((a, b) => b.score - a.score),
            follow: contacted.filter(followDue).sort((a, b) => new Date(a.nextFollowUpAt) - new Date(b.nextFollowUpAt)),
            sent: contacted,
            replied: active.filter((l) => ['replied', 'booked', 'proposal', 'won'].includes(l.statusKey)),
        };
    }

    function renderOutreach() {
        renderCounts();
        const g = outreachGroups();
        const booked = g.replied.filter((l) => ['booked', 'won'].includes(l.statusKey)).length;
        const contacted = g.sent.length + g.replied.length;
        $('outreach-kpis').innerHTML = [
            ['Drafts', state.due.length, 'Waiting to send'],
            ['Follow-ups due', g.follow.length, 'Reminders that came up'],
            ['Waiting on reply', g.sent.length, 'Any channel, no answer yet'],
            ['Reply rate', contacted ? `${Math.round((g.replied.length / contacted) * 100)}%` : '–', `${g.replied.length} of ${contacted}, ${booked} booked`],
        ].map(([k, v, s]) => `<div class="kpi"><small>${k}</small><b>${escapeHtml(v)}</b><span>${escapeHtml(s)}</span></div>`).join('');
        $('o-due-n').textContent = String(state.due.length);
        $('o-ready-n').textContent = String(g.ready.length);
        $('o-follow-n').textContent = String(g.follow.length);
        $('o-sent-n').textContent = String(g.sent.length);
        $('o-replied-n').textContent = String(g.replied.length);
        qsa('#outreach-tabs button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.otab === state.outreachTab)));
        placeInd($('outreach-tabs'));

        const tile = (name) => `<span class="tile ${tileClass(name)}" aria-hidden="true">${escapeHtml(initials(name))}</span>`;
        const list = $('outreach-list');
        let rows = '';
        if (state.outreachTab === 'due') {
            rows = state.due.map((o) => {
                const l = leadById(o.lead_id);
                const name = o.company_name || (l ? l.company : `Lead ${o.lead_id}`);
                const when = o.already_sent ? 'This step went out already' : o.planned_india ? `Planned for ${plannedLabel(o.planned_india)}` : 'No date yet';
                const step = Math.min(4, Math.max(1, Number(o.step_number) || 1));
                return `<li><div class="o-row">${tile(name)}<span><b>${escapeHtml(name)}</b><span class="step" role="img" aria-label="Step ${step} of 4">${[1, 2, 3, 4].map((n) => `<i class="${n <= step ? 'on' : ''}"></i>`).join('')}</span><p>${escapeHtml(o.subject)}</p><p>${escapeHtml(when)}</p></span>
                    <span class="acts">${o.channel === 'email' && !o.already_sent ? `<button class="btn sm" type="button" data-send-due="${escapeHtml(o.id)}">Send</button>` : ''}<button class="btn quiet sm" type="button" data-edit-draft="${escapeHtml(o.id)}">Edit</button><button class="btn quiet sm" type="button" data-mark-sent="${escapeHtml(o.id)}">Mark sent</button><button class="btn quiet sm" type="button" data-dossier="${escapeHtml(o.lead_id)}">Open</button></span></div></li>`;
            }).join('');
            if (!rows) rows = '<li class="empty"><b>No drafts</b>Queue a first email from the Ready tab.</li>';
        } else if (state.outreachTab === 'follow') {
            rows = g.follow.slice(0, 40).map((l) => `<li><div class="o-row">${tile(l.company)}<span><b>${escapeHtml(l.company)}</b><p>Follow-up due ${escapeHtml(dayLabel(l.nextFollowUpAt))}${l.contactEmail ? `, ${escapeHtml(l.contactEmail)}` : ''}</p></span>
                <span class="acts"><button class="btn sm" type="button" data-log-lead="${escapeHtml(l.id)}">Log follow-up</button><button class="btn quiet sm" type="button" data-menu="reply" data-lead="${escapeHtml(l.id)}" aria-haspopup="menu" aria-expanded="false">Log reply</button><button class="btn quiet sm" type="button" data-dossier="${escapeHtml(l.id)}">Open</button></span></div></li>`).join('');
            if (!rows) rows = '<li class="empty"><b>No follow-ups due</b>Every message you send or log sets a reminder. They show here on the day.</li>';
        } else if (state.outreachTab === 'ready') {
            rows = g.ready.slice(0, 40).map((l) => `<li><div class="o-row">${tile(l.company)}<span><b>${escapeHtml(l.company)}</b><p>Score ${l.score}, ${escapeHtml(l.contactEmail || hostLabel(l.contactSocialUrl || ''))}</p></span>
                <span class="acts">${l.contactEmail ? `<button class="btn sm" type="button" data-queue="${escapeHtml(l.id)}">Queue first email</button>` : ''}<button class="btn quiet sm" type="button" data-log-lead="${escapeHtml(l.id)}">Log contact</button><button class="btn quiet sm" type="button" data-dossier="${escapeHtml(l.id)}">Open</button></span></div></li>`).join('');
            if (!rows) rows = '<li class="empty"><b>No one ready</b>Leads appear here once research finds an email, or once you add one you found yourself.</li>';
        } else {
            const items = state.outreachTab === 'sent' ? g.sent : g.replied;
            rows = items.slice(0, 40).map((l) => `<li><div class="o-row">${tile(l.company)}<span><b>${escapeHtml(l.company)}</b><p>${escapeHtml(l.status)}${l.contactEmail ? `, ${escapeHtml(l.contactEmail)}` : ''}${state.outreachTab === 'sent' && l.nextFollowUpAt ? `, follow up ${escapeHtml(dayLabel(l.nextFollowUpAt))}` : ''}</p></span>
                <span class="acts">${state.outreachTab === 'sent' ? `<button class="btn sm" type="button" data-menu="reply" data-lead="${escapeHtml(l.id)}" aria-haspopup="menu" aria-expanded="false">Log reply</button>` : ''}<button class="btn quiet sm" type="button" data-dossier="${escapeHtml(l.id)}">Open</button></span></div></li>`).join('');
            if (!rows) rows = `<li class="empty"><b>${state.outreachTab === 'sent' ? 'Nothing sent yet' : 'No replies yet'}</b>${state.outreachTab === 'sent' ? 'Sent emails wait here for an answer.' : 'Log a reply from the Sent tab.'}</li>`;
        }
        list.innerHTML = rows;
        renderSuppressions();
    }

    function renderSuppressions() {
        const list = $('suppress-list');
        list.innerHTML = state.suppressions.length
            ? state.suppressions.slice(0, 100).map((s) => `<li><span>${escapeHtml(s.email)} <small>${escapeHtml(s.reason)}</small></span><button class="btn quiet sm" type="button" data-unsuppress="${escapeHtml(s.id)}">Remove</button></li>`).join('')
            : '<li><small>No one blocked yet.</small></li>';
    }

    async function postJson(path, payload, timeout = 6000) {
        return apiFetch(`${API_BASE}${path}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
            signal: AbortSignal.timeout(timeout),
        });
    }

    // ---------- clearing out useless leads ----------
    const CLEAN_GROUPS = [
        ['low', 'Weak leads', true], ['duplicate', 'Second copies of a company', true],
        ['dismissed', 'Archived or marked not a fit', false], ['stale', 'Older than 14 days and never touched (30 for YouTube)', false],
    ];
    const CLEAN_BATCH = 1000;

    function renderCleanup() {
        const found = state.cleanup ? state.cleanup.leads : [];
        const groups = CLEAN_GROUPS.map(([key, label, on]) => [key, label, on, found.filter((l) => l.reason === key)]).filter(([, , , rows]) => rows.length);
        $('clean-groups').innerHTML = groups.map(([key, label, on, rows]) => `<label class="tick"><input type="checkbox" data-clean="${key}"${on ? ' checked' : ''}><span>${escapeHtml(label)}: <b>${rows.length}</b><small>${escapeHtml(rows.slice(0, 4).map((l) => l.name.slice(0, 50)).join(', '))}${rows.length > 4 ? ' and more' : ''}</small></span></label>`).join('');
        $('clean-sub').textContent = !state.cleanup ? 'Checking your leads.'
            : found.length ? `Choose what goes. ${state.cleanup.worked_on} you've worked on, noted or added yourself always stay.`
                : 'Nothing to clean up. Every lead is worth keeping.';
        syncCleanup();
    }
    function cleanupIds() {
        const chosen = new Set(qsa('[data-clean]').filter((b) => b.checked).map((b) => b.dataset.clean));
        return (state.cleanup ? state.cleanup.leads : []).filter((l) => chosen.has(l.reason)).map((l) => l.id);
    }
    function syncCleanup() {
        const n = cleanupIds().length;
        $('clean-ok').disabled = !n;
        $('clean-ok').textContent = n ? `Delete ${n} lead${n === 1 ? '' : 's'}` : 'Delete';
    }
    let cleanupTurn = 0;
    async function loadCleanup() {
        const turn = ++cleanupTurn;
        state.cleanup = null;
        renderCleanup();
        let problem = 'Couldn\'t reach the server.';
        try {
            const resp = await apiFetch(`${API_BASE}/api/leads/cleanup?below=${encodeURIComponent($('clean-below').value)}`, { signal: AbortSignal.timeout(20000) });
            if (resp.ok) {
                const body = await resp.json();
                if (turn !== cleanupTurn) return; // another score was picked meanwhile
                state.cleanup = body;
                renderCleanup();
                return;
            }
            problem = await readError(resp, `Couldn't check (${resp.status}).`);
        } catch {
            // said below
        }
        if (turn === cleanupTurn) $('clean-sub').textContent = problem;
    }
    function openCleanup() {
        $('clean-form').reset();
        $('clean-dialog').showModal();
        loadCleanup();
    }
    async function runCleanup() {
        const ids = cleanupIds();
        if (!ids.length) return;
        busy($('clean-ok'), true, 'Deleting');
        let deleted = 0;
        let problem = '';
        try {
            for (let i = 0; i < ids.length && !problem; i += CLEAN_BATCH) {
                const resp = await postJson('/api/leads/cleanup', { ids: ids.slice(i, i + CLEAN_BATCH) }, 60000);
                if (resp.ok) deleted += (await resp.json()).deleted;
                else problem = await readError(resp, `Couldn't delete (${resp.status}).`);
            }
        } catch {
            problem = 'Couldn\'t reach the server.';
        } finally {
            busy($('clean-ok'), false);
        }
        await loadLeads();
        if (problem) { showToast(`${deleted} deleted, then it stopped. ${problem}`); loadCleanup(); return; }
        $('clean-dialog').close();
        showToast(`${deleted} lead${deleted === 1 ? '' : 's'} deleted`);
    }
    async function deleteLead(l) {
        const talked = l.pinned || (state.history.get(l.id) || []).length > 0;
        const ok = await confirmAction({
            title: `Delete ${l.company}?`,
            body: `${talked ? 'Its messages and replies go too. ' : ''}This can't be undone. Scans won't bring it back.`, ok: 'Delete',
        });
        if (!ok) return;
        try {
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(l.id)}`, { method: 'DELETE', signal: AbortSignal.timeout(10000) });
            if (!resp.ok) { showToast(await readError(resp, `Couldn't delete (${resp.status})`)); return; }
        } catch {
            showToast('Couldn\'t reach the server.');
            return;
        }
        state.leads = state.leads.filter((x) => x.id !== l.id);
        go('leads');
        showToast(`${l.company} deleted`);
        loadDue();
    }

    // ---------- adding leads found elsewhere ----------
    const MATCH_LABELS = { domain: 'same website', email: 'same email', social_url: 'same profile link', company_name: 'same name' };
    const BULK_ROWS = 50;
    const BULK_BYTES = 50000;
    const IMPORT_MAX_ROWS = 1000;

    // The text of a CSV file as rows of cells: quotes, line breaks inside them, and , ; or tab between.
    function parseCsv(text) {
        const src = String(text).replace(/^\uFEFF/, '');
        const head = src.split(/\r?\n/, 1)[0];
        const sep = [',', ';', '\t'].sort((a, b) => head.split(b).length - head.split(a).length)[0];
        const rows = [];
        let row = [];
        let cell = '';
        let quoted = false;
        for (let i = 0; i < src.length; i++) {
            const ch = src[i];
            if (quoted) {
                if (ch !== '"') cell += ch;
                else if (src[i + 1] === '"') { cell += '"'; i++; } else quoted = false;
            } else if (ch === '"' && !cell) quoted = true;
            else if (ch === sep) { row.push(cell); cell = ''; } else if (ch === '\n' || ch === '\r') {
                if (ch === '\r' && src[i + 1] === '\n') i++;
                row.push(cell); rows.push(row); row = []; cell = '';
            } else cell += ch;
        }
        if (cell || row.length) { row.push(cell); rows.push(row); }
        return rows.map((r) => r.map((c) => c.trim())).filter((r) => r.some(Boolean));
    }

    // Column names people use, as the fields the server knows. Other columns are left out.
    const CSV_COLUMNS = {
        company_name: ['company_name', 'company', 'name', 'startup', 'business'],
        website_url: ['website_url', 'website', 'site', 'domain', 'url'],
        contact_email: ['contact_email', 'email', 'email_address'],
        contact_social_url: ['contact_social_url', 'linkedin', 'linkedin_url', 'social', 'profile', 'profile_link', 'twitter', 'x', 'instagram'],
        contact_name: ['contact_name', 'contact', 'founder', 'person'],
        contact_role: ['contact_role', 'role', 'job_title'],
        signal_type: ['signal_type', 'signal'],
        signal_summary: ['signal_summary', 'summary', 'why_now', 'what_happened'],
        signal_date: ['signal_date', 'date'],
        source_url: ['source_url', 'found_at'],
        source: ['source'],
        country: ['country'],
        city: ['city'],
        gap: ['gap', 'missing'],
        pitch_opener: ['pitch_opener', 'opener'],
        notes: ['notes', 'note'],
        status: ['status', 'stage'],
        tags: ['tags'],
    };
    function csvLeads(text) {
        const [header, ...body] = parseCsv(text);
        const names = (header || []).map((h) => h.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, ''));
        const at = {};
        for (const [fieldName, aliases] of Object.entries(CSV_COLUMNS)) {
            const hit = aliases.find((a) => names.includes(a));
            if (hit) at[fieldName] = names.indexOf(hit);
        }
        if (at.company_name === undefined) return null;
        return body.map((cells) => {
            const lead = {};
            for (const [fieldName, i] of Object.entries(at)) if (cells[i]) lead[fieldName] = cells[i];
            if (lead.tags) lead.tags = lead.tags.split(/[;,|]/).map((t) => t.trim()).filter(Boolean);
            for (const k of ['signal_type', 'status']) if (lead[k]) lead[k] = lead[k].toLowerCase();
            return lead;
        });
    }

    // Requests the server takes: at most 50 leads, and under its limit on a request's size.
    function bulkBatches(leads) {
        const size = (x) => new TextEncoder().encode(JSON.stringify(x)).length + 1;
        const out = [];
        let bytes = Infinity;
        for (const lead of leads) {
            const n = size(lead);
            if (bytes + n > BULK_BYTES || out[out.length - 1].length >= BULK_ROWS) { out.push([]); bytes = 0; }
            out[out.length - 1].push(lead);
            bytes += n;
        }
        return out;
    }

    function addResult(html, warn = false) {
        const box = $('add-result');
        box.hidden = !html;
        box.classList.toggle('warn', warn);
        box.innerHTML = html;
        if (html) box.scrollIntoView({ block: 'nearest' });
    }

    function openAddDialog() {
        $('add-form').reset();
        $('add-date').max = dateInputValue();
        addResult('');
        $('add-dialog').showModal();
        $('add-company').focus();
    }

    // The server's reasons, by field, in words.
    async function addErrors(resp) {
        const body = await resp.json().catch(() => ({}));
        if (typeof body.detail === 'string') return body.detail;
        const types = (Array.isArray(body.detail) ? body.detail : []).map((d) => d.type);
        const field = String(body.detail?.[0]?.loc?.[1] || '').replace(/_/g, ' ');
        if (types.includes('contact_missing')) return 'Add a website, an email or a profile link too.';
        if (types.includes('invalid_email')) return 'That email doesn\'t look right. Use name@company.com.';
        if (types.some((t) => String(t).startsWith('url_'))) return `Check the ${field || 'link'}: it should be a public web address.`;
        return field ? `Check the ${field}.` : `Couldn't add it (${resp.status}).`;
    }

    async function submitLead(merge = false) {
        const val = (id) => $(id).value.trim() || undefined;
        const payload = {
            company_name: val('add-company'), website_url: val('add-website'), contact_email: val('add-email'),
            contact_social_url: val('add-social'), contact_name: val('add-name'), contact_role: val('add-role'),
            signal_type: val('add-signal'), signal_date: val('add-date'), signal_summary: val('add-summary'),
            gap: val('add-gap'), notes: val('add-notes'), research: $('add-research').checked, merge: merge || $('add-merge').checked,
        };
        if (!payload.company_name) { addResult('Add the company\'s name.', true); $('add-company').focus(); return; }
        if (!payload.website_url && !payload.contact_email && !payload.contact_social_url) {
            addResult('Add a website, an email or a profile link too.', true);
            $('add-website').focus();
            return;
        }
        busy($('add-ok'), true, 'Adding');
        try {
            const resp = await postJson('/api/leads', payload, 20000);
            if (!resp.ok) { addResult(escapeHtml(await addErrors(resp)), true); return; }
            const data = await resp.json();
            const name = `<b>${escapeHtml(data.lead.company_name || data.lead.title)}</b>`;
            const why = MATCH_LABELS[data.matched_on] || 'same company';
            const warnings = (data.warnings || []).map((w) => `<span>${escapeHtml(w)}</span>`).join('');
            const open = `<button class="btn quiet sm" type="button" data-added-open="${escapeHtml(data.lead.id)}">Open lead</button>`;
            await loadLeads();
            if (data.outcome === 'created') {
                $('add-form').reset();
                addResult(`<span>${name} is added, score ${Number(data.lead.radar_score) || 0}.${data.research_queued ? ' Research runs in the background.' : ''}</span>${warnings}${open}`);
            } else if (data.outcome === 'merged') {
                addResult(`<span>${name} was already in Beakon (${why}). Filled in: ${escapeHtml(data.merged_fields.join(', ').replace(/_/g, ' '))}.</span>${warnings}${open}`);
            } else {
                const fill = payload.merge ? '' : ' <button class="btn sm" type="button" data-added-merge>Fill its empty fields</button>';
                addResult(`<span>${name} is already in Beakon (${why}). ${payload.merge ? 'There was nothing new to fill in.' : 'Nothing was changed.'}</span>${warnings}<span>${open}${fill}</span>`, true);
            }
        } catch {
            addResult('Couldn\'t reach the server.', true);
        } finally {
            busy($('add-ok'), false, 'Add lead');
        }
    }

    async function importCsv(file) {
        if (!file) return;
        if (file.size > 5000000) { addResult('That file is over 5 MB. Split it first.', true); return; }
        const leads = csvLeads(await file.text());
        if (!leads) { addResult('The first row needs column names, with one called company_name. Beakon also reads website, email, linkedin, contact_name, role, signal_type, summary, date, source, country, city, gap and notes.', true); return; }
        if (!leads.length) { addResult('There are no leads in that file.', true); return; }
        if (leads.length > IMPORT_MAX_ROWS) { addResult(`That file has ${leads.length} leads. Import up to ${IMPORT_MAX_ROWS} at a time.`, true); return; }
        const extras = { research: $('add-research').checked, merge: $('add-merge').checked };
        const ready = leads.map((l) => ({ source: 'CSV import', ...l, ...extras }));
        const count = { created: 0, merged: 0, existing: 0, invalid: 0 };
        const problems = [];
        let done = 0;
        let stopped = '';
        busy($('add-csv'), true, 'Importing');
        try {
            for (const batch of bulkBatches(ready)) {
                const resp = await postJson('/api/leads/bulk', { leads: batch }, 60000);
                if (!resp.ok) { stopped = await readError(resp, `The server answered ${resp.status}.`); break; }
                for (const row of await resp.json()) {
                    count[row.outcome] += 1;
                    // The header is row 1 of the file.
                    if (row.outcome === 'invalid') problems.push(`Row ${done + row.index + 2}, ${batch[row.index].company_name || 'no company'}: ${(row.errors || []).join('; ')}`);
                    for (const w of row.warnings || []) problems.push(`Row ${done + row.index + 2}, ${batch[row.index].company_name || ''}: ${w}`);
                }
                done += batch.length;
                addResult(`Imported ${done} of ${ready.length}.`);
            }
        } catch {
            stopped = 'Couldn\'t reach the server.';
        } finally {
            busy($('add-csv'), false, 'Import CSV');
        }
        const parts = [`${count.created} added`, count.merged && `${count.merged} filled in`, count.existing && `${count.existing} already in Beakon`, count.invalid && `${count.invalid} skipped`].filter(Boolean);
        const more = problems.length > 8 ? `<li>and ${problems.length - 8} more</li>` : '';
        addResult(`<b>${escapeHtml(parts.join(', '))}</b>${stopped ? `<span>Stopped after ${done} of ${ready.length}: ${escapeHtml(stopped)} You can import the file again: leads already added are not added twice.</span>` : ''}${problems.length ? `<ul>${problems.slice(0, 8).map((p) => `<li>${escapeHtml(p)}</li>`).join('')}${more}</ul>` : ''}`, Boolean(stopped));
        await loadLeads();
    }

    // They answered, on any channel. The server marks the message replied, moves the lead and clears the reminder.
    async function logReply(kind) {
        const l = leadById(state.menuLeadId);
        closeMenus();
        if (!l) return;
        if (kind === 'snooze') {
            const saved = await saveLead(l.id, { next_follow_up_at: new Date(Date.now() + 3 * 86400000).toISOString() });
            if (saved) { showToast(`Reminder for ${saved.company} moved to ${dayLabel(saved.nextFollowUpAt)}`); renderRoute(); renderCounts(); }
            return;
        }
        const outcome = { interested: 'interested', booked: 'booked', lost: 'not_interested', unsubscribe: 'unsubscribe' }[kind];
        if (!outcome) return;
        try {
            const resp = await postJson(`/leads/${encodeURIComponent(l.id)}/reply`, { outcome });
            if (!resp.ok) { showToast(await readError(resp, `Couldn't log the reply (${resp.status})`)); return; }
        } catch {
            showToast('Couldn\'t reach the server.');
            return;
        }
        const messages = {
            interested: `Logged: ${l.company} is interested`,
            booked: `Call booked with ${l.company}`,
            not_interested: `Logged: ${l.company} isn't interested`,
            unsubscribe: `${l.company} unsubscribed and won't be emailed again`,
        };
        showToast(messages[outcome]);
        await refreshTracking(l);
        if (outcome === 'unsubscribe') loadSuppressions();
    }

    // ---------- Sources ----------
    const SOURCES = [
        ['creative_jobs', 'PP', 'Paid projects', 'Companies paying for video, design or web work', 'Freelance and contract posts on remote job boards.', 'The public feeds of Remotive, Remote OK and We Work Remotely, no login.', 'They already have a budget and a need. The closest thing to a client looking for you.'],
        ['hn_freelance', 'HF', 'HN Freelance', 'People asking for a freelancer', 'The monthly Hacker News thread where people post freelance work; only the "SEEKING FREELANCER" posts are kept.', 'HN\'s free public search API (hn.algolia.com).', 'Someone asking to pay for work now, often with an email address in the post.'],
        ['yc_directory', 'YC', 'YC Directory', 'Newly funded startups with their websites', 'The list of companies in the latest Y Combinator batches.', 'The open yc-oss copy of the public YC directory.', 'Small, funded, launching soon, and every entry comes with the company\'s own website.'],
        ['github_launches', 'GL', 'GitHub Launches', 'New products with a website', 'New, fast-growing projects that have a product site of their own.', 'GitHub\'s official search API for repositories.', 'Technical teams with a product and no launch film or polished site yet.'],
        ['product_hunt', 'PH', 'Product Hunt', 'New launches and product updates', 'A daily launch site where makers post new products and people upvote them.', 'Product Hunt\'s public RSS feed (producthunt.com/feed), no login.', 'A team that just launched needs launch videos, demos and social clips right now.'],
        ['vc_funding', 'VC', 'Funding news', 'Startup funding announcements', 'Startup news, mostly funding announcements.', 'The GDELT Project (www.gdeltproject.org), an open index of the world\'s online news, and the public feed of EU-Startups. Only headlines saying one company raised money are kept.', 'Freshly funded companies spend on launches, hiring and content.'],
        ['show_hn', 'SH', 'Show HN', 'Founders showing what they built', 'Hacker News, a tech community run by Y Combinator; "Show HN" posts are founders showing what they built.', 'HN\'s free public search API (hn.algolia.com), matched to your keywords.', 'Early products, often with a founder you can reach directly.'],
        ['launch_hn', 'LH', 'Launch HN', 'YC startups announcing their company', '"Launch HN" posts, where Y Combinator startups announce their company, written by the founders.', 'HN\'s free public search API (hn.algolia.com), launches from the last 90 days.', 'YC-backed means funded, and the post usually names the founders.'],
        ['hn_hiring', 'HH', 'HN Who is hiring', 'Companies hiring this month', 'The monthly "Ask HN: Who is hiring?" thread, where companies post open roles.', 'HN\'s free public search API, this month\'s thread, posts matching your keywords.', 'A company hiring is a company spending, and many posts include a founder\'s or hiring manager\'s email.'],
        ['reddit', 'RD', 'Reddit', 'People asking for help or sharing launches', 'A forum site made of communities ("subreddits").', 'The public feeds of startup communities and of the ones where people post paid work, no login.', 'People ask for help or share launches here. The noisiest source: AI checks filter out rants and job seekers. Reddit rate-limits often.'],
        ['github', 'GH', 'GitHub', 'Teams asking for help in public', 'The site where software is built and shared in the open.', 'GitHub\'s official search API for open issues that mention your keywords (a GITHUB_TOKEN raises the limit).', 'Mostly developers reporting bugs. It has rarely led to anyone who pays, so it is off by default.'],
        ['youtube', 'YT', 'YouTube', 'Channels that stopped posting', 'The video platform.', 'The public upload feeds of the channels listed in YOUTUBE_CHANNEL_IDS, no API key.', 'A channel that stopped posting has a content gap a video agency can fill.'],
    ];

    const AGENCY_MODE_PRESETS = {
        full_service: {
            label: 'Film, web and software', industry: 'SaaS, AI tools, Developer tools, E-commerce, Consumer apps', company_size: '2-50 employees',
            offer: 'Launch and ad films, websites and stores, internal tools and automations', target_location: 'United States, Europe, India',
            enabled_sources: ['creative_jobs', 'hn_freelance', 'reddit', 'yc_directory', 'launch_hn', 'vc_funding', 'product_hunt', 'show_hn', 'github_launches', 'hn_hiring'],
            weight_gap: 35, weight_recency: 25, weight_fit: 20, weight_contact: 20,
        },
        video_creative: {
            label: 'Video and creative', industry: 'B2B SaaS, AI tools, Developer tools', company_size: '2-50 employees',
            offer: 'Product videos, launch trailers & creative strategy', target_location: 'United States, Europe, India',
            enabled_sources: ['product_hunt', 'vc_funding', 'show_hn', 'reddit', 'youtube'],
            weight_gap: 40, weight_recency: 30, weight_fit: 20, weight_contact: 10,
        },
        ai_software: {
            label: 'AI and software', industry: 'AI agents, SaaS, Fintech, Healthcare, E-commerce', company_size: '5-200 employees',
            offer: 'Custom AI agents, LLM automation & full-stack software', target_location: 'United States, Europe, India',
            enabled_sources: ['show_hn', 'hn_freelance', 'vc_funding', 'reddit', 'product_hunt', 'yc_directory'],
            weight_gap: 35, weight_recency: 25, weight_fit: 25, weight_contact: 15,
        },
    };
    const WEIGHTS = ['gap', 'recency', 'fit', 'contact'];

    function renderSourceList(enabled) {
        $('sources-list').innerHTML = SOURCES.map(([slug, ic, name, short, what, where, why]) => `<div class="src"><span class="ic" aria-hidden="true">${ic}</span>
            <span><b>${escapeHtml(name)}</b><p>${escapeHtml(short)}</p><details><summary>About this source</summary><p><b>What it is:</b> ${escapeHtml(what)}<br><b>Where we read:</b> ${escapeHtml(where)}<br><b>Why it matters:</b> ${escapeHtml(why)}</p></details></span>
            <button class="sw" type="button" role="switch" aria-checked="${enabled.has(slug)}" data-source="${slug}" aria-label="${escapeHtml(name)}"></button></div>`).join('');
    }

    function setMode(mode) {
        state.agencyMode = AGENCY_MODE_PRESETS[mode] ? mode : 'video_creative';
        const seg = $('mode-seg');
        qsa('button', seg).forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === state.agencyMode)));
        placeInd(seg);
    }

    function fillRadarForm(cfg) {
        $('icp-industry').value = cfg.industry || '';
        $('icp-size').value = cfg.company_size || '';
        $('icp-offer').value = cfg.offer || '';
        $('icp-location').value = cfg.target_location || '';
        if (cfg.excluded_domains !== undefined) $('icp-excluded-domains').value = cfg.excluded_domains || '';
        if (cfg.negative_keywords !== undefined) $('icp-negative-keywords').value = cfg.negative_keywords || '';
        WEIGHTS.forEach((w) => {
            const v = Number(cfg[`weight_${w}`]);
            if (Number.isFinite(v)) { $(`weight-${w}`).value = v; $(`weight-${w}-val`).textContent = `${v}%`; }
        });
        if (cfg.auto_tune !== undefined) $('auto-tune').setAttribute('aria-checked', String(Boolean(cfg.auto_tune)));
        renderSourceList(new Set(Array.isArray(cfg.enabled_sources) ? cfg.enabled_sources : []));
    }

    async function loadRadarConfig() {
        renderSourceList(new Set(AGENCY_MODE_PRESETS.video_creative.enabled_sources));
        try {
            const resp = await apiFetch(`${API_BASE}/leads/radar`, { signal: AbortSignal.timeout(6000) });
            if (!resp.ok) return;
            const cfg = await resp.json();
            if (!cfg || typeof cfg !== 'object') return;
            setMode(cfg.agency_mode);
            fillRadarForm(cfg);
        } catch {
            // the form keeps its defaults
        }
    }

    const enabledSources = () => qsa('#sources-list [data-source]').filter((b) => b.getAttribute('aria-checked') === 'true').map((b) => b.dataset.source);

    async function saveRadarConfig(quiet = false) {
        const payload = {
            agency_mode: state.agencyMode,
            industry: $('icp-industry').value.trim() || 'B2B SaaS',
            company_size: $('icp-size').value.trim() || '2-50 employees',
            offer: $('icp-offer').value.trim() || 'Product videos & creative strategy',
            target_location: $('icp-location').value.trim() || 'India',
            enabled_sources: enabledSources(),
            excluded_domains: $('icp-excluded-domains').value.trim(),
            negative_keywords: $('icp-negative-keywords').value.trim(),
            weight_gap: Number($('weight-gap').value),
            weight_recency: Number($('weight-recency').value),
            weight_fit: Number($('weight-fit').value),
            weight_contact: Number($('weight-contact').value),
            auto_tune: $('auto-tune').getAttribute('aria-checked') === 'true',
        };
        try {
            const resp = await apiFetch(`${API_BASE}/leads/radar`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
                signal: AbortSignal.timeout(6000),
            });
            if (!resp.ok) { showToast(await readError(resp, `Couldn't save (${resp.status})`)); return false; }
            if (!quiet) showToast('Saved');
            return true;
        } catch {
            showToast('Couldn\'t reach the server.');
            return false;
        }
    }

    let discovering = false;
    async function findLeads() {
        if (discovering) return;
        const sources = enabledSources();
        if (!sources.length) { showToast('Turn on at least one source first.'); go('sources'); return; }
        discovering = true;
        const buttons = qsa('[data-run]');
        buttons.forEach((b) => busy(b, true, 'Finding…'));
        try {
            if (!(await saveRadarConfig(true))) return;
            showToast(`Scanning ${sources.length} source${sources.length === 1 ? '' : 's'}…`);
            let anyOk = false;
            let saved = 0;
            let firstError = '';
            // Three at a time: one after the other, ten sources took minutes.
            const waiting = [...sources];
            const scanNext = async () => {
                const src = waiting.shift();
                if (!src) return;
                try {
                    const resp = await apiFetch(`${API_BASE}/leads/sync?source=${encodeURIComponent(src)}&keyword=radar&triage=false`, {
                        method: 'POST', signal: AbortSignal.timeout(20000),
                    });
                    if (resp.ok) {
                        anyOk = true;
                        const created = await resp.json();
                        if (Array.isArray(created)) saved += created.length;
                    } else if (!firstError) {
                        firstError = await readError(resp, `A source refused the scan (${resp.status})`);
                    }
                } catch {
                    // one slow source doesn't stop the others
                }
                await scanNext();
            };
            await Promise.all([scanNext(), scanNext(), scanNext()]);
            if (!anyOk) { showToast(firstError || 'Couldn\'t reach the server.'); return; }
            if (saved) {
                try {
                    await apiFetch(`${API_BASE}/leads/triage`, { method: 'POST', signal: AbortSignal.timeout(25000) });
                } catch {
                    // scoring by AI is best effort
                }
            }
            const before = new Set(state.leads.map((l) => l.id));
            await Promise.all([loadLeads(true), loadRuns(), loadUsage()]);
            const fresh = new Set(state.leads.filter((l) => !before.has(l.id)).map((l) => l.id));
            if (state.route !== 'leads') go('leads');
            renderLeads(fresh);
            loadShortlist();
            showToast(saved ? `${saved} new lead${saved === 1 ? '' : 's'} found` : 'No new leads since the last scan');
        } finally {
            discovering = false;
            buttons.forEach((b) => busy(b, false));
        }
    }

    async function loadRuns() {
        try {
            const resp = await apiFetch(`${API_BASE}/runs/recent?limit=8`, { signal: AbortSignal.timeout(6000) });
            if (!resp.ok) return;
            const runs = await resp.json();
            state.runs = Array.isArray(runs) ? runs.filter((r) => r && r.started_at) : [];
        } catch {
            return;
        }
        $('runs').innerHTML = state.runs.length
            ? state.runs.map((r) => `<li>${escapeHtml(shortDate(r.started_at))}<span>${escapeHtml(SOURCE_LABELS[normalizeSourceSlug(r.source)] || r.source)}: ${r.status === 'ok' || r.status === 'success'
                ? `${Number(r.saved_count) || 0} new of ${Number(r.fetched_count) || 0}`
                : escapeHtml(r.error_type ? 'didn\'t answer' : r.status)}</span></li>`).join('')
            : '<li>No scans yet<span>Press Find leads</span></li>';
        $('last-scan').textContent = state.runs.length
            ? `Last scan ${timeAgo(state.runs[0].started_at)} ago.`
            : 'No scans yet.';
    }

    // ---------- Stats ----------
    function renderOutcomes() {
        const data = state.outcomes;
        if (!data) { $('status-table').innerHTML = '<tbody><tr><td>Loading…</td></tr></tbody>'; return; }
        const names = ['sent', 'bounced', 'replied', 'booked', 'won'];
        const cells = (row) => names.map((k) => `<td class="n">${Number(row[k]) || 0}</td>`).join('');
        const day = (d) => { const [y, m, n] = String(d).split('-').map(Number); return new Intl.DateTimeFormat(undefined, { weekday: 'short', month: 'short', day: 'numeric' }).format(new Date(y, m - 1, n)); };
        const undated = names.some((k) => Number(data.undated[k]) > 0);
        $('status-table').innerHTML = `<thead><tr><th>Day</th><th class="n">Sent</th><th class="n">Bounced</th><th class="n">Replied</th><th class="n">Booked</th><th class="n">Won</th></tr></thead><tbody>
            <tr><td><b>Total</b></td>${cells(data.totals)}</tr>
            ${data.days.map((d) => `<tr><td>${escapeHtml(day(d.day))}</td>${cells(d)}</tr>`).join('')}
            ${undated ? `<tr><td>No date kept</td>${cells(data.undated)}</tr>` : ''}</tbody>`;
    }

    function renderStats() {
        renderOutcomes();
        const all = state.leads;
        const contacted = all.filter((l) => PINNED.has(l.statusKey) || l.statusKey === 'lost');
        const replied = all.filter((l) => ['replied', 'booked', 'proposal', 'won'].includes(l.statusKey));
        const booked = all.filter((l) => ['booked', 'won'].includes(l.statusKey));
        const researched = all.filter((l) => l.researched);
        $('stats-kpis').innerHTML = [
            ['Leads found', all.length, `${all.filter((l) => !l.archived).length} active`],
            ['Contacted', contacted.length, `${researched.length} researched`],
            ['Reply rate', contacted.length ? `${Math.round((replied.length / contacted.length) * 100)}%` : '–', `${replied.length} replied`],
            ['Booked', booked.length, 'Calls and wins'],
        ].map(([k, v, s]) => `<div class="kpi"><small>${k}</small><b>${escapeHtml(v)}</b><span>${escapeHtml(s)}</span></div>`).join('');

        // Leads found per day, last 14 days.
        const today = new Date();
        today.setHours(0, 0, 0, 0);
        const days = Array.from({ length: 14 }, (_, i) => new Date(today.getTime() - (13 - i) * 86400000));
        const counts = days.map((d) => all.filter((l) => {
            const t = new Date(l.createdAt || 0);
            return t.getFullYear() === d.getFullYear() && t.getMonth() === d.getMonth() && t.getDate() === d.getDate();
        }).length);
        const max = Math.max(1, ...counts);
        const pts = counts.map((v, i) => [Math.round((i / 13) * 600), Math.round(170 - (v / max) * 150)]);
        const line = pts.map((p, i) => `${i ? 'L' : 'M'}${p[0]},${p[1]}`).join(' ');
        $('chart').innerHTML = `<line class="grid" x1="0" y1="20" x2="600" y2="20"/><line class="grid" x1="0" y1="95" x2="600" y2="95"/><line class="grid" x1="0" y1="170" x2="600" y2="170"/>
            <path class="area" d="${line} L600,180 L0,180Z"/><path class="line" pathLength="1000" d="${line}"/>`;
        $('chart').setAttribute('aria-label', `Leads found per day for the last 14 days; most in one day: ${max}`);
        const fmt = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric' });
        $('chart-axis').innerHTML = [days[0], days[6], days[13]].map((d) => `<span>${escapeHtml(fmt.format(d))}</span>`).join('');

        const bars = (rows, total) => rows.map(([label, n]) => `<div>${escapeHtml(label)}<span class="bar"><i data-w="${total ? Math.min(1, n / total) : 0}"></i></span><b>${n}</b></div>`).join('');
        $('funnel').innerHTML = bars([['Found', all.length], ['Researched', researched.length], ['Contacted', contacted.length], ['Replied', replied.length], ['Booked', booked.length]], all.length);
        $('score-spread').innerHTML = bars([
            ['80 to 100', all.filter((l) => l.score >= 80).length],
            ['60 to 79', all.filter((l) => l.score >= 60 && l.score < 80).length],
            ['40 to 59', all.filter((l) => l.score >= 40 && l.score < 60).length],
            ['Under 40', all.filter((l) => l.score < 40).length],
        ], all.length);

        const pct = (rate) => (typeof rate === 'number' && Number.isFinite(rate) ? `${Math.round(rate * 100)}%` : '–');
        const num = (v) => (Number.isFinite(Number(v)) ? Number(v) : 0);
        const conv = state.conversion;
        if (conv && Array.isArray(conv.sources)) {
            // Counted on the server over every lead, not only those loaded on this page.
            $('source-table').innerHTML = conv.sources.length
                ? `<thead><tr><th>Source</th><th class="n">Leads</th><th class="n">Contacted</th><th class="n">Reply rate</th><th class="n">Booked</th></tr></thead><tbody>${conv.sources.map((r) => `<tr><td>${escapeHtml(String(r.source || ''))}</td><td class="n">${num(r.leads)}</td><td class="n">${num(r.contacted)}</td><td class="n" title="${num(r.replied)} of ${num(r.contacted)} contacted">${pct(r.reply_rate)}</td><td class="n">${num(r.booked)}</td></tr>`).join('')}</tbody>`
                : '<tbody><tr><td>No leads yet.</td></tr></tbody>';
        }
        const channels = conv && Array.isArray(conv.channels) ? conv.channels : [];
        $('channel-table').innerHTML = channels.length
            ? `<thead><tr><th>Channel</th><th class="n">Reached</th><th class="n">Replied</th><th class="n">Reply rate</th></tr></thead><tbody>${channels.map((r) => `<tr><td>${escapeHtml(CHANNEL_LABELS[r.channel] || String(r.channel || ''))}</td><td class="n">${num(r.leads_contacted)}</td><td class="n">${num(r.replied)}</td><td class="n">${pct(r.reply_rate)}</td></tr>`).join('')}</tbody>`
            : '<tbody><tr><td>Nothing sent or logged yet.</td></tr></tbody>';

        const bySource = new Map();
        all.forEach((l) => {
            const row = bySource.get(l.source) || { n: 0, c: 0, r: 0, b: 0 };
            row.n += 1;
            if (contacted.includes(l)) row.c += 1;
            if (replied.includes(l)) row.r += 1;
            if (booked.includes(l)) row.b += 1;
            bySource.set(l.source, row);
        });
        const srcRows = Array.from(bySource.entries()).sort((a, b) => b[1].n - a[1].n);
        if (!(conv && Array.isArray(conv.sources))) $('source-table').innerHTML = srcRows.length
            ? `<thead><tr><th>Source</th><th class="n">Leads</th><th class="n">Reply rate</th><th class="n">Booked</th></tr></thead><tbody>${srcRows.map(([src, r]) => `<tr><td>${escapeHtml(src)}</td><td class="n">${r.n}</td><td class="n">${r.c ? `${Math.round((r.r / r.c) * 100)}%` : '–'}</td><td class="n">${r.b}</td></tr>`).join('')}</tbody>`
            : '<tbody><tr><td>No leads yet.</td></tr></tbody>';
        $('team-table').innerHTML = state.team.length
            ? `<thead><tr><th>Person</th><th class="n">Leads</th><th class="n">Contacted</th><th class="n">Won</th></tr></thead><tbody>${state.team.map((m) => `<tr><td>${escapeHtml(m.name)}</td><td class="n">${Number(m.assigned_count) || 0}</td><td class="n">${Number(m.contacted_count) || 0}</td><td class="n">${Number(m.won_count) || 0}</td></tr>`).join('')}</tbody>`
            : '<tbody><tr><td>Add your team in Settings.</td></tr></tbody>';
        // Restart the chart's draw-in each time Stats opens.
        const path = qs('#chart .line');
        if (path) { path.style.animation = 'none'; void path.getBoundingClientRect(); path.style.animation = ''; }
        requestAnimationFrame(() => paint($('stats-kpis').parentElement));
    }

    // ---------- Settings and Plans ----------
    function renderTeam() {
        renderKeyState();
        $('team-list').innerHTML = state.team.length
            ? state.team.map((m) => `<div class="setrow"><span>${escapeHtml(m.name)}<small>${escapeHtml(m.role)}</small></span><span class="pill">${Number(m.assigned_count) || 0} leads</span></div>`).join('')
            : '<p class="hint">No one added yet.</p>';
    }

    function renderPlans() {
        const total = state.leads.length;
        const month = state.usage ? Number(state.usage.found_this_month) || 0 : 0;
        $('plans-usage').textContent = `Runs on your own server, with no lead cap: ${month} found this month, ${total} stored.`;
        $('plans-bar').dataset.w = String(Math.min(1, month / Math.max(1, month, Number(state.usage?.found_last_month) || 0)));
        requestAnimationFrame(() => paint(qs('[data-screen="plans"]')));
    }

    // ---------- the business: what is sold and to whom ----------
    const BUSINESS_FIELDS = {
        'bp-name': 'business_name', 'bp-site': 'website_url', 'bp-sell': 'what_we_sell', 'bp-help': 'who_we_help',
        'bp-why': 'why_they_buy', 'bp-proof': 'proof', 'bp-avoid': 'avoid', 'bp-places': 'places',
    };
    function fillBusinessForm(b) {
        Object.entries(BUSINESS_FIELDS).forEach(([id, name]) => { $(id).value = typeof b[name] === 'string' ? b[name] : ''; });
    }
    async function loadBusiness() {
        try {
            const resp = await apiFetch(`${API_BASE}/business-profile`, { signal: AbortSignal.timeout(6000) });
            if (resp.ok) fillBusinessForm(await resp.json() || {});
        } catch {
            // the form stays empty
        }
    }
    async function saveBusiness() {
        const payload = Object.fromEntries(Object.entries(BUSINESS_FIELDS).map(([id, name]) => [name, $(id).value.trim()]));
        try {
            const resp = await apiFetch(`${API_BASE}/business-profile`, {
                method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), signal: AbortSignal.timeout(6000),
            });
            if (!resp.ok) { showToast(await readError(resp, `Couldn't save (${resp.status})`)); return; }
            fillBusinessForm(await resp.json());
            showToast('Saved. New leads are scored against it, and Claude reads it before a search.');
        } catch {
            showToast('Couldn\'t reach the server.');
        }
    }

    // ---------- signature and portfolio ----------
    const SAMPLE_SLOTS = [1, 2, 3];
    function fillProfileForm(p) {
        $('pf-name').value = p.sender_name || '';
        $('pf-from').value = p.from_name || '';
        $('pf-title').value = p.sender_title || '';
        $('pf-portfolio').value = p.portfolio_url || '';
        $('pf-booking').value = p.booking_url || '';
        const samples = Array.isArray(p.work_samples) ? p.work_samples : [];
        SAMPLE_SLOTS.forEach((n, i) => {
            $(`pf-s${n}-title`).value = typeof samples[i]?.title === 'string' ? samples[i].title : '';
            $(`pf-s${n}-url`).value = typeof samples[i]?.url === 'string' ? samples[i].url : '';
        });
        $('pf-closing').value = p.closing_line || '';
        $('pf-length').value = ['short', 'standard', 'detailed'].includes(p.pitch_length) ? p.pitch_length : 'standard';
        $('pf-postal').value = p.postal_address || '';
        fillDefaultFrom();
        $('pf-include').setAttribute('aria-checked', String(p.include_in_emails !== false));
        $('sig-preview').textContent = typeof p.signature === 'string' ? p.signature : '';
    }

    async function loadProfile() {
        try {
            const resp = await apiFetch(`${API_BASE}/outreach/profile`, { signal: AbortSignal.timeout(6000) });
            if (!resp.ok) return;
            const p = await resp.json();
            if (!p || typeof p !== 'object') return;
            state.profile = p;
            fillProfileForm(p);
            if (state.route === 'dossier') renderDossier();
        } catch {
            // the form stays empty
        }
    }

    async function saveProfile() {
        const work = SAMPLE_SLOTS
            .map((n) => ({ title: $(`pf-s${n}-title`).value.trim(), url: $(`pf-s${n}-url`).value.trim() }))
            .filter((w) => w.title || w.url);
        if (work.some((w) => !w.title || !w.url)) { showToast('Each piece of work needs a title and a link.'); return; }
        const payload = {
            sender_name: $('pf-name').value.trim(),
            from_name: $('pf-from').value.trim(),
            sender_title: $('pf-title').value.trim(),
            portfolio_url: $('pf-portfolio').value.trim(),
            booking_url: $('pf-booking').value.trim(),
            work_samples: work,
            closing_line: $('pf-closing').value.trim(),
            postal_address: $('pf-postal').value.trim(),
            default_from: $('pf-default-from').value,
            include_in_emails: $('pf-include').getAttribute('aria-checked') === 'true',
            pitch_length: $('pf-length').value,
        };
        try {
            const resp = await apiFetch(`${API_BASE}/outreach/profile`, {
                method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), signal: AbortSignal.timeout(6000),
            });
            if (!resp.ok) { showToast(await readError(resp, `Couldn't save (${resp.status})`)); return; }
            state.profile = await resp.json();
            state.footers = {};
            fillProfileForm(state.profile);
            showToast('Saved. New pitches use this length; Send and Gmail add the signature.');
        } catch {
            showToast('Couldn\'t reach the server.');
        }
    }

    // ---------- loading ----------
    // A free host sleeps when nobody visits and takes about a minute to wake. Until it answers, keep asking.
    const WAKE_MS = 100000;
    async function fetchLeads() {
        const started = Date.now();
        const slow = setTimeout(() => {
            if (state.loaded) return;
            state.waking = true;
            $('health-text').textContent = 'Waking the server';
            $('list-info').textContent = WAKING;
        }, 4000);
        try {
            for (;;) {
                try {
                    const resp = await apiFetch(`${API_BASE}/leads/board`, { signal: AbortSignal.timeout(60000) });
                    if (!resp.ok) throw Object.assign(new Error(`HTTP ${resp.status}`), { final: resp.status < 500 });
                    const rows = await resp.json();
                    if (!Array.isArray(rows)) throw new Error('not a list');
                    return rows.filter((row) => row && typeof row === 'object' && row.id !== undefined);
                } catch (err) {
                    // Leads already on screen stay there; only the first load waits for the server.
                    if (state.loaded || err.final || Date.now() - started > WAKE_MS) throw err;
                    await new Promise((resolve) => { setTimeout(resolve, 3000); });
                }
            }
        } finally {
            clearTimeout(slow);
            state.waking = false;
        }
    }

    async function loadLeads(silent = false) {
        try {
            const rows = await fetchLeads();
            const prev = new Map(state.leads.map((l) => [l.id, l]));
            state.leads = rows.map((row) => mapBackendLead(row, prev.get(String(row.id)) || null));
            state.loaded = true;
            state.loadFailed = false;
            $('health-dot').className = 'ok';
            $('health-text').textContent = 'Connected';
        } catch {
            state.loaded = true;
            state.loadFailed = !state.leads.length;
            $('health-dot').className = 'bad';
            $('health-text').textContent = 'Can\'t reach the server';
        }
        if (!silent) renderRoute();
        renderCounts();
    }

    async function loadList(path, key, after) {
        try {
            const resp = await apiFetch(`${API_BASE}${path}`, { signal: AbortSignal.timeout(6000) });
            if (!resp.ok) return;
            const rows = await resp.json();
            if (Array.isArray(rows)) state[key] = rows.filter((r) => r && typeof r === 'object');
            if (after) after();
        } catch {
            // keep what is on screen
        }
    }
    const loadDue = () => loadList('/outreach/due', 'due', () => { renderCounts(); if (['outreach', 'dossier'].includes(state.route) && !typing()) renderRoute(); });
    // Redrawing the page would take the text away from under the cursor.
    const typing = () => Boolean(document.activeElement?.matches('#dossier input, #dossier textarea'));
    const loadTeam = () => loadList('/team', 'team', () => { if (state.route === 'settings') renderTeam(); if (state.route === 'stats') renderStats(); });
    async function loadUsage() {
        try {
            const resp = await apiFetch(`${API_BASE}/leads/usage`, { signal: AbortSignal.timeout(6000) });
            if (!resp.ok) return;
            const data = await resp.json();
            if (data && typeof data === 'object') { state.usage = data; renderCounts(); }
        } catch {
            // the rail shows a dash
        }
    }
    async function loadConversion() {
        try {
            const resp = await apiFetch(`${API_BASE}/outreach/conversion`, { signal: AbortSignal.timeout(8000) });
            if (!resp.ok) return;
            const data = await resp.json();
            if (data && typeof data === 'object' && Array.isArray(data.sources)) state.conversion = data;
            if (state.route === 'stats') renderStats();
        } catch {
            // the page keeps its own count
        }
    }
    async function loadOutcomes() {
        try {
            const resp = await apiFetch(`${API_BASE}/outreach/status?days=30`, { signal: AbortSignal.timeout(8000) });
            if (!resp.ok) return;
            const data = await resp.json();
            if (data && Array.isArray(data.days) && data.totals && data.undated) state.outcomes = data;
            if (state.route === 'stats') renderOutcomes();
        } catch {
            // the table keeps what it had
        }
    }
    const loadSuppressions = () => loadList('/outreach/suppressions?limit=200', 'suppressions', renderSuppressions);

    async function exportCsv() {
        try {
            const resp = await apiFetch(`${API_BASE}/leads/export`, { signal: AbortSignal.timeout(15000) });
            if (!resp.ok) { showToast(`Couldn't export (${resp.status})`); return; }
            const blob = await resp.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'beakon-leads.csv';
            document.body.appendChild(a);
            a.click();
            a.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
            showToast('Exported leads as CSV');
        } catch {
            showToast('Couldn\'t reach the server.');
        }
    }

    // ---------- menus grow from the button that opened them ----------
    function closeMenus() {
        qsa('.menu.open').forEach((m) => m.classList.remove('open'));
        qsa('[data-menu][aria-expanded="true"]').forEach((b) => b.setAttribute('aria-expanded', 'false'));
    }
    function openMenu(btn) {
        const box = qs(`[data-menu-box="${btn.dataset.menu}"]`);
        const wasOpen = box.classList.contains('open') && btn.getAttribute('aria-expanded') === 'true';
        closeMenus();
        if (wasOpen) return;
        if (btn.dataset.lead) state.menuLeadId = btn.dataset.lead;
        const r = btn.getBoundingClientRect();
        const vw = window.innerWidth;
        const vh = window.innerHeight;
        const below = r.top < vh / 2;
        const left = r.left < vw / 2;
        box.style.left = left ? `${Math.max(8, r.left)}px` : 'auto';
        box.style.right = left ? 'auto' : `${Math.max(8, vw - r.right)}px`;
        box.style.top = below ? `${r.bottom + 6}px` : 'auto';
        box.style.bottom = below ? 'auto' : `${vh - r.top + 6}px`;
        box.style.setProperty('--origin', `${below ? 'top' : 'bottom'} ${left ? 'left' : 'right'}`);
        box.classList.add('open');
        btn.setAttribute('aria-expanded', 'true');
        qs('button', box).focus({ preventScroll: true });
    }

    // ---------- quick navigation: opens instantly, because it is used constantly ----------
    let cmdItems = [];
    let cmdIndex = 0;
    function cmdOpen() {
        closeMenus();
        $('cmd').hidden = false;
        $('cmd-input').value = '';
        cmdFill('');
        $('cmd-input').focus();
    }
    const cmdClose = () => { $('cmd').hidden = true; };
    function cmdFill(q) {
        const query = q.trim().toLowerCase();
        const screens = [['Leads', 'leads'], ['Today', 'today'], ['Archive', 'archive'], ['Outreach', 'outreach'], ['Sources', 'sources'], ['Stats', 'stats'], ['Settings', 'settings'], ['Plans', 'plans']]
            .map(([label, to]) => ({ label, sub: 'Screen', to }));
        const leads = state.leads.filter((l) => !query || l.company.toLowerCase().includes(query))
            .sort((a, b) => b.score - a.score).slice(0, 6)
            .map((l) => ({ label: l.company, sub: `Lead, score ${l.score}`, to: `lead:${l.id}` }));
        cmdItems = [...screens.filter((s) => !query || s.label.toLowerCase().includes(query)), ...leads].slice(0, 10);
        cmdIndex = 0;
        renderCmd();
    }
    function renderCmd() {
        $('cmd-list').innerHTML = cmdItems.map((it, i) => `<li><button type="button" data-cmd-i="${i}" aria-selected="${i === cmdIndex}">${escapeHtml(it.label)}<small>${escapeHtml(it.sub)}</small></button></li>`).join('')
            || '<li class="empty">Nothing found</li>';
    }
    function cmdGo(i) {
        const it = cmdItems[i];
        cmdClose();
        if (!it) return;
        if (it.to.startsWith('lead:')) go('dossier', it.to.slice(5));
        else if (it.to === 'archive') { state.leadTab = 'archive'; syncLeadTabs(); go('leads'); }
        else go(it.to);
    }

    function syncLeadTabs() {
        const seg = $('lead-tabs');
        qsa('button', seg).forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.tab === state.leadTab)));
        placeInd(seg);
    }

    // ---------- events ----------
    document.addEventListener('click', async (e) => {
        const t = e.target;
        if (!(t instanceof Element)) return;

        const menuBtn = t.closest('[data-menu]');
        if (menuBtn) { openMenu(menuBtn); return; }
        if (!t.closest('.menu')) closeMenus();

        if (t.closest('[data-theme-toggle]')) { toggleTheme(); return; }
        if (t.closest('[data-cmd-open]')) { cmdOpen(); return; }
        if (t === $('cmd')) { cmdClose(); return; }
        const cmdBtn = t.closest('[data-cmd-i]');
        if (cmdBtn) { cmdGo(Number(cmdBtn.dataset.cmdI)); return; }

        const goBtn = t.closest('[data-go]');
        if (goBtn) { closeMenus(); go(goBtn.dataset.go); return; }
        if (t.closest('[data-key]')) { closeMenus(); askForKey(); return; }

        const open = t.closest('[data-open]');
        if (open) {
            // On a phone, a lead opens as a sheet; on a wide screen as a side panel. Archived leads go straight to their page.
            const l = leadById(open.dataset.open);
            if (l && l.archived) go('dossier', l.id);
            else openPeek(open.dataset.open, open);
            return;
        }
        const dossierBtn = t.closest('[data-dossier]');
        if (dossierBtn) { closePeek(false); go('dossier', dossierBtn.dataset.dossier); return; }
        if (t.closest('[data-close]') || t === $('scrim')) { closePeek(); return; }

        const copyPitch = t.closest('[data-copy-pitch]');
        if (copyPitch) {
            const l = leadById(copyPitch.dataset.copyPitch);
            try { await navigator.clipboard.writeText(l ? `${l.emailSubject}\n\n${l.emailPitch}` : ''); showToast('Pitch copied'); } catch { showToast('Couldn\'t copy. Open the dossier to select it.'); }
            return;
        }

        if (t.closest('[data-run]')) { findLeads(); return; }
        const shortOpen = t.closest('[data-short-open]');
        if (shortOpen) { go('dossier', shortOpen.dataset.shortOpen); return; }
        if (t.closest('[data-add-lead]')) { openAddDialog(); return; }
        if (t.closest('[data-cleanup]')) { openCleanup(); return; }
        if (t === $('clean-close')) { $('clean-dialog').close(); return; }
        if (t === $('clean-export')) { $('export-btn').click(); return; }
        if (t.closest('[data-delete-lead]')) { const l = leadById(state.currentLeadId); if (l) deleteLead(l); return; }
        if (t === $('add-close')) { $('add-dialog').close(); return; }
        if (t === $('add-csv')) { $('add-file').click(); return; }
        if (t.closest('[data-added-merge]')) { submitLead(true); return; }
        const addedOpen = t.closest('[data-added-open]');
        if (addedOpen) { $('add-dialog').close(); go('dossier', addedOpen.dataset.addedOpen); return; }
        const copyDm = t.closest('[data-copy-dm]');
        if (copyDm) {
            const draft = leadById(state.currentLeadId)?.added?.dm_drafts?.[Number(copyDm.dataset.copyDm)];
            try { await navigator.clipboard.writeText(draft?.text || ''); showToast('Copied'); } catch { showToast('Couldn\'t copy. Select the text instead.'); }
            return;
        }
        if (t.closest('[data-export]') || t === $('export-btn')) { exportCsv(); return; }

        const bestStep = t.closest('[data-best-step]');
        if (bestStep) { bestGo(bestIndex() + Number(bestStep.dataset.bestStep)); return; }
        const bestDot = t.closest('[data-best-go]');
        if (bestDot) { bestGo(Number(bestDot.dataset.bestGo)); return; }

        const tabJump = t.closest('[data-tabjump]');
        if (tabJump) { state.leadTab = tabJump.dataset.tabjump; state.shown = 20; syncLeadTabs(); renderLeads(); return; }
        if (t === $('more-btn')) { state.shown += 20; renderLeads(); return; }

        const restore = t.closest('[data-restore]');
        if (restore) { setStatus(restore.dataset.restore, 'new', '{name} is back in Active'); return; }

        // segmented controls
        const segBtn = t.closest('.seg button');
        if (segBtn) {
            const seg = segBtn.parentElement;
            if (seg.id === 'lead-tabs') { state.leadTab = segBtn.dataset.tab; state.shown = 20; syncLeadTabs(); renderLeads(); return; }
            if (seg.id === 'kind-filter') { state.kind = segBtn.dataset.kind; state.shown = 20; pressSeg(seg, segBtn); renderLeads(); return; }
            if (seg.id === 'outreach-tabs') { state.outreachTab = segBtn.dataset.otab; renderOutreach(); return; }
            if (seg.id === 'pitch-seg') { state.pitchMode = segBtn.dataset.pitch; renderDossier(); return; }
            if (seg.id === 'mode-seg') {
                const preset = AGENCY_MODE_PRESETS[segBtn.dataset.mode];
                setMode(segBtn.dataset.mode);
                fillRadarForm(preset);
                showToast(`${preset.label} settings loaded. Save to keep them.`);
                return;
            }
            pressSeg(seg, segBtn);
            return;
        }
        const sw = t.closest('.sw');
        if (sw) { sw.setAttribute('aria-checked', String(sw.getAttribute('aria-checked') !== 'true')); return; }
        if (t.closest('#save-radar')) { saveRadarConfig(); return; }

        // dossier actions
        const research = t.closest('[data-research]');
        if (research) { runResearch(research.dataset.research === 'force'); return; }
        if (t.closest('[data-book]')) {
            const l = leadById(state.currentLeadId);
            if (l) setStatus(l.id, l.statusKey === 'booked' ? 'replied' : 'booked', l.statusKey === 'booked' ? '{name} is no longer booked' : 'Booked a call with {name}');
            return;
        }
        if (t.closest('[data-skip]')) {
            const l = leadById(state.currentLeadId);
            if (l && await setStatus(l.id, 'archived', '{name} moved to Archive')) go('leads');
            return;
        }
        const country = t.closest('[data-country]');
        if (country) {
            const l = leadById(state.currentLeadId);
            if (l) setCountry(l, country.dataset.country === 'us');
            return;
        }
        if (t.closest('[data-check-email]')) {
            const l = leadById(state.currentLeadId);
            if (!l || !l.contactEmail) return;
            showToast(`Checking ${l.contactEmail}…`);
            try {
                const resp = await postJson(`/outreach/email-check/${encodeURIComponent(l.id)}`, {}, 45000);
                if (!resp.ok) { showToast(await readError(resp, `Couldn't check (${resp.status})`)); return; }
                const data = await resp.json();
                l.emailStatus = typeof data.status === 'string' ? data.status : null;
                l.emailCheckedFor = typeof data.address === 'string' ? data.address : null;
                showToast(String(data.note || 'Checked'));
                renderDossier();
            } catch {
                showToast('Couldn\'t reach the server.');
            }
            return;
        }
        const pick = t.closest('[data-pick-email]');
        if (pick) {
            const l = leadById(state.currentLeadId);
            if (!l || pick.dataset.pickEmail === l.contactEmail) return;
            const saved = await saveLead(l.id, { contact_email: pick.dataset.pickEmail });
            if (saved) { showToast(`Will send to ${saved.contactEmail}`); renderDossier(); }
            return;
        }
        if (t.closest('[data-copy]')) {
            const l = leadById(state.currentLeadId);
            const text = state.pitchMode === 'email' && l ? `${l.emailSubject}\n\n${$('pitch-body').value}` : $('pitch-body')?.value || '';
            try { await navigator.clipboard.writeText(text); showToast('Copied'); } catch { showToast('Couldn\'t copy. Select the text instead.'); }
            return;
        }
        const regen = t.closest('[data-regenerate]');
        if (regen) { regeneratePitch(regen); return; }
        const send = t.closest('[data-send]');
        if (send) { sendFromDossier(send); return; }

        // tracking
        if (t.closest('[data-log]')) {
            const l = leadById(state.currentLeadId);
            if (l) openLogDialog(l);
            return;
        }
        if (t.closest('[data-log-composer]')) {
            const l = leadById(state.currentLeadId);
            if (l) openLogDialog(l, composerPreset(l, 'Log as sent'));
            return;
        }
        const logLead = t.closest('[data-log-lead]');
        if (logLead) {
            const l = leadById(logLead.dataset.logLead);
            if (l) openLogDialog(l, l.statusKey === 'contacted' ? { title: 'Log follow-up' } : {});
            return;
        }
        if (t.closest('#gmail-link')) {
            // Gmail opens in a new tab; when they come back, the question is waiting so the send gets tracked.
            const l = leadById(state.currentLeadId);
            if (l) setTimeout(() => openLogDialog(l, composerPreset(l, 'Sent it from Gmail?')), 400);
            return;
        }
        const delLog = t.closest('[data-del-log]');
        if (delLog) {
            const l = leadById(state.currentLeadId);
            const ok = await confirmAction({ title: 'Remove this entry?', body: 'For a mistake or a duplicate. Emails Beakon sent stay in the history.', ok: 'Remove' });
            if (!ok || !l) return;
            try {
                const resp = await apiFetch(`${API_BASE}/outreach/${encodeURIComponent(delLog.dataset.delLog)}`, { method: 'DELETE', signal: AbortSignal.timeout(6000) });
                if (!resp.ok) { showToast(await readError(resp, `Couldn't remove (${resp.status})`)); return; }
                showToast('Removed');
                await refreshTracking(l);
            } catch {
                showToast('Couldn\'t reach the server.');
            }
            return;
        }
        if (t.closest('[data-edit-contact]')) { state.editContact = !state.editContact; renderDossier(); if (state.editContact) $('ct-email')?.focus(); return; }
        if (t.closest('[data-clear-follow]')) {
            const l = leadById(state.currentLeadId);
            if (l && await saveLead(l.id, { next_follow_up_at: null })) { showToast('Reminder cleared'); renderRoute(); renderCounts(); }
            return;
        }

        // outreach actions
        const sendNow = t.closest('[data-send-today]');
        if (sendNow) { sendToday(sendNow.dataset.sendToday); return; }
        if (t.closest('[data-today-again]')) { state.todayFailed = false; renderToday(); loadToday(); return; }
        const editDraft = t.closest('[data-edit-draft]');
        if (editDraft) { openDraftDialog(editDraft.dataset.editDraft); return; }
        const bounce = t.closest('[data-bounce], [data-unbounce]');
        if (bounce) {
            const back = Boolean(bounce.dataset.unbounce);
            const l = leadById(state.currentLeadId);
            const ok = back || await confirmAction({ title: 'Did this email bounce?', body: 'Its address goes on the do-not-contact list, so no email goes there again.', ok: 'It bounced' });
            if (!ok || !l) return;
            const row = await saveDraft(bounce.dataset.bounce || bounce.dataset.unbounce, { status: back ? 'sent' : 'bounced' });
            if (!row) return;
            showToast(back ? 'Marked as sent. Its address stays blocked until you remove it under Outreach.' : 'Marked as bounced');
            await Promise.all([refreshTracking(l), loadSuppressions()]);
            return;
        }
        const queue = t.closest('[data-queue]');
        if (queue) {
            const l = leadById(queue.dataset.queue);
            if (!l) return;
            busy(queue, true, 'Queuing…');
            try {
                const resp = await postJson(`/leads/${encodeURIComponent(l.id)}/outreach`, {
                    step_number: 1, channel: 'email', subject: l.emailSubject.slice(0, 255), body: (l.aiPitch || l.emailPitch).slice(0, 2000),
                });
                if (!resp.ok) { showToast(await readError(resp, `Couldn't queue (${resp.status})`)); return; }
                showToast(`First email for ${l.company} is in Drafts`);
                await loadDue();
            } catch {
                showToast('Couldn\'t reach the server.');
            } finally {
                busy(queue, false, 'Queue first email');
            }
            return;
        }
        const sendDue = t.closest('[data-send-due]');
        if (sendDue) {
            const item = state.due.find((o) => String(o.id) === sendDue.dataset.sendDue);
            const l = item ? leadById(item.lead_id) : null;
            const to = item?.recipient_email || l?.contactEmail;
            if (!to) { showToast('No email for this lead yet.'); return; }
            const answer = await confirmAction({ title: `Send to ${to}?`, body: `Subject: ${item.subject}`, ok: 'Send', provider: true, followUp: Number(item.step_number) > 1 });
            if (!answer) return;
            busy(sendDue, true, 'Sending…');
            try {
                const resp = await postJson(`/outreach/${encodeURIComponent(item.id)}/send`, { provider: answer.provider, ...(answer.from ? { from_email: answer.from } : {}) }, 35000);
                if (!resp.ok) { showToast(await readError(resp, `Couldn't send (${resp.status})`)); return; }
                showToast(`Sent to ${to}`);
                await Promise.all([loadDue(), loadLeads(true)]);
                renderOutreach();
            } catch {
                showToast('Couldn\'t reach the server.');
            } finally {
                busy(sendDue, false, 'Send');
            }
            return;
        }
        const markSent = t.closest('[data-mark-sent]');
        if (markSent) {
            try {
                const resp = await apiFetch(`${API_BASE}/outreach/${encodeURIComponent(markSent.dataset.markSent)}`, {
                    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ status: 'sent' }), signal: AbortSignal.timeout(6000),
                });
                if (!resp.ok) { showToast(await readError(resp, `Couldn't update (${resp.status})`)); return; }
                showToast('Marked as sent');
                await Promise.all([loadDue(), loadLeads(true)]);
                renderOutreach();
            } catch {
                showToast('Couldn\'t reach the server.');
            }
            return;
        }
        const reply = t.closest('[data-reply]');
        if (reply) { logReply(reply.dataset.reply); return; }
        const unsuppress = t.closest('[data-unsuppress]');
        if (unsuppress) {
            const entry = state.suppressions.find((s) => String(s.id) === unsuppress.dataset.unsuppress);
            if (!entry) return;
            const ok = await confirmAction({ title: `Allow ${entry.email} again?`, body: 'Future emails to this address will be sent.', ok: 'Allow' });
            if (!ok) return;
            try {
                const resp = await apiFetch(`${API_BASE}/outreach/suppressions/${encodeURIComponent(entry.id)}`, { method: 'DELETE', signal: AbortSignal.timeout(6000) });
                if (!resp.ok) { showToast(await readError(resp, `Couldn't remove (${resp.status})`)); return; }
                showToast(`${entry.email} can be emailed again`);
                loadSuppressions();
            } catch {
                showToast('Couldn\'t reach the server.');
            }
            return;
        }
        const plan = t.closest('[data-plan]');
        if (plan) showToast('Billing isn\'t connected yet. Write to us to change plans.');
    });

    $('suppress-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        const email = $('suppress-email').value.trim();
        if (!email) return;
        try {
            const resp = await postJson('/outreach/suppressions', { email, reason: 'manual', source: 'dashboard' });
            if (!resp.ok) { showToast(await readError(resp, `Couldn't block (${resp.status})`)); return; }
            $('suppress-email').value = '';
            showToast(`${email} won't be emailed`);
            loadSuppressions();
        } catch {
            showToast('Couldn\'t reach the server.');
        }
    });

    $('business-form').addEventListener('submit', (e) => { e.preventDefault(); saveBusiness(); });
    $('profile-form').addEventListener('submit', (e) => { e.preventDefault(); saveProfile(); });

    // The lead page's contact form is drawn with the page, so its submit is caught here.
    document.addEventListener('submit', async (e) => {
        if (e.target.id !== 'contact-form') return;
        e.preventDefault();
        const l = leadById(state.currentLeadId);
        if (!l) return;
        const email = $('ct-email').value.trim();
        const social = $('ct-social').value.trim();
        const changes = {};
        if (email !== (l.contactEmail || '')) changes.contact_email = email || null;
        if (social !== (l.contactSocialUrl && l.contactSocialUrl !== '#' ? l.contactSocialUrl : '')) changes.contact_social_url = social;
        if (!Object.keys(changes).length) { state.editContact = false; renderDossier(); return; }
        const saved = await saveLead(l.id, changes);
        if (!saved) return;
        state.editContact = false;
        showToast(saved.contactEmail ? `Saved. Emails go to ${saved.contactEmail}; its domain is checked when you send.` : 'Contact saved');
        renderDossier();
        renderCounts();
    });

    $('team-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        const name = $('team-name').value.trim();
        if (!name) return;
        const role = $('team-role').value.trim() || 'Account lead';
        try {
            const resp = await postJson('/team', { name, role, initials: initials(name).slice(0, 4) });
            if (!resp.ok) { showToast(await readError(resp, `Couldn't add (${resp.status})`)); return; }
            $('team-name').value = '';
            $('team-role').value = '';
            showToast(`${name} added`);
            loadTeam();
        } catch {
            showToast('Couldn\'t reach the server.');
        }
    });

    let searchTimer = 0;
    $('search').addEventListener('input', (e) => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => { state.search = e.target.value; state.shown = 20; renderLeads(); }, 120);
    });
    $('source-filter').addEventListener('change', (e) => { state.source = e.target.value; state.shown = 20; renderLeads(); });
    $('clean-form').addEventListener('submit', (e) => { e.preventDefault(); runCleanup(); });
    $('clean-below').addEventListener('change', loadCleanup);
    $('clean-groups').addEventListener('change', syncCleanup);
    $('add-form').addEventListener('submit', (e) => { e.preventDefault(); submitLead(); });
    $('add-file').addEventListener('change', async (e) => { const file = e.target.files[0]; await importCsv(file); e.target.value = ''; });
    $('sort').addEventListener('change', (e) => { state.sort = e.target.value; renderLeads(); });
    WEIGHTS.forEach((w) => $(`weight-${w}`).addEventListener('input', (e) => { $(`weight-${w}-val`).textContent = `${e.target.value}%`; }));

    // The composer keeps edits locally as you type and saves the message when you leave the box.
    document.addEventListener('input', (e) => {
        const l = leadById(state.currentLeadId);
        if (!l) return;
        if (e.target.id === 'pitch-subject') { l.emailSubject = e.target.value; updateComposerMeta(l); }
        if (e.target.id === 'pitch-body') {
            if (state.pitchMode === 'email') l.emailPitch = e.target.value; else l.dmPitch = e.target.value;
            updateComposerMeta(l);
        }
        if (e.target.id === 'cmd-input') cmdFill(e.target.value);
    });
    document.addEventListener('change', async (e) => {
        if (e.target.id === 'stage-select') {
            const l = leadById(state.currentLeadId);
            if (l && e.target.value !== l.statusKey) await setStatus(l.id, e.target.value, `{name} moved to ${STATUS_LABELS[e.target.value]}`);
            return;
        }
        if (e.target.id === 'follow-date') {
            const l = leadById(state.currentLeadId);
            if (!l) return;
            const when = e.target.value ? fromDateInput(e.target.value) : null;
            if (when && e.target.value !== dateInputValue()) when.setHours(9, 0, 0, 0);
            const saved = await saveLead(l.id, { next_follow_up_at: when ? when.toISOString() : null });
            if (saved) { showToast(when ? `Follow up ${dayLabel(saved.nextFollowUpAt)}` : 'Reminder cleared'); renderRoute(); renderCounts(); }
            return;
        }
        if (e.target.id !== 'pitch-body' && e.target.id !== 'pitch-subject') return;
        const l = leadById(state.currentLeadId);
        const text = e.target.value.trim();
        if (!l || !text || state.pitchMode !== 'email') return;
        const waiting = waitingDraft(l);
        if (waiting) { saveDraft(waiting.id, e.target.id === 'pitch-body' ? { body: text.slice(0, 2000) } : { subject: text.slice(0, 255) }); return; }
        if (e.target.id !== 'pitch-body') return;
        l.aiPitch = text;
        saveLead(l.id, { outreach_pitch: text.slice(0, 2000) });
    });

    document.addEventListener('keydown', (e) => {
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
            e.preventDefault();
            if ($('cmd').hidden) cmdOpen(); else cmdClose();
            return;
        }
        if (!$('cmd').hidden) {
            if (e.key === 'Escape') { cmdClose(); return; }
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault();
                cmdIndex = (cmdIndex + (e.key === 'ArrowDown' ? 1 : -1) + cmdItems.length) % Math.max(1, cmdItems.length);
                renderCmd();
                return;
            }
            if (e.key === 'Enter') { e.preventDefault(); cmdGo(cmdIndex); return; }
        }
        if (e.key === 'Escape') {
            if (qs('.menu.open')) closeMenus();
            else if ($('peek').classList.contains('open')) closePeek();
        }
    });

    window.addEventListener('hashchange', show);
    window.addEventListener('resize', () => { closeMenus(); });

    // ---------- light and dark ----------
    // Until the button is used the page follows the device. A choice is kept in this browser (theme.js reads it first).
    const THEME_KEY = 'leadsense_theme';
    const PAPER = { light: '#F3F5FA', dark: '#0D0E11' };
    const deviceDark = window.matchMedia('(prefers-color-scheme: dark)');
    const currentTheme = () => document.documentElement.dataset.theme || (deviceDark.matches ? 'dark' : 'light');

    function renderThemeButtons() {
        const next = currentTheme() === 'dark' ? 'light' : 'dark';
        qsa('[data-theme-toggle]').forEach((b) => b.setAttribute('aria-label', `Switch to ${next} mode`));
        if (document.documentElement.dataset.theme) {
            qsa('meta[name="theme-color"]').forEach((m) => m.setAttribute('content', PAPER[currentTheme()]));
        }
    }

    function setTheme(theme) {
        document.documentElement.dataset.theme = theme;
        try { localStorage.setItem(THEME_KEY, theme); } catch { /* the choice lasts this visit */ }
        renderThemeButtons();
    }

    function toggleTheme() {
        const next = currentTheme() === 'dark' ? 'light' : 'dark';
        // A cross-fade where the browser can do one and motion is welcome; otherwise the switch is instant.
        if (document.startViewTransition && !reduceMotion()) document.startViewTransition(() => setTheme(next));
        else setTheme(next);
    }
    deviceDark.addEventListener('change', renderThemeButtons);

    // ---------- start ----------
    renderKeyState();
    renderThemeButtons();
    show();
    const firstLoads = [loadShortlist, loadRadarConfig, loadRuns, loadDue, loadTeam, loadSuppressions, loadProfile, loadBusiness, loadUsage, loadSenders];
    const opened = Date.now();
    firstLoads.forEach((load) => load());
    // The small requests give up after six seconds. When the server was asleep they all did, so they are asked again.
    loadLeads().then(() => { if (state.leads.length && Date.now() - opened > 5500) firstLoads.forEach((load) => load()); });
})();
