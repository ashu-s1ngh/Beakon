"""the Message-ID and Gmail thread of a sent email, so follow-ups go out as replies in the same thread

Revision ID: m4b5c6d7e8f9
Revises: l3a4b5c6d7e8
Create Date: 2026-12-22 00:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "m4b5c6d7e8f9"
down_revision: Union[str, Sequence[str], None] = "l3a4b5c6d7e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.add_column(sa.Column("rfc_message_id", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("thread_id", sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.drop_column("thread_id")
        batch_op.drop_column("rfc_message_id")
