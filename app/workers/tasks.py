import fnmatch
import hashlib
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from celery.utils.log import get_task_logger
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.connectors.location import Location, open_location
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.paths import resolve_upload, resolve_within
from app.models.connection import Connection
from app.models.transfer import Transfer, TransferStatus
from app.services.runs import as_utc, start_following_flows
from app.workers.alerts import send_failure_alert
from app.workers.celery_app import celery_app
from app.workers.errors import (
    IntegrityMismatchError,
    NoMatchingFileError,
    Stage,
    explain,
)
from app.workers.heartbeat import transfer_heartbeat

logger = get_task_logger(__name__)

MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 5
MAX_RECOVERIES = 3


def _collect_files(transfer: Transfer, source: Location | None, tmpdir: str) -> list[tuple[str, str]]:
    """Rapatrie les fichiers à envoyer. Renvoie des couples (chemin local, nom)."""
    if transfer.is_upload:
        path = resolve_upload(transfer.source)
        if not path.is_file():
            raise FileNotFoundError(f"Uploaded file not found: {path.name}")
        return [(str(path), path.name)]
    if source is None:
        raise FileNotFoundError("This transfer has no source location")

    names = [name for name in source.list_files(transfer.source) if fnmatch.fnmatch(name, transfer.file_pattern)]
    if not names:
        raise NoMatchingFileError(transfer.file_pattern)

    files = []
    for name in sorted(names):
        # Le nom vient d'un serveur distant : « ../x » ne doit pas sortir de tmpdir.
        local_path = resolve_within(tmpdir, Path(tmpdir) / name)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        source.download(transfer.source, name, str(local_path))
        files.append((str(local_path), name))
    return files


def _arrived_intact(files: list[tuple[str, str]], transfer: Transfer, destination: Location) -> bool:
    """Compare chaque fichier relu à destination avec l'original. Renvoie False si
    le serveur accepte les dépôts mais interdit la relecture."""
    for local_path, name in files:
        try:
            remote_hash = destination.sha256(transfer.destination, name)
        except PermissionError:
            return False
        with open(local_path, "rb") as local:
            if remote_hash != hashlib.file_digest(local, "sha256").hexdigest():
                raise IntegrityMismatchError(f"Checksum mismatch for {name}")
    return True


def _get_connection(db: Session, connection_id: uuid.UUID | None) -> Connection | None:
    return db.get(Connection, connection_id) if connection_id else None


def _delete_upload(transfer: Transfer) -> None:
    path = resolve_upload(transfer.source)
    path.unlink(missing_ok=True)
    path.parent.rmdir()


def _wait_for_file(db: Session, transfer: Transfer, attempt: int) -> None:
    """Le fichier n'est pas encore là, mais l'heure limite n'est pas passée :
    le planificateur relancera ce transfert un peu plus tard."""
    transfer.status = TransferStatus.WAITING
    transfer.next_attempt_at = datetime.now(UTC) + timedelta(seconds=settings.file_check_interval_seconds)
    # Une seule ligne de journal, même après des centaines de vérifications.
    transfer.log = transfer.log.removesuffix(f"Attempt {attempt} started\n")
    line = f"Waiting for a file matching {transfer.file_pattern!r}\n"
    if line not in transfer.log:
        transfer.log += line
    db.commit()


