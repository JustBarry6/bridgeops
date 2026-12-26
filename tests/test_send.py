import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from paramiko import AuthenticationException
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, settings
from app.models.connection import Connection
from app.models.transfer import Transfer, TransferStatus
from app.workers import tasks


@pytest.fixture
def guest(client):
    assert client.post("/dashboard/guest").status_code == 200
    return client


@pytest.fixture
def dispatched():
    with patch("app.services.transfers.execute_transfer") as task:
        task.delay.return_value.id = "fake-task-id"
        yield task.delay


def recipient(db_session, name="Serveur de démo") -> Connection:
    return (
        db_session.query(Connection)
        .filter(Connection.name == name)
        .order_by(Connection.created_at.desc())
        .first()
    )


def send(client, connection_id, filename="rapport.txt", content=b"bonjour"):
    return client.post(
        "/dashboard/api/send",
        data={"connection_id": str(connection_id)},
        files={"file": (filename, content)},
    )


def run_worker(db_session, monkeypatch, transfer_id, retries=0):
    monkeypatch.setattr(
        tasks,
        "SessionLocal",
        sessionmaker(bind=db_session.connection(), join_transaction_mode="create_savepoint"),
    )
    tasks.execute_transfer.push_request(retries=retries)
    try:
        tasks.execute_transfer.run(transfer_id)
    finally:
        tasks.execute_transfer.pop_request()
    db_session.expire_all()
    return db_session.get(Transfer, uuid.UUID(transfer_id))


def test_guest_gets_demo_recipients_only_once(guest, db_session):
    page = guest.get("/dashboard").text
    assert "Serveur de démo" in page
    assert "Cloud de démo" in page

    guest.post(f"/dashboard/connections/{recipient(db_session).id}/delete")
    assert "Serveur de démo" not in guest.get("/dashboard").text


def test_uploaded_file_is_stored_and_dispatched(guest, db_session, dispatched):
    response = send(guest, recipient(db_session).id, filename="../../rapport.txt")

    assert response.status_code == 201
    assert response.json()["name"] == "rapport.txt"
    transfer = db_session.get(Transfer, uuid.UUID(response.json()["id"]))
    assert Path(transfer.source).read_bytes() == b"bonjour"
    assert Path(transfer.source).is_relative_to(settings.uploads_dir)
    dispatched.assert_called_once_with(str(transfer.id))


def test_too_large_upload_is_rejected_and_removed(guest, db_session, dispatched, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 0)
    response = send(guest, recipient(db_session).id)

    assert response.status_code == 413
    assert list(settings.uploads_dir.iterdir()) == []
    dispatched.assert_not_called()


def test_cannot_send_to_someone_else_recipient(guest, db_session, dispatched):
    other_recipient = recipient(db_session).id
    guest.post("/dashboard/guest")

    assert send(guest, other_recipient).status_code == 404
    dispatched.assert_not_called()


def test_worker_verifies_then_deletes_upload(guest, db_session, dispatched, monkeypatch):
    transfer_id = send(guest, recipient(db_session, "Cloud de démo").id).json()["id"]
    transfer = run_worker(db_session, monkeypatch, transfer_id)

    assert transfer.status == TransferStatus.COMPLETED, transfer.log
    assert transfer.verified_at is not None
    assert not Path(transfer.source).exists()


def test_corrupted_file_is_not_reported_as_arrived(guest, db_session, dispatched, monkeypatch):
    transfer_id = send(guest, recipient(db_session, "Cloud de démo").id).json()["id"]
    monkeypatch.setattr(tasks, "azure_file_sha256", lambda *_: "autre")
    transfer = run_worker(db_session, monkeypatch, transfer_id, retries=tasks.MAX_RETRIES)

    assert transfer.status == TransferStatus.FAILED
    assert transfer.verified_at is None
    assert "différent de l'original" in transfer.error_message


def test_unreachable_server_is_explained_then_retry_works(guest, db_session, dispatched, monkeypatch):
    transfer_id = send(guest, recipient(db_session).id).json()["id"]

    def refuse(**_):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(tasks, "upload_to_sftp", refuse)
    transfer = run_worker(db_session, monkeypatch, transfer_id, retries=tasks.MAX_RETRIES)
    assert transfer.status == TransferStatus.FAILED
    assert "« Serveur de démo » ne répond pas" in transfer.error_message
    assert Path(transfer.source).exists()

    response = guest.post(f"/dashboard/api/transfers/{transfer_id}/retry")
    assert response.json()["status"] == "queued"
    assert dispatched.call_count == 2
    assert guest.post(f"/dashboard/api/transfers/{transfer_id}/retry").status_code == 409


def test_wrong_password_fails_without_useless_retries(guest, db_session, dispatched, monkeypatch):
    transfer_id = send(guest, recipient(db_session).id).json()["id"]

    def reject(**_):
        raise AuthenticationException("denied")

    monkeypatch.setattr(tasks, "upload_to_sftp", reject)
    transfer = run_worker(db_session, monkeypatch, transfer_id)
    assert transfer.status == TransferStatus.FAILED
    assert "refusé les identifiants" in transfer.error_message


def test_missing_secrets_are_generated_once(tmp_path):
    options = {"data_dir": tmp_path / "secrets", "jwt_secret_key": "change-me", "fernet_key": ""}
    first, second = Settings(**options), Settings(**options)

    assert first.jwt_secret_key not in ("", "change-me")
    assert (first.jwt_secret_key, first.fernet_key) == (second.jwt_secret_key, second.fernet_key)
