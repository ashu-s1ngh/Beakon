"""add triage scores on leads and delivery metadata on outreach_logs

Revision ID: h9c0d1e2f3a4
Revises: g8b9c0d1e2f3
Create Date: 2026-12-16 01:05:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "h9c0d1e2f3a4"
down_revision: Union[str, Sequence[str], None] = "g8b9c0d1e2f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.add_column(sa.Column("ai_score", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("icp_fit", sa.Integer(), nullable=True))
        batch_op.add_column(
            sa.Column("triage_attempts", sa.Integer(), nullable=False, server_default="0")
        )

    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.add_column(sa.Column("recipient_email", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("provider", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("provider_message_id", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("error_message", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.drop_column("error_message")
        batch_op.drop_column("provider_message_id")
        batch_op.drop_column("provider")
        batch_op.drop_column("recipient_email")

    with op.batch_alter_table("leads") as batch_op:
        batch_op.drop_column("triage_attempts")
        batch_op.drop_column("icp_fit")
        batch_op.drop_column("ai_score")