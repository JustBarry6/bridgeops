import logging
import posixpath
import shutil
import uuid
from datetime import UTC
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from fastapi import HTTPException
from kombu.exceptions import OperationalError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.paths import PathNotAllowedError, resolve_local_source
from app.models.connection import Connection, ConnectionType
from app.models.transfer import Transfer, TransferStatus
from app.models.user import User
from app.schemas.transfer import TransferCreate
from app.services.connections import get_owned_connection
from app.workers.tasks import execute_transfer

logger = logging.getLogger(__name__)

DEFAULT_AZURE_CONTAINER = "bridgeops"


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

    dispatch(db, transfer)
    return transfer


def dispatch(db: Session, transfer: Transfer) -> None:
    try:
        if transfer.status == TransferStatus.SCHEDULED:
            async_result = execute_transfer.apply_async(
                args=[str(transfer.id)], eta=_normalize_utc(transfer.scheduled_at)
            )
        else:
            async_result = execute_transfer.delay(str(transfer.id))
    except OperationalError as exc:
        # Sans cela, l'envoi resterait « en file » sans que personne ne le traite.
        logger.exception("Could not queue transfer %s", transfer.id)
        transfer.status = TransferStatus.FAILED
        transfer.error_message = "La file d'attente de BridgeOps ne répond pas."
        transfer.log += f"Could not queue: {exc}\n"
    else:
        transfer.celery_task_id = async_result.id
    db.commit()
    db.refresh(transfer)


def recipient_destination(recipient: Connection) -> str:
    """Dossier SFTP ou conteneur Azure où ranger les fichiers de ce destinataire."""
    if recipient.type == ConnectionType.SFTP:
        return recipient.default_path or ""
    return recipient.default_path or DEFAULT_AZURE_CONTAINER


def _safe_filename(filename: str | None) -> str:
    name = PurePosixPath((filename or "").replace("\\", "/")).name.replace("\0", "")
    if name in ("", ".", "..") or len(name.encode()) > 200:
        raise HTTPException(422, "Le nom de ce fichier n'est pas accepté.")
    return name


def _save_upload(file: BinaryIO, path: Path) -> int:
    limit = settings.max_upload_mb * 1024 * 1024
    size = 0
    path.parent.mkdir(parents=True)
    try:
        with open(path, "wb") as target:
            while chunk := file.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"Ce fichier dépasse {settings.max_upload_mb} Mo.")
                target.write(chunk)
    except BaseException:
        shutil.rmtree(path.parent, ignore_errors=True)
        raise
    return size


def send_uploaded_file(
    db: Session, user: User, connection_id: uuid.UUID, filename: str | None, file: BinaryIO
) -> Transfer:
    """Envoie un fichier déposé dans le navigateur vers un destinataire enregistré."""
    recipient = get_owned_connection(db, connection_id, user.id)
    if recipient is None:
        raise HTTPException(404, "Ce destinataire n'existe plus.")

    name = _safe_filename(filename)
    destination = recipient_destination(recipient)
    if recipient.type == ConnectionType.SFTP:
        destination = posixpath.join(destination, name)

    transfer_id = uuid.uuid4()
    path = settings.uploads_dir / str(transfer_id) / name
    transfer = Transfer(
        id=transfer_id,
        name=name,
        source=str(path),
        is_upload=True,
        file_size=_save_upload(file, path),
        destination=destination,
        destination_connection_id=recipient.id,
        owner_id=user.id,
        status=TransferStatus.QUEUED,
    )
    db.add(transfer)
    db.commit()
    dispatch(db, transfer)
    return transfer


def retry_transfer(db: Session, transfer_id: uuid.UUID, user: User) -> Transfer:
    transfer = (
        db.query(Transfer)
        .filter(Transfer.id == transfer_id, Transfer.owner_id == user.id)
        .with_for_update()
        .first()
    )
    if transfer is None:
        raise HTTPException(404, "Transfer not found")
    if transfer.status != TransferStatus.FAILED:
        raise HTTPException(409, "Seul un envoi échoué peut être relancé.")

    transfer.status = TransferStatus.QUEUED
    transfer.error_message = None
    transfer.sent_at = None
    transfer.recovery_count = 0
    transfer.log += "Retry requested by user\n"
    db.commit()
    dispatch(db, transfer)
    return transfer
