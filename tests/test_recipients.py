import json

import pytest

from app.core.config import settings
from app.core.crypto import decrypt
from app.models.connection import Connection
from app.services import probe

SFTP_FORM = {
    "type": "sftp",
    "name": "Compta",
    "sftp_host": "sftp.example.com",
    "sftp_port": "22",
    "sftp_user": "moi",
    "sftp_pass": "secret",
    "default_path": "depot",
}


@pytest.fixture
def guest(client):
    client.post("/dashboard/guest")
    return client


@pytest.fixture
def sftp_probe(monkeypatch):
    calls = []

    def fake(remote_dir, filename, **server):
        calls.append({"remote_dir": remote_dir, **server})
        return True

    monkeypatch.setattr(probe, "probe_sftp", fake)
    return calls


def saved_connection(db_session) -> Connection:
    return db_session.query(Connection).filter(Connection.name == "Compta").one()


def test_connection_test_does_not_save_anything(guest, db_session, sftp_probe):
    response = guest.post("/dashboard/api/connections/test", data=SFTP_FORM)

    assert response.json()["ok"] is True
    assert sftp_probe[0]["host"] == "sftp.example.com"
    assert sftp_probe[0]["remote_dir"] == "depot"
    assert db_session.query(Connection).filter(Connection.name == "Compta").count() == 0


def test_azure_connection_is_really_tried(guest):
    form = {
        "type": "azure_blob",
        "name": "Cloud",
        "azure_conn_string": settings.azure_storage_connection_string,
        "default_path": "pytest-probe",
    }
    assert guest.post("/dashboard/api/connections/test", data=form).json()["ok"] is True

    malformed = guest.post("/dashboard/api/connections/test", data=form | {"azure_conn_string": "bonjour"}).json()
    assert malformed == {"ok": False, "message": "Les informations de connexion de « Cloud » sont mal écrites."}


def test_edit_and_test_reuse_the_saved_password(guest, db_session, sftp_probe):
    guest.post("/dashboard/connections", data=SFTP_FORM)
    connection = saved_connection(db_session)
    changes = SFTP_FORM | {"sftp_host": "nouveau.example.com", "sftp_pass": ""}

    guest.post("/dashboard/api/connections/test", data=changes | {"connection_id": str(connection.id)})
    assert sftp_probe[0]["password"] == "secret"

    guest.post(f"/dashboard/connections/{connection.id}/edit", data=changes)
    db_session.refresh(connection)
    credentials = json.loads(decrypt(connection.encrypted_credentials))
    assert credentials["host"] == "nouveau.example.com"
    assert credentials["password"] == "secret"
    assert "secret" not in guest.get(f"/dashboard/connections/{connection.id}/edit").text


def test_cannot_test_with_someone_else_saved_password(guest, db_session, sftp_probe):
    guest.post("/dashboard/connections", data=SFTP_FORM)
    connection_id = str(saved_connection(db_session).id)
    guest.post("/dashboard/guest")

    response = guest.post(
        "/dashboard/api/connections/test", data=SFTP_FORM | {"sftp_pass": "", "connection_id": connection_id}
    )
    assert response.status_code == 404
    assert sftp_probe == []
