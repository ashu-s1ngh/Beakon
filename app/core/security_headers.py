from app.core.asset_cache import cache_rule
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# What every answer tells the browser that gets it, whatever the answer is. One table, set in this one place:
# a header set in two layers goes out twice, and the browser picks.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",  # an answer is what its Content-Type says, never guessed to be a script
    "X-Frame-Options": "DENY",  # no page may show an answer in a frame; for browsers older than the next line
    "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'",
    "Referrer-Policy": "no-referrer",  # a followed link tells the other site nothing about this address
    "Cache-Control": "no-store",  # leads are kept in no browser or proxy cache; the dashboard's own files are (asset_cache.py)
}
DASHBOARD_SECURITY_HEADERS = {
    **SECURITY_HEADERS,
    "Content-Security-Policy": "default-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'",
}

# As they go on the wire: names in lower case, as ASGI asks.
TABLE = [(name.lower().encode(), value.encode()) for name, value in SECURITY_HEADERS.items()]
DASHBOARD_TABLE = [(name.lower().encode(), value.encode()) for name, value in DASHBOARD_SECURITY_HEADERS.items()]
NAMES = frozenset(name for name, value in TABLE)
HTML_PATHS = frozenset({"/dashboard", "/dashboard/", "/dashboard/index.html"})

# The message that starts an answer, and the one that starts the refusal of a websocket before it is accepted.
STARTS = frozenset({"http.response.start", "websocket.http.response.start"})


class SecurityHeadersMiddleware:
    """Puts `SECURITY_HEADERS` on every answer, each header exactly once and with the value above.

    A header of the table that the answer brings along is replaced, however its name is spelled and however often
    it is there: no route and no library can weaken the table. Every other header stays as it is, in its place.
    One value differs: the dashboard's own files hold no lead and may be kept (asset_cache.py).
    The layer judges nothing, reads nothing and holds nothing back: each message goes on as it comes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        table = (
            DASHBOARD_TABLE
            if scope["type"] == "http" and scope.get("path") in HTML_PATHS
            else TABLE
        )

        async def send_with_table(message: Message) -> None:
            if message["type"] in STARTS:
                others = [(name, value) for name, value in message.get("headers", []) if name.lower() not in NAMES]
                rule = cache_rule(scope["path"], scope.get("query_string", b""), message["status"]) if (
                    scope["type"] == "http" and scope.get("method") in ("GET", "HEAD") and "path" in scope
                ) else None
                own = [(name, rule if rule and name == b"cache-control" else value) for name, value in table]
                message = {**message, "headers": [*others, *own]}
            await send(message)

        await self.app(scope, receive, send_with_table)
