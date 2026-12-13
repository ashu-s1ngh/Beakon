from datetime import datetime, timezone
import json
import time

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.url_security import is_public_https_url
from app.db.models import Lead, RadarConfig
from app.services.llm import generate_structured_json
from app.services.radar import calculate_radar_score
from app.services.scorer import ProgressionEngine

_last_triage_at: float = 0.0
TRIAGE_COOLDOWN_SECONDS = 60.0


class TriagedLeadItem(BaseModel):
    id: int
    is_buyer_signal: bool = Field(
        description=(
            "True if this is a real startup, founder, product launch, or company looking "
            "for help/customers; False if meme, rant, or noise."
        )
    )
    icp_fit: int = Field(ge=0, le=10, description="0-10 fit against target industry and offer.")
    company_name: str | None = Field(
        default=None, description="Exact startup or product name if identifiable, else null."
    )
    domain_hint: str | None = Field(
        default=None, description="Bare domain mentioned in text (e.g. 'acme.ai'), else null."
    )


class BatchTriageResponse(BaseModel):
    items: list[TriagedLeadItem]


async def auto_triage_new_leads(
    db: AsyncSession,
    radar_config: RadarConfig | None,
    batch_size: int = 15,
) -> int:
    """
    Classifies up to `batch_size` untriaged leads in ONE batched LLM call.
    Protected by a 60s cooldown so rapid sync clicks never burn free quota.
    """
    
    stmt = (
        select(Lead)
        .where(Lead.triaged_at.is_(None))
        .order_by(Lead.id.desc())
        .limit(batch_size)
    )
    leads = (await db.execute(stmt)).scalars().all()
    if not leads:
        return 0

    global _last_triage_at
    now_mono = time.monotonic()
    if _last_triage_at and (now_mono - _last_triage_at) < TRIAGE_COOLDOWN_SECONDS:
        return 0
    _last_triage_at = now_mono

    payload = [
        {
            "id": lead.id,
            "source": lead.source,
            "author": lead.author,
            "title": lead.title,
            "website_url": lead.website_url,
            "context": (lead.raw_context or "")[:450],
        }
        for lead in leads
    ]

    industry = radar_config.industry if radar_config else "B2B SaaS, AI tools"
    offer = radar_config.offer if radar_config else "Product videos & creative strategy"

    system_instruction = (
        "You are a B2B lead qualification engine. Analyze each candidate signal against the "
        "user's target industry and offer. Extract the exact company/product name and any bare "
        "domain mentioned. Be strict: filter out unrelated news, memes, or generic discussions."
    )
    prompt = (
        f"Target Industry: {industry}\n"
        f"Our Offer: {offer}\n\n"
        f"Leads JSON:\n{json.dumps(payload, ensure_ascii=False)}"
    )

    result = await generate_structured_json(
        prompt=prompt,
        schema=BatchTriageResponse,
        system_instruction=system_instruction,
        use_research_model=False,
    )

    now = datetime.now(timezone.utc)
    if result is None:
        for lead in leads:
            lead.triaged_at = now
        return 0

    by_id = {item.id: item for item in result.items}
    engine = ProgressionEngine()
    updated = 0

    for lead in leads:
        lead.triaged_at = now
        item = by_id.get(lead.id)
        if not item:
            continue

        if item.company_name and not lead.company_name:
            lead.company_name = item.company_name.strip()[:255]

        if item.domain_hint and not lead.website_url:
            clean_domain = (
                item.domain_hint.strip()
                .removeprefix("https://")
                .removeprefix("http://")
                .strip("/")
            )
            candidate_url = f"https://{clean_domain}"
            if "." in clean_domain and " " not in clean_domain and len(candidate_url) <= 512 and is_public_https_url(candidate_url):
                lead.website_url = candidate_url

        if radar_config is not None:
            base_100, rationale = calculate_radar_score(lead, radar_config, engine, now=now)
        else:
            base_100 = lead.comfort_score * 20
            rationale = list(lead.score_rationale or [])

        if not item.is_buyer_signal:
            final_100 = max(5, int(base_100 * 0.35))
            ai_note = "AI triage: low buyer intent"
        else:
            final_100 = max(0, min(100, base_100 + (item.icp_fit - 5) * 3))
            label = f" ({lead.company_name})" if lead.company_name else ""
            ai_note = f"AI fit: {item.icp_fit}/10{label}"

        lead.comfort_score = min(5, max(0, round(final_100 / 20)))
        if final_100 >= 70:
            lead.confidence_tier = "high_fit"
        elif final_100 >= 40:
            lead.confidence_tier = "medium_fit"
        else:
            lead.confidence_tier = "low_fit"

        cleaned_rationale = [
            r for r in rationale if not r.startswith("Radar score:") and not r.startswith("AI ")
        ]
        lead.score_rationale = ([f"Radar score: {final_100}/100", ai_note] + cleaned_rationale)[:8]
        updated += 1

    return updated