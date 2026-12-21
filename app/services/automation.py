import asyncio
from datetime import datetime, timezone
import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.services.alerts import send_hot_lead_alert
from app.db.models import RadarConfig, ScanRun
from app.db.session import AsyncSessionLocal as session_factory
from app.services.github import GitHubProvider, ProviderError
from app.services.leads import save_new_leads
from app.services.providers import ProviderError as SourceProviderError, get_provider
from app.services.radar import apply_radar_scoring, build_radar_search_keywords
from app.services.scorer import ProgressionEngine
from app.services.triage import auto_triage_new_leads

logger = logging.getLogger(__name__)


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
        for source in sources:
            if source == "github":
                provider = GitHubProvider()
                active_keywords = keywords
            else:
                try:
                    provider = get_provider(source)
                except ValueError:
                    continue
                if source in {"show_hn", "launch_hn", "hn_hiring", "reddit"}:
                    active_keywords = keywords
                elif source in {"product_hunt", "vc_funding", "rss"} and radar_cfg is not None:
                    active_keywords = [",".join(keywords)]
                else:
                    active_keywords = [keywords[0]]

            for kw in active_keywords:
                try:
                    fetched_leads.extend(await provider.fetch_leads(kw))
                except (ProviderError, SourceProviderError) as e:
                    logger.error("Background sync failed: %s", e)
                except Exception as e:
                    logger.error("Background sync failed: %s", type(e).__name__)

        if not fetched_leads:
            logger.info("Background sync found no new leads")
            return

        try:
            async with session_factory() as db:
                saved_leads = await save_new_leads(db, fetched_leads)
                if saved_leads:
                    if radar_cfg is not None:
                        apply_radar_scoring(saved_leads, radar_cfg, ProgressionEngine())
                    await auto_triage_new_leads(db, radar_cfg)
                db.add(
                    ScanRun(
                        source=",".join(sources)[:64],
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
    except asyncio.CancelledError:
        logger.info("Background sync stopped by shutdown")
        raise
