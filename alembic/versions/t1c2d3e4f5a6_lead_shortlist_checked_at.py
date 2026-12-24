"""when a lead was last researched for the daily shortlist

Revision ID: t1c2d3e4f5a6
Revises: s0b1c2d3e4f5
"""

from alembic import op
import sqlalchemy as sa

revision = "t1c2d3e4f5a6"
down_revision = "s0b1c2d3e4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.add_column(sa.Column("shortlist_checked_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index("ix_leads_shortlist_checked_at", ["shortlist_checked_at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.drop_index("ix_leads_shortlist_checked_at")
        batch_op.drop_column("shortlist_checked_at")
