import json

import pytest

from app.connectors.sftp import SftpServer
from app.core.config import settings
from app.core.crypto import decrypt
from app.models.connection import Connection

FORM = {
    "type": "sftp",
    "name": "Compta",
    "sftp_host": "sftp.example.com",
    "sftp_port": "22",
    "sftp_user": "moi",
    "sftp_pass": "secret",
    "default_path": "depot",
}


@pytest.fixture
def probed(monkeypatch) -> list[dict]:
    servers = []

    def probe(self, folder, name):
        servers.append(vars(self) | {"folder": folder})
        return True

    monkeypatch.setattr(SftpServer, "probe", probe)
    return servers


def saved(db_session) -> Connection:
    return db_session.query(Connection).filter(Connection.name == "Compta").one()


def test_testing_a_location_does_not_save_it(guest, db_session, probed):
    assert guest.post("/dashboard/locations/test", data=FORM).json()["ok"] is True
    assert probed[0]["host"] == "sftp.example.com"
    assert probed[0]["folder"] == "depot"
    assert db_session.query(Connection).filter(Connection.name == "Compta").count() == 0


def test_azure_connection_is_really_tried(guest, monkeypatch):
    monkeypatch.setattr(settings, "allow_private_hosts", True)
    form = {
        "type": "azure_blob",
        "name": "Cloud",
        "azure_conn_string": settings.demo_azure_connection_string,
        "default_path": "pytest-probe",
    }
    assert guest.post("/dashboard/locations/test", data=form).json()["ok"] is True
    malformed = guest.post("/dashboard/locations/test", data=form | {"azure_conn_string": "bonjour"}).json()
    assert malformed == {"ok": False, "message": "Les informations de connexion de « Cloud » sont mal écrites."}


def test_edit_and_test_reuse_the_saved_password(guest, db_session, probed):
    guest.post("/dashboard/locations", data=FORM)
    location = saved(db_session)
    changes = FORM | {"sftp_host": "nouveau.example.com", "sftp_pass": ""}

    guest.post("/dashboard/locations/test", data=changes | {"connection_id": str(location.id)})
    assert probed[0]["password"] == "secret"

    assert guest.post(f"/dashboard/locations/{location.id}", data=changes).status_code == 204
    db_session.refresh(location)
    credentials = json.loads(decrypt(location.encrypted_credentials))
    assert credentials["host"] == "nouveau.example.com"
    assert credentials["password"] == "secret"
    assert "secret" not in guest.get(f"/dashboard/locations/{location.id}").text


def test_someone_else_location_is_not_reachable(guest, db_session, probed):
    guest.post("/dashboard/locations", data=FORM)
    location_id = saved(db_session).id
    guest.post("/dashboard/guest")

    form = FORM | {"sftp_pass": "", "connection_id": str(location_id)}
    assert guest.post("/dashboard/locations/test", data=form).status_code == 404
    assert guest.get(f"/dashboard/locations/{location_id}").status_code == 404
    assert probed == []


def test_private_addresses_are_refused(guest, authenticated_client, db_session):
    message = "L'adresse de « Compta » n'est pas autorisée. Seuls les serveurs publics et les comptes Azure le sont."
    guest.post("/dashboard/locations", data=FORM)
    location = saved(db_session)
    azure = {"type": "azure_blob", "name": "Compta", "azure_conn_string": settings.demo_azure_connection_string}
    for form in (FORM | {"sftp_host": "192.168.1.10"}, FORM | {"sftp_host": "localhost"}, azure):
        assert guest.post("/dashboard/locations/test", data=form).json() == {"ok": False, "message": message}
        added = guest.post("/dashboard/locations", data=form)
        assert (added.status_code, added.json()["detail"]) == (422, message)

    edited = guest.post(f"/dashboard/locations/{location.id}", data=FORM | {"sftp_host": "127.0.0.1"})
    assert (edited.status_code, edited.json()["detail"]) == (422, message)
    by_api = authenticated_client.post("/connections", json={
        "name": "Compta",
        "type": "sftp",
        "credentials": {"host": "10.0.0.1", "port": "22", "username": "moi", "password": "secret"},
    })
    assert (by_api.status_code, by_api.json()["detail"]) == (422, message)
    assert saved(db_session).id == location.id


def test_saved_identity_is_expected_until_the_server_changes(guest, db_session, probed):
    guest.post("/dashboard/locations", data=FORM)
    location = saved(db_session)
    location.host_key = "ssh-ed25519 AAAA"
    db_session.commit()
    same = FORM | {"sftp_pass": "", "connection_id": str(location.id)}

    for changes in ({}, {"accept_new_key": "true"}, {"sftp_host": "nouveau.example.com"}):
        guest.post("/dashboard/locations/test", data=same | changes)
    assert [server["host_key"] for server in probed] == ["ssh-ed25519 AAAA", None, None]

    guest.post(f"/dashboard/locations/{location.id}", data=same)
    db_session.refresh(location)
    assert location.host_key == "ssh-ed25519 AAAA"
    assert "SHA256:" in guest.get(f"/dashboard/locations/{location.id}").text

    guest.post(f"/dashboard/locations/{location.id}", data=same | {"accept_new_key": "true"})
    db_session.refresh(location)
    assert location.host_key is None
