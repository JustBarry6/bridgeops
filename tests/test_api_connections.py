from unittest.mock import patch


def test_delete_connection_in_use_is_blocked(authenticated_client):
    connection_response = authenticated_client.post(
        "/connections",
        json={
            "name": "in-use-sftp",
            "type": "sftp",
            "credentials": {"host": "sftp-test", "port": "22", "username": "testuser", "password": "testpass"},
        },
    )
    connection_id = connection_response.json()["id"]

    with patch("app.services.transfers.execute_transfer") as mock_execute_transfer:
        mock_execute_transfer.delay.return_value.id = "fake-task-id"
        authenticated_client.post(
            "/transfers",
            json={
                "source": "sample-files/test.txt",
                "destination": "upload/test.txt",
                "destination_connection_id": connection_id,
            },
        )

    response = authenticated_client.delete(f"/connections/{connection_id}")
    assert response.status_code == 409


def test_create_connection_encrypts_credentials(authenticated_client, db_session):
    response = authenticated_client.post(
        "/connections",
        json={
            "name": "test-sftp",
            "type": "sftp",
            "credentials": {
                "host": "sftp-test", "port": "22",
                "username": "testuser", "password": "testpass",
            },
        },
    )
    assert response.status_code == 201
    body = response.json()
    assert "credentials" not in body
    assert "encrypted_credentials" not in body

    from app.models.connection import Connection
    connection = db_session.query(Connection).filter(Connection.id == body["id"]).first()
    assert "testpass" not in connection.encrypted_credentials


def test_create_connection_missing_fields_returns_422(authenticated_client):
    response = authenticated_client.post(
        "/connections",
        json={"name": "bad-sftp", "type": "sftp", "credentials": {"host": "x"}},
    )
    assert response.status_code == 422


def test_list_connections_never_exposes_credentials(authenticated_client):
    authenticated_client.post(
        "/connections",
        json={
            "name": "test-blob",
            "type": "azure_blob",
            "credentials": {"connection_string": "UseDevelopmentStorage=true"},
        },
    )
    response = authenticated_client.get("/connections")
    assert response.status_code == 200
    for connection in response.json():
        assert "credentials" not in connection
        assert "encrypted_credentials" not in connection