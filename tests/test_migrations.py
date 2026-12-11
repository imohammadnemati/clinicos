"""Safety tests for the Alembic bootstrap migration."""
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

ROOT = Path(__file__).resolve().parents[1]


def _upgrade(connection):
    config = Config(str(ROOT / "alembic.ini"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


def test_initial_migration_creates_schema_and_version_table(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    try:
        with engine.begin() as connection:
            _upgrade(connection)
            tables = set(inspect(connection).get_table_names())
            assert "clinics" in tables
            assert "patients" in tables
            assert "appointments" in tables
            assert "followup_tasks" in tables
            assert "alembic_version" in tables
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261211_0002"
    finally:
        engine.dispose()


def test_initial_migration_preserves_existing_legacy_data(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    try:
        from models import Base, Clinic

        with engine.begin() as connection:
            Base.metadata.create_all(
                bind=connection,
                tables=[table for table in Base.metadata.sorted_tables if table.name != "followup_tasks"],
            )
            connection.execute(
                Clinic.__table__.insert().values(name="Legacy Clinic", subdomain="legacy-clinic")
            )
            _upgrade(connection)
            row = connection.execute(
                text("SELECT name FROM clinics WHERE subdomain = 'legacy-clinic'")
            ).scalar_one()
            assert row == "Legacy Clinic"
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261211_0001"
    finally:
        engine.dispose()
