"""track outreach done outside LeadSense, follow-up dates, and the sender's portfolio profile

Revision ID: k2f3a4b5c6d7
Revises: j1e2f3a4b5c6
Create Date: 2026-12-21 20:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "k2f3a4b5c6d7"
down_revision: Union[str, Sequence[str], None] = "j1e2f3a4b5c6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.add_column(sa.Column("next_follow_up_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index("ix_leads_next_follow_up_at", ["next_follow_up_at"])

    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.add_column(sa.Column("contact_detail", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("note", sa.Text(), nullable=True))

    op.create_table(
        "outreach_profiles",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("sender_name", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("sender_title", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("portfolio_url", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("booking_url", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("work_samples", sa.JSON(), nullable=False),
        sa.Column("closing_line", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("include_in_emails", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("pitch_length", sa.String(length=16), nullable=False, server_default="standard"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("outreach_profiles")
    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.drop_column("note")
        batch_op.drop_column("contact_detail")
    with op.batch_alter_table("leads") as batch_op:
        batch_op.drop_index("ix_leads_next_follow_up_at")
        batch_op.drop_column("next_follow_up_at")
