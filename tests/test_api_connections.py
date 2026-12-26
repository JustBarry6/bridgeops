import json
import uuid

from app.core.crypto import decrypt
from app.models.connection import Connection

SFTP = {
    "name": "Compta",
    "type": "sftp",
    "credentials": {"host": "sftp.example.com", "port": "22", "username": "moi", "password": "secret"},
    "default_path": "depot",
}


def test_create_connection_encrypts_credentials(authenticated_client, db_session):
    response = authenticated_client.post("/connections", json=SFTP)

    assert response.status_code == 201
    connection = db_session.get(Connection, uuid.UUID(response.json()["id"]))
    assert "secret" not in connection.encrypted_credentials
    assert json.loads(decrypt(connection.encrypted_credentials)) == SFTP["credentials"]
    assert connection.default_path == "depot"


def test_create_connection_missing_fields_returns_422(authenticated_client):
    response = authenticated_client.post("/connections", json=SFTP | {"credentials": {"host": "x"}})
    assert response.status_code == 422


def test_list_connections_never_exposes_credentials(authenticated_client):
    authenticated_client.post("/connections", json=SFTP)
    response = authenticated_client.get("/connections")
    assert "Compta" in response.text
    assert "secret" not in response.text
    assert "credentials" not in response.text


def test_delete_connection_in_use_is_blocked(authenticated_client, dispatched):
    connection_id = authenticated_client.post("/connections", json=SFTP).json()["id"]
    authenticated_client.post("/transfers", json={
        "source_connection_id": connection_id,
        "source": "a",
        "destination_connection_id": connection_id,
        "destination": "b",
    })
    assert authenticated_client.delete(f"/connections/{connection_id}").status_code == 409
