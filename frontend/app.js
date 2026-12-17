(() => {
    const API_BASE = window.LEADSENSE_API_URL || (
        ['http:', 'https:'].includes(location.protocol) && location.pathname.startsWith('/dashboard/')
            ? location.origin
            : 'http://127.0.0.1:8000'
    );

    const $ = (id) => document.getElementById(id);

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
            // ignore storage errors
        }
    }

    function updateApiKeyButton() {
        const btn = $('api-key-btn');
        if (!btn) return;
        btn.textContent = getApiKey() ? '🔑 Key set' : '🔑 Key';
    }

    function promptForApiKey() {
        const current = getApiKey();
        const entered = window.prompt(
            'Enter your LeadSense API key (X-API-Key). Leave blank to clear:',
            current
        );
        if (entered === null) return false;
        setApiKey(entered);
        updateApiKeyButton();
        showToast(entered.trim() ? 'API key saved for this browser.' : 'API key cleared.');
        return Boolean(entered.trim());
    }

    // Reads need the key too, so the page's first parallel loads can all get 401 together. Only the first one asks;
    // the others see the key changed since they were sent and retry with it.
    let keyPromptOpen = false;

    async function apiFetch(url, options = {}) {
        const buildInit = () => {
            const headers = new Headers(options.headers || {});
            const key = getApiKey();
            if (key && !headers.has('X-API-Key')) {
                headers.set('X-API-Key', key);
            }
            return { ...options, headers };
        };

        const sentKey = getApiKey();
        let resp = await fetch(url, buildInit());
        if (resp.status === 401) {
            let retry = getApiKey() !== sentKey && Boolean(getApiKey());
            if (!retry && !keyPromptOpen) {
                keyPromptOpen = true;
                try {
                    retry = promptForApiKey();
                } finally {
                    keyPromptOpen = false;
                }
            }
            if (retry) {
                resp = await fetch(url, buildInit());
            }
        }
        return resp;
    }

    function escapeHtml(value) {
        return String(value ?? '').replace(/[&<>'"]/g, (ch) => ({
            '&': '&amp;',
            '<': '&lt;',
            '>': '&gt;',
            "'": '&#39;',
            '"': '&quot;',
        }[ch]));
    }

    function safeUrl(value) {
        return typeof value === 'string' && /^https?:\/\//i.test(value) ? value : '#';
    }

    function showToast(message) {
        const toast = $('toast');
        if (!toast) return;
        toast.textContent = message;
        toast.classList.add('toast-shown');
        clearTimeout(showToast.timer);
        showToast.timer = setTimeout(() => toast.classList.remove('toast-shown'), 3200);
    }

    function hostLabel(url) {
        try {
            return new URL(url).hostname.replace(/^www\./, '');
        } catch {
            return 'source';
        }
    }

    const NON_COMPANY_HOSTS = new Set([
        'arxiv.org', 'biorxiv.org', 'medrxiv.org', 'github.com', 'huggingface.co',
        'pypi.org', 'npmjs.com', 'crates.io', 'news.ycombinator.com', 'ycombinator.com',
        'reddit.com', 'old.reddit.com', 'redd.it', 'producthunt.com', 'techcrunch.com',
        'youtube.com', 'youtu.be', 'vimeo.com', 'loom.com', 'x.com', 'twitter.com',
        'linkedin.com', 'medium.com', 'substack.com', 'notion.site', 'notion.so', 'figma.com',
    ]);

    function isNonCompanyHost(url) {
        const host = hostLabel(url).toLowerCase();
        return NON_COMPANY_HOSTS.has(host);
    }

    const SOURCE_LABELS = {
        github: 'GitHub',
        show_hn: 'Show HN',
        launch_hn: 'Launch HN',
        hn_hiring: 'HN Hiring',
        product_hunt: 'Product Hunt',
        vc_funding: 'VC Funding',
        reddit: 'Reddit',
        youtube: 'YouTube',
        rss: 'RSS',
        greenhouse: 'Greenhouse',
        manual: 'Manual',
    };

    function normalizeSourceSlug(raw) {
        const key = String(raw || 'github').trim().toLowerCase().replace(/[\s-]+/g, '_');
        return SOURCE_LABELS[key] ? key : String(raw || 'github').trim().toLowerCase();
    }

    function formatSourceLabel(raw) {
        const slug = normalizeSourceSlug(raw);
        return SOURCE_LABELS[slug] || String(raw || 'github');
    }

    function formatDate(value) {
        if (!value) return 'Recently';
        const d = new Date(value);
        if (Number.isNaN(d.getTime())) return 'Recently';
        return new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric' }).format(d);
    }

    function normalizeStatus(raw) {
        const map = {
            new: 'New',
            qualified: 'Qualified',
            contacted: 'In outreach',
            replied: 'Replied',
            booked: 'Booked',
            proposal: 'Proposal',
            won: 'Won',
            lost: 'Lost',
            archived: 'Archived',
        };
        return map[String(raw || 'new').toLowerCase()] || 'New';
    }

    function mapBackendLead(row, prev = null) {
        const comfort = Number(row.comfort_score ?? 0);
        const stack = Array.isArray(row.tech_stack) ? row.tech_stack : [];
        const rationale = Array.isArray(row.score_rationale) ? row.score_rationale : [];
        const radarEntry = rationale.find((item) => typeof item === 'string' && /^Radar score:\s*(\d+)\/100/i.test(item));
        const radarMatch = radarEntry ? radarEntry.match(/(\d+)\/100/) : null;
        const score = radarMatch
            ? Math.min(100, Math.max(0, Number(radarMatch[1])))
            : Math.min(100, Math.max(0, Math.round((comfort / 5) * 100)));
        const status = normalizeStatus(row.status);
        const archived = String(row.status || '').toLowerCase() === 'archived';
        const companyName = row.company_name ? String(row.company_name).trim() : null;
        const author = row.author ? String(row.author).trim() : null;
        const sourceUrl = safeUrl(row.url);
        const websiteUrl = row.website_url ? safeUrl(row.website_url) : null;
        const resolvedSite = (websiteUrl && websiteUrl !== '#' && !isNonCompanyHost(websiteUrl))
            ? websiteUrl
            : null;
        const company = companyName || author || hostLabel(resolvedSite || row.url);

        let parsedEnrichment = null;
        if (row.enrichment_json) {
            try {
                const raw = JSON.parse(row.enrichment_json);
                if (raw && typeof raw === 'object') parsedEnrichment = raw;
            } catch {
                parsedEnrichment = null;
            }
        }
        const hydratedSummary = parsedEnrichment?.company_summary || prev?.companySummary || null;
        const hydratedGaps = Array.isArray(parsedEnrichment?.detected_gaps)
            ? parsedEnrichment.detected_gaps
            : (prev?.detectedGaps || []);
        const hydratedPages = Array.isArray(parsedEnrichment?.pages_checked)
            ? parsedEnrichment.pages_checked
            : (prev?.pagesChecked || []);
        const hydratedPitch = (typeof parsedEnrichment?.outreach_pitch === 'string' && parsedEnrichment.outreach_pitch.trim())
            ? parsedEnrichment.outreach_pitch.trim()
            : (prev?.aiPitch || null);
        const hasDossier = Boolean(parsedEnrichment || prev?.dossierLoaded);

        return {
            id: String(row.id),
            company,
            companyName,
            author,
            tagline: row.title || 'Untitled opportunity',
            shortDesc: resolvedSite
                ? hostLabel(resolvedSite)
                : (stack.length ? stack.slice(0, 3).join(' · ') : hostLabel(row.url)),
            sourceUrl,
            sourceLabel: hostLabel(row.url),
            websiteUrl: resolvedSite,
            website: resolvedSite || sourceUrl,
            websiteLabel: resolvedSite ? hostLabel(resolvedSite) : hostLabel(row.url),
            category: row.category || 'ai_dev',
            confidenceTier: row.confidence_tier || 'medium_fit',
            signal: row.title || 'Untitled opportunity',
            source: formatSourceLabel(row.source || 'github'),
            sourceSlug: normalizeSourceSlug(row.source || 'github'),
            comfortScore: comfort,
            score,
            status,
            archived,
            pinned: ['In outreach', 'Replied', 'Booked', 'Won'].includes(status),
            contactName: author || company,
            contactEmail: row.contact_email || null,
            contactEmails: Array.isArray(parsedEnrichment?.contact_emails) ? parsedEnrichment.contact_emails : (prev?.contactEmails || []),
            contactSocialUrl: row.contact_social_url ? safeUrl(row.contact_social_url) : null,
            socials: Array.isArray(parsedEnrichment?.socials) ? parsedEnrichment.socials : (prev?.socials || []),
            people: Array.isArray(parsedEnrichment?.people) ? parsedEnrichment.people : (prev?.people || []),
            founderName: parsedEnrichment?.founder_name || prev?.founderName || null,
            founderRole: parsedEnrichment?.founder_role || prev?.founderRole || null,
            emailSource: row.email_source || null,
            mxVerified: Boolean(row.mx_verified),
            techStack: stack,
            rationale,
            createdAt: row.created_at || null,
            companySummary: hydratedSummary,
            detectedGaps: hydratedGaps,
            pagesChecked: hydratedPages,
            dossierLoaded: hasDossier,
            dossierCached: Boolean(parsedEnrichment ? true : prev?.dossierCached),
            // Fallback text names no source: no post title, no username, no host. Only a real company name.
            emailSubject: prev?.emailSubject || (companyName ? `quick idea for ${companyName}` : 'quick idea'),
            emailPitch: hydratedPitch || prev?.emailPitch || `hi there,\n\ncame across ${companyName || 'your product'} and had a quick idea for how it could come across in its first few seconds.\n\nopen to a 30-second look?`,
            dmPitch: hydratedPitch || prev?.dmPitch || `hi, came across ${companyName || 'your product'} and had a quick idea for it. open to a 30-second look?`,
            aiPitch: hydratedPitch,
        };
    }

    const state = {
        route: 'radar',
        queueTab: 'active',
        outreachTab: 'due',
        currentLeadId: null,
        pitchMode: 'email',
        leads: [],
        dueOutreach: [],
        team: [],
        lastSyncAt: null,
        search: '',
        sourceFilter: 'all',
        minScore: 0,
        sortBy: 'score',
        page: 1,
        perPage: 8,
    };

    const ROUTE_BREADCRUMBS = {
        radar: 'Workspace / <strong>Signal radar</strong>',
        queue: 'Workspace / <strong>Lead queue</strong>',
        archive: 'Workspace / Lead queue / <strong>Archive</strong>',
        dossier: 'Workspace / <strong>Lead dossier</strong>',
        outreach: 'Workspace / <strong>Outreach</strong>',
        analytics: 'Workspace / <strong>Analytics</strong>',
        billing: 'Workspace / <strong>Plans &amp; billing</strong>',
    };

    function updateGlobalCounts() {
        const total = state.leads.length;
        const active = state.leads.filter((l) => !l.archived).length;
        const outreach = state.leads.filter((l) => !l.archived && l.status === 'In outreach').length;
        const pct = Math.min(100, Math.round((total / 250) * 100));

        $('nav-queue-count').textContent = String(active);
        $('nav-outreach-count').textContent = String(outreach);
        $('sidebar-quota-text').textContent = `${total} of 250 leads discovered`;
        $('sidebar-footer-sub').textContent = `${total} lead${total === 1 ? '' : 's'} in database`;
        $('radar-lead-count').textContent = String(total);
        $('billing-usage-text').textContent = `${total} / 250 used this cycle`;
        $('billing-usage-pct').textContent = `${pct}% used`;

        // Update source filter options dynamically from actual leads
        const sourceSelect = $('queue-source-filter');
        if (sourceSelect) {
            const current = state.sourceFilter;
            const sources = Array.from(new Set(state.leads.map((l) => l.source))).sort();
            sourceSelect.innerHTML = '<option value="all">All sources</option>' +
                sources.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join('');
            sourceSelect.value = sources.includes(current) ? current : 'all';
        }
    }

    function navigate(route, options = {}) {
        if (route === 'archive') {
            state.route = 'queue';
            state.queueTab = 'archive';
        } else {
            state.route = route;
            if (options.tab) state.queueTab = options.tab;
        }
        if (options.leadId) state.currentLeadId = options.leadId;

        const views = ['radar', 'queue', 'dossier', 'outreach', 'analytics', 'billing'];
        for (const v of views) {
            const el = $(`view-${v}`);
            if (el) el.classList.toggle('hidden', v !== state.route);
        }

        const navKey = state.route === 'dossier' ? 'queue' : state.route;
        document.querySelectorAll('.signal-nav-btn[data-route]').forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.route === navKey);
        });

        const crumbKey = state.route === 'queue' && state.queueTab === 'archive' ? 'archive' : state.route;
        $('topbar-breadcrumb').innerHTML = ROUTE_BREADCRUMBS[crumbKey] || ROUTE_BREADCRUMBS.radar;

        if (state.route === 'queue') renderQueue();
        if (state.route === 'dossier') renderDossier();
        if (state.route === 'outreach') renderOutreach();
        if (state.route === 'analytics') renderAnalytics();

        $('signal-main')?.scrollTo({ top: 0, behavior: 'auto' });
    }

    function statusBadgeClass(status) {
        if (['In outreach', 'Replied', 'Booked', 'Won'].includes(status)) return 'pill-green';
        if (['New', 'Qualified'].includes(status)) return 'pill-violet';
        return 'pill-neutral';
    }

    function renderQueue() {
        const isArchive = state.queueTab === 'archive';
        $('tab-active-leads').classList.toggle('active', !isArchive);
        $('tab-archived-leads').classList.toggle('active', isArchive);

        const activeLeads = state.leads.filter((l) => !l.archived);
        const archivedLeads = state.leads.filter((l) => l.archived);
        $('active-count-badge').textContent = String(activeLeads.length);
        $('archive-count-badge').textContent = String(archivedLeads.length);

        const highIntentCount = activeLeads.filter((l) => l.score >= 80).length;
        const readyContactCount = activeLeads.filter((l) => Boolean(l.contactEmail || l.contactSocialUrl)).length;
        const bookedCount = activeLeads.filter((l) => l.status === 'Booked' || l.status === 'Won').length;

        if (isArchive) {
            $('queue-eyebrow').textContent = 'LEAD LIFECYCLE · ARCHIVE';
            $('queue-title').textContent = 'Archived signals';
            $('queue-subtitle').textContent = 'Restore an archived lead back to the active queue.';
            $('queue-primary-cta').textContent = 'Back to active →';
            $('banner-title').textContent = 'Archive policy';
            $('banner-sub').textContent = 'Archived leads are excluded from the active queue until restored.';
            $('banner-action-btn').textContent = 'Back to active →';
            $('queue-kpis').innerHTML = `
                <article class="kpi-card"><p class="kpi-label">Archived leads</p><div class="kpi-bottom"><p class="kpi-value">${archivedLeads.length}</p><span class="kpi-meta-muted">Excluded from active</span></div></article>
                <article class="kpi-card"><p class="kpi-label">Active leads</p><div class="kpi-bottom"><p class="kpi-value">${activeLeads.length}</p><span class="kpi-meta-muted">In pipeline</span></div></article>
                <article class="kpi-card"><p class="kpi-label">Total stored</p><div class="kpi-bottom"><p class="kpi-value">${state.leads.length}</p><span class="kpi-meta-muted">Database rows</span></div></article>
                <article class="kpi-card"><p class="kpi-label">Booked</p><div class="kpi-bottom"><p class="kpi-value">${bookedCount}</p><span class="kpi-meta">Total booked</span></div></article>
            `;
        } else {
            const modeBadge = currentAgencyMode === 'ai_software' ? '🤖 AI & SOFTWARE' : '🎬 VIDEO & CREATIVE';
            $('queue-eyebrow').textContent = `DISCOVER · QUALIFY · CONNECT · ${modeBadge}`;
            $('queue-title').textContent = 'Lead queue';
            $('queue-subtitle').textContent = 'Live opportunities loaded from your FastAPI database.';
            $('queue-primary-cta').textContent = '↻ Discover leads';
            $('banner-title').textContent = 'Fresh signals. Protected conversations.';
            $('banner-sub').textContent = 'Leads in Outreach, Replied, or Booked stay pinned in your active pipeline.';
            $('banner-action-btn').textContent = 'View archive →';
            $('queue-kpis').innerHTML = `
                <article class="kpi-card"><p class="kpi-label">Active leads</p><div class="kpi-bottom"><p class="kpi-value">${activeLeads.length}</p><span class="kpi-meta-muted">From database</span></div></article>
                <article class="kpi-card"><p class="kpi-label">High intent</p><div class="kpi-bottom"><p class="kpi-value">${highIntentCount}</p><span class="kpi-meta">Score 80+</span></div></article>
                <article class="kpi-card"><p class="kpi-label">Contact ready</p><div class="kpi-bottom"><p class="kpi-value">${readyContactCount}</p><span class="kpi-meta-muted">Email or social</span></div></article>
                <article class="kpi-card"><p class="kpi-label">Booked</p><div class="kpi-bottom"><p class="kpi-value">${bookedCount}</p><span class="kpi-meta">Converted</span></div></article>
            `;
        }

        const pool = isArchive ? archivedLeads : activeLeads;
        const q = state.search.trim().toLowerCase();
        const filtered = pool.filter((lead) => {
            if (state.sourceFilter !== 'all' && lead.source !== state.sourceFilter) return false;
            if (!isArchive && lead.score < state.minScore) return false;
            if (!q) return true;
            return [lead.company, lead.companyName, lead.author, lead.websiteLabel, lead.signal, lead.source, ...lead.techStack]
                .some((f) => String(f ?? '').toLowerCase().includes(q));
        });

        filtered.sort((a, b) => {
            if (state.sortBy === 'newest') return new Date(b.createdAt || 0) - new Date(a.createdAt || 0);
            return b.score - a.score;
        });

        const totalPages = Math.max(1, Math.ceil(filtered.length / state.perPage));
        state.page = Math.min(state.page, totalPages);
        const start = (state.page - 1) * state.perPage;
        const pageRows = filtered.slice(start, start + state.perPage);

        $('queue-table-head').innerHTML = isArchive
            ? '<tr><th>Company / Author</th><th>Signal</th><th>Source</th><th>Score</th><th>Created</th><th class="text-right">Action</th></tr>'
            : '<tr><th>Company / Author</th><th>Buying signal</th><th>Source</th><th>Score</th><th>Status</th><th class="text-right">Action</th></tr>';

        if (!pageRows.length) {
            const emptyMsg = state.leads.length === 0
                ? 'No leads in the database yet. Click <strong>↻ Discover leads</strong> or <strong>Run discovery</strong> to sync real leads.'
                : 'No leads match the current filters.';
            $('queue-table-body').innerHTML = `<tr><td colspan="6" class="py-10 text-center text-sm text-slate-400">${emptyMsg}</td></tr>`;
        } else {
            $('queue-table-body').innerHTML = pageRows.map((lead) => {
                if (isArchive) {
                    const authorTag = (lead.companyName && lead.author && lead.companyName.toLowerCase() !== lead.author.toLowerCase())
                        ? ` <span class="text-xs font-normal text-slate-400">(@${escapeHtml(lead.author)})</span>`
                        : '';
                    return `
                        <tr class="lead-row">
                            <td><p class="row-title">${escapeHtml(lead.company)}${authorTag}</p><p class="row-sub">${escapeHtml(lead.shortDesc)}</p></td>
                            <td><p class="row-title font-medium">${escapeHtml(lead.signal)}</p><p class="row-sub">${escapeHtml(formatDate(lead.createdAt))}</p></td>
                            <td><span class="pill pill-neutral">${escapeHtml(lead.source)}</span></td>
                            <td><span class="pill pill-green">${escapeHtml(lead.score)}</span></td>
                            <td><span class="pill ${statusBadgeClass(lead.status)}">${escapeHtml(lead.status)}</span></td>
                            <td class="text-right"><button type="button" class="quota-link text-indigo-600" data-open-lead="${escapeHtml(lead.id)}">View lead →</button></td>
                        </tr>
                    `;
                }
                return `
                    <tr class="lead-row">
                        <td><p class="row-title">${escapeHtml(lead.company)}</p><p class="row-sub">${escapeHtml(lead.shortDesc)}</p></td>
                        <td><p class="row-title font-medium">${escapeHtml(lead.signal)}</p><p class="row-sub">${escapeHtml(formatDate(lead.createdAt))}</p></td>
                        <td><span class="pill pill-neutral">${escapeHtml(lead.source)}</span></td>
                        <td><span class="pill pill-green">${escapeHtml(lead.score)}</span></td>
                        <td><span class="pill ${statusBadgeClass(lead.status)}">${escapeHtml(lead.status)}</span></td>
                        <td class="text-right"><button type="button" class="quota-link text-indigo-600" data-open-lead="${escapeHtml(lead.id)}">View lead →</button></td>
                    </tr>
                `;
            }).join('');
        }

        const shownFrom = filtered.length ? start + 1 : 0;
        const shownTo = start + pageRows.length;
        $('queue-pagination-info').textContent = `Showing ${shownFrom}–${shownTo} of ${filtered.length} ${isArchive ? 'archived' : 'active'} leads`;
        $('queue-page-num').textContent = String(state.page);
        $('queue-prev-btn').disabled = state.page <= 1;
        $('queue-next-btn').disabled = state.page >= totalPages;
    }

    function renderDossier() {
        const lead = state.leads.find((l) => l.id === state.currentLeadId) || state.leads[0];
        if (!lead) {
            $('dossier-company').textContent = 'No lead selected';
            $('dossier-tagline').textContent = 'Sync or select a lead from the Lead queue.';
            return;
        }

        $('dossier-company').textContent = lead.company;
        $('dossier-score-pill').textContent = `${lead.score} score (${lead.comfortScore}/5)`;
        $('dossier-status-pill').textContent = lead.status;

        const forceBtn = $('dossier-force-research-btn');
        if (forceBtn) {
            forceBtn.classList.toggle('hidden', !lead.dossierLoaded);
        }

        const bookedBtn = $('dossier-booked-btn');
        if (bookedBtn) {
            const isBooked = lead.status === 'Booked';
            bookedBtn.textContent = isBooked ? '✓ Booked' : '✓ Mark booked';
            bookedBtn.classList.toggle('btn-primary', !isBooked);
            bookedBtn.classList.toggle('btn-secondary', isBooked);
            bookedBtn.setAttribute('aria-pressed', String(isBooked));
        }
        $('dossier-tagline').textContent = lead.tagline;

        const siteEl = $('dossier-website');
        if (lead.websiteUrl && lead.websiteUrl !== '#') {
            siteEl.href = safeUrl(lead.websiteUrl);
            siteEl.textContent = `${hostLabel(lead.websiteUrl)} ↗`;
            siteEl.classList.remove('text-slate-400');
        } else {
            siteEl.href = safeUrl(lead.sourceUrl);
            siteEl.textContent = 'Not resolved yet';
            siteEl.classList.add('text-slate-400');
        }

        $('dossier-size').textContent = lead.category;
        $('dossier-industry').textContent = lead.confidenceTier;
        $('dossier-source').textContent = lead.source;

        const auditMeta = lead.dossierLoaded
            ? ` · ${lead.pagesChecked.length} page(s) checked${lead.dossierCached ? ' (cached)' : ''}`
            : '';
        $('dossier-protection-note').textContent = `Discovered ${formatDate(lead.createdAt)}${auditMeta}`;

        const signalLinkEl = $('dossier-signal-link');
        if (signalLinkEl) {
            signalLinkEl.href = safeUrl(lead.sourceUrl);
            signalLinkEl.textContent = `Original signal (${lead.sourceLabel}) ↗`;
        }

        const summaryEl = $('dossier-company-summary');
        if (summaryEl) {
            if (lead.companySummary) {
                summaryEl.textContent = lead.companySummary;
                summaryEl.classList.remove('hidden');
            } else {
                summaryEl.textContent = '';
                summaryEl.classList.add('hidden');
            }
        }

        const gapsEl = $('dossier-detected-gaps');
        if (gapsEl) {
            if (lead.detectedGaps && lead.detectedGaps.length) {
                gapsEl.innerHTML = lead.detectedGaps
                    .map((gap) => `<div class="gap-item">• ${escapeHtml(gap)}</div>`)
                    .join('');
                gapsEl.classList.remove('hidden');
            } else {
                gapsEl.innerHTML = '';
                gapsEl.classList.add('hidden');
            }
        }

        $('dossier-gap-title').textContent = lead.rationale.length ? 'Matched scoring signals' : 'Matched lead criteria';
        $('dossier-gap-body').textContent = lead.rationale.length
            ? lead.rationale.join(' · ')
            : `Matched via ${lead.source} with a comfort score of ${lead.comfortScore}/5.`;
        $('dossier-stack-pills').innerHTML = lead.techStack.length
            ? lead.techStack.map((tag) => `<span class="pill pill-neutral">${escapeHtml(tag)}</span>`).join('')
            : '<span class="text-slate-400">No tech stack tags recorded</span>';

        $('dossier-timeline').innerHTML = `
            <div class="timeline-item">
                <span class="timeline-date">${escapeHtml(formatDate(lead.createdAt))}</span>
                <span class="timeline-dot primary"></span>
                <div>
                    <p class="row-title">${escapeHtml(lead.signal)}</p>
                    <p class="row-sub">${escapeHtml(lead.source)}</p>
                </div>
            </div>
        `;

        $('dossier-contact-name').textContent = lead.founderName || lead.contactName;
        $('dossier-contact-role').textContent = lead.founderName
            ? `${lead.founderRole || 'Decision maker'} · ${lead.companyName || lead.source}`
            : (lead.companyName && lead.companyName !== lead.contactName ? `${lead.companyName} · ${lead.source}` : `Source: ${lead.source}`);

        const sourceTag = lead.emailSource ? ` · via ${escapeHtml(lead.emailSource)}` : '';
        const altEmails = (lead.contactEmails || []).filter((item) => item?.email);
        const altEmailHtml = altEmails.length > 1
            ? `<div class="mt-2 flex flex-wrap gap-1.5">${altEmails.map((item) => {
                const active = item.email === lead.contactEmail;
                return `<button type="button" class="pill ${active ? 'pill-green' : 'pill-neutral'}" data-select-email="${escapeHtml(item.email)}" title="${escapeHtml(item.category || 'contact')} · ${escapeHtml(item.source || '')}">${escapeHtml(item.email)}</button>`;
            }).join('')}</div>`
            : '';

        $('dossier-email-status').innerHTML = lead.contactEmail
            ? `<span class="pill pill-green">${lead.mxVerified ? '✓ Domain accepts email (MX)' : 'Public email found'}${sourceTag}</span><p class="mt-2 text-sm font-medium text-slate-800">${escapeHtml(lead.contactEmail)}</p>${altEmailHtml}`
            : `<span class="pill pill-neutral">${lead.mxVerified ? 'Domain accepts email (MX) · No public email' : 'No email extracted yet'}</span>`;

        renderPeople(lead);

        document.querySelectorAll('[data-select-email]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const chosen = btn.dataset.selectEmail;
                if (!chosen || chosen === lead.contactEmail) return;
                lead.contactEmail = chosen;
                renderDossier();
                try {
                    await apiFetch(`${API_BASE}/leads/${encodeURIComponent(lead.id)}`, {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ contact_email: chosen }),
                        signal: AbortSignal.timeout(5000),
                    });
                    showToast(`Selected ${chosen}`);
                } catch {
                    showToast(`Switched to ${chosen} locally.`);
                }
            });
        });

        const socialEl = $('dossier-social-status');
        if (socialEl) {
            const socialsList = Array.isArray(lead.socials) && lead.socials.length
                ? lead.socials
                : (lead.contactSocialUrl && lead.contactSocialUrl !== '#' ? [{ platform: hostLabel(lead.contactSocialUrl), url: lead.contactSocialUrl }] : []);
            socialEl.innerHTML = socialsList
                .filter((s) => s?.url && safeUrl(s.url) !== '#')
                .map((s) => `<a href="${escapeHtml(safeUrl(s.url))}" target="_blank" rel="noopener noreferrer" class="pill pill-violet mr-1.5 mb-1.5">${escapeHtml(String(s.platform || 'Social').toUpperCase())} ↗</a>`)
                .join('');
        }

        updatePitchBox(lead);
    }

    // Decision makers found on the company's own site. A "found" address was published there and can be chosen as
    // the send address; a "guessed" one only follows the company's proven pattern, so it is shown, marked, and
    // never offered as a one-click choice.
    function renderPeople(lead) {
        const el = $('dossier-people');
        if (!el) return;
        const people = (Array.isArray(lead.people) ? lead.people : []).filter((p) => p && p.name);
        if (!people.length) {
            el.innerHTML = '';
            return;
        }
        el.innerHTML = `<p class="field-label">DECISION MAKERS</p>` + people.map((p) => {
            const links = [['LinkedIn', p.linkedin], ['X', p.x]]
                .filter(([, url]) => url && safeUrl(url) !== '#')
                .map(([label, url]) => `<a href="${escapeHtml(safeUrl(url))}" target="_blank" rel="noopener noreferrer" class="pill pill-violet">${label} \u2197</a>`)
                .join(' ');
            let email = '';
            if (p.email && p.email_status === 'found') {
                const active = p.email === lead.contactEmail;
                email = `<button type="button" class="pill ${active ? 'pill-green' : 'pill-neutral'}" data-select-email="${escapeHtml(p.email)}" title="Published on their website">${escapeHtml(p.email)}</button>`;
            } else if (p.email && p.email_status === 'guessed') {
                email = `<span class="pill pill-neutral" title="Not published: follows the address pattern of a colleague's published email. Check before sending.">${escapeHtml(p.email)} \u00b7 guessed</span>`;
            }
            return `<div class="mt-2 text-sm"><p class="font-medium text-slate-800">${escapeHtml(p.name)}<span class="text-xs text-slate-500">${p.role ? ' \u00b7 ' + escapeHtml(p.role) : ''}</span></p><div class="mt-1 flex flex-wrap gap-1.5">${email} ${links}</div></div>`;
        }).join('');
    }

    function updatePitchBox(lead) {
        const isEmail = state.pitchMode === 'email';
        $('pitch-tab-email').classList.toggle('active', isEmail);
        $('pitch-tab-dm').classList.toggle('active', !isEmail);
        const text = isEmail ? `Subject: ${lead.emailSubject}\n\n${lead.emailPitch}` : lead.dmPitch;
        $('dossier-pitch-box').value = text;
        const words = text.trim().split(/\s+/).filter(Boolean).length;
        $('dossier-pitch-meta').textContent = `${words} words · Plain text · No tracking pixels`;

        const to = lead.contactEmail ? encodeURIComponent(lead.contactEmail) : '';
        const gmailUrl = `https://mail.google.com/mail/?view=cm&fs=1&to=${to}&su=${encodeURIComponent(lead.emailSubject)}&body=${encodeURIComponent(lead.emailPitch)}`;
        $('open-gmail-btn').href = safeUrl(gmailUrl);
    }

    function renderOutreach() {
        const active = state.leads.filter((l) => !l.archived);
        const queuedLeadIds = new Set(state.dueOutreach.map((item) => Number(item.lead_id)));
        const ready = active.filter((l) => !queuedLeadIds.has(Number(l.id)) && ['New', 'Qualified'].includes(l.status));
        const sent = active.filter((l) => l.status === 'In outreach');
        const repliedList = active.filter((l) => ['Replied', 'Booked', 'Won'].includes(l.status));

        const inOutreach = sent.length;
        const replied = active.filter((l) => l.status === 'Replied').length;
        const booked = active.filter((l) => l.status === 'Booked' || l.status === 'Won').length;

        $('outreach-kpis').innerHTML = `
            <article class="kpi-card"><p class="kpi-label">Active leads</p><div class="kpi-bottom"><p class="kpi-value">${active.length}</p><span class="kpi-meta-muted">In pipeline</span></div></article>
            <article class="kpi-card"><p class="kpi-label">In outreach</p><div class="kpi-bottom"><p class="kpi-value">${inOutreach}</p><span class="kpi-meta-muted">Awaiting reply</span></div></article>
            <article class="kpi-card"><p class="kpi-label">Replied</p><div class="kpi-bottom"><p class="kpi-value">${replied}</p><span class="kpi-meta">Responses</span></div></article>
            <article class="kpi-card"><p class="kpi-label">Booked</p><div class="kpi-bottom"><p class="kpi-value">${booked}</p><span class="kpi-meta">Converted</span></div></article>
        `;

        if ($('outreach-tab-due')) $('outreach-tab-due').textContent = state.dueOutreach.length;
        if ($('outreach-tab-ready')) $('outreach-tab-ready').textContent = ready.length;
        if ($('outreach-tab-sent')) $('outreach-tab-sent').textContent = sent.length;
        if ($('outreach-tab-replied')) $('outreach-tab-replied').textContent = repliedList.length;

        document.querySelectorAll('[data-outreach-tab]').forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.outreachTab === state.outreachTab);
        });

        const listEl = $('outreach-due-list');
        if (state.outreachTab === 'due') {
            $('outreach-due-badge').textContent = `${state.dueOutreach.length} due`;
            listEl.innerHTML = state.dueOutreach.length
                ? state.dueOutreach.slice(0, 20).map((item) => {
                    const lead = state.leads.find((l) => Number(l.id) === Number(item.lead_id));
                    const company = lead ? lead.company : `Lead #${item.lead_id}`;
                    return `
                        <div class="flex flex-wrap items-center justify-between gap-4 py-3.5">
                            <div class="min-w-[140px]">
                                <p class="row-title">${escapeHtml(company)}</p>
                                <p class="row-sub">Step ${escapeHtml(item.step_number)} · ${escapeHtml(item.channel)}</p>
                            </div>
                            <div class="flex-1 min-w-[180px]">
                                <p class="row-title font-medium">${escapeHtml(item.subject)}</p>
                                <p class="row-sub">${escapeHtml(item.body.slice(0, 90))}</p>
                            </div>
                            <div class="flex items-center gap-2">
                                <button type="button" class="btn-secondary" data-open-lead="${escapeHtml(item.lead_id)}">Review</button>
                                ${item.channel === 'email' ? `
                                    <select class="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700" data-send-provider="${escapeHtml(item.id)}" aria-label="Email sender">
                                        <option value="auto">Auto</option>
                                        <option value="smtp">Personal (Gmail)</option>
                                        <option value="resend">Business (Resend)</option>
                                    </select>
                                    <button type="button" class="btn-primary" data-send-email="${escapeHtml(item.id)}">Send Email</button>
                                ` : ''}
                                <button type="button" class="btn-secondary" data-mark-sent="${escapeHtml(item.id)}">Mark sent</button>
                            </div>
                        </div>
                    `;
                }).join('')
                : '<p class="py-6 text-sm text-slate-400">Nothing due right now. Switch to the Ready tab to queue Step 1.</p>';
            return;
        }

        if (state.outreachTab === 'ready') {
            $('outreach-due-badge').textContent = `${ready.length} ready`;
            listEl.innerHTML = ready.length
                ? ready.slice(0, 20).map((lead) => `
                    <div class="flex flex-wrap items-center justify-between gap-4 py-3.5">
                        <div class="min-w-[140px]">
                            <p class="row-title">${escapeHtml(lead.company)}</p>
                            <p class="row-sub">${escapeHtml(lead.source)} · Score ${escapeHtml(lead.score)}</p>
                        </div>
                        <div class="flex-1 min-w-[180px]">
                            <p class="row-title font-medium">${escapeHtml(lead.signal)}</p>
                            <p class="row-sub">${escapeHtml(lead.status)}</p>
                        </div>
                        <div class="flex items-center gap-2">
                            <button type="button" class="btn-secondary" data-queue-outreach="${escapeHtml(lead.id)}">Queue Step 1</button>
                            <button type="button" class="btn-secondary" data-open-lead="${escapeHtml(lead.id)}">Review →</button>
                        </div>
                    </div>
                `).join('')
                : '<p class="py-6 text-sm text-slate-400">No uncontacted leads left. Run discovery for fresh signals.</p>';
            return;
        }

        const items = state.outreachTab === 'sent' ? sent : repliedList;
        $('outreach-due-badge').textContent = `${items.length} ${state.outreachTab}`;
        listEl.innerHTML = items.length
            ? items.slice(0, 20).map((lead) => `
                <div class="flex flex-wrap items-center justify-between gap-4 py-3.5">
                    <div class="min-w-[140px]">
                        <p class="row-title">${escapeHtml(lead.company)}</p>
                        <p class="row-sub">${escapeHtml(lead.source)} · Score ${escapeHtml(lead.score)}</p>
                    </div>
                    <div class="flex-1 min-w-[180px]">
                        <p class="row-title font-medium">${escapeHtml(lead.signal)}</p>
                        <p class="row-sub">${escapeHtml(lead.status)}</p>
                    </div>
                    <button type="button" class="btn-secondary" data-open-lead="${escapeHtml(lead.id)}">Review →</button>
                </div>
            `).join('')
            : `<p class="py-6 text-sm text-slate-400">No leads in ${escapeHtml(state.outreachTab)} yet.</p>`;
    }

    function renderAnalytics() {
        const total = state.leads.length;
        const contacted = state.leads.filter((l) => ['In outreach', 'Replied', 'Booked', 'Won'].includes(l.status)).length;
        const replied = state.leads.filter((l) => ['Replied', 'Booked', 'Won'].includes(l.status)).length;
        const booked = state.leads.filter((l) => ['Booked', 'Won'].includes(l.status)).length;
        const replyRate = contacted ? `${((replied / contacted) * 100).toFixed(1)}%` : '0%';

        $('analytics-kpis').innerHTML = `
            <article class="kpi-card"><p class="kpi-label">Total leads</p><div class="kpi-bottom"><p class="kpi-value">${total}</p><span class="kpi-meta-muted">Stored in DB</span></div></article>
            <article class="kpi-card"><p class="kpi-label">Contacted</p><div class="kpi-bottom"><p class="kpi-value">${contacted}</p><span class="kpi-meta-muted">In outreach+</span></div></article>
            <article class="kpi-card"><p class="kpi-label">Reply rate</p><div class="kpi-bottom"><p class="kpi-value">${replyRate}</p><span class="kpi-meta-muted">${replied} replied</span></div></article>
            <article class="kpi-card"><p class="kpi-label">Booked</p><div class="kpi-bottom"><p class="kpi-value">${booked}</p><span class="kpi-meta-muted">Converted</span></div></article>
        `;

        // 7-day trend SVG from real created_at timestamps
        const trendSvg = $('analytics-trend-svg');
        if (trendSvg) {
            const today = new Date();
            today.setHours(0, 0, 0, 0);
            const days = Array.from({ length: 7 }, (_, i) => {
                const d = new Date(today);
                d.setDate(today.getDate() - 6 + i);
                return d;
            });
            const counts = days.map((d) => {
                const key = `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`;
                return state.leads.filter((l) => {
                    if (!l.createdAt) return false;
                    const ld = new Date(l.createdAt);
                    return `${ld.getFullYear()}-${ld.getMonth()}-${ld.getDate()}` === key;
                }).length;
            });
            const max = Math.max(1, ...counts);
            const pts = counts.map((v, i) => `${24 + i * 92},${148 - (v / max) * 110}`).join(' ');
            trendSvg.innerHTML = `
                <line x1="24" y1="38" x2="580" y2="38" stroke="#eef0f6" stroke-width="1"/>
                <line x1="24" y1="93" x2="580" y2="93" stroke="#eef0f6" stroke-width="1"/>
                <line x1="24" y1="148" x2="580" y2="148" stroke="#e2e6f0" stroke-width="1"/>
                <polyline fill="none" stroke="#6342ff" stroke-width="2.5" stroke-linejoin="round" points="${pts}"/>
                ${days.map((d, i) => `<text x="${24 + i * 92}" y="170" text-anchor="middle" font-size="11" fill="#8b92a5">${escapeHtml(formatDate(d))}</text>`).join('')}
            `;
        }

        // Funnel
        const funnelSteps = [
            { label: 'Total leads', val: total },
            { label: 'Contacted', val: contacted },
            { label: 'Replied', val: replied },
            { label: 'Booked', val: booked },
        ];
        $('analytics-funnel').innerHTML = funnelSteps.map((s) => `
            <div class="flex items-center justify-between text-xs font-semibold border-b border-slate-100 pb-2">
                <span>${escapeHtml(s.label)}</span>
                <span>${s.val}</span>
            </div>
        `).join('');

        // Sources breakdown
        const bySource = new Map();
        state.leads.forEach((l) => bySource.set(l.source, (bySource.get(l.source) || 0) + 1));
        const sourceRows = Array.from(bySource.entries()).sort((a, b) => b[1] - a[1]);
        $('analytics-sources').innerHTML = sourceRows.length
            ? sourceRows.map(([src, cnt]) => `
                <div class="flex items-center justify-between text-xs font-semibold border-b border-slate-100 pb-2">
                    <span>${escapeHtml(src)}</span>
                    <span>${cnt} lead${cnt === 1 ? '' : 's'}</span>
                </div>
            `).join('')
            : '<p class="text-xs text-slate-400">No leads stored yet.</p>';

        // Score buckets SVG
        const calSvg = $('analytics-calibration-svg');
        if (calSvg) {
            const buckets = [
                { label: '0–39', count: state.leads.filter((l) => l.score < 40).length },
                { label: '40–59', count: state.leads.filter((l) => l.score >= 40 && l.score < 60).length },
                { label: '60–79', count: state.leads.filter((l) => l.score >= 60 && l.score < 80).length },
                { label: '80–100', count: state.leads.filter((l) => l.score >= 80).length },
            ];
            const maxB = Math.max(1, ...buckets.map((b) => b.count));
            calSvg.innerHTML = `
                <line x1="36" y1="120" x2="400" y2="120" stroke="#e2e6f0" stroke-width="1"/>
                ${buckets.map((b, idx) => {
                    const h = Math.round((b.count / maxB) * 95);
                    const x = 66 + idx * 86;
                    const y = 120 - h;
                    const fill = idx === 3 ? '#6342ff' : '#e2dbfb';
                    return `<rect x="${x}" y="${y}" width="44" height="${h}" rx="6" fill="${fill}"/><text x="${x + 22}" y="${Math.max(14, y - 6)}" text-anchor="middle" font-size="11" fill="#5e6478">${b.count}</text><text x="${x + 22}" y="140" text-anchor="middle" font-size="11" fill="#5e6478">${b.label}</text>`;
                }).join('')}
            `;
        }
    }

    async function loadBackendLeads() {
        try {
            const pageSize = 500;
            const maxPages = 10;
            const allRows = [];
            for (let page = 0; page < maxPages; page++) {
                const offset = page * pageSize;
                const resp = await apiFetch(`${API_BASE}/leads/?limit=${pageSize}&offset=${offset}`, {
                    signal: AbortSignal.timeout(8000),
                });
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                const rows = await resp.json();
                if (!Array.isArray(rows) || !rows.length) break;
                allRows.push(...rows);
                if (rows.length < pageSize) break;
            }
            const prevById = new Map(state.leads.map((l) => [l.id, l]));
            state.leads = allRows.map((row) => mapBackendLead(row, prevById.get(String(row.id)) || null));
            if (!state.currentLeadId && state.leads.length) {
                state.currentLeadId = state.leads[0].id;
            }
            $('system-status-text').textContent = 'API connected';
            $('queue-scan-label').textContent = `Loaded ${state.leads.length} leads`;
        } catch {
            state.leads = [];
            $('system-status-text').textContent = 'API unreachable (start uvicorn)';
            $('queue-scan-label').textContent = 'API offline';
        }
        updateGlobalCounts();
        if (state.route === 'queue') renderQueue();
        if (state.route === 'dossier') renderDossier();
        if (state.route === 'outreach') renderOutreach();
        if (state.route === 'analytics') renderAnalytics();
    }

    async function loadRecentRuns() {
        try {
            const resp = await apiFetch(`${API_BASE}/runs/recent?limit=8`, { signal: AbortSignal.timeout(5000) });
            if (!resp.ok) return;
            const runs = await resp.json();
            if (!Array.isArray(runs) || !runs.length) return;
            const latestTime = new Date(runs[0].started_at).getTime();
            const batch = runs.filter((r) => Math.abs(latestTime - new Date(r.started_at).getTime()) <= 120000);
            const totalSaved = batch.reduce((sum, r) => sum + (Number(r.saved_count) || 0), 0);
            const sourcesList = Array.from(new Set(batch.map((r) => formatSourceLabel(r.source))));
            const el = $('radar-last-discovery');
            if (el) {
                el.textContent = `${formatDate(runs[0].started_at)} · +${totalSaved} (${sourcesList.length} source${sourcesList.length === 1 ? '' : 's'})`;
                el.title = sourcesList.join(', ');
            }
        } catch {
            // Keep default label if API is unreachable
        }
    }

    async function loadDueOutreach() {
        try {
            const resp = await apiFetch(`${API_BASE}/outreach/due?limit=50`, { signal: AbortSignal.timeout(5000) });
            if (!resp.ok) return;
            const rows = await resp.json();
            state.dueOutreach = Array.isArray(rows) ? rows : [];
            if (state.route === 'outreach') renderOutreach();
        } catch {
            // Keep existing queue state if unreachable
        }
    }

    async function loadTeamMembers() {
        try {
            const resp = await apiFetch(`${API_BASE}/team`, { signal: AbortSignal.timeout(5000) });
            if (!resp.ok) return;
            const rows = await resp.json();
            state.team = Array.isArray(rows) ? rows : [];
        } catch {
            // Keep empty team list if unreachable
        }
    }

    async function updateLeadStatus(leadId, backendStatus) {
        try {
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(leadId)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ status: backendStatus }),
                signal: AbortSignal.timeout(5000),
            });
            if (!resp.ok) {
                showToast(`Could not update lead (${resp.status}).`);
                return null;
            }
            const updatedRow = await resp.json();
            const idx = state.leads.findIndex((l) => l.id === String(updatedRow.id));
            const mapped = mapBackendLead(updatedRow, idx !== -1 ? state.leads[idx] : null);
            if (idx !== -1) {
                state.leads[idx] = mapped;
            }
            return mapped;
        } catch {
            showToast('Could not reach FastAPI server to update lead.');
            return null;
        }
    }

    function getEnabledRadarSources() {
        return Array.from(document.querySelectorAll('[data-source-toggle]'))
            .filter((btn) => btn.getAttribute('aria-checked') === 'true')
            .map((btn) => btn.dataset.sourceToggle);
    }

    const AGENCY_MODE_PRESETS = {
        video_creative: {
            label: 'Video & Creative Agency',
            industry: 'B2B SaaS, AI tools, Developer tools',
            company_size: '2-50 employees',
            offer: 'Product videos, launch trailers & creative strategy',
            target_location: 'United States, Europe, India',
            enabled_sources: ['product_hunt', 'vc_funding', 'show_hn', 'reddit', 'youtube'],
            weight_gap: 40,
            weight_recency: 30,
            weight_fit: 20,
            weight_contact: 10,
        },
        ai_software: {
            label: 'AI & Software Agency',
            industry: 'AI agents, SaaS, Fintech, Healthcare, E-commerce',
            company_size: '5-200 employees',
            offer: 'Custom AI agents, LLM automation & full-stack software',
            target_location: 'United States, Europe, India',
            enabled_sources: ['show_hn', 'vc_funding', 'reddit', 'product_hunt', 'github'],
            weight_gap: 35,
            weight_recency: 25,
            weight_fit: 25,
            weight_contact: 15,
        },
    };

    let currentAgencyMode = 'video_creative';

    function renderAgencyModeButtons(mode) {
        currentAgencyMode = AGENCY_MODE_PRESETS[mode] ? mode : 'video_creative';
        document.querySelectorAll('[data-agency-mode]').forEach((btn) => {
            const active = btn.dataset.agencyMode === currentAgencyMode;
            btn.setAttribute('aria-pressed', String(active));
            btn.className = active ? 'btn-primary' : 'btn-secondary';
        });
    }

    function applyAgencyModePreset(mode) {
        const preset = AGENCY_MODE_PRESETS[mode];
        if (!preset) return;
        renderAgencyModeButtons(mode);
        if ($('icp-industry')) $('icp-industry').value = preset.industry;
        if ($('icp-size')) $('icp-size').value = preset.company_size;
        if ($('icp-offer')) $('icp-offer').value = preset.offer;
        if ($('icp-location')) $('icp-location').value = preset.target_location;
        if ($('weight-gap')) { $('weight-gap').value = preset.weight_gap; $('weight-gap-val').textContent = `${preset.weight_gap}%`; }
        if ($('weight-recency')) { $('weight-recency').value = preset.weight_recency; $('weight-recency-val').textContent = `${preset.weight_recency}%`; }
        if ($('weight-fit')) { $('weight-fit').value = preset.weight_fit; $('weight-fit-val').textContent = `${preset.weight_fit}%`; }
        if ($('weight-contact')) { $('weight-contact').value = preset.weight_contact; $('weight-contact-val').textContent = `${preset.weight_contact}%`; }
        const enabled = new Set(preset.enabled_sources);
        document.querySelectorAll('[data-source-toggle]').forEach((btn) => {
            btn.setAttribute('aria-checked', String(enabled.has(btn.dataset.sourceToggle)));
        });
        showToast(`Switched to ${preset.label} preset. Click Save or Run discovery.`);
    }

    async function loadRadarConfig() {
        try {
            const resp = await apiFetch(`${API_BASE}/leads/radar`, { signal: AbortSignal.timeout(5000) });
            if (!resp.ok) return;
            const cfg = await resp.json();
            renderAgencyModeButtons(cfg.agency_mode || 'video_creative');
            if ($('icp-industry')) $('icp-industry').value = cfg.industry || '';
            if ($('icp-size')) $('icp-size').value = cfg.company_size || '';
            if ($('icp-offer')) $('icp-offer').value = cfg.offer || '';
            if ($('icp-location')) $('icp-location').value = cfg.target_location || '';
            if ($('icp-excluded-domains')) $('icp-excluded-domains').value = cfg.excluded_domains || '';
            if ($('icp-negative-keywords')) $('icp-negative-keywords').value = cfg.negative_keywords || '';
            if ($('weight-gap')) { $('weight-gap').value = cfg.weight_gap; $('weight-gap-val').textContent = `${cfg.weight_gap}%`; }
            if ($('weight-recency')) { $('weight-recency').value = cfg.weight_recency; $('weight-recency-val').textContent = `${cfg.weight_recency}%`; }
            if ($('weight-fit')) { $('weight-fit').value = cfg.weight_fit; $('weight-fit-val').textContent = `${cfg.weight_fit}%`; }
            if ($('weight-contact')) { $('weight-contact').value = cfg.weight_contact; $('weight-contact-val').textContent = `${cfg.weight_contact}%`; }
            if ($('auto-tune-toggle')) $('auto-tune-toggle').setAttribute('aria-checked', String(Boolean(cfg.auto_tune)));
            const enabled = new Set(cfg.enabled_sources || []);
            document.querySelectorAll('[data-source-toggle]').forEach((btn) => {
                btn.setAttribute('aria-checked', String(enabled.has(btn.dataset.sourceToggle)));
            });
        } catch {
            // Keep form defaults if API is unreachable
        }
    }

    async function saveRadarConfig() {
        const payload = {
            agency_mode: currentAgencyMode,
            industry: ($('icp-industry')?.value || '').trim() || 'B2B SaaS',
            company_size: ($('icp-size')?.value || '').trim() || '2-50 employees',
            offer: ($('icp-offer')?.value || '').trim() || 'Product videos & creative strategy',
            target_location: ($('icp-location')?.value || '').trim() || 'India',
            enabled_sources: getEnabledRadarSources(),
            excluded_domains: ($('icp-excluded-domains')?.value || '').trim(),
            negative_keywords: ($('icp-negative-keywords')?.value || '').trim(),
            weight_gap: Number($('weight-gap')?.value ?? 40),
            weight_recency: Number($('weight-recency')?.value ?? 30),
            weight_fit: Number($('weight-fit')?.value ?? 20),
            weight_contact: Number($('weight-contact')?.value ?? 10),
            auto_tune: $('auto-tune-toggle')?.getAttribute('aria-checked') === 'true',
        };
        try {
            const resp = await apiFetch(`${API_BASE}/leads/radar`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
                signal: AbortSignal.timeout(5000),
            });
            if (!resp.ok) {
                showToast(`Could not save radar config (${resp.status}).`);
                return;
            }
            showToast('Signal radar configuration saved.');
        } catch {
            showToast('Could not reach FastAPI server to save radar config.');
        }
    }

    async function triggerDiscovery() {
        const sources = getEnabledRadarSources();
        if (!sources.length) {
            showToast('Enable at least one signal source in Signal radar.');
            return;
        }
        await saveRadarConfig();
        showToast(`Scanning ${sources.length} enabled source(s) for your ICP...`);
        let totalNew = 0;
        let anyOk = false;
        for (const src of sources) {
            try {
                const kw = 'radar';
                const resp = await apiFetch(`${API_BASE}/leads/sync?source=${encodeURIComponent(src)}&keyword=${encodeURIComponent(kw)}&triage=false`, {
                    method: 'POST',
                    signal: AbortSignal.timeout(20000),
                });
                if (resp.ok) {
                    anyOk = true;
                    const created = await resp.json();
                    if (Array.isArray(created)) totalNew += created.length;
                }
            } catch {
                // Continue remaining sources if one times out
            }
        }
        if (anyOk && totalNew > 0) {
            try {
                await apiFetch(`${API_BASE}/leads/triage`, {
                    method: 'POST',
                    signal: AbortSignal.timeout(25000),
                });
            } catch {
                // Triage is best-effort
            }
        }
        if (!anyOk) {
            showToast('Could not reach FastAPI server at /leads/sync.');
            return;
        }
        state.lastSyncAt = new Date();
        $('radar-last-discovery').textContent = 'Just now';
        await loadBackendLeads();
        await loadRecentRuns();
        showToast(`Discovery complete: ${totalNew} new lead(s) saved.`);
    }

    function openCommandPalette() {
        $('cmd-modal-backdrop').classList.add('open');
        const input = $('cmd-search-input');
        input.value = '';
        renderCmdResults('');
        input.focus();
    }

    function closeCommandPalette() {
        $('cmd-modal-backdrop').classList.remove('open');
    }

    function renderCmdResults(query) {
        const q = query.trim().toLowerCase();
        const items = [
            { label: 'Signal radar', sub: 'ICP & scoring weights', action: () => navigate('radar') },
            { label: 'Lead queue', sub: 'Active leads from database', action: () => navigate('queue', { tab: 'active' }) },
            { label: 'Lead archive', sub: 'Archived leads', action: () => navigate('archive') },
            { label: 'Outreach', sub: 'Pipeline outreach view', action: () => navigate('outreach') },
            { label: 'Analytics', sub: 'Live database metrics', action: () => navigate('analytics') },
            { label: 'Plans & billing', sub: 'Quota & plans', action: () => navigate('billing') },
            ...state.leads.slice(0, 5).map((l) => ({
                label: `Dossier: ${l.company}`,
                sub: `${l.score} score · ${l.source}`,
                action: () => navigate('dossier', { leadId: l.id }),
            })),
        ].filter((item) => !q || item.label.toLowerCase().includes(q) || item.sub.toLowerCase().includes(q));

        const container = $('cmd-results');
        container.innerHTML = items.map((item, idx) => `
            <button type="button" class="signal-nav-btn text-slate-900 hover:bg-slate-100" data-cmd-idx="${idx}">
                <span><strong>${escapeHtml(item.label)}</strong> <span class="text-xs text-slate-400 ml-2">${escapeHtml(item.sub)}</span></span>
            </button>
        `).join('');
        container.querySelectorAll('[data-cmd-idx]').forEach((btn) => {
            btn.addEventListener('click', () => {
                items[Number(btn.dataset.cmdIdx)].action();
                closeCommandPalette();
            });
        });
    }

    document.addEventListener('click', (e) => {
        const routeBtn = e.target.closest('[data-route]');
        if (routeBtn) {
            navigate(routeBtn.dataset.route);
            return;
        }

        const outreachTabBtn = e.target.closest('[data-outreach-tab]');
        if (outreachTabBtn) {
            state.outreachTab = outreachTabBtn.dataset.outreachTab;
            renderOutreach();
            return;
        }
        
        const openLeadBtn = e.target.closest('[data-open-lead]');
        if (openLeadBtn) {
            navigate('dossier', { leadId: openLeadBtn.dataset.openLead });
            return;
        }
        const restoreBtn = e.target.closest('[data-restore-id]');
        if (restoreBtn) {
            updateLeadStatus(restoreBtn.dataset.restoreId, 'new').then((updated) => {
                if (!updated) return;
                updateGlobalCounts();
                renderQueue();
                showToast(`${updated.company} restored to Active queue.`);
            });
            return;
        }
        const sendEmailBtn = e.target.closest('[data-send-email]');
        if (sendEmailBtn) {
            if (sendEmailBtn.disabled) return;
            const outreachId = sendEmailBtn.dataset.sendEmail;
            const item = state.dueOutreach.find((o) => String(o.id) === String(outreachId));
            const lead = item ? state.leads.find((l) => Number(l.id) === Number(item.lead_id)) : null;
            const toAddr = lead?.contactEmail || 'this lead';
            const subj = item?.subject || 'Outreach email';
            const providerSelect = document.querySelector(`[data-send-provider="${CSS.escape(String(outreachId))}"]`);
            const provider = providerSelect?.value || 'auto';
            const viaLabel = provider === 'smtp' ? 'Personal (Gmail)' : (provider === 'resend' ? 'Business (Resend)' : 'Auto');
            if (!window.confirm(`Send email to ${toAddr} via ${viaLabel}?\n\nSubject: ${subj}`)) return;

            sendEmailBtn.disabled = true;
            sendEmailBtn.textContent = 'Sending...';
            apiFetch(`${API_BASE}/outreach/${encodeURIComponent(outreachId)}/send`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ provider }),
                signal: AbortSignal.timeout(20000),
            }).then(async (resp) => {
                if (!resp.ok) {
                    const err = await resp.json().catch(() => ({}));
                    showToast(err.detail || `Could not send email (${resp.status}).`);
                    return;
                }
                showToast(`Email sent to ${toAddr}.`);
                await Promise.all([loadDueOutreach(), loadBackendLeads()]);
            }).catch(() => showToast('Could not reach FastAPI server.'))
            .finally(() => {
                sendEmailBtn.disabled = false;
                sendEmailBtn.textContent = 'Send Email';
            });
            return;
        }
        const markSentBtn = e.target.closest('[data-mark-sent]');
        if (markSentBtn) {
            apiFetch(`${API_BASE}/outreach/${encodeURIComponent(markSentBtn.dataset.markSent)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ status: 'sent' }),
                signal: AbortSignal.timeout(5000),
            }).then(async (resp) => {
                if (!resp.ok) {
                    const err = await resp.json().catch(() => ({}));
                    showToast(err.detail || `Could not mark sent (${resp.status}).`);
                    return;
                }
                showToast('Marked outreach step as sent.');
                await Promise.all([loadDueOutreach(), loadBackendLeads()]);
            }).catch(() => showToast('Could not reach FastAPI server.'));
            return;
        }
        const queueOutreachBtn = e.target.closest('[data-queue-outreach]');
        if (queueOutreachBtn) {
            const leadId = queueOutreachBtn.dataset.queueOutreach;
            const lead = state.leads.find((l) => String(l.id) === String(leadId));
            const payload = { step_number: 1, channel: 'email' };
            if (lead?.emailSubject) payload.subject = lead.emailSubject.slice(0, 255);
            if (lead?.aiPitch || lead?.emailPitch) payload.body = (lead.aiPitch || lead.emailPitch).slice(0, 2000);
            apiFetch(`${API_BASE}/leads/${encodeURIComponent(leadId)}/outreach`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
                signal: AbortSignal.timeout(5000),
            }).then(async (resp) => {
                if (!resp.ok) {
                    showToast(`Could not queue outreach (${resp.status}).`);
                    return;
                }
                showToast('Queued Step 1 in Due Today.');
                await loadDueOutreach();
            }).catch(() => showToast('Could not reach FastAPI server.'));
            return;
        }

        const switchBtn = e.target.closest('.switch-btn[role="switch"]');
        if (switchBtn) {
            const next = switchBtn.getAttribute('aria-checked') !== 'true';
            switchBtn.setAttribute('aria-checked', String(next));
            if (switchBtn.dataset.sourceToggle) {
                showToast(`${switchBtn.dataset.sourceToggle} ${next ? 'enabled' : 'paused'}.`);
            }
            return;
        }
        const planBtn = e.target.closest('[data-plan]');
        if (planBtn) {
            showToast(`${planBtn.dataset.plan} plan selected.`);
        }
    });

    [
        ['weight-gap', 'weight-gap-val'],
        ['weight-recency', 'weight-recency-val'],
        ['weight-fit', 'weight-fit-val'],
        ['weight-contact', 'weight-contact-val'],
    ].forEach(([inputId, labelId]) => {
        $(inputId)?.addEventListener('input', (e) => {
            $(labelId).textContent = `${e.target.value}%`;
        });
    });

    document.querySelectorAll('[data-agency-mode]').forEach((btn) => {
        btn.addEventListener('click', () => applyAgencyModePreset(btn.dataset.agencyMode));
    });
    $('save-radar-btn')?.addEventListener('click', saveRadarConfig);
    $('run-discovery-btn')?.addEventListener('click', triggerDiscovery);

    $('tab-active-leads')?.addEventListener('click', () => { state.queueTab = 'active'; state.page = 1; renderQueue(); });
    $('tab-archived-leads')?.addEventListener('click', () => { state.queueTab = 'archive'; state.page = 1; renderQueue(); });
    $('queue-primary-cta')?.addEventListener('click', () => {
        if (state.queueTab === 'archive') {
            state.queueTab = 'active';
            renderQueue();
        } else {
            triggerDiscovery();
        }
    });
    $('banner-action-btn')?.addEventListener('click', () => {
        state.queueTab = state.queueTab === 'archive' ? 'active' : 'archive';
        state.page = 1;
        renderQueue();
    });
    $('queue-search')?.addEventListener('input', (e) => { state.search = e.target.value; state.page = 1; renderQueue(); });
    $('queue-source-filter')?.addEventListener('change', (e) => { state.sourceFilter = e.target.value; state.page = 1; renderQueue(); });
    $('queue-score-filter')?.addEventListener('change', (e) => { state.minScore = Number(e.target.value); state.page = 1; renderQueue(); });
    $('queue-sort')?.addEventListener('change', (e) => { state.sortBy = e.target.value; renderQueue(); });
    $('queue-prev-btn')?.addEventListener('click', () => { if (state.page > 1) { state.page -= 1; renderQueue(); } });
    $('queue-next-btn')?.addEventListener('click', () => { state.page += 1; renderQueue(); });

    async function exportLeadsCsv() {
        try {
            const resp = await apiFetch(`${API_BASE}/leads/export`, {
                signal: AbortSignal.timeout(10000),
            });
            if (!resp.ok) {
                showToast(`Could not export CSV (${resp.status}).`);
                return;
            }
            const blob = await resp.blob();
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = 'signal-leads.csv';
            document.body.appendChild(a);
            a.click();
            a.remove();
            URL.revokeObjectURL(url);
            showToast('Exported CSV from server.');
        } catch {
            showToast('Could not reach FastAPI server to export CSV.');
        }
    }

    $('export-csv-btn')?.addEventListener('click', exportLeadsCsv);
    $('export-report-btn')?.addEventListener('click', exportLeadsCsv);

    $('back-to-queue-btn')?.addEventListener('click', () => navigate('queue'));
    $('pitch-tab-email')?.addEventListener('click', () => { state.pitchMode = 'email'; renderDossier(); });
    $('pitch-tab-dm')?.addEventListener('click', () => { state.pitchMode = 'dm'; renderDossier(); });
    function parsePitchBox(lead, rawText) {
        if (state.pitchMode === 'email') {
            const match = rawText.match(/^Subject:\s*(.+?)\r?\n\r?\n([\s\S]*)$/i);
            if (match) {
                lead.emailSubject = match[1].trim() || lead.emailSubject;
                lead.emailPitch = match[2];
                return lead.emailPitch;
            }
            lead.emailPitch = rawText;
            return rawText;
        }
        lead.dmPitch = rawText;
        return rawText;
    }

    $('dossier-pitch-box')?.addEventListener('input', (e) => {
        const lead = state.leads.find((l) => l.id === state.currentLeadId);
        if (!lead) return;
        const rawText = e.target.value;
        const bodyText = parsePitchBox(lead, rawText);
        lead.aiPitch = bodyText;
        const words = rawText.trim().split(/\s+/).filter(Boolean).length;
        $('dossier-pitch-meta').textContent = `${words} words · Plain text · No tracking pixels`;
        const to = lead.contactEmail ? encodeURIComponent(lead.contactEmail) : '';
        $('open-gmail-btn').href = safeUrl(`https://mail.google.com/mail/?view=cm&fs=1&to=${to}&su=${encodeURIComponent(lead.emailSubject)}&body=${encodeURIComponent(lead.emailPitch)}`);
    });

    $('dossier-pitch-box')?.addEventListener('change', async (e) => {
        const lead = state.leads.find((l) => l.id === state.currentLeadId);
        if (!lead) return;
        const bodyText = parsePitchBox(lead, e.target.value).trim();
        lead.aiPitch = bodyText;
        if (!bodyText) return;
        try {
            await apiFetch(`${API_BASE}/leads/${encodeURIComponent(lead.id)}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ outreach_pitch: bodyText.slice(0, 2000) }),
                signal: AbortSignal.timeout(5000),
            });
        } catch {
            // Keep local edits even if server save fails
        }
    });
    $('copy-dm-btn')?.addEventListener('click', async () => {
        try {
            await navigator.clipboard.writeText($('dossier-pitch-box').value);
            showToast('Pitch copied to clipboard.');
        } catch {
            showToast('Ready to copy from the pitch box.');
        }
    });
    async function runLeadResearch(force = false) {
        const lead = state.leads.find((l) => l.id === state.currentLeadId);
        if (!lead) return;
        const btn = $('dossier-research-btn');
        const forceBtn = $('dossier-force-research-btn');
        if (btn) {
            btn.disabled = true;
            btn.textContent = force ? 'Re-running audit...' : 'Researching...';
        }
        if (forceBtn) forceBtn.disabled = true;

        try {
            const suffix = force ? '?force=true' : '';
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(lead.id)}/research${suffix}`, {
                method: 'POST',
                signal: AbortSignal.timeout(65000),
            });
            if (!resp.ok) {
                const err = await resp.json().catch(() => ({}));
                showToast(err.detail || `Research failed (${resp.status}).`);
                return;
            }
            const data = await resp.json();
            const idx = state.leads.findIndex((l) => l.id === String(data.lead.id));
            const mapped = mapBackendLead(data.lead, idx !== -1 ? state.leads[idx] : lead);
            mapped.companySummary = data.company_summary || mapped.companySummary;
            mapped.detectedGaps = Array.isArray(data.detected_gaps) ? data.detected_gaps : mapped.detectedGaps;
            if (Array.isArray(data.contact_emails)) mapped.contactEmails = data.contact_emails;
            if (Array.isArray(data.socials)) mapped.socials = data.socials;
            if (Array.isArray(data.people)) mapped.people = data.people;
            if (data.founder_name) mapped.founderName = data.founder_name;
            if (data.founder_role) mapped.founderRole = data.founder_role;
            mapped.pagesChecked = Array.isArray(data.pages_checked) ? data.pages_checked : mapped.pagesChecked;
            mapped.dossierLoaded = true;
            mapped.dossierCached = Boolean(data.cached);
            if (data.outreach_pitch) {
                mapped.aiPitch = data.outreach_pitch;
                mapped.emailPitch = data.outreach_pitch;
                mapped.dmPitch = data.outreach_pitch;
            }
            if (idx !== -1) state.leads[idx] = mapped;
            updateGlobalCounts();
            renderDossier();
            if (data.cached) {
                showToast('Loaded cached research dossier.');
            } else {
                showToast(mapped.contactEmail ? `Found ${mapped.contactEmail} (${data.mx_label})` : `Audit complete · ${data.mx_label}`);
            }
        } catch (err) {
            console.error('runLeadResearch error:', err);
            if (err?.name === 'TimeoutError' || err?.name === 'AbortError') {
                showToast('Research timed out waiting for the site or AI audit. Try again.');
            } else {
                showToast('Could not reach FastAPI server for research.');
            }
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.textContent = '🔍 Research lead';
            }
            if (forceBtn) forceBtn.disabled = false;
        }
    }

    $('dossier-research-btn')?.addEventListener('click', () => runLeadResearch(false));
    $('dossier-force-research-btn')?.addEventListener('click', () => runLeadResearch(true));

    async function regeneratePitch() {
        const lead = state.leads.find((l) => l.id === state.currentLeadId);
        if (!lead) return;
        const btn = $('regenerate-pitch-btn');
        if (btn) {
            btn.disabled = true;
            btn.textContent = '↻ Regenerating...';
        }
        try {
            const previousPitch = ($('dossier-pitch-box')?.value || lead.aiPitch || '').trim();
            const resp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(lead.id)}/regenerate-pitch`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ previous_pitch: previousPitch || null }),
                signal: AbortSignal.timeout(45000),
            });
            if (!resp.ok) {
                const err = await resp.json().catch(() => ({}));
                showToast(err.detail || `Pitch regeneration failed (${resp.status}).`);
                return;
            }
            const data = await resp.json();
            const idx = state.leads.findIndex((l) => l.id === String(data.lead.id));
            const mapped = mapBackendLead(data.lead, idx !== -1 ? state.leads[idx] : lead);
            if (data.outreach_pitch) {
                mapped.aiPitch = data.outreach_pitch;
                mapped.emailPitch = data.outreach_pitch;
                mapped.dmPitch = data.outreach_pitch;
            }
            if (idx !== -1) state.leads[idx] = mapped;
            renderDossier();
            showToast('Fresh pitch generated.');
        } catch (err) {
            console.error('regeneratePitch error:', err);
            if (err?.name === 'TimeoutError' || err?.name === 'AbortError') {
                showToast('Pitch regeneration timed out. Try again.');
            } else {
                showToast('Could not reach FastAPI server to regenerate pitch.');
            }
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.textContent = '↻ Regenerate';
            }
        }
    }

    $('regenerate-pitch-btn')?.addEventListener('click', regeneratePitch);

    $('send-email-btn')?.addEventListener('click', async () => {
        if ($('send-email-btn')?.disabled) return;
        const lead = state.leads.find((l) => l.id === state.currentLeadId);
        if (!lead) return;
        if (!lead.contactEmail) {
            showToast('No contact email yet. Run Research or add an email first.');
            return;
        }
        if (!lead.mxVerified) {
            showToast('Recipient domain MX is not verified yet. Run Research first.');
            return;
        }
        const subject = (lead.emailSubject || (lead.companyName ? `quick idea for ${lead.companyName}` : 'quick idea')).slice(0, 255);
        const body = (lead.emailPitch || lead.aiPitch || '').trim().slice(0, 2000);
        if (!body) {
            showToast('Write or generate an email pitch first.');
            return;
        }
        const provider = $('send-provider-select')?.value || 'auto';
        const viaLabel = provider === 'smtp' ? 'Personal (Gmail)' : (provider === 'resend' ? 'Business (Resend)' : 'Auto');
        if (!window.confirm(`Send email to ${lead.contactEmail} via ${viaLabel}?\n\nSubject: ${subject}`)) return;

        const btn = $('send-email-btn');
        if (btn) {
            btn.disabled = true;
            btn.textContent = 'Sending...';
        }
        try {
            let draft = state.dueOutreach.find((o) => Number(o.lead_id) === Number(lead.id) && o.channel === 'email' && o.status === 'draft');
            if (!draft) {
                const createResp = await apiFetch(`${API_BASE}/leads/${encodeURIComponent(lead.id)}/outreach`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ step_number: 1, channel: 'email', subject, body }),
                    signal: AbortSignal.timeout(5000),
                });
                if (!createResp.ok) {
                    const err = await createResp.json().catch(() => ({}));
                    showToast(err.detail || `Could not queue email (${createResp.status}).`);
                    return;
                }
                draft = await createResp.json();
            }
            const sendResp = await apiFetch(`${API_BASE}/outreach/${encodeURIComponent(draft.id)}/send`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ provider }),
                signal: AbortSignal.timeout(20000),
            });
            if (!sendResp.ok) {
                const err = await sendResp.json().catch(() => ({}));
                showToast(err.detail || `Could not send email (${sendResp.status}).`);
                return;
            }
            showToast(`Email sent to ${lead.contactEmail}.`);
            await Promise.all([loadDueOutreach(), loadBackendLeads()]);
            renderDossier();
        } catch {
            showToast('Could not reach FastAPI server.');
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.textContent = 'Send Email';
            }
        }
    });

    $('dossier-booked-btn')?.addEventListener('click', async () => {
        const lead = state.leads.find((l) => l.id === state.currentLeadId);
        if (!lead) return;
        const nextStatus = lead.status === 'Booked' ? 'new' : 'booked';
        const updated = await updateLeadStatus(lead.id, nextStatus);
        if (!updated) return;
        updateGlobalCounts();
        renderDossier();
        showToast(nextStatus === 'booked' ? `${updated.company} marked as Booked.` : `${updated.company} unmarked as Booked.`);
    });

    $('dossier-skip-btn')?.addEventListener('click', async () => {
        const lead = state.leads.find((l) => l.id === state.currentLeadId);
        if (!lead) return;
        const updated = await updateLeadStatus(lead.id, 'archived');
        if (!updated) return;
        updateGlobalCounts();
        showToast(`${updated.company} moved to Archive.`);
        navigate('queue', { tab: 'active' });
    });

    $('open-cmd-k')?.addEventListener('click', openCommandPalette);
    updateApiKeyButton();
    $('api-key-btn')?.addEventListener('click', promptForApiKey);
    $('cmd-modal-backdrop')?.addEventListener('click', (e) => {
        if (e.target === $('cmd-modal-backdrop')) closeCommandPalette();
    });
    $('cmd-search-input')?.addEventListener('input', (e) => renderCmdResults(e.target.value));
    document.addEventListener('keydown', (e) => {
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
            e.preventDefault();
            openCommandPalette();
        } else if (e.key === 'Escape') {
            closeCommandPalette();
        }
    });

    navigate('radar');
    loadRadarConfig();
    loadBackendLeads();
    loadRecentRuns();
    loadDueOutreach();
    loadTeamMembers();
})();