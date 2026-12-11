"""Add durable follow-up task queue.

Revision ID: 20261211_0002
Revises: 20261211_0001
"""
from alembic import op
import sqlalchemy as sa

revision = "20261211_0002"
down_revision = "20261211_0001"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "followup_tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("clinic_id", sa.Integer(), sa.ForeignKey("clinics.id"), nullable=False),
        sa.Column("patient_id", sa.Integer(), sa.ForeignKey("patients.id"), nullable=False),
        sa.Column("lead_id", sa.Integer(), sa.ForeignKey("leads.id"), nullable=True),
        sa.Column("due_at", sa.DateTime(), nullable=False),
        sa.Column("message_text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_followup_tasks_clinic_id", "followup_tasks", ["clinic_id"])
    op.create_index("ix_followup_tasks_patient_id", "followup_tasks", ["patient_id"])
    op.create_index("ix_followup_tasks_lead_id", "followup_tasks", ["lead_id"])
    op.create_index("ix_followup_tasks_due_at", "followup_tasks", ["due_at"])
    op.create_index("ix_followup_tasks_status", "followup_tasks", ["status"])


def downgrade():
    op.drop_index("ix_followup_tasks_status", table_name="followup_tasks")
    op.drop_index("ix_followup_tasks_due_at", table_name="followup_tasks")
    op.drop_index("ix_followup_tasks_lead_id", table_name="followup_tasks")
    op.drop_index("ix_followup_tasks_patient_id", table_name="followup_tasks")
    op.drop_index("ix_followup_tasks_clinic_id", table_name="followup_tasks")
    op.drop_table("followup_tasks")
