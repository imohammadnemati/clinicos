"""Make clinic-user the safe default platform role."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "20261211_0005"
down_revision = "20261211_0004"
branch_labels = None
depends_on = None


def upgrade():
    if "platform_users" not in inspect(op.get_bind()).get_table_names():
        return
    with op.batch_alter_table("platform_users") as batch:
        batch.alter_column(
            "role",
            existing_type=sa.String(length=30),
            existing_nullable=False,
            server_default="clinic_user",
        )


def downgrade():
    # Keep the safer default when rolling application code back.
    pass
