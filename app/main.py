import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from errno import EINVAL
from pathlib import Path
from urllib.parse import urlsplit

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

import app.db.models  # noqa: F401
from app.api import added, agency, business, cleanup, leads, mcp, sending, shortlist
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import settings
from app.core.host_check import HostCheckMiddleware
from app.core.security_headers import SecurityHeadersMiddleware
from app.core.uncaught_errors import UncaughtErrorMiddleware
from app.db.base import Base
from app.db.models import Lead
from app.db.session import anchored_url, engine_options, get_db
from app.services import automation
from app.services.automation import auto_sync_github_gigs, catch_up_scan

logger = logging.getLogger(__name__)

DASHBOARD_DIR = Path(__file__).resolve().parent.parent / "frontend"

NEW_LEAD_COLUMNS: tuple[tuple[str, str], ...] = (
    ("raw_context", "TEXT"),
    ("company_name", "VARCHAR(255)"),
    ("website_url", "VARCHAR(512)"),
    ("contact_social_url", "VARCHAR(512)"),
    ("enrichment_json", "TEXT"),
    ("ai_score", "INTEGER"),
    ("icp_fit", "INTEGER"),
    ("triage_attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("triaged_at", "TIMESTAMP"),
    ("published_at", "TIMESTAMP"),
    ("radar_score", "INTEGER"),
    ("next_follow_up_at", "TIMESTAMP"),
    ("email_status", "VARCHAR(32)"),
    ("email_checked_for", "VARCHAR(320)"),
    ("email_checked_at", "TIMESTAMP"),
    ("added_details", "JSON"),
    ("research_requested_at", "TIMESTAMP"),
    ("shortlist_checked_at", "TIMESTAMP"),
    ("news", "JSON"),
    ("news_at", "TIMESTAMP"),
    ("country", "VARCHAR(120)"),
    ("booked_at", "TIMESTAMP"),
    ("won_at", "TIMESTAMP"),
)

NEW_OUTREACH_COLUMNS: tuple[tuple[str, str], ...] = (
    ("recipient_email", "VARCHAR(255)"),
    ("provider", "VARCHAR(32)"),
    ("provider_message_id", "VARCHAR(255)"),
    ("error_message", "TEXT"),
    ("contact_detail", "VARCHAR(255)"),
    ("note", "TEXT"),
    ("rfc_message_id", "VARCHAR(255)"),
    ("thread_id", "VARCHAR(64)"),
    ("sender_email", "VARCHAR(255)"),
    ("planned_at", "TIMESTAMP"),
    ("bounced_at", "TIMESTAMP"),
)


def dashboard_files(directory: Path = DASHBOARD_DIR) -> StaticFiles:
    return DashboardStaticFiles(directory=directory, html=True)


class DashboardStaticFiles(StaticFiles):
    def lookup_path(self, path: str) -> tuple[str, os.stat_result | None]:
        try:
            return super().lookup_path(path)
        except OSError as error:
            if os.name == "nt" and error.errno == EINVAL:
                return "", None
            raise


def build_scheduler() -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler()
    if settings.SCHEDULER_ENABLED:
        scheduler.add_job(
            auto_sync_github_gigs,
            "interval",
            minutes=settings.SYNC_INTERVAL_MINUTES,
            misfire_grace_time=settings.SYNC_INTERVAL_MINUTES * 60,
            id="github_sync",
            max_instances=1,
            coalesce=True,
        )
    return scheduler


CATCH_UP_AFTER = timedelta(minutes=2)


def add_hosted_jobs(scheduler: AsyncIOScheduler) -> None:
    """What only a hosted copy needs: a scan soon after a start. The app never keeps itself awake: free hours are limited,
    so it sleeps when idle, and the request that wakes it also brings the scan."""
    if not settings.RENDER_EXTERNAL_URL:
        return
    if settings.SCHEDULER_ENABLED:
        scheduler.add_job(
            catch_up_scan, "date", run_date=datetime.now(timezone.utc) + CATCH_UP_AFTER,
            args=[timedelta(minutes=settings.SYNC_INTERVAL_MINUTES)], misfire_grace_time=600, id="catch_up_scan",
        )
    # Research that was waiting when the host put the app to sleep goes on.
    scheduler.add_job(added.resume_research, "date", id="resume_research", misfire_grace_time=600)
    # So does the shortlist, after the scan above had its turn: that scan is skipped when one ran lately.
    scheduler.add_job(
        shortlist.start_shortlist, "date", run_date=datetime.now(timezone.utc) + CATCH_UP_AFTER + timedelta(minutes=1),
        id="resume_shortlist", misfire_grace_time=600,
    )


def docs_urls() -> dict[str, str | None]:
    on = settings.API_DOCS_ENABLED is True
    return {
        "docs_url": "/docs" if on else None,
        "redoc_url": "/redoc" if on else None,
        "openapi_url": "/openapi.json" if on else None,
    }


LOG_HANDLER = logging.StreamHandler()
LOG_HANDLER.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))


