"""add excluded_domains and negative_keywords to radar_configs

Revision ID: g8b9c0d1e2f3
Revises: f7a8b9c0d1e2
Create Date: 2026-12-15 00:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "g8b9c0d1e2f3"
down_revision: Union[str, Sequence[str], None] = "f7a8b9c0d1e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("radar_configs") as batch_op:
        batch_op.add_column(
            sa.Column("excluded_domains", sa.Text(), nullable=False, server_default="")
        )
        batch_op.add_column(
            sa.Column("negative_keywords", sa.Text(), nullable=False, server_default="")
        )


def downgrade() -> None:
    with op.batch_alter_table("radar_configs") as batch_op:
        batch_op.drop_column("negative_keywords")
        batch_op.drop_column("excluded_domains")