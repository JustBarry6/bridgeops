from datetime import UTC

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.paths import PathNotAllowedError, resolve_local_source
from app.models.transfer import Transfer, TransferStatus
from app.models.user import User
from app.schemas.transfer import TransferCreate
from app.services.connections import get_owned_connection
from app.workers.tasks import execute_transfer


def _normalize_utc(value):
    if value is None:
        return None
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def create_transfer_for_user(db: Session, current_user: User, payload: TransferCreate) -> Transfer:
    if payload.source_connection_id and not get_owned_connection(
        db, payload.source_connection_id, current_user.id
    ):
        raise HTTPException(404, "Source connection not found")
    if payload.destination_connection_id and not get_owned_connection(
        db, payload.destination_connection_id, current_user.id
    ):
        raise HTTPException(404, "Destination connection not found")

    if not payload.source_connection_id:
        try:
            resolve_local_source(payload.source)
        except PathNotAllowedError as exc:
            raise HTTPException(422, "Local source must be inside the allowed directory") from exc

    normalized_name = payload.name.strip() if payload.name else None
    normalized_file_pattern = payload.file_pattern.strip() if payload.file_pattern else None
    scheduled_at = _normalize_utc(payload.scheduled_at)
    initial_status = TransferStatus.SCHEDULED if scheduled_at else TransferStatus.QUEUED

    transfer = Transfer(
        name=normalized_name,
        source=payload.source,
        file_pattern=normalized_file_pattern,
        destination=payload.destination,
        source_connection_id=payload.source_connection_id,
        destination_connection_id=payload.destination_connection_id,
        owner_id=current_user.id,
        status=initial_status,
        scheduled_at=scheduled_at,
    )
    db.add(transfer)
    db.commit()
    db.refresh(transfer)

    if scheduled_at:
        async_result = execute_transfer.apply_async(args=[str(transfer.id)], eta=scheduled_at)
    else:
        async_result = execute_transfer.delay(str(transfer.id))

    transfer.celery_task_id = async_result.id
    db.commit()
    db.refresh(transfer)

    return transfer