"""the owner's business, their postal address, and the country of a lead

Revision ID: w4f5a6b7c8d9
Revises: v3e4f5a6b7c8
"""

from alembic import op
import sqlalchemy as sa

revision = "w4f5a6b7c8d9"
down_revision = "v3e4f5a6b7c8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "business_profiles",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("business_name", sa.String(120), nullable=False, server_default=""),
        sa.Column("website_url", sa.String(512), nullable=False, server_default=""),
        sa.Column("what_we_sell", sa.String(800), nullable=False, server_default=""),
        sa.Column("who_we_help", sa.String(800), nullable=False, server_default=""),
        sa.Column("why_they_buy", sa.String(800), nullable=False, server_default=""),
        sa.Column("proof", sa.String(800), nullable=False, server_default=""),
        sa.Column("avoid", sa.String(400), nullable=False, server_default=""),
        sa.Column("places", sa.String(200), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    with op.batch_alter_table("outreach_profiles") as batch_op:
        batch_op.add_column(sa.Column("postal_address", sa.String(200), nullable=False, server_default=""))
    with op.batch_alter_table("leads") as batch_op:
        batch_op.add_column(sa.Column("country", sa.String(120), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("leads") as batch_op:
        batch_op.drop_column("country")
    with op.batch_alter_table("outreach_profiles") as batch_op:
        batch_op.drop_column("postal_address")
    op.drop_table("business_profiles")
