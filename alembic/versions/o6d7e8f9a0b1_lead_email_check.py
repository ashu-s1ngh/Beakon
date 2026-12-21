"""the last mailbox check of a lead's address

Revision ID: o6d7e8f9a0b1
Revises: n5c6d7e8f9a0
Create Date: 2026-12-22 03:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "o6d7e8f9a0b1"
down_revision: Union[str, Sequence[str], None] = "n5c6d7e8f9a0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.add_column(sa.Column("email_status", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("email_checked_for", sa.String(length=320), nullable=True))
        batch_op.add_column(sa.Column("email_checked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.drop_column("email_checked_at")
        batch_op.drop_column("email_checked_for")
        batch_op.drop_column("email_status")
