import asyncio
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = ROOT / ".venv" / "tmp"
TMP.mkdir(parents=True, exist_ok=True)

# Must run before `app` is imported: settings and the engine are built at import time.
os.environ["TMPDIR"] = str(TMP)
tempfile.tempdir = None
os.environ["PROJECT_NAME"] = "Beakon"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite://"
# Two, the first two of the app's default: what the page must be able to read is asked from each, not only the first.
os.environ["CORS_ORIGINS"] = "http://127.0.0.1:5500,http://localhost:5500"
os.environ["ALLOWED_HOSTS"] = "127.0.0.1,localhost"
os.environ["DB_ECHO"] = "false"
os.environ["SCHEDULER_ENABLED"] = "true"
os.environ["SYNC_INTERVAL_MINUTES"] = "60"
os.environ["MAX_BODY_BYTES"] = "65536"
os.environ["BODY_TIMEOUT_SECONDS"] = "30"
# Off: all tests share one app and many call the sync route, some twice. The cooldown's own tests bring one, with a clock.
os.environ["SYNC_COOLDOWN_SECONDS"] = "0"
os.environ["MANUAL_LEADS_PER_MINUTE"] = "30"
# Off, as shipped: a value in the developer's shell or `.env` must not switch the docs pages on for the tests.
os.environ["API_DOCS_ENABLED"] = "false"
# As shipped: a value in the developer's shell or `.env` must not change the level the tests run with.
os.environ["LOG_LEVEL"] = "INFO"
# Empty beats a token in the developer's shell or `.env`: no test may send a real one.
os.environ["GITHUB_TOKEN"] = ""
os.environ["PAUSED_SITES"] = "techcrunch.com,inc42.com,entrackr.com"

import pytest
from multidict import CIMultiDict
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.core.config import settings
from app.db.session import SESSION_OPTIONS, engine_options, get_db
from app.main import app
from app.services import llm
from app.services.limits import RateLimiter
from tests.network_guard import block_network


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail loudly if a test reaches for the network: every patch is taken back after the test."""
    block_network(monkeypatch.setattr)


@pytest.fixture(autouse=True)
def rested_models():
    """Which AI models failed lately is remembered for the process, not from test to test."""
    llm._failed_at.clear()


@pytest.fixture
def session_factory(monkeypatch):
    """Fresh in-memory database per test, shared by the API and the scheduled job."""
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, **engine_options(settings.DB_ECHO))

    async def create_tables():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(create_tables())
    factory = async_sessionmaker(bind=engine, **SESSION_OPTIONS)
    monkeypatch.setattr("app.services.automation.session_factory", factory)
    yield factory
    asyncio.run(engine.dispose())


@pytest.fixture
def client(session_factory, monkeypatch):
    monkeypatch.setattr(
        "app.api.leads.manual_lead_rate_limiter",
        RateLimiter(settings.MANUAL_LEADS_PER_MINUTE, 60),
    )
    monkeypatch.setattr("app.api.added.added_lead_rate_limiter", RateLimiter(settings.MANUAL_LEADS_PER_MINUTE, 60))

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    # No `with`: the lifespan must not run, or the scheduler would start.
    # The address the API is run at: the test client's own name, `testserver`, is not one the host check lets in.
    yield TestClient(app, base_url="http://127.0.0.1:8000")
    app.dependency_overrides.clear()


@pytest.fixture
def issue():
    """Build one item of a GitHub issue-search response."""

    def make(number=1, title="Need FastAPI help", login="octocat"):
        return {
            "title": title,
            "html_url": f"https://github.com/acme/repo/issues/{number}",
            "user": {"login": login},
        }

    return make


class FakeBody:
    """Stands in for `response.content`. Like the real one, a read may hand out less than was asked for: here
    never more than half of the piece at hand, so a body of two bytes or more takes more than one read."""

    def __init__(self, pieces):
        self.pieces, self.pending = iter(pieces), b""
        self.handed_out = self.largest_ask = 0

    async def read(self, n):
        assert n > 0, "the body must be read in pieces of a known size"
        self.largest_ask = max(self.largest_ask, n)
        self.pending = self.pending or next(self.pieces, b"")
        if isinstance(self.pending, Exception):
            raise self.pending
        size = min(n, (len(self.pending) + 1) // 2)
        piece, self.pending = self.pending[:size], self.pending[size:]
        self.handed_out += len(piece)
        return piece


class FakeGitHub:
    """Stands in for `aiohttp.ClientSession` and the response it gives, and records how it was used.
    It has no `json()`: the body is only to be had through `content`."""

    def __init__(self, items, status, headers, error, body):
        self.items, self.status, self.error = items, status, error
        # No length is declared unless a test declares one. A header given as None is left out.
        headers = {"Content-Type": "application/json; charset=utf-8", **(headers or {})}
        self.headers = CIMultiDict({name: value for name, value in headers.items() if value is not None})
        if body is None:
            body = json.dumps({"items": list(items)}).encode()
        self.body = [body] if isinstance(body, bytes) else body
        self.content = None  # the body of the latest request
        self.session_kwargs = None
        self.calls = []

    def __call__(self, **kwargs):
        self.session_kwargs = kwargs
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error:
            raise self.error
        self.content = FakeBody(self.body)
        return self


@pytest.fixture
def fake_github(monkeypatch):
    """`body` is the bytes of the answer, or an iterable of its pieces; an exception among them is raised by the read."""

    def install(items=(), status=200, headers=None, error=None, body=None):
        fake = FakeGitHub(items, status, headers, error, body)
        monkeypatch.setattr("app.services.github.aiohttp.ClientSession", fake)
        return fake

    return install
