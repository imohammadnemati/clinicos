"""Add opaque tenant webhook routes and durable Telegram update receipts."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261213_0006"
down_revision = "20261211_0005"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())

    if "clinic_bots" in tables:
        columns = {column["name"] for column in inspector.get_columns("clinic_bots")}
        if "webhook_route_id" not in columns:
            op.add_column("clinic_bots", sa.Column("webhook_route_id", sa.String(64), nullable=True))
        indexes = {index["name"] for index in inspect(bind).get_indexes("clinic_bots")}
        if "ix_clinic_bots_webhook_route_id" not in indexes:
            op.create_index("ix_clinic_bots_webhook_route_id", "clinic_bots", ["webhook_route_id"], unique=True)

    if "telegram_update_receipts" not in tables:
        op.create_table(
            "telegram_update_receipts",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("clinic_bot_id", sa.Integer(), sa.ForeignKey("clinic_bots.id"), nullable=False),
            sa.Column("clinic_id", sa.Integer(), sa.ForeignKey("clinics.id"), nullable=False),
            sa.Column("update_id", sa.BigInteger(), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("last_error_code", sa.String(80), nullable=True),
            sa.Column("received_at", sa.DateTime(), nullable=False),
            sa.Column("processed_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_telegram_update_receipts_clinic_bot_id", "telegram_update_receipts", ["clinic_bot_id"])
        op.create_index("ix_telegram_update_receipts_clinic_id", "telegram_update_receipts", ["clinic_id"])
        op.create_index("ix_telegram_update_receipts_status", "telegram_update_receipts", ["status"])
        op.create_index("ix_telegram_update_receipts_received_at", "telegram_update_receipts", ["received_at"])
        op.create_index(
            "uq_telegram_update_bot_update",
            "telegram_update_receipts",
            ["clinic_bot_id", "update_id"],
            unique=True,
        )


def downgrade():
    # Keep inbound update receipts and route identifiers for safe rollback.
    pass
