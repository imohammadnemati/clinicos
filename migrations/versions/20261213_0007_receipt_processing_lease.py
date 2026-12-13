"""Add processing lease timestamp to Telegram update receipts."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261213_0007"
down_revision = "20261213_0006"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = inspect(bind)
    if "telegram_update_receipts" in set(inspector.get_table_names()):
        columns = {column["name"] for column in inspector.get_columns("telegram_update_receipts")}
        if "processing_started_at" not in columns:
            op.add_column(
                "telegram_update_receipts",
                sa.Column("processing_started_at", sa.DateTime(), nullable=True),
            )


def downgrade():
    bind = op.get_bind()
    inspector = inspect(bind)
    if "telegram_update_receipts" in set(inspector.get_table_names()):
        columns = {column["name"] for column in inspector.get_columns("telegram_update_receipts")}
        if "processing_started_at" in columns:
            op.drop_column("telegram_update_receipts", "processing_started_at")
