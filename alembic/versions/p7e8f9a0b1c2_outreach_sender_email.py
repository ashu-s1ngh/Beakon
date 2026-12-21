"""the From address each email went out from

Revision ID: p7e8f9a0b1c2
Revises: o6d7e8f9a0b1
Create Date: 2026-12-22 04:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "p7e8f9a0b1c2"
down_revision: Union[str, Sequence[str], None] = "o6d7e8f9a0b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.add_column(sa.Column("sender_email", sa.String(length=255), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.drop_column("sender_email")
