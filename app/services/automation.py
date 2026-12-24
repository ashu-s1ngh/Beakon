import asyncio
from datetime import datetime, timedelta, timezone
import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.services.alerts import send_hot_lead_alert
from app.db.models import Lead, RadarConfig, ScanRun
from app.db.session import AsyncSessionLocal as session_factory
from app.services.github import GitHubProvider, ProviderError
from app.services.leads import save_new_leads
from app.services.providers import ProviderError as SourceProviderError, RateLimitError as SourceRateLimitError, get_provider
from app.services.radar import apply_radar_scoring, build_radar_search_keywords, search_plan
from app.services.scorer import ProgressionEngine
from app.services.triage import triage_backlog

logger = logging.getLogger(__name__)

# Sources that change slowly or ask for few requests: hours between two scheduled reads. The rest are read every round.
SOURCE_HOURS = {"creative_jobs": 6, "yc_directory": 12, "github_launches": 6, "hn_freelance": 6, "launch_hn": 3, "vc_funding": 2}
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

        fetched_leads = []
        due = [source for source in sources if _is_due(source, started_at)]
        for source in due:
            _last_read[source] = started_at
            if source == "github":
                provider = GitHubProvider()
                active_keywords = keywords
            else:
                try:
                    provider = get_provider(source)
                except ValueError:
                    continue
                if radar_cfg is not None:
                    active_keywords = search_plan(source, keywords, turn=int(started_at.timestamp() // 3600))
                else:
                    active_keywords = [keywords[0]]

            for kw in active_keywords:
                try:
                    fetched_leads.extend(await provider.fetch_leads(kw))
                except (ProviderError, SourceProviderError) as e:
                    logger.error("Background sync failed for %s: %s", source, e)
                    if isinstance(e, SourceRateLimitError):
                        break
                except Exception as e:
                    logger.error("Background sync failed: %s", type(e).__name__)

        if not fetched_leads:
            logger.info("Background sync found no new leads")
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
        await scan_finished()
    except asyncio.CancelledError:
        logger.info("Background sync stopped by shutdown")
        raise
