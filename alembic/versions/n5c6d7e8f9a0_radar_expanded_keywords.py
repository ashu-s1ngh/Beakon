"""search phrases written by an AI from the saved industry and offer

Revision ID: n5c6d7e8f9a0
Revises: m4b5c6d7e8f9
Create Date: 2026-12-22 01:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "n5c6d7e8f9a0"
down_revision: Union[str, Sequence[str], None] = "m4b5c6d7e8f9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("radar_configs") as batch_op:
        batch_op.add_column(sa.Column("expanded_keywords", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("radar_configs") as batch_op:
        batch_op.drop_column("expanded_keywords")
