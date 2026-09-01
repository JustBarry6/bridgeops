import uuid
from unittest.mock import patch


@patch("app.api.transfers.execute_transfer")
def test_create_transfer_dispatches_task(mock_execute_transfer, authenticated_client):
    response = authenticated_client.post(
        "/transfers",
        json={"source": "sample-files/test.txt", "destination": "transfers"},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "queued"
    mock_execute_transfer.delay.assert_called_once_with(body["id"])


def test_get_transfer_not_found_returns_404(authenticated_client):
    response = authenticated_client.get(f"/transfers/{uuid.uuid4()}")
    assert response.status_code == 404


@patch("app.api.transfers.execute_transfer")
def test_list_transfers_returns_created_transfer(mock_execute_transfer, authenticated_client):
    create_response = authenticated_client.post(
        "/transfers",
        json={"source": "sample-files/test.txt", "destination": "transfers"},
    )
    transfer_id = create_response.json()["id"]

    response = authenticated_client.get("/transfers")
    assert transfer_id in [t["id"] for t in response.json()]


def test_create_transfer_rejects_connection_not_owned(authenticated_client):
    fake_connection_id = uuid.uuid4()
    response = authenticated_client.post(
        "/transfers",
        json={
            "source": "sample-files/test.txt",
            "destination": "transfers",
            "destination_connection_id": str(fake_connection_id),
        },
    )
    assert response.status_code == 404


@patch("app.api.dashboard.list_azure_files", return_value=["demo-transfer_test.txt"])
@patch("app.api.transfers.execute_transfer")
def test_transfer_detail_shows_before_after_snapshot(
    mock_execute_transfer,
    _mock_azure_files,
    authenticated_client,
):
    authenticated_client.post(
        "/dashboard/login",
        data={"email": "pytest@example.com", "password": "testpassword123"},
    )

    create_response = authenticated_client.post(
        "/transfers",
        json={"source": "sample-files/test.txt", "destination": "transfers"},
    )
    transfer_id = create_response.json()["id"]

    response = authenticated_client.get(f"/dashboard/transfers/{transfer_id}")

    assert response.status_code == 200
    body = response.text
    assert "Source" in body
    assert "Destination" in body
    assert "test.txt" in body
    mock_execute_transfer.delay.assert_called_once_with(transfer_id)