def setup_logging() -> None:
    app_logger = logging.getLogger("app")
    app_logger.addHandler(LOG_HANDLER)
    app_logger.setLevel(settings.LOG_LEVEL)
    scheduler_logger = logging.getLogger("apscheduler")
    scheduler_logger.addHandler(LOG_HANDLER)
    scheduler_logger.setLevel(logging.WARNING)


def undo_logging() -> None:
    app_logger = logging.getLogger("app")
    app_logger.removeHandler(LOG_HANDLER)
    app_logger.setLevel(logging.NOTSET)
    scheduler_logger = logging.getLogger("apscheduler")
    scheduler_logger.removeHandler(LOG_HANDLER)
    scheduler_logger.setLevel(logging.NOTSET)


def _sync_schema(sync_conn) -> None:
    Base.metadata.create_all(sync_conn)
    inspector = inspect(sync_conn)
    if inspector.has_table("leads"):
        existing = {col["name"] for col in inspector.get_columns("leads")}
        for col_name, col_type in NEW_LEAD_COLUMNS:
            if col_name not in existing:
                sync_conn.execute(text(f"ALTER TABLE leads ADD COLUMN {col_name} {col_type}"))
    if inspector.has_table("outreach_logs"):
        outreach_cols = {col["name"] for col in inspector.get_columns("outreach_logs")}
        for col_name, col_type in NEW_OUTREACH_COLUMNS:
            if col_name not in outreach_cols:
                sync_conn.execute(text(f"ALTER TABLE outreach_logs ADD COLUMN {col_name} {col_type}"))
    if inspector.has_table("outreach_profiles"):
        profile_cols = {col["name"] for col in inspector.get_columns("outreach_profiles")}
        if "from_name" not in profile_cols:
            sync_conn.execute(text("ALTER TABLE outreach_profiles ADD COLUMN from_name VARCHAR(80) NOT NULL DEFAULT ''"))
        if "postal_address" not in profile_cols:
            sync_conn.execute(text("ALTER TABLE outreach_profiles ADD COLUMN postal_address VARCHAR(200) NOT NULL DEFAULT ''"))
        if "default_from" not in profile_cols:
            sync_conn.execute(text("ALTER TABLE outreach_profiles ADD COLUMN default_from VARCHAR(254) NOT NULL DEFAULT ''"))
    if inspector.has_table("radar_configs"):
        radar_cols = {col["name"] for col in inspector.get_columns("radar_configs")}
        if "agency_mode" not in radar_cols:
            sync_conn.execute(text("ALTER TABLE radar_configs ADD COLUMN agency_mode VARCHAR(32) NOT NULL DEFAULT 'video_creative'"))
        if "excluded_domains" not in radar_cols:
            sync_conn.execute(text("ALTER TABLE radar_configs ADD COLUMN excluded_domains TEXT NOT NULL DEFAULT ''"))
        if "negative_keywords" not in radar_cols:
            sync_conn.execute(text("ALTER TABLE radar_configs ADD COLUMN negative_keywords TEXT NOT NULL DEFAULT ''"))
        if "expanded_keywords" not in radar_cols:
            sync_conn.execute(text("ALTER TABLE radar_configs ADD COLUMN expanded_keywords JSON"))


async def init_database() -> None:
    init_engine = create_async_engine(anchored_url(settings.DATABASE_URL), **engine_options(settings.DB_ECHO))
    try:
        async with init_engine.begin() as conn:
            await conn.run_sync(_sync_schema)
    finally:
        await init_engine.dispose()


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    await init_database()
    scheduler = build_scheduler()
    add_hosted_jobs(scheduler)
    automation.after_scan = shortlist.start_shortlist
    scheduler.start()
    yield
    automation.after_scan = None
    scheduler.shutdown()
    undo_logging()


