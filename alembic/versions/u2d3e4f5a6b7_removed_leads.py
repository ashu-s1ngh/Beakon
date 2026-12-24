"""addresses of deleted leads, so a scan doesn't store them again

Revision ID: u2d3e4f5a6b7
Revises: t1c2d3e4f5a6
"""

from alembic import op
import sqlalchemy as sa

revision = "u2d3e4f5a6b7"
down_revision = "t1c2d3e4f5a6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "removed_leads",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("url", sa.String(length=255), nullable=False),
        sa.Column("site", sa.String(length=255), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_removed_leads_url", "removed_leads", ["url"], unique=True)
    op.create_index("ix_removed_leads_site", "removed_leads", ["site"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_removed_leads_site", table_name="removed_leads")
    op.drop_index("ix_removed_leads_url", table_name="removed_leads")
    op.drop_table("removed_leads")
