"""Tenant webhook receipt worker tests, including concurrency isolation."""
import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import tenant_update_worker as worker
from models import Base, Clinic, ClinicBot, TelegramUpdateReceipt, PlatformUser, ClinicMembership


@pytest.fixture
def worker_db(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    session.add(Clinic(id=1, name="Tenant A", subdomain="tenant-a"))
    session.flush()
    session.add(ClinicBot(
        id=11, clinic_id=1, telegram_bot_id=111, username="TenantABot",
        token_ciphertext="encrypted-token", webhook_secret_ciphertext="encrypted-secret",
        webhook_route_id="A" * 32, encryption_key_version=1, status="active",
    ))
    session.add(TelegramUpdateReceipt(
        id=101, clinic_bot_id=11, clinic_id=1, update_id=9001,
        payload={"update_id": 9001, "message": {"text": "سلام"}},
        status="pending", attempts=0, received_at=datetime.utcnow(),
    ))
    session.commit()
    monkeypatch.setattr(worker, "SessionLocal", lambda: session)
    monkeypatch.setattr(worker, "_RECEIPT_PROCESSING_LOCK", asyncio.Lock())
    monkeypatch.setattr(worker, "get_user_role", lambda user_id: "patient")
    monkeypatch.setattr(worker, "get_user_clinic_id", lambda user_id: None)
    monkeypatch.setattr(worker, "get_user_language", lambda user_id: "fa")
    monkeypatch.setattr(worker, "get_bot_runtime_credentials", lambda db, bot_id: {
        "token": "test-token", "webhook_secret": "not-used", "clinic_id": 1,
    })
    yield session
    session.close()
    engine.dispose()


@pytest.mark.asyncio
async def test_worker_processes_text_in_trusted_clinic_context(worker_db, monkeypatch):
    calls = []

    class FakeBot:
        def __init__(self, token):
            assert token == "test-token"
        async def initialize(self):
            pass
        async def shutdown(self):
            pass

    user = SimpleNamespace(id=777, is_bot=False, username="patient", full_name="Patient")
    message = SimpleNamespace(text="سلام", chat=SimpleNamespace(type="private"))
    update = SimpleNamespace(message=message, effective_user=user)

    monkeypatch.setattr(worker, "Bot", FakeBot)
    monkeypatch.setattr(worker.Update, "de_json", staticmethod(lambda payload, bot: update))

    async def fake_process(update_arg, context, clinic_id, platform, external_id, raw_text, **kwargs):
        calls.append((clinic_id, platform, external_id, raw_text, kwargs.get("db")))

    monkeypatch.setattr(worker, "process_patient_message", fake_process)
    result = await worker.process_receipt(101)

    assert result == "processed"
    assert calls == [(1, "telegram", "777", "سلام", None)]
    receipt = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    refreshed = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    assert refreshed.status == "processed"
    assert refreshed.attempts == 1
    assert receipt.processing_started_at is None
    assert receipt.processed_at is not None


@pytest.mark.asyncio
async def test_worker_ignores_group_messages(worker_db, monkeypatch):
    class FakeBot:
        def __init__(self, token):
            pass
        async def initialize(self):
            pass
        async def shutdown(self):
            pass

    user = SimpleNamespace(id=777, is_bot=False)
    message = SimpleNamespace(text="سلام", chat=SimpleNamespace(type="group"))
    update = SimpleNamespace(message=message, effective_user=user)
    monkeypatch.setattr(worker, "Bot", FakeBot)
    monkeypatch.setattr(worker.Update, "de_json", staticmethod(lambda payload, bot: update))

    async def should_not_process(*args, **kwargs):
        raise AssertionError("Group messages must not enter patient processing")

    monkeypatch.setattr(worker, "process_patient_message", should_not_process)
    assert await worker.process_receipt(101) == "ignored"
    receipt = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    assert receipt.status == "ignored"


@pytest.mark.asyncio
async def test_worker_reclaims_expired_processing_lease(worker_db, monkeypatch):
    receipt = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    receipt.status = "processing"
    receipt.processing_started_at = datetime.utcnow() - timedelta(minutes=10)
    worker_db.commit()

    class FakeBot:
        def __init__(self, token):
            pass
        async def initialize(self):
            pass
        async def shutdown(self):
            pass

    user = SimpleNamespace(id=777, is_bot=False)
    async def fake_reply_text(*args, **kwargs):
        return None

    message = SimpleNamespace(text="/start", chat=SimpleNamespace(type="private"), reply_text=fake_reply_text)
    update = SimpleNamespace(message=message, effective_user=user, effective_message=message)
    monkeypatch.setattr(worker, "Bot", FakeBot)
    monkeypatch.setattr(worker.Update, "de_json", staticmethod(lambda payload, bot: update))

    async def fake_process(*args, **kwargs):
        return None

    monkeypatch.setattr(worker, "process_patient_message", fake_process)
    assert await worker.process_receipt(101) == "processed"
    refreshed = worker_db.query(TelegramUpdateReceipt).filter_by(id=101).one()
    assert refreshed.status == "processed"
    assert refreshed.attempts == 1



@pytest.mark.asyncio
async def test_active_clinic_owner_is_routed_to_staff_menu_not_patient_agent(worker_db, monkeypatch):
    owner = PlatformUser(telegram_id=777, role="clinic_user", status="active")
    worker_db.add(owner)
    worker_db.flush()
    worker_db.add(ClinicMembership(
        platform_user_id=owner.id, clinic_id=1, role="owner", status="active"
    ))
    worker_db.commit()

    calls = []

    class FakeBot:
        def __init__(self, token):
            pass
        async def initialize(self):
            pass
        async def shutdown(self):
            pass

    user = SimpleNamespace(id=777, is_bot=False, username="owner", full_name="Owner")
    message = SimpleNamespace(text="/start", chat=SimpleNamespace(type="private"))
    update = SimpleNamespace(message=message, effective_user=user, effective_message=message)

    monkeypatch.setattr(worker, "Bot", FakeBot)
    monkeypatch.setattr(worker.Update, "de_json", staticmethod(lambda payload, bot: update))
    monkeypatch.setattr(worker, "get_user_role", lambda user_id: "owner")
    monkeypatch.setattr(worker, "get_user_clinic_id", lambda user_id: 1)
    monkeypatch.setattr(worker, "get_user_language", lambda user_id: "fa")

    async def dispatch(update_arg, clinic_id, role):
        calls.append((clinic_id, role))

    async def should_not_process(*args, **kwargs):
        raise AssertionError("Clinic owner messages must never enter patient processing")

    monkeypatch.setattr(worker, "_dispatch_staff_message", dispatch)
    monkeypatch.setattr(worker, "process_patient_message", should_not_process)

    assert await worker.process_receipt(101) == "processed"
    assert calls == [(1, "owner")]


def test_owner_menu_contains_clinic_management_options():
    labels = worker._staff_menu_labels("owner", "fa")
    assert len(labels) == 6
    assert all(labels)


@pytest.mark.asyncio
async def test_concurrent_receipts_are_serialized_for_thread_scoped_sessions(worker_db, monkeypatch):
    worker_db.add(TelegramUpdateReceipt(
        id=102, clinic_bot_id=11, clinic_id=1, update_id=9002,
        payload={"update_id": 9002, "message": {"text": "سلام دوم"}},
        status="pending", attempts=0, received_at=datetime.utcnow(),
    ))
    worker_db.commit()

    class FakeBot:
        def __init__(self, token):
            pass
        async def initialize(self):
            pass
        async def shutdown(self):
            pass

    user = SimpleNamespace(id=777, is_bot=False, username="patient", full_name="Patient")
    message = SimpleNamespace(text="سلام", chat=SimpleNamespace(type="private"))
    update = SimpleNamespace(message=message, effective_user=user)
    monkeypatch.setattr(worker, "Bot", FakeBot)
    monkeypatch.setattr(worker.Update, "de_json", staticmethod(lambda payload, bot: update))

    entered = asyncio.Event()
    release = asyncio.Event()
    active = 0
    max_active = 0

    async def fake_process(*args, **kwargs):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        if not entered.is_set():
            entered.set()
            await release.wait()
        active -= 1

    monkeypatch.setattr(worker, "process_patient_message", fake_process)
    first = asyncio.create_task(worker.process_receipt(101))
    await entered.wait()
    second = asyncio.create_task(worker.process_receipt(102))
    await asyncio.sleep(0)
    assert max_active == 1
    release.set()
    results = await asyncio.gather(first, second)

    assert results == ["processed", "processed"]
    assert max_active == 1
