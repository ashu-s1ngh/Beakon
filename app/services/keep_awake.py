"""A request to the app's own public address, so a host that stops idle apps keeps this one running."""

import logging

import aiohttp

from app.core.url_security import is_public_https_url
from app.services.providers.base import public_session

logger = logging.getLogger(__name__)
PING_TIMEOUT_SECONDS = 20


async def ping_self(base_url: str) -> bool:
    url = f"{base_url.strip().rstrip('/')}/health"
    if not is_public_https_url(url):
        return False
    try:
        async with public_session(timeout=aiohttp.ClientTimeout(total=PING_TIMEOUT_SECONDS)) as session:
            async with session.get(url, allow_redirects=False) as response:
                return response.status == 200
    except (aiohttp.ClientError, TimeoutError, OSError) as error:
        logger.warning("Keep-awake ping failed: %s", type(error).__name__)
        return False
