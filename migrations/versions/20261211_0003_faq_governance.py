"""Add governed FAQ review and provenance metadata.

Revision ID: 20261211_0003
Revises: 20261211_0002
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

revision = "20261211_0003"
down_revision = "20261211_0002"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = inspect(bind)
    if "knowledge_items" not in inspector.get_table_names():
        return

    existing = {column["name"] for column in inspector.get_columns("knowledge_items")}
    if "status" not in existing:
        op.add_column(
            "knowledge_items",
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        )
    if "source_count" not in existing:
        op.add_column(
            "knowledge_items",
            sa.Column("source_count", sa.Integer(), nullable=False, server_default="1"),
        )
    if "last_seen_at" not in existing:
        op.add_column("knowledge_items", sa.Column("last_seen_at", sa.DateTime(), nullable=True))
    if "language" not in existing:
        op.add_column(
            "knowledge_items",
            sa.Column("language", sa.String(length=10), nullable=False, server_default="fa"),
        )

    # Preserve previously approved knowledge while keeping AI-generated drafts pending.
    bind.execute(text(
        "UPDATE knowledge_items SET status = 'approved' "
        "WHERE approved_by IS NOT NULL AND status = 'pending'"
    ))
    inspector = inspect(bind)
    indexes = {index["name"] for index in inspector.get_indexes("knowledge_items")}
    if "ix_knowledge_items_status" not in indexes:
        op.create_index("ix_knowledge_items_status", "knowledge_items", ["status"])


def downgrade():
    bind = op.get_bind()
    if "knowledge_items" not in inspect(bind).get_table_names():
        return
    indexes = {index["name"] for index in inspect(bind).get_indexes("knowledge_items")}
    if "ix_knowledge_items_status" in indexes:
        op.drop_index("ix_knowledge_items_status", table_name="knowledge_items")
    columns = {column["name"] for column in inspect(bind).get_columns("knowledge_items")}
    for name in ("language", "last_seen_at", "source_count", "status"):
        if name in columns:
            op.drop_column("knowledge_items", name)
