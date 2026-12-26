import uuid
from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.models.connection import Connection
from app.models.schedule import Schedule, ScheduleDays
from app.models.transfer import Transfer, TransferStatus
from app.services.schedules import next_run, run_due
from app.workers import alerts, tasks


@pytest.mark.parametrize(
    ("after", "days", "expected"),
    [
        # Plus tôt le même jour, puis pile à l'heure : le passage suivant est le lendemain.
        ("2026-12-21T06:00", ScheduleDays.EVERY_DAY, "2026-12-21T07:00"),
        ("2026-12-21T07:00", ScheduleDays.EVERY_DAY, "2026-12-22T07:00"),
        # Vendredi soir : lundi matin en semaine, samedi sinon.
        ("2026-12-18T20:00", ScheduleDays.WEEKDAYS, "2026-12-21T07:00"),
        ("2026-12-18T20:00", ScheduleDays.EVERY_DAY, "2026-12-19T07:00"),
        # Passage à l'heure d'été le 29 mars 2026 : toujours 8 h à Paris, donc 6 h UTC.
        ("2026-03-28T12:00", ScheduleDays.EVERY_DAY, "2026-03-29T06:00"),
    ],
)
def test_next_run_keeps_local_time(after, days, expected):
    start = datetime.fromisoformat(after).replace(tzinfo=UTC)
    assert next_run(start, time(8), days, "Europe/Paris") == datetime.fromisoformat(expected).replace(tzinfo=UTC)


@pytest.fixture
def guest(client):
    client.post("/dashboard/guest")
    return client


@pytest.fixture
def dispatched():
    with patch("app.services.transfers.execute_transfer") as task:
        task.delay.return_value.id = "fake-task-id"
        yield task.delay


def recipient(db_session) -> Connection:
    return db_session.query(Connection).filter(Connection.name == "Cloud de démo").order_by(
        Connection.created_at.desc()
    ).first()


def create(client, db_session, **changes):
    form = {
        "name": f"Export {uuid.uuid4().hex}",
        "file_pattern": "*.txt",
        "destination_connection_id": str(recipient(db_session).id),
        "time_of_day": "08:00",
        "timezone": "Europe/Paris",
        "days": "every_day",
    } | changes
    response = client.post("/dashboard/schedules", data=form)
    return response, db_session.query(Schedule).filter(Schedule.name == form["name"]).first()


def test_due_schedule_runs_once_even_after_a_long_stop(guest, db_session, dispatched):
    _, schedule = create(guest, db_session)
    schedule.next_run_at = datetime.now(UTC) - timedelta(days=3)
    db_session.commit()

    run_due(db_session)
    run_due(db_session)

    transfers = db_session.query(Transfer).filter(Transfer.schedule_id == schedule.id).all()
    assert len(transfers) == 1
    assert schedule.next_run_at > datetime.now(UTC).replace(tzinfo=None)
    dispatched.assert_called_once_with(str(transfers[0].id))


def test_paused_schedule_does_not_run(guest, db_session, dispatched):
    _, schedule = create(guest, db_session)
    guest.post(f"/dashboard/schedules/{schedule.id}/pause")
    schedule.next_run_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()
    run_due(db_session)
    assert db_session.query(Transfer).filter(Transfer.schedule_id == schedule.id).count() == 0

    guest.post(f"/dashboard/schedules/{schedule.id}/resume")
    assert schedule.next_run_at > datetime.now(UTC).replace(tzinfo=None)


@pytest.mark.parametrize("changes", [{"source_folder": "../app"}, {"timezone": "Mars/Base"}, {"timezone": "../etc"}])
def test_invalid_schedule_is_rejected(guest, db_session, changes):
    response, schedule = create(guest, db_session, **changes)
    assert response.status_code == 422
    assert schedule is None


def test_schedule_belongs_to_its_owner(guest, db_session, dispatched):
    _, schedule = create(guest, db_session)
    guest.post("/dashboard/guest")
    for action in ("run", "pause", "delete"):
        assert guest.post(f"/dashboard/schedules/{schedule.id}/{action}").status_code == 404


def test_deleting_a_schedule_keeps_its_history(guest, db_session, dispatched):
    _, schedule = create(guest, db_session)
    guest.post(f"/dashboard/schedules/{schedule.id}/run")
    transfer = db_session.query(Transfer).filter(Transfer.schedule_id == schedule.id).one()

    guest.post(f"/dashboard/schedules/{schedule.id}/delete")
    db_session.expire_all()
    assert db_session.get(Transfer, transfer.id).schedule_id is None


def test_failed_automatic_transfer_sends_an_alert(guest, db_session, dispatched, monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(
        tasks,
        "SessionLocal",
        sessionmaker(bind=db_session.connection(), join_transaction_mode="create_savepoint"),
    )
    _, schedule = create(guest, db_session, file_pattern="*.absent")
    guest.post(f"/dashboard/schedules/{schedule.id}/run")
    transfer = db_session.query(Transfer).filter(Transfer.schedule_id == schedule.id).one()

    with patch.object(alerts.send_failure_alert, "delay") as alert:
        tasks.execute_transfer.run(str(transfer.id))

    db_session.expire_all()
    assert transfer.status == TransferStatus.FAILED
    assert "Aucun fichier à envoyer" in transfer.error_message
    alert.assert_called_once_with(str(transfer.id))


def test_alert_content():
    transfer = Transfer(id=uuid.uuid4(), name="Export\nBcc: pirate@example.com", error_message="Le serveur est éteint.")
    message = alerts.build_alert(transfer, "moi@example.com")

    assert message["Subject"] == "BridgeOps : « Export Bcc: pirate@example.com » n'a pas pu être envoyé"
    assert message["Bcc"] is None
    assert "Le serveur est éteint." in message.get_content()
    assert str(transfer.id) in message.get_content()
