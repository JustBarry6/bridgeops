"""Exécution d'un transfert par le worker, et envoi rapide depuis le navigateur."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from paramiko import AuthenticationException

from app.core.config import Settings, settings
from app.core.paths import PathNotAllowedError, resolve_within
from app.models.transfer import Transfer, TransferStatus
from app.workers import tasks


def send(client, connection_id, filename="rapport.txt", content=b"bonjour"):
    return client.post(
        "/dashboard/api/send",
        data={"connection_id": str(connection_id)},
        files={"file": (filename, content)},
    )


@pytest.fixture
def sent(guest, demo, dispatched) -> uuid.UUID:
    return uuid.UUID(send(guest, demo["sftp"].id).json()["id"])


def test_demo_locations_are_added_only_once(guest, demo):
    guest.post(f"/dashboard/locations/{demo['sftp'].id}/delete")
    page = guest.get("/dashboard/locations").text
    assert "Serveur de démo" not in page
    assert "Cloud de démo" in page


def test_uploaded_file_is_stored_and_dispatched(guest, demo, db_session, dispatched):
    response = send(guest, demo["sftp"].id, filename="../../rapport.txt")

    assert response.status_code == 201
    transfer = db_session.get(Transfer, uuid.UUID(response.json()["id"]))
    assert transfer.name == "rapport.txt"
    assert Path(transfer.source).read_bytes() == b"bonjour"
    assert Path(transfer.source).is_relative_to(settings.uploads_dir)
    dispatched.assert_called_once_with(str(transfer.id))


def test_too_large_upload_is_rejected_and_removed(guest, demo, dispatched, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 0)
    assert send(guest, demo["sftp"].id).status_code == 413
    assert list(settings.uploads_dir.iterdir()) == []
    dispatched.assert_not_called()


def test_cannot_send_to_someone_else_location(guest, demo, dispatched):
    guest.post("/dashboard/guest")
    assert send(guest, demo["sftp"].id).status_code == 404


def test_arrived_file_is_verified_then_removed_from_bridgeops(sent, storage, run_worker):
    transfer = run_worker(sent)

    assert transfer.status == TransferStatus.COMPLETED, transfer.log
    assert transfer.verified_at is not None
    assert list(storage.files.values()) == [b"bonjour"]
    assert not Path(transfer.source).exists()


def test_corrupted_file_is_not_reported_as_arrived(sent, storage, run_worker):
    storage.corrupt = True
    transfer = run_worker(sent, retries=tasks.MAX_RETRIES)
    assert transfer.status == TransferStatus.FAILED
    assert transfer.verified_at is None
    assert "différent de l'original" in transfer.error_message


def test_unreadable_destination_is_reported_as_not_verified(sent, storage, run_worker):
    storage.read_error = PermissionError("write only")
    transfer = run_worker(sent)
    assert transfer.status == TransferStatus.COMPLETED
    assert transfer.verified_at is None


def test_unreachable_server_is_explained_then_retry_works(guest, sent, storage, run_worker, dispatched):
    storage.upload_error = ConnectionRefusedError("refused")
    transfer = run_worker(sent, retries=tasks.MAX_RETRIES)
    assert transfer.status == TransferStatus.FAILED
    assert "« Serveur de démo » ne répond pas" in transfer.error_message
    assert Path(transfer.source).exists()

    assert guest.post(f"/dashboard/api/transfers/{sent}/retry").status_code == 204
    assert dispatched.call_count == 2
    assert guest.post(f"/dashboard/api/transfers/{sent}/retry").status_code == 409


def test_wrong_password_fails_without_useless_retries(sent, storage, run_worker):
    storage.upload_error = AuthenticationException("denied")
    transfer = run_worker(sent)
    assert transfer.status == TransferStatus.FAILED
    assert "refusé les identifiants" in transfer.error_message


def test_remote_file_name_cannot_escape_the_temporary_folder(db_session, demo, guest_user, storage, run_worker):
    storage.files["depart", "../evil.txt"] = b"x"
    transfer = Transfer(
        source_connection_id=demo["sftp"].id, source="depart", file_pattern="*",
        destination_connection_id=demo["azure_blob"].id, destination="arrivee",
        owner_id=guest_user.id,
    )
    db_session.add(transfer)
    db_session.commit()

    assert run_worker(transfer.id).status == TransferStatus.FAILED
    assert ("arrivee", "../evil.txt") not in storage.files


def test_resolve_within(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "link").symlink_to(tmp_path)
    assert resolve_within(root, root / "a/b.txt") == (root / "a/b.txt").resolve()
    for path in ("/etc/passwd", root / "../x", root / "link/x", f"{root}-other/a"):
        with pytest.raises(PathNotAllowedError):
            resolve_within(root, path)


def test_missing_secrets_are_generated_once(tmp_path):
    options = {"data_dir": tmp_path / "secrets", "jwt_secret_key": "change-me", "fernet_key": ""}
    first, second = Settings(**options), Settings(**options)
    assert first.jwt_secret_key not in ("", "change-me")
    assert (first.jwt_secret_key, first.fernet_key) == (second.jwt_secret_key, second.fernet_key)


@pytest.fixture
def abandoned(sent, db_session, storage, run_worker) -> Transfer:
    """Un transfert dont le worker est mort il y a dix minutes."""
    transfer = db_session.get(Transfer, sent)
    transfer.status = TransferStatus.RUNNING
    transfer.heartbeat_at = datetime.now(UTC) - timedelta(minutes=10)
    db_session.commit()
    return transfer


def test_abandoned_transfer_is_requeued(abandoned, db_session, dispatched):
    dispatched.reset_mock()
    tasks.recover_stale_transfers()
    db_session.refresh(abandoned)
    assert abandoned.status == TransferStatus.QUEUED
    assert abandoned.recovery_count == 1
    dispatched.assert_any_call(str(abandoned.id))


def test_transfer_with_recent_heartbeat_is_left_alone(abandoned, db_session):
    abandoned.heartbeat_at = datetime.now(UTC)
    db_session.commit()
    tasks.recover_stale_transfers()
    db_session.refresh(abandoned)
    assert abandoned.status == TransferStatus.RUNNING


def test_transfer_fails_after_too_many_recoveries(abandoned, db_session):
    abandoned.recovery_count = tasks.MAX_RECOVERIES
    db_session.commit()
    tasks.recover_stale_transfers()
    db_session.refresh(abandoned)
    assert abandoned.status == TransferStatus.FAILED


def test_transfer_that_never_reached_the_queue_is_queued(sent, db_session, storage, run_worker, dispatched):
    transfer = db_session.get(Transfer, sent)
    transfer.celery_task_id = None
    transfer.created_at = datetime.now(UTC) - timedelta(minutes=10)
    db_session.commit()
    dispatched.reset_mock()
    tasks.recover_stale_transfers()
    dispatched.assert_any_call(str(sent))