@celery_app.task(name="execute_transfer", bind=True, max_retries=MAX_RETRIES)
def execute_transfer(self, transfer_id: str):
    db = SessionLocal()
    attempt = self.request.retries + 1
    stage = Stage.PREPARATION
    server_name = "BridgeOps"
    transfer = None

    try:
        transfer = (
            db.query(Transfer)
            .filter(Transfer.id == uuid.UUID(transfer_id))
            .with_for_update()
            .first()
        )
        if not transfer:
            return

        if transfer.status not in {TransferStatus.QUEUED, TransferStatus.SCHEDULED}:
            logger.info("Skipping transfer %s because it is already %s", transfer.id, transfer.status.value)
            return

        transfer.retry_count = self.request.retries
        transfer.status = TransferStatus.RUNNING
        transfer.heartbeat_at = datetime.now(UTC)
        transfer.next_attempt_at = None
        transfer.sent_at = None
        transfer.log += f"Attempt {attempt} started\n"
        db.commit()

        source = _get_connection(db, transfer.source_connection_id)
        destination = _get_connection(db, transfer.destination_connection_id)
        if destination is None:
            raise ValueError("This transfer has no destination location")

        with transfer_heartbeat(transfer.id), tempfile.TemporaryDirectory() as tmpdir:
            stage = Stage.SOURCE
            server_name = source.name if source else "BridgeOps"
            files = _collect_files(transfer, open_location(source) if source else None, tmpdir)
            transfer.file_names = [name for _, name in files]
            transfer.file_size = sum(Path(local_path).stat().st_size for local_path, _ in files)

            stage = Stage.DESTINATION
            server_name = destination.name
            target = open_location(destination)
            for local_path, name in files:
                target.upload(local_path, transfer.destination, name)
                transfer.log += f"Attempt {attempt}: sent {name} to {transfer.destination}\n"
            transfer.sent_at = datetime.now(UTC)
            db.commit()

            if _arrived_intact(files, transfer, target):
                transfer.verified_at = datetime.now(UTC)
                transfer.log += f"Attempt {attempt}: SHA-256 checked at destination\n"
            else:
                transfer.log += f"Attempt {attempt}: destination does not allow reading, not checked\n"

        transfer.status = TransferStatus.COMPLETED
        transfer.error_message = None
        transfer.log += f"Attempt {attempt} succeeded: {len(files)} file(s)\n"
        # Les passages suivants sont enregistrés avec l'arrivée de celui-ci. Si le
        # worker s'arrête ici, recover_stale_transfers les mettra en file.
        following = start_following_flows(db, transfer)
        db.commit()
        for run in following:
            run.celery_task_id = execute_transfer.delay(str(run.id)).id
        db.commit()

    # Toute erreur doit finir en nouvelle tentative ou en échec expliqué, jamais
    # en transfert bloqué sur « running ».
    except Exception as exc:
        db.rollback()
        if transfer is None or transfer.status == TransferStatus.COMPLETED:
            raise

        file_is_missing = stage is Stage.SOURCE and isinstance(exc, FileNotFoundError)
        if file_is_missing and transfer.deadline_at and as_utc(transfer.deadline_at) > datetime.now(UTC):
            _wait_for_file(db, transfer, attempt)
            return

        logger.exception("Transfer %s failed on attempt %s", transfer_id, attempt)
        explanation = explain(exc, stage, server_name)
        detail = str(exc) or type(exc).__name__
        transfer.error_message = explanation.message

        if explanation.retryable and attempt <= MAX_RETRIES:
            countdown = RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
            transfer.log += f"Attempt {attempt} failed: {detail}. Retrying in {countdown}s...\n"
            transfer.status = TransferStatus.QUEUED
            transfer.next_attempt_at = datetime.now(UTC) + timedelta(seconds=countdown)
            db.commit()
            raise self.retry(exc=exc, countdown=countdown)

        transfer.log += f"Attempt {attempt} failed: {detail}. Marking as failed.\n"
        transfer.status = TransferStatus.FAILED
        db.commit()
        send_failure_alert(transfer)
    else:
        # Conservé en cas d'échec, pour permettre de réessayer sans redéposer.
        if transfer.is_upload:
            try:
                _delete_upload(transfer)
            except OSError:
                logger.exception("Could not delete the uploaded file of transfer %s", transfer_id)
    finally:
        db.close()


@celery_app.task(name="recover_stale_transfers")
def recover_stale_transfers() -> int:
    """Relance les transferts restés « running » alors que leur worker est mort, et
    ceux qui n'ont jamais atteint la file (arrêt juste après leur création)."""
    threshold = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=settings.stale_after_seconds)

    with SessionLocal() as db:
        stale_transfers = (
            db.query(Transfer)
            .filter(
                Transfer.status == TransferStatus.RUNNING,
                func.coalesce(Transfer.heartbeat_at, Transfer.updated_at) < threshold,
            )
            .with_for_update(skip_locked=True)
            .all()
        )

        lost_for_good = []
        for transfer in stale_transfers:
            # Borne le nombre de reprises : un fichier qui fait planter le worker
            # à chaque fois ne doit pas tourner en boucle.
            if transfer.recovery_count >= MAX_RECOVERIES:
                transfer.status = TransferStatus.FAILED
                transfer.error_message = "L'envoi a été interrompu plusieurs fois. Réessaie plus tard."
                transfer.log += "Worker lost again. No more recoveries — marking as failed.\n"
                lost_for_good.append(transfer)
                continue

            transfer.recovery_count += 1
            transfer.status = TransferStatus.QUEUED
            transfer.log += f"Worker lost. Recovery {transfer.recovery_count}/{MAX_RECOVERIES} queued\n"
            # Envoi avant le commit : le verrou de ligne fait attendre le worker
            # jusqu'au commit, et un plantage ici laisse le transfert « running »,
            # donc récupérable au passage suivant.
            transfer.celery_task_id = execute_transfer.delay(str(transfer.id)).id

        never_queued = (
            db.query(Transfer)
            .filter(
                Transfer.status == TransferStatus.QUEUED,
                Transfer.celery_task_id.is_(None),
                Transfer.created_at < threshold,
            )
            .with_for_update(skip_locked=True)
            .all()
        )
        for transfer in never_queued:
            transfer.celery_task_id = execute_transfer.delay(str(transfer.id)).id

        db.commit()
        for transfer in lost_for_good:
            send_failure_alert(transfer)
        return len(stale_transfers) + len(never_queued)
