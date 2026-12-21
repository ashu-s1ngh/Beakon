"""the name in the From line of outreach emails, set in the dashboard

Revision ID: l3a4b5c6d7e8
Revises: k2f3a4b5c6d7
Create Date: 2026-12-21 23:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "l3a4b5c6d7e8"
down_revision: Union[str, Sequence[str], None] = "k2f3a4b5c6d7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("outreach_profiles") as batch_op:
        batch_op.add_column(sa.Column("from_name", sa.String(length=80), nullable=False, server_default=""))


def downgrade() -> None:
    with op.batch_alter_table("outreach_profiles") as batch_op:
        batch_op.drop_column("from_name")
