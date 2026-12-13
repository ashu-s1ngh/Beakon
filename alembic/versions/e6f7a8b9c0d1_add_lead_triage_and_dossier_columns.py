"""add lead triage and dossier columns

Revision ID: e6f7a8b9c0d1
Revises: d5e6f7a8b9c0
Create Date: 2026-12-14 01:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e6f7a8b9c0d1"
down_revision: Union[str, Sequence[str], None] = "d5e6f7a8b9c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.add_column(sa.Column("raw_context", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("company_name", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("website_url", sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column("contact_social_url", sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column("enrichment_json", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("triaged_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.drop_column("triaged_at")
        batch_op.drop_column("enrichment_json")
        batch_op.drop_column("contact_social_url")
        batch_op.drop_column("website_url")
        batch_op.drop_column("company_name")
        batch_op.drop_column("raw_context")