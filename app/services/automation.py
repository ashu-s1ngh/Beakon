import asyncio
from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.services.alerts import send_hot_lead_alert
from app.db.models import Lead, RadarConfig, ScanRun
from app.db.session import AsyncSessionLocal as session_factory
from app.services.github import GitHubProvider, ProviderError
from app.services.leads import save_new_leads
from app.services.providers import ProviderError as SourceProviderError, RateLimitError as SourceRateLimitError, get_provider
from app.services.radar import apply_radar_scoring, build_radar_search_keywords, rescore_lead, search_plan
from app.services.scorer import ProgressionEngine
from app.services.triage import recheck_judged, triage_backlog

logger = logging.getLogger(__name__)

# Sources that change slowly or ask for few requests: hours between two scheduled reads. The rest are read every round.
SOURCE_HOURS = {"creative_jobs": 6, "yc_directory": 12, "github_launches": 6, "hn_freelance": 6, "launch_hn": 3, "vc_funding": 2}
SOURCES_AT_ONCE = 3
RESCORE_AFTER = timedelta(hours=20)
RESCORE_LEADS_FROM = timedelta(days=30)
RESCORE_LIMIT = 500
_last_read: dict[str, datetime] = {}
# Started when a scan is over; the app sets it (app/main.py), so a scan alone, as in the tests, starts nothing.
after_scan = None


async def scan_finished() -> None:
    if after_scan is not None:
        await after_scan()


def _is_due(source: str, now: datetime) -> bool:
    last = _last_read.get(source)
    return last is None or now - last >= timedelta(hours=SOURCE_HOURS.get(source, 0))


async def catch_up_scan(max_age: timedelta) -> None:
    """The scan soon after a start, unless one ran lately. Without it a host that sleeps when idle never scans: the
    hourly job counts from the start, and the app was asleep again long before the hour was up."""
    try:
        async with session_factory() as db:
            last = (await db.execute(select(ScanRun.started_at).order_by(ScanRun.started_at.desc()).limit(1))).scalar_one_or_none()
    except SQLAlchemyError as e:
        logger.error("Catch-up scan could not read the scan log: %s", type(e).__name__)
        return
    if last is None or datetime.now(timezone.utc) - last >= max_age:
        await auto_sync_github_gigs()


async def _score_unscored(db, radar_cfg) -> None:
    """Leads stored before the ideal customer was saved have no score, so they never showed up in any ranking."""
    rows = (await db.execute(select(Lead).where(Lead.radar_score.is_(None), Lead.status == "new").limit(200))).scalars().all()
    apply_radar_scoring(rows, radar_cfg, ProgressionEngine())


