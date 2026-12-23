"""send the first paid-work and funded-brand leads through the AI check again

Their first check (2026-12-23) marked paid requests and consumer brands as "low buyer intent".
Research that saved the news site itself as the company's website is cleared, so it runs again.

Revision ID: r9a0b1c2d3e4
Revises: q8f9a0b1c2d3
Create Date: 2026-12-23 14:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "r9a0b1c2d3e4"
down_revision: Union[str, Sequence[str], None] = "q8f9a0b1c2d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

leads = sa.table(
    "leads",
    sa.column("source", sa.String), sa.column("status", sa.String), sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("triaged_at", sa.DateTime(timezone=True)), sa.column("triage_attempts", sa.Integer),
    sa.column("website_url", sa.String), sa.column("contact_social_url", sa.String), sa.column("enrichment_json", sa.Text),
)


def upgrade() -> None:
    op.execute(
        leads.update()
        .where(
            leads.c.source.in_(["VC Funding", "Creative Jobs", "HN Freelance"]),
            leads.c.status == "new",
            leads.c.created_at >= sa.text("'2026-12-23 08:16:00'"),
        )
        .values(triaged_at=None, triage_attempts=0)
    )
    op.execute(
        leads.update()
        .where(
            leads.c.source == "VC Funding",
            leads.c.status == "new",
            leads.c.created_at >= sa.text("'2026-12-23 08:16:00'"),
            leads.c.website_url.in_(["https://entrackr.com", "https://inc42.com", "https://www.eu-startups.com"]),
        )
        .values(website_url=None, contact_social_url=None, enrichment_json=None)
    )


def downgrade() -> None:
    pass  # only asks for a check to be repeated; nothing to undo
