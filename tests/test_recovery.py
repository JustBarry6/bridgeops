import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy.orm import sessionmaker

from app.models.transfer import Transfer, TransferStatus
from app.models.user import User
from app.workers import tasks


@pytest.fixture
def make_transfer(db_session, monkeypatch):
    # Les tâches ouvrent leur propre session : on la branche sur la connexion du
    # test pour que tout soit annulé à la fin.
    monkeypatch.setattr(
        tasks,
        "SessionLocal",
        sessionmaker(bind=db_session.connection(), join_transaction_mode="create_savepoint"),
    )
    user = User(email=f"{uuid.uuid4()}@example.com", hashed_password="x")
    db_session.add(user)
    db_session.commit()

    def make(heartbeat_age: int, **fields) -> Transfer:
        transfer = Transfer(
            source="sample-files/test.txt",
            destination="transfers",
            owner_id=user.id,
            status=fields.pop("status", TransferStatus.RUNNING),
            heartbeat_at=datetime.now(UTC) - timedelta(seconds=heartbeat_age),
            **fields,
        )
        db_session.add(transfer)
        db_session.commit()
        return transfer

    return make


def run_recovery(db_session, transfer):
    with patch.object(tasks.execute_transfer, "delay") as delay:
        delay.return_value.id = "recovered-task"
        tasks.recover_stale_transfers()
    db_session.refresh(transfer)
    return [call.args[0] for call in delay.call_args_list]


def test_stale_running_transfer_is_requeued(db_session, make_transfer):
    transfer = make_transfer(heartbeat_age=600)
    dispatched = run_recovery(db_session, transfer)

    assert str(transfer.id) in dispatched
    assert transfer.status == TransferStatus.QUEUED
    assert transfer.recovery_count == 1
    assert transfer.celery_task_id == "recovered-task"


@pytest.mark.parametrize(
    ("heartbeat_age", "status"),
    [(5, TransferStatus.RUNNING), (600, TransferStatus.COMPLETED)],
)
def test_active_or_finished_transfer_is_left_alone(db_session, make_transfer, heartbeat_age, status):
    transfer = make_transfer(heartbeat_age=heartbeat_age, status=status)
    dispatched = run_recovery(db_session, transfer)

    assert str(transfer.id) not in dispatched
    assert transfer.status == status


def test_transfer_fails_after_too_many_recoveries(db_session, make_transfer):
    transfer = make_transfer(heartbeat_age=600, recovery_count=tasks.MAX_RECOVERIES)
    dispatched = run_recovery(db_session, transfer)

    assert str(transfer.id) not in dispatched
    assert transfer.status == TransferStatus.FAILED
