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
            assert "status" in {column["name"] for column in inspect(connection).get_columns("clinics")}
            assert "deleted_at" in {column["name"] for column in inspect(connection).get_columns("clinics")}
            assert "patients" in tables
            assert "appointments" in tables
            assert "followup_tasks" in tables
            assert "platform_users" in tables
            assert "clinic_memberships" in tables
            assert "clinic_bots" in tables
            assert "platform_audit_logs" in tables
            assert "telegram_update_receipts" in tables
            assert "processing_started_at" in {column["name"] for column in inspect(connection).get_columns("telegram_update_receipts")}
            assert "webhook_route_id" in {column["name"] for column in inspect(connection).get_columns("clinic_bots")}
            assert "alembic_version" in tables
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261213_0008"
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
            assert connection.execute(text("SELECT status FROM clinics WHERE subdomain = 'legacy-clinic'")).scalar_one() == "active"
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261213_0008"
    finally:
        engine.dispose()



def test_faq_migration_upgrades_legacy_knowledge_table(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy_faq.db'}")
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE clinics (id INTEGER PRIMARY KEY, name VARCHAR(200), subdomain VARCHAR(100), created_at DATETIME)"))
            connection.execute(text("CREATE TABLE staff (id INTEGER PRIMARY KEY, clinic_id INTEGER, telegram_id INTEGER, name VARCHAR(200), role VARCHAR(50), language VARCHAR(10), invited_by INTEGER, created_at DATETIME)"))
            connection.execute(text("""
                CREATE TABLE knowledge_items (
                    id INTEGER PRIMARY KEY,
                    clinic_id INTEGER,
                    question_text TEXT,
                    answer_text TEXT,
                    service VARCHAR(50),
                    version INTEGER,
                    effective_date DATETIME,
                    expires_at DATETIME,
                    usage_count INTEGER,
                    success_rate FLOAT,
                    created_at DATETIME,
                    approved_by INTEGER
                )
            """))
            connection.execute(text("INSERT INTO knowledge_items (id, clinic_id, question_text, answer_text, approved_by) VALUES (1, 1, 'سؤال قدیمی', 'پاسخ تأییدشده', 1)"))
            connection.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"))
            connection.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261211_0002')"))
            _upgrade(connection)
            row = connection.execute(text(
                "SELECT status, source_count, language FROM knowledge_items WHERE id = 1"
            )).one()
            assert tuple(row) == ("approved", 1, "fa")
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20261213_0008"
    finally:
        engine.dispose()
