"""planned drafts, one draft per step, and the days of a bounce, a booking and a win

Nothing is deleted. Of several drafts for the same step only the newest stays a draft; the others keep their text.

Revision ID: x5a6b7c8d9e0
Revises: w4f5a6b7c8d9
"""

from alembic import op
import sqlalchemy as sa

revision = "x5a6b7c8d9e0"
down_revision = "w4f5a6b7c8d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.add_column(sa.Column("planned_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("bounced_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index("ix_outreach_logs_planned_at", ["planned_at"])
    with op.batch_alter_table("leads") as batch_op:
        batch_op.add_column(sa.Column("booked_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("won_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("outreach_profiles") as batch_op:
        batch_op.add_column(sa.Column("default_from", sa.String(254), nullable=False, server_default=""))
    op.execute(
        "UPDATE outreach_logs SET status = 'replaced' WHERE status = 'draft' AND EXISTS ("
        "SELECT 1 FROM outreach_logs AS newer WHERE newer.status = 'draft' AND newer.lead_id = outreach_logs.lead_id "
        "AND newer.step_number = outreach_logs.step_number AND newer.channel = outreach_logs.channel "
        "AND newer.id > outreach_logs.id)"
    )


def downgrade() -> None:
    # "replaced" and "closed" stay as they are: as drafts they could be sent again.
    with op.batch_alter_table("outreach_profiles") as batch_op:
        batch_op.drop_column("default_from")
    with op.batch_alter_table("leads") as batch_op:
        batch_op.drop_column("won_at")
        batch_op.drop_column("booked_at")
    with op.batch_alter_table("outreach_logs") as batch_op:
        batch_op.drop_index("ix_outreach_logs_planned_at")
        batch_op.drop_column("bounced_at")
        batch_op.drop_column("planned_at")