async def _read_source(source: str, keywords: list[str], started_at: datetime, *, planned: bool) -> list:
    """What one source has now. A source that fails says so in the log and doesn't stop the others."""
    _last_read[source] = started_at
    if source == "github":
        provider = GitHubProvider()
        active_keywords = keywords
    else:
        try:
            provider = get_provider(source)
        except ValueError:
            return []
        active_keywords = search_plan(source, keywords, turn=int(started_at.timestamp() // 3600)) if planned else [keywords[0]]

    found = []
    for kw in active_keywords:
        try:
            found.extend(await provider.fetch_leads(kw))
        except (ProviderError, SourceProviderError) as e:
            logger.error("Background sync failed for %s: %s", source, e)
            if isinstance(e, SourceRateLimitError):
                break
        except Exception as e:
            logger.error("Background sync failed: %s", type(e).__name__)
    return found


async def _refresh_scores(radar_cfg: RadarConfig) -> None:
    """Score the open leads again once a day. A score was worked out when the lead came in and never again, so a post
    from last week still counted, and read, as fresh. No AI is asked: its verdict on the lead stays."""
    now = datetime.now(timezone.utc)
    async with session_factory() as db:
        rows = (await db.execute(
            select(Lead).where(
                Lead.status.in_(("new", "qualified")), Lead.radar_score.is_not(None), Lead.added_details.is_(None),
                or_(Lead.created_at >= now - RESCORE_LEADS_FROM, Lead.news_at >= now - RESCORE_LEADS_FROM), or_(Lead.updated_at.is_(None), Lead.updated_at < now - RESCORE_AFTER),
            ).order_by(Lead.updated_at).limit(RESCORE_LIMIT)
        )).scalars().all()
        engine = ProgressionEngine()
        for lead in rows:
            rescore_lead(lead, radar_cfg, engine)
            lead.updated_at = now  # also when nothing changed: it had its turn
        await db.commit()


async def _recheck(radar_cfg: RadarConfig | None) -> None:
    """After the new leads had their turn: the ones judged before the scoring rule changed."""
    if radar_cfg is None:
        return
    try:
        async with session_factory() as db:
            done = await recheck_judged(db, radar_cfg)
        if done:
            logger.info("Background sync judged %d earlier leads again", done)
    except SQLAlchemyError as e:
        logger.error("Background sync could not judge earlier leads again: %s", type(e).__name__)


async def auto_sync_github_gigs():
    """The scheduled scan. Stopped by a shutdown mid-way, it says so in one line and lets the stop go on."""
    try:
        logger.info("Background sync started")
        started_at = datetime.now(timezone.utc)

        radar_cfg = None
        try:
            async with session_factory() as db:
                radar_cfg = (
                    await db.execute(select(RadarConfig).order_by(RadarConfig.id.asc()).limit(1))
                ).scalar_one_or_none()
        except SQLAlchemyError as e:
            logger.error("Background sync could not load RadarConfig: %s", type(e).__name__)
            return

        if radar_cfg is not None:
            sources = list(radar_cfg.enabled_sources or ["github"])
            keywords = build_radar_search_keywords(radar_cfg)
        else:
            sources = ["github"]
            keywords = ["fastapi"]

        if radar_cfg is not None:
            try:
                await _refresh_scores(radar_cfg)
            except SQLAlchemyError as e:
                logger.error("Background sync could not refresh scores: %s", type(e).__name__)

        due = [source for source in sources if _is_due(source, started_at)]
        gate = asyncio.Semaphore(SOURCES_AT_ONCE)

        async def read(source: str) -> list:
            async with gate:
                return await _read_source(source, keywords, started_at, planned=radar_cfg is not None)

        fetched_leads = [lead for found in await asyncio.gather(*map(read, due)) for lead in found]

        if not fetched_leads:
            logger.info("Background sync found no new leads")
            await _recheck(radar_cfg)
            await scan_finished()
            return

        try:
            async with session_factory() as db:
                saved_leads = await save_new_leads(db, fetched_leads)
                if saved_leads:
                    if radar_cfg is not None:
                        apply_radar_scoring(saved_leads, radar_cfg, ProgressionEngine())
                        await _score_unscored(db, radar_cfg)
                    await db.commit()  # the leads are safe before the slow AI pass
                    await triage_backlog(db, radar_cfg)
                db.add(
                    ScanRun(
                        source=",".join(due)[:64],
                        keyword=",".join(keywords)[:80],
                        status="success",
                        fetched_count=len(fetched_leads),
                        saved_count=len(saved_leads),
                        skipped_count=max(0, len(fetched_leads) - len(saved_leads)),
                        started_at=started_at,
                        finished_at=datetime.now(timezone.utc),
                    )
                )
                await db.commit()
                for item in saved_leads:
                    await db.refresh(item)
        except SQLAlchemyError as e:
            logger.error("Background sync could not save leads: %s", type(e).__name__)
            return

        if saved_leads:
            logger.info("Background sync saved %d new leads", len(saved_leads))
            await send_hot_lead_alert(saved_leads)
        else:
            logger.info("Background sync found no new leads")
        await _recheck(radar_cfg)
        await scan_finished()
    except asyncio.CancelledError:
        logger.info("Background sync stopped by shutdown")
        raise
