from pathlib import Path

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from app.core.config import settings

ROOT = Path(__file__).resolve().parents[2]

def engine_options(echo: bool) -> dict:
    """How an engine is built, shared with the test fixture so its engine cannot drift from the real one.
    The error of a failed statement repeats the statement's values, and the server logs it: they are hidden,
    except when echo is on, which is there to show them."""
    return dict(echo=echo, hide_parameters=not echo)

def anchored_url(value: str) -> URL:
    """Normalize Postgres URLs for asyncpg and anchor relative SQLite paths to the repo root."""
    url = make_url(value)
    if url.drivername in ("postgres", "postgresql", "postgresql+psycopg2", "postgresql+psycopg"):
        query = dict(url.query)
        sslmode = query.pop("sslmode", None)
        query.pop("channel_binding", None)
        if sslmode in ("require", "verify-ca", "verify-full") and "ssl" not in query:
            query["ssl"] = "require"
        return url.set(drivername="postgresql+asyncpg", query=query)
    if url.drivername == "postgresql+asyncpg" and ("sslmode" in url.query or "channel_binding" in url.query):
        query = dict(url.query)
        sslmode = query.pop("sslmode", None)
        query.pop("channel_binding", None)
        if sslmode in ("require", "verify-ca", "verify-full") and "ssl" not in query:
            query["ssl"] = "require"
        return url.set(query=query)
    name = url.database
    if url.get_backend_name() != "sqlite" or not name or name == ":memory:" or name.startswith("file:") or Path(name).is_absolute():
        return url
    return url.set(database=str(ROOT / name))

def pool_options(url: URL) -> dict:
    """A hosted Postgres closes connections it finds idle, and a scan then failed on a dead one (seen live,
    2026-12-23: InterfaceError). Each connection is tried before use, and none is kept longer than four minutes."""
    return {"pool_pre_ping": True, "pool_recycle": 240} if url.get_backend_name() == "postgresql" else {}

DATABASE = anchored_url(settings.DATABASE_URL)
engine = create_async_engine(DATABASE, **engine_options(settings.DB_ECHO), **pool_options(DATABASE))

# Shared with the test fixture so test sessions cannot drift from the real ones.
SESSION_OPTIONS = dict(autoflush=False, expire_on_commit=False, class_=AsyncSession)

AsyncSessionLocal = async_sessionmaker(bind=engine, **SESSION_OPTIONS)

async def get_db():
    async with AsyncSessionLocal() as session:
        yield session