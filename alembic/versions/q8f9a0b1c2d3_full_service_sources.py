"""move saved ideal customers to the film, web and software mode and its sources

Revision ID: q8f9a0b1c2d3
Revises: p7e8f9a0b1c2
Create Date: 2026-12-23 12:00:00.000000
"""

from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


revision: str = "q8f9a0b1c2d3"
down_revision: Union[str, Sequence[str], None] = "p7e8f9a0b1c2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_SOURCES = ("creative_jobs", "hn_freelance", "yc_directory", "github_launches")
ALSO_ON = ("launch_hn", "hn_hiring")
configs = sa.table(
    "radar_configs",
    sa.column("id", sa.Integer), sa.column("agency_mode", sa.String), sa.column("enabled_sources", sa.JSON),
)


def upgrade() -> None:
    if context.is_offline_mode():
        return  # rows can't be read while writing SQL to a file; the settings can be saved from the dashboard
    bind = op.get_bind()
    for row in bind.execute(sa.select(configs)).all():
        # GitHub issues gave 129 leads and nobody to contact. It can be switched back on in Sources.
        kept = [s for s in (row.enabled_sources or []) if s != "github"]
        sources = list(dict.fromkeys([*NEW_SOURCES, *kept, *ALSO_ON]))
        mode = "full_service" if row.agency_mode == "video_creative" else row.agency_mode
        bind.execute(configs.update().where(configs.c.id == row.id).values(enabled_sources=sources, agency_mode=mode))


def downgrade() -> None:
    if context.is_offline_mode():
        return
    bind = op.get_bind()
    for row in bind.execute(sa.select(configs)).all():
        sources = [s for s in (row.enabled_sources or []) if s not in NEW_SOURCES] or ["show_hn"]
        mode = "video_creative" if row.agency_mode == "full_service" else row.agency_mode
        bind.execute(configs.update().where(configs.c.id == row.id).values(enabled_sources=sources, agency_mode=mode))
