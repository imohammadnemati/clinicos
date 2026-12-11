"""Initial schema baseline.

This migration bootstraps an empty database and safely stamps an existing
Clinicos database without dropping or rewriting existing tables. The baseline
is intentionally irreversible; all future schema changes must use explicit,
reviewable forward migrations.
"""
from alembic import op

from models import Base

revision = "20261211_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    # checkfirst=True is essential for databases created by the legacy
    # create_all bootstrap: existing tables remain untouched.
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade():
    # Never drop the application schema as a side effect of downgrading the
    # initial baseline. Recovery is handled by a verified database backup.
    pass
