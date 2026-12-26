import uuid

import pytest


@pytest.fixture
def payload(authenticated_client) -> dict:
    connection = authenticated_client.post("/connections", json={
        "name": "Stock",
        "type": "sftp",
        "credentials": {"host": "sftp.example.com", "port": "22", "username": "moi", "password": "secret"},
    }).json()
    return {
        "source_connection_id": connection["id"],
        "source": "depart",
        "file_pattern": "*.csv",
        "destination_connection_id": connection["id"],
        "destination": "arrivee",
    }


def test_create_transfer_dispatches_task(authenticated_client, payload, dispatched):
    response = authenticated_client.post("/transfers", json=payload)

    assert response.status_code == 201
    assert response.json()["status"] == "queued"
    dispatched.assert_called_once_with(response.json()["id"])
    assert response.json()["id"] in [t["id"] for t in authenticated_client.get("/transfers").json()]


def test_get_transfer_not_found_returns_404(authenticated_client):
    assert authenticated_client.get(f"/transfers/{uuid.uuid4()}").status_code == 404


@pytest.mark.parametrize("field", ["source_connection_id", "destination_connection_id"])
def test_create_transfer_rejects_connection_not_owned(authenticated_client, payload, dispatched, field):
    response = authenticated_client.post("/transfers", json=payload | {field: str(uuid.uuid4())})
    assert response.status_code == 404
    dispatched.assert_not_called()


def test_a_server_file_cannot_be_used_as_source(authenticated_client, payload, dispatched):
    """Un transfert part toujours d'un emplacement enregistré, jamais du disque de BridgeOps."""
    del payload["source_connection_id"]
    response = authenticated_client.post("/transfers", json=payload | {"source": "/etc/passwd"})
    assert response.status_code == 422


def test_queued_transfer_can_be_cancelled_once(authenticated_client, payload, dispatched):
    transfer_id = authenticated_client.post("/transfers", json=payload).json()["id"]
    assert authenticated_client.post(f"/transfers/{transfer_id}/cancel").json()["status"] == "cancelled"
    assert authenticated_client.post(f"/transfers/{transfer_id}/cancel").status_code == 409
