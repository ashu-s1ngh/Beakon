import json
import logging
import time
from typing import TypeVar

import aiohttp
from pydantic import BaseModel, SecretStr

from app.core.config import settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

# Tried after the configured models. Providers retire model names and overload single models (Gemini answers 503,
# Groq 404 for a retired one), and one dead name made every research pitch fall back to the template (2026-12-21).
# The "-latest" names are aliases Google keeps pointed at a current model.
GEMINI_BACKUP_MODELS = ("gemini-flash-lite-latest", "gemini-flash-latest")
GROQ_BACKUP_MODELS = ("openai/gpt-oss-120b", "qwen/qwen3.8-27b")


def _chain(*names: str | None) -> list[str]:
    return list(dict.fromkeys(n.strip() for n in names if n and n.strip()))


# A model that just failed goes to the back of the line for a while. Every call used to try the dead ones first, up to
# ten seconds each, so research took a minute while a working model stood last. None is left out: if all of them
# failed lately, all are still tried.
REST_SECONDS = 120.0
_failed_at: dict[tuple[str, str], float] = {}


def _in_order(models: list[tuple[str, str]]) -> list[tuple[str, str]]:
    now = time.monotonic()
    return sorted(models, key=lambda m: m in _failed_at and now - _failed_at[m] < REST_SECONDS)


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
    keys = {"gemini": _read_key(settings.GEMINI_API_KEY), "groq": _read_key(settings.GROQ_API_KEY)}
    research = [settings.GEMINI_RESEARCH_MODEL] if use_research_model else []
    chains = {
        "gemini": _chain(*research, settings.GEMINI_TRIAGE_MODEL, *GEMINI_BACKUP_MODELS),
        "groq": _chain(settings.GROQ_MODEL, *GROQ_BACKUP_MODELS),
    }
    models = [(provider, name) for provider, names in chains.items() if keys[provider] for name in names]
    for provider, name in _in_order(models):
        call = _call_gemini if provider == "gemini" else _call_groq
        result = await call(
            api_key=keys[provider], prompt=prompt, schema=schema, system_instruction=system_instruction,
            timeout=timeout, model=name,
        )
        if result is not None:
            _failed_at.pop((provider, name), None)
            return result
        _failed_at[provider, name] = time.monotonic()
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
    model: str | None = None,
) -> T | None:
    schema_hint = json.dumps(schema.model_json_schema(), indent=2)
    full_system = (
        f"{system_instruction}\n\n"
        f"Respond ONLY with valid JSON matching this JSON Schema:\n{schema_hint}"
    )
    groq_model = model or getattr(settings, "GROQ_MODEL", None) or GROQ_BACKUP_MODELS[0]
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
        logger.warning("Groq call failed (%s): %s", groq_model, exc)
    return None