app = FastAPI(
    title=f"{settings.PROJECT_NAME} API",
    description="Personal developer opportunity discovery & skill progression engine",
    version="0.1.0",
    lifespan=lifespan,
    **docs_urls(),
)

app.add_middleware(UncaughtErrorMiddleware)
# The leads are over two megabytes of text and shrink to about a sixth; the lowest level is
# twice as quick as the usual one and nearly as small. Nothing a stranger sends comes back beside a
# secret, so packing gives nothing away.
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=1)
app.add_middleware(BodyLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    allow_headers=["Accept", "Content-Type", "Authorization", "X-API-Key"],
)

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@app.middleware("http")
async def reject_foreign_origin_writes(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in SAFE_METHODS and request.headers.get("sec-fetch-site", "").lower() == "cross-site":
        return JSONResponse(status_code=403, content={"detail": "Origin not allowed"}, headers={"Connection": "close"})
    if request.method not in SAFE_METHODS and origin is not None:
        try:
            origin_parts = urlsplit(origin)
            request_parts = urlsplit(str(request.url))
            origin_port = origin_parts.port
            request_port = request_parts.port
            if origin_port is None:
                origin_port = 443 if origin_parts.scheme == "https" else 80
            if request_port is None:
                request_port = 443 if request_parts.scheme == "https" else 80
            same_origin = (
                origin_parts.scheme == request_parts.scheme
                and origin_parts.hostname is not None
                and origin_parts.hostname.lower() == (request_parts.hostname or "").lower()
                and origin_port == request_port
                and not (origin_parts.path or origin_parts.query or origin_parts.fragment)
                and origin_parts.username is None
                and origin_parts.password is None
            )
        except ValueError:
            same_origin = False
        if not same_origin and origin.lower() not in settings.CORS_ORIGINS:
            return JSONResponse(status_code=403, content={"detail": "Origin not allowed"}, headers={"Connection": "close"})
    return await call_next(request)


app.add_middleware(HostCheckMiddleware, allowed_hosts=settings.ALLOWED_HOSTS)
app.add_middleware(SecurityHeadersMiddleware)

PLAIN_ERROR_TYPES = frozenset({
    "missing", "extra_forbidden", "model_attributes_type", "json_invalid",
    "string_type", "string_too_short", "string_too_long", "list_type", "too_long",
    "url_type", "url_parsing", "url_scheme", "url_too_long", "url_not_https", "url_has_credentials", "url_not_public",
    "literal_error", "contact_missing", "invalid_email", "signal_date_ahead",
    "text_has_control_characters", "source_not_manual", "greater_than_equal", "less_than_equal",
})

LOC_PART_MAX = 64


def short_loc(loc) -> list:
    return [part[:LOC_PART_MAX] if isinstance(part, str) else part for part in loc]


ERRORS_MAX = 32
MORE_ERRORS = {"type": "more_errors", "loc": [], "msg": "Further errors are not listed"}


@app.exception_handler(RequestValidationError)
async def hide_input_in_validation_errors(request: Request, exc: RequestValidationError):
    found = exc.errors()
    errors = [
        {"type": error["type"], "loc": short_loc(error["loc"]), "msg": error["msg"] if error["type"] in PLAIN_ERROR_TYPES else "Invalid value"}
        for error in found[:ERRORS_MAX]
    ]
    if len(found) > ERRORS_MAX:
        errors.append(MORE_ERRORS)
    return JSONResponse(status_code=422, content={"detail": errors})


app.include_router(leads.router)
app.include_router(added.router)
app.include_router(shortlist.router)
app.include_router(cleanup.router)
app.include_router(business.router)
app.include_router(agency.router)
app.include_router(sending.router)
app.include_router(mcp.router)


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse(url="/dashboard/", status_code=307)


@app.get("/health")
async def health_check(db: AsyncSession = Depends(get_db)):
    try:
        await db.execute(select(Lead.id).limit(1))
    except SQLAlchemyError as error:
        logger.warning("Database health check failed: %s", type(error).__name__)
        raise HTTPException(status_code=503, detail="Database unavailable") from None
    return {"status": "healthy", "database": "connected"}


app.mount("/dashboard", dashboard_files(), name="dashboard")