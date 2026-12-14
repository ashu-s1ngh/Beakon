import json
import logging
from typing import TypeVar

import aiohttp
from pydantic import BaseModel, SecretStr

from app.core.config import settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


def _read_key(value: str | SecretStr | None) -> str | None:
    if value is None:
        return None
    raw = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
    cleaned = raw.strip()
    return cleaned or None


async def generate_structured_json(
    prompt: str,
    schema: type[T],
    *,
    system_instruction: str,
    use_research_model: bool = False,
    timeout: float = 10.0,
) -> T | None:
    """
    Tries Gemini free tier first, falls back to Groq free tier,
    and returns validated Pydantic output (or None on quota/network failure).
    """
    gemini_key = _read_key(getattr(settings, "GEMINI_API_KEY", None))
    if gemini_key:
        triage_model = getattr(settings, "GEMINI_TRIAGE_MODEL", "gemini-3.5-flash-lite")
        research_model = getattr(settings, "GEMINI_RESEARCH_MODEL", "gemini-3.8-flash")
        models_to_try = [research_model, triage_model] if (use_research_model and research_model != triage_model) else [triage_model]
        for model_name in models_to_try:
            result = await _call_gemini(
                api_key=gemini_key,
                prompt=prompt,
                schema=schema,
                system_instruction=system_instruction,
                model=model_name,
                timeout=timeout,
            )
            if result is not None:
                return result

    groq_key = _read_key(getattr(settings, "GROQ_API_KEY", None))
    if groq_key:
        return await _call_groq(
            api_key=groq_key,
            prompt=prompt,
            schema=schema,
            system_instruction=system_instruction,
            timeout=timeout,
        )

    return None


async def _call_gemini(
    api_key: str,
    prompt: str,
    schema: type[T],
    system_instruction: str,
    model: str,
    timeout: float,
) -> T | None:
    schema_hint = json.dumps(schema.model_json_schema(), indent=2)
    full_system = (
        f"{system_instruction}\n\n"
        f"Respond ONLY with valid JSON matching this JSON Schema:\n{schema_hint}"
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.post(
                url,
                headers={
                    "x-goog-api-key": api_key,
                    "Content-Type": "application/json",
                },
                json={
                    "systemInstruction": {"parts": [{"text": full_system}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.2,
                        "responseMimeType": "application/json",
                    },
                },
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                content = data["candidates"][0]["content"]["parts"][0]["text"]
                return schema.model_validate_json(content)
    except Exception as exc:
        logger.warning("Gemini call failed (%s), falling back to Groq: %s", model, exc)
    return None


async def _call_groq(
    api_key: str,
    prompt: str,
    schema: type[T],
    system_instruction: str,
    timeout: float,
) -> T | None:
    schema_hint = json.dumps(schema.model_json_schema(), indent=2)
    full_system = (
        f"{system_instruction}\n\n"
        f"Respond ONLY with valid JSON matching this JSON Schema:\n{schema_hint}"
    )
    groq_model = getattr(settings, "GROQ_MODEL", "llama-3.3-70b-versatile")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": groq_model,
                    "temperature": 0.2,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": full_system},
                        {"role": "user", "content": prompt},
                    ],
                },
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                content = data["choices"][0]["message"]["content"]
                return schema.model_validate_json(content)
    except Exception as exc:
        logger.warning("Groq fallback failed: %s", exc)
    return None