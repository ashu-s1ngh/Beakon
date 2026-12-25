"""what happened to a company after its lead was stored

Revision ID: v3e4f5a6b7c8
Revises: u2d3e4f5a6b7
"""

from alembic import op
import sqlalchemy as sa

revision = "v3e4f5a6b7c8"
down_revision = "u2d3e4f5a6b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.add_column(sa.Column("news", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("news_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.drop_column("news_at")
        batch_op.drop_column("news")
