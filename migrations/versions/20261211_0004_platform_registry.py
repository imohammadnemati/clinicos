"""Add platform identities, clinic memberships, bot credentials and audit logs."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261211_0004"
down_revision = "20261211_0003"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "platform_users" not in tables:
        op.create_table(
            "platform_users",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("telegram_id", sa.BigInteger(), nullable=False),
            sa.Column("role", sa.String(30), nullable=False, server_default="platform_owner"),
            sa.Column("status", sa.String(20), nullable=False, server_default="active"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("telegram_id", name="uq_platform_users_telegram_id"),
        )
        op.create_index("ix_platform_users_telegram_id", "platform_users", ["telegram_id"], unique=True)
    if "clinic_memberships" not in tables:
        op.create_table(
            "clinic_memberships",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("platform_user_id", sa.Integer(), sa.ForeignKey("platform_users.id"), nullable=False),
            sa.Column("clinic_id", sa.Integer(), sa.ForeignKey("clinics.id"), nullable=False),
            sa.Column("role", sa.String(30), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="active"),
            sa.Column("invited_by_platform_user_id", sa.Integer(), sa.ForeignKey("platform_users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_clinic_memberships_platform_user_id", "clinic_memberships", ["platform_user_id"])
        op.create_index("ix_clinic_memberships_clinic_id", "clinic_memberships", ["clinic_id"])
        op.create_index("uq_clinic_membership_user_clinic", "clinic_memberships", ["platform_user_id", "clinic_id"], unique=True)
    if "clinic_bots" not in tables:
        op.create_table(
            "clinic_bots",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("clinic_id", sa.Integer(), sa.ForeignKey("clinics.id"), nullable=False),
            sa.Column("telegram_bot_id", sa.BigInteger(), nullable=False),
            sa.Column("username", sa.String(100), nullable=False),
            sa.Column("display_name", sa.String(200), nullable=True),
            sa.Column("token_ciphertext", sa.Text(), nullable=False),
            sa.Column("webhook_secret_ciphertext", sa.Text(), nullable=True),
            sa.Column("webhook_secret_hash", sa.String(64), nullable=True),
            sa.Column("encryption_key_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
            sa.Column("last_verified_at", sa.DateTime(), nullable=True),
            sa.Column("last_error_code", sa.String(80), nullable=True),
            sa.Column("created_by_platform_user_id", sa.Integer(), sa.ForeignKey("platform_users.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("clinic_id", name="uq_clinic_bots_clinic_id"),
            sa.UniqueConstraint("telegram_bot_id", name="uq_clinic_bots_telegram_bot_id"),
        )
        op.create_index("ix_clinic_bots_clinic_id", "clinic_bots", ["clinic_id"], unique=True)
        op.create_index("ix_clinic_bots_telegram_bot_id", "clinic_bots", ["telegram_bot_id"], unique=True)
    if "platform_audit_logs" not in tables:
        op.create_table(
            "platform_audit_logs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("actor_platform_user_id", sa.Integer(), sa.ForeignKey("platform_users.id"), nullable=True),
            sa.Column("clinic_id", sa.Integer(), sa.ForeignKey("clinics.id"), nullable=True),
            sa.Column("action", sa.String(100), nullable=False),
            sa.Column("target_type", sa.String(50), nullable=False),
            sa.Column("target_id", sa.String(100), nullable=True),
            sa.Column("request_id", sa.String(100), nullable=True),
            sa.Column("metadata_json", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_platform_audit_logs_clinic_id", "platform_audit_logs", ["clinic_id"])
        op.create_index("ix_platform_audit_logs_created_at", "platform_audit_logs", ["created_at"])


def downgrade():
    # Keep platform identity and credential records during downgrade; dropping
    # credentials or audit history implicitly would be unsafe.
    pass
