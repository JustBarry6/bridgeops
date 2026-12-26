import uuid
from datetime import UTC, datetime, time, timedelta
from unittest.mock import patch

import pytest

from app.models.flow import Flow, FlowDays
from app.models.transfer import Transfer, TransferStatus
from app.services.board import day_board
from app.services.flows import alert_late_runs, look_again_for_files, start_due_flows
from app.services.runs import next_occurrence
from app.workers import alerts
from app.workers.alerts import build_alert


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("after", "days", "expected"),
    [
        # Plus tôt le même jour, puis pile à l'heure : le suivant est le lendemain.
        ("2026-12-21T06:00", FlowDays.EVERY_DAY, "2026-12-21T07:00"),
        ("2026-12-21T07:00", FlowDays.EVERY_DAY, "2026-12-22T07:00"),
        # Vendredi soir : lundi matin en semaine, samedi sinon.
        ("2026-12-18T20:00", FlowDays.WEEKDAYS, "2026-12-21T07:00"),
        ("2026-12-18T20:00", FlowDays.EVERY_DAY, "2026-12-19T07:00"),
        # Passage à l'heure d'été le 29 mars 2026 : toujours 8 h à Paris, donc 6 h UTC.
        ("2026-03-28T12:00", FlowDays.EVERY_DAY, "2026-03-29T06:00"),
    ],
)
def test_next_occurrence_keeps_local_time(after, days, expected):
    assert next_occurrence(utc(after), time(8), "Europe/Paris", days) == utc(expected)


@pytest.fixture
def create(guest, places, db_session, dispatched):
    def create(name: str, expect: int = 204, flow_id=None, **changes) -> Flow:
        form = {
            "name": name,
            "source_connection_id": places["sftp"].id,
            "source_folder": "depart",
            "file_pattern": "*.csv",
            "destination_connection_id": places["azure_blob"].id,
            "destination_folder": name.lower(),
            "trigger": "time",
            "time_of_day": "08:00",
            "days": "every_day",
            "timezone": "Europe/Paris",
        } | changes
        url = f"/dashboard/flows/{flow_id}" if flow_id else "/dashboard/flows"
        assert guest.post(url, data=form).status_code == expect
        return db_session.query(Flow).filter(Flow.name == name).first()

    return create


def runs(db_session, flow) -> list[Transfer]:
    db_session.expire_all()
    return db_session.query(Transfer).filter(Transfer.flow_id == flow.id).order_by(Transfer.created_at).all()


def make_due(db_session, flow, ago: timedelta) -> None:
    flow.next_run_at = datetime.now(UTC) - ago
    db_session.commit()
    start_due_flows(db_session)


def states(db_session, user) -> dict[str, str]:
    return {row.flow.name: row.state.value for row in day_board(db_session, user, "Europe/Paris")}


def test_due_flow_runs_once_even_after_a_long_stop(create, db_session):
    flow = create("A")
    make_due(db_session, flow, timedelta(days=3))
    start_due_flows(db_session)

    assert len(runs(db_session, flow)) == 1
    assert flow.next_run_at > datetime.now(UTC).replace(tzinfo=None)


def test_next_flow_starts_only_when_the_previous_one_arrived(create, db_session, guest_user, storage, run_worker):
    first = create("A", deadline="23:59")
    second = create("B", trigger="after", after_flow_id=first.id)
    third = create("C", trigger="after", after_flow_id=second.id)
    storage.files["depart", "x.csv"] = b"1"
    make_due(db_session, first, timedelta(seconds=1))
    first_run = runs(db_session, first)[0]

    storage.upload_error = ConnectionRefusedError("down")
    run_worker(first_run.id, retries=3)
    assert runs(db_session, second) == []
    assert states(db_session, guest_user) == {"A": "failed", "B": "blocked", "C": "blocked"}

    storage.upload_error = None
    first_run.status = TransferStatus.QUEUED
    db_session.commit()
    run_worker(first_run.id)
    second_run = runs(db_session, second)[0]
    assert second_run.parent_run_id == first_run.id
    assert second_run.planned_at == first_run.planned_at
    assert states(db_session, guest_user) == {"A": "arrived", "B": "running", "C": "after"}

    run_worker(second_run.id)
    run_worker(runs(db_session, third)[0].id)
    assert set(states(db_session, guest_user).values()) == {"arrived"}

    # Un nouveau passage en échec : les arrivées précédentes ne comptent plus.
    make_due(db_session, first, timedelta(seconds=1))
    storage.upload_error = ConnectionRefusedError("down")
    run_worker(runs(db_session, first)[-1].id, retries=3)
    assert states(db_session, guest_user) == {"A": "failed", "B": "blocked", "C": "blocked"}


def test_paused_flow_does_not_run_nor_follow(create, guest, db_session, storage, run_worker):
    first = create("A")
    second = create("B", trigger="after", after_flow_id=first.id)
    guest.post(f"/dashboard/flows/{second.id}/pause")
    storage.files["depart", "x.csv"] = b"1"
    make_due(db_session, first, timedelta(seconds=1))
    run_worker(runs(db_session, first)[0].id)
    assert runs(db_session, second) == []

    guest.post(f"/dashboard/flows/{first.id}/pause")
    make_due(db_session, first, timedelta(seconds=1))
    assert len(runs(db_session, first)) == 1

    guest.post(f"/dashboard/flows/{first.id}/resume")
    db_session.refresh(first)
    assert first.next_run_at > datetime.now(UTC).replace(tzinfo=None)


