import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch


@patch("app.services.transfers.execute_transfer")
def test_create_transfer_dispatches_task(mock_execute_transfer, authenticated_client):
    mock_execute_transfer.delay.return_value.id = "fake-task-id"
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


@patch("app.services.transfers.execute_transfer")
def test_list_transfers_returns_created_transfer(mock_execute_transfer, authenticated_client):
    mock_execute_transfer.delay.return_value.id = "fake-task-id"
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
@patch("app.services.transfers.execute_transfer")
def test_transfer_detail_shows_before_after_snapshot(
    mock_execute_transfer,
    _mock_azure_files,
    authenticated_client,
):
    mock_execute_transfer.delay.return_value.id = "fake-task-id"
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


@patch("app.services.transfers.execute_transfer")
def test_create_transfer_with_future_schedule_is_scheduled(mock_execute_transfer, authenticated_client):
    mock_execute_transfer.apply_async.return_value.id = "fake-task-id"
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    response = authenticated_client.post(
        "/transfers",
        json={"source": "sample-files/test.txt", "destination": "transfers", "scheduled_at": future},
    )
    assert response.status_code == 201
    assert response.json()["status"] == "scheduled"
    mock_execute_transfer.apply_async.assert_called_once()


def test_create_transfer_with_past_schedule_rejected(authenticated_client):
    past = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    response = authenticated_client.post(
        "/transfers",
        json={"source": "sample-files/test.txt", "destination": "transfers", "scheduled_at": past},
    )
    assert response.status_code == 422


@patch("app.services.transfers.execute_transfer")
def test_cancel_scheduled_transfer(mock_execute_transfer, authenticated_client):
    mock_execute_transfer.apply_async.return_value.id = "fake-task-id"
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    create_response = authenticated_client.post(
        "/transfers",
        json={"source": "sample-files/test.txt", "destination": "transfers", "scheduled_at": future},
    )
    transfer_id = create_response.json()["id"]

    with patch("app.api.transfers.celery_app") as mock_celery_app:
        cancel_response = authenticated_client.post(f"/transfers/{transfer_id}/cancel")
        assert cancel_response.status_code == 200
        assert cancel_response.json()["status"] == "cancelled"
        mock_celery_app.control.revoke.assert_called_once_with("fake-task-id")

        second_cancel = authenticated_client.post(f"/transfers/{transfer_id}/cancel")
        assert second_cancel.status_code == 409