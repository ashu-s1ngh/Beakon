"""Search phrases for the scans, written once by an AI when the ideal customer is saved.

"B2B SaaS, AI tools" is not how founders title their launches; "ai agent" or "developer tool" is. One short model
call turns the saved industry and offer into a few such phrases. Each must pass the same keyword check as typed
terms, and a failed or slow call leaves the literal terms in use."""

import asyncio
import logging

from pydantic import BaseModel, Field

from app.db.models import RadarConfig
from app.services.llm import generate_structured_json
from app.services.radar import SAFE_KEYWORD_RE

logger = logging.getLogger(__name__)

MAX_EXPANDED_KEYWORDS = 5
EXPAND_TIMEOUT_SECONDS = 15


class IcpKeywords(BaseModel):
    keywords: list[str] = Field(default_factory=list, max_length=12)


def clean_keywords(raw: list[object]) -> list[str]:
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        phrase = " ".join(item.lower().split())
        if SAFE_KEYWORD_RE.fullmatch(phrase) and len(phrase.split()) <= 3 and phrase not in out:
            out.append(phrase)
        if len(out) >= MAX_EXPANDED_KEYWORDS:
            break
    return out


async def expand_icp_keywords(config: RadarConfig) -> list[str]:
    try:
        result = await asyncio.wait_for(
            generate_structured_json(
                prompt=(
                    f"Industry: {config.industry}\nCompany size: {config.company_size}\n"
                    f"What we sell to them: {config.offer}\n"
                ),
                schema=IcpKeywords,
                system_instruction=(
                    "You help an agency find startups to pitch. Give 3 to 5 short search phrases (1 to 3 words, "
                    "lowercase, letters, digits and spaces only) that such startups use in their launch posts and "
                    "product titles, for example 'ai agent' or 'developer tool'. No locations, no company names, no "
                    "words about hiring or funding."
                ),
                timeout=8.0,
            ),
            timeout=EXPAND_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.warning("Keyword expansion failed: %s", type(exc).__name__)
        return []
    return clean_keywords(result.keywords) if result else []
