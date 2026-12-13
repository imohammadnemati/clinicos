"""Add explicit clinic activation, suspension, and soft-deletion state."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261213_0008"
down_revision = "20261213_0007"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("clinics")}
    if "status" not in columns:
        op.add_column(
            "clinics",
            sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        )
    if "deleted_at" not in columns:
        op.add_column("clinics", sa.Column("deleted_at", sa.DateTime(), nullable=True))
    indexes = {index["name"] for index in inspect(bind).get_indexes("clinics")}
    if "ix_clinics_status" not in indexes:
        op.create_index("ix_clinics_status", "clinics", ["status"], unique=False)


def downgrade():
    # Keep lifecycle state on rollback; deleting it could reactivate suspended tenants.
    pass