def test_missing_file_is_awaited_until_the_deadline(create, db_session, guest_user, storage, run_worker, dispatched):
    flow = create("A", deadline="23:59")
    make_due(db_session, flow, timedelta(seconds=1))
    run = runs(db_session, flow)[0]
    run.deadline_at = datetime.now(UTC) + timedelta(hours=1)
    db_session.commit()

    for _ in range(3):
        assert run_worker(run.id).status == TransferStatus.WAITING
        run.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        db_session.commit()
        look_again_for_files(db_session)
        assert run.status == TransferStatus.QUEUED
    assert run.log.count("Waiting for a file") == 1

    storage.files["depart", "x.csv"] = b"1"
    assert run_worker(run.id).status == TransferStatus.COMPLETED


def test_file_still_missing_after_the_deadline_is_a_failure(create, db_session, storage, run_worker):
    flow = create("A", deadline="23:59")
    make_due(db_session, flow, timedelta(seconds=1))
    run = runs(db_session, flow)[0]
    run.deadline_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()

    with patch.object(alerts.settings, "smtp_host", "smtp.example.com"), patch.object(alerts.send_alert, "delay") as alert:
        run = run_worker(run.id)
    assert run.status == TransferStatus.FAILED
    assert "Pas de fichier" in run.error_message
    alert.assert_called_once_with(str(run.id), "failed")


def test_late_run_is_shown_and_alerts_once(create, db_session, guest_user):
    flow = create("A", deadline="23:59")
    make_due(db_session, flow, timedelta(seconds=1))
    run = runs(db_session, flow)[0]
    run.deadline_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()

    with patch.object(alerts.settings, "smtp_host", "smtp.example.com"), patch.object(alerts.send_alert, "delay") as alert:
        alert_late_runs(db_session)
        alert_late_runs(db_session)
    alert.assert_called_once_with(str(run.id), "late")
    assert states(db_session, guest_user) == {"A": "late"}


def test_manual_run_waits_for_its_file_and_is_never_late(create, guest, db_session, guest_user, storage, run_worker):
    flow = create("A")
    guest.post(f"/dashboard/flows/{flow.id}/run")
    run = runs(db_session, flow)[0]
    assert run_worker(run.id).status == TransferStatus.WAITING

    run.status = TransferStatus.QUEUED
    run.deadline_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()
    with patch.object(alerts.settings, "smtp_host", "smtp.example.com"), patch.object(alerts.send_alert, "delay") as alert:
        alert_late_runs(db_session)
    alert.assert_not_called()
    assert states(db_session, guest_user) == {"A": "running"}


def test_retry_leaves_time_to_send_the_missing_file(create, guest, db_session, storage, run_worker):
    flow = create("A")
    make_due(db_session, flow, timedelta(seconds=1))
    run = run_worker(runs(db_session, flow)[0].id)
    assert run.error_message == "Pas de fichier « *.csv » dans « Lieu sftp »."

    guest.post(f"/dashboard/api/transfers/{run.id}/retry")
    assert run_worker(run.id).status == TransferStatus.WAITING


def test_flows_cannot_wait_for_each_other(create, guest, db_session):
    first = create("A")
    second = create("B", trigger="after", after_flow_id=first.id)
    create("A", expect=422, flow_id=first.id, trigger="after", after_flow_id=second.id)
    create("A", expect=422, flow_id=first.id, trigger="after", after_flow_id=first.id)
    assert guest.post(f"/dashboard/flows/{first.id}/delete").status_code == 409


@pytest.mark.parametrize(
    "changes",
    [
        {"timezone": "Mars/Base"},
        {"timezone": "../etc"},
        {"time_of_day": ""},
        {"trigger": "after"},
    ],
)
def test_invalid_flow_is_rejected(create, changes):
    assert create("A", expect=422, **changes) is None


def test_source_and_destination_must_differ(create, places):
    create("A", expect=422, destination_connection_id=places["sftp"].id, destination_folder="depart/")


def test_flow_belongs_to_its_owner(create, guest):
    flow = create("A")
    guest.post("/dashboard/guest")
    assert guest.get(f"/dashboard/flows/{flow.id}").status_code == 404
    for action in ("run", "pause", "delete"):
        assert guest.post(f"/dashboard/flows/{flow.id}/{action}").status_code == 404


def test_deleting_a_flow_keeps_its_history(create, guest, db_session):
    flow = create("A")
    guest.post(f"/dashboard/flows/{flow.id}/run")
    run = runs(db_session, flow)[0]
    assert guest.post(f"/dashboard/flows/{flow.id}/delete").status_code == 204
    db_session.expire_all()
    assert db_session.get(Transfer, run.id).flow_id is None


def test_alert_content():
    run = Transfer(id=uuid.uuid4(), name="Export\nBcc: pirate@example.com", error_message="Le serveur est éteint.")
    message = build_alert(run, "failed", "moi@example.com", "Europe/Paris", ["Stock", "Rapport"])
    assert message["Subject"] == "BridgeOps : « Export Bcc: pirate@example.com » n'est pas arrivé"
    assert message["Bcc"] is None
    assert b"Subject: BridgeOps : =?utf-8?" in message.as_bytes()
    assert b"\n " not in message.as_bytes().split(b"\n\n")[0]
    assert message.as_bytes().isascii()
    assert "Le serveur est éteint." in message.get_content()
    assert "En attente à cause de lui : Stock, Rapport." in message.get_content()

    run.deadline_at = datetime(2026, 12, 21, 7, 0)
    assert "avant 08:00" in build_alert(run, "late", "moi@example.com", "Europe/Paris", []).get_content()
