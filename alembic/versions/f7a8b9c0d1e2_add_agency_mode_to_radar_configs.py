"""add agency_mode to radar_configs

Revision ID: f7a8b9c0d1e2
Revises: e6f7a8b9c0d1
Create Date: 2026-12-14 22:55:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f7a8b9c0d1e2"
down_revision: Union[str, Sequence[str], None] = "e6f7a8b9c0d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("radar_configs") as batch_op:
        batch_op.add_column(
            sa.Column("agency_mode", sa.String(length=32), nullable=False, server_default="video_creative")
        )


def downgrade() -> None:
    with op.batch_alter_table("radar_configs") as batch_op:
        batch_op.drop_column("agency_mode")