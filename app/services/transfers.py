import logging
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from fastapi import HTTPException
from kombu.exceptions import OperationalError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.paths import resolve_upload
from app.models.transfer import Transfer, TransferStatus
from app.models.user import User
from app.schemas.transfer import TransferCreate
from app.services.connections import default_folder, get_owned_connection
from app.services.runs import MANUAL_WAIT, as_utc
from app.workers.tasks import execute_transfer

logger = logging.getLogger(__name__)


def create_transfer_for_user(db: Session, current_user: User, payload: TransferCreate) -> Transfer:
    for connection_id in (payload.source_connection_id, payload.destination_connection_id):
        if get_owned_connection(db, connection_id, current_user.id) is None:
            raise HTTPException(404, "Connection not found")

    transfer = Transfer(**payload.model_dump(), owner_id=current_user.id, status=TransferStatus.QUEUED)
    db.add(transfer)
    db.commit()
    dispatch(db, transfer)
    return transfer


def dispatch(db: Session, transfer: Transfer) -> None:
    try:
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
    """Envoie un fichier déposé dans le navigateur vers un emplacement enregistré."""
    location = get_owned_connection(db, connection_id, user.id)
    if location is None:
        raise HTTPException(404, "Cet emplacement n'existe plus.")

    name = _safe_filename(filename)

    transfer_id = uuid.uuid4()
    path = settings.uploads_dir / str(transfer_id) / name
    transfer = Transfer(
        id=transfer_id,
        name=name,
        source=str(path),
        is_upload=True,
        file_size=_save_upload(file, path),
        destination=default_folder(location),
        destination_connection_id=location.id,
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

    if transfer.is_upload and not resolve_upload(transfer.source).is_file():
        raise HTTPException(409, "Le fichier n'est plus disponible. Dépose-le à nouveau.")

    transfer.status = TransferStatus.QUEUED
    transfer.error_message = None
    transfer.sent_at = None
    transfer.recovery_count = 0
    transfer.late_alerted_at = None
    if transfer.flow_id:
        wait_until = datetime.now(UTC) + MANUAL_WAIT
        if transfer.deadline_at is None or as_utc(transfer.deadline_at) < wait_until:
            transfer.deadline_at = wait_until
    transfer.log += "Retry requested by user\n"
    db.commit()
    dispatch(db, transfer)
    return transfer


def cancel_transfer(db: Session, transfer_id: uuid.UUID, user: User) -> Transfer:
    transfer = (
        db.query(Transfer)
        .filter(Transfer.id == transfer_id, Transfer.owner_id == user.id)
        .with_for_update()
        .first()
    )
    if transfer is None:
        raise HTTPException(404, "Transfer not found")
    # Un transfert en cours n'est pas interrompu : le fichier pourrait être à moitié écrit.
    if transfer.status not in {TransferStatus.QUEUED, TransferStatus.SCHEDULED, TransferStatus.WAITING}:
        raise HTTPException(409, "Cet envoi a déjà démarré ou est terminé.")

    transfer.status = TransferStatus.CANCELLED
    transfer.error_message = None
    transfer.log += "Cancelled by user\n"
    db.commit()
    return transfer
