"""what came with a lead added by hand or by Claude, and the queue of leads waiting for research

Revision ID: s0b1c2d3e4f5
Revises: r9a0b1c2d3e4
Create Date: 2026-12-24 07:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "s0b1c2d3e4f5"
down_revision: Union[str, Sequence[str], None] = "r9a0b1c2d3e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.add_column(sa.Column("added_details", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("research_requested_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index("ix_leads_research_requested_at", ["research_requested_at"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.drop_index("ix_leads_research_requested_at")
        batch_op.drop_column("research_requested_at")
        batch_op.drop_column("added_details")
