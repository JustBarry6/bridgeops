import fnmatch
import hashlib
import json
import os
import posixpath
import tempfile
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

from celery.utils.log import get_task_logger
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.connectors.azure_blob import download_file as download_from_azure_blob
from app.connectors.azure_blob import file_sha256 as azure_file_sha256
from app.connectors.azure_blob import list_files as list_azure_files
from app.connectors.azure_blob import upload_file as upload_to_azure_blob
from app.connectors.sftp import download_file as download_from_sftp
from app.connectors.sftp import file_sha256 as sftp_file_sha256
from app.connectors.sftp import list_files as list_sftp_files
from app.connectors.sftp import upload_file as upload_to_sftp
from app.core.config import settings
from app.core.crypto import decrypt
from app.core.database import SessionLocal
from app.core.paths import resolve_local_source, resolve_upload, resolve_within
from app.models.connection import Connection, ConnectionType
from app.models.transfer import Transfer, TransferStatus
from app.workers.alerts import alert_if_automatic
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


class SimulatedFailure(Exception):
    pass


def _resolve_source_to_local(transfer: Transfer, connection: Connection | None, tmpdir: str) -> str:
    """Renvoie un chemin local vers le fichier source, en le téléchargeant
    d'abord si la source vient d'une connexion distante."""
    if connection is None:
        path = resolve_upload(transfer.source) if transfer.is_upload else resolve_local_source(transfer.source)
        if not path.is_file():
            raise FileNotFoundError(f"Source file not found: {transfer.source}")
        return str(path)

    credentials = json.loads(decrypt(connection.encrypted_credentials))
    local_path = os.path.join(tmpdir, os.path.basename(transfer.source) or "source-file")

    if connection.type == ConnectionType.SFTP:
        download_from_sftp(
            remote_path=transfer.source,
            local_path=local_path,
            host=credentials["host"],
            port=int(credentials["port"]),
            username=credentials["username"],
            password=credentials.get("password"),
            private_key=credentials.get("private_key"),
        )
    else:
        container_name, _, blob_name = transfer.source.partition("/")
        download_from_azure_blob(
            container_name=container_name,
            blob_name=blob_name,
            local_path=local_path,
            connection_string=credentials["connection_string"],
        )

    return local_path


def _resolve_source_files(transfer: Transfer, connection: Connection | None, tmpdir: str) -> list[tuple[str, str]]:
    if not transfer.file_pattern:
        local_path = _resolve_source_to_local(transfer, connection, tmpdir)
        return [(local_path, os.path.basename(transfer.source))]

    if connection is None:
        source_dir = resolve_local_source(transfer.source)
        if not source_dir.is_dir():
            raise FileNotFoundError(f"Source directory not found: {transfer.source}")

        files = sorted(p for p in source_dir.glob(transfer.file_pattern) if p.is_file())
        if not files:
            raise NoMatchingFileError(
                f"No files matched pattern {transfer.file_pattern!r} in {transfer.source!r}"
            )
        # Un filtre comme « ../* » ou un lien symbolique peut sortir du dossier.
        return [(str(resolve_local_source(path)), path.name) for path in files]

    credentials = json.loads(decrypt(connection.encrypted_credentials))

    if connection.type == ConnectionType.SFTP:
        remote_dir = transfer.source.rstrip("/") or "."
        remote_files = list_sftp_files(
            remote_dir=remote_dir,
            host=credentials["host"],
            port=int(credentials["port"]),
            username=credentials["username"],
            password=credentials.get("password"),
            private_key=credentials.get("private_key"),
        )
        matched_files = [name for name in remote_files if fnmatch.fnmatch(name, transfer.file_pattern)]
        if not matched_files:
            raise NoMatchingFileError(
                f"No files matched pattern {transfer.file_pattern!r} in {transfer.source!r}"
            )

        resolved_files: list[tuple[str, str]] = []
        for filename in matched_files:
            local_path = str(resolve_within(tmpdir, Path(tmpdir) / filename))
            Path(local_path).parent.mkdir(parents=True, exist_ok=True)
            download_from_sftp(
                remote_path=posixpath.join(remote_dir, filename),
                local_path=local_path,
                host=credentials["host"],
                port=int(credentials["port"]),
                username=credentials["username"],
                password=credentials.get("password"),
                private_key=credentials.get("private_key"),
            )
            resolved_files.append((local_path, filename))
        return resolved_files

    container_name, _, prefix = transfer.source.partition("/")
    blob_names = list_azure_files(
        container_name=container_name,
        prefix=prefix,
        connection_string=credentials["connection_string"],
    )
    matched_blobs = []
    for blob_name in blob_names:
        relative_name = blob_name[len(prefix):].lstrip("/") if prefix else blob_name
        if fnmatch.fnmatch(relative_name, transfer.file_pattern):
            matched_blobs.append((blob_name, relative_name))

    if not matched_blobs:
        raise NoMatchingFileError(
            f"No blobs matched pattern {transfer.file_pattern!r} in {transfer.source!r}"
        )

    resolved_files = []
    for blob_name, relative_name in matched_blobs:
        local_path = str(resolve_within(tmpdir, Path(tmpdir) / relative_name))
        Path(local_path).parent.mkdir(parents=True, exist_ok=True)
        download_from_azure_blob(
            container_name=container_name,
            blob_name=blob_name,
            local_path=local_path,
            connection_string=credentials["connection_string"],
        )
        resolved_files.append((local_path, relative_name))
    return resolved_files


def _local_sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _upload_to_destination(
    local_path: str, transfer: Transfer, connection: Connection | None
) -> tuple[str, Callable[[], str]]:
    """Envoie un fichier. Renvoie son emplacement à l'arrivée et une fonction qui
    le relit pour calculer son empreinte."""
    credentials = json.loads(decrypt(connection.encrypted_credentials)) if connection else {}

    if connection and connection.type == ConnectionType.SFTP:
        remote_path = transfer.destination
        if transfer.file_pattern:
            remote_path = posixpath.join(transfer.destination.rstrip("/"), os.path.basename(local_path))
        server = {
            "host": credentials["host"],
            "port": int(credentials["port"]),
            "username": credentials["username"],
            "password": credentials.get("password"),
            "private_key": credentials.get("private_key"),
        }
        upload_to_sftp(source_path=local_path, remote_path=remote_path, **server)
        return remote_path, partial(sftp_file_sha256, remote_path, **server)

    connection_string = credentials.get("connection_string")
    blob_name, _ = upload_to_azure_blob(
        source_path=local_path,
        container_name=transfer.destination,
        transfer_id=str(transfer.id),
        connection_string=connection_string,
    )
    return (
        f"{transfer.destination}/{blob_name}",
        partial(azure_file_sha256, transfer.destination, blob_name, connection_string),
    )


def _get_connection(db: Session, connection_id: uuid.UUID | None) -> Connection | None:
    if connection_id is None:
        return None
    connection = db.get(Connection, connection_id)
    if connection is None:
        raise ValueError(f"Connection {connection_id} not found")
    return connection


def _verify(sent_files: list[tuple[str, str, Callable[[], str]]]) -> bool:
    """Compare chaque fichier relu à destination avec l'original. Renvoie False si
    le serveur accepte les dépôts mais interdit la relecture."""
    for local_path, location, read_remote_hash in sent_files:
        try:
            remote_hash = read_remote_hash()
        except PermissionError:
            return False
        if remote_hash != _local_sha256(local_path):
            raise IntegrityMismatchError(f"Checksum mismatch for {location}")
    return True


def _delete_upload(transfer: Transfer) -> None:
    path = resolve_upload(transfer.source)
    path.unlink(missing_ok=True)
    path.parent.rmdir()


@celery_app.task(name="execute_transfer", bind=True, max_retries=MAX_RETRIES)
def execute_transfer(self, transfer_id: str):
    db = SessionLocal()
    attempt = self.request.retries + 1
    stage = Stage.PREPARATION
    server_name = "Azure par défaut"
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

        if settings.simulate_failure and attempt == 1:
            raise SimulatedFailure("Simulated network timeout")

        source_connection = _get_connection(db, transfer.source_connection_id)
        destination_connection = _get_connection(db, transfer.destination_connection_id)

        with transfer_heartbeat(transfer.id), tempfile.TemporaryDirectory() as tmpdir:
            stage = Stage.SOURCE
            server_name = source_connection.name if source_connection else "BridgeOps"
            source_files = _resolve_source_files(transfer, source_connection, tmpdir)

            stage = Stage.DESTINATION
            server_name = destination_connection.name if destination_connection else "Azure par défaut"
            sent_files = []
            for local_path, original_name in source_files:
                location, read_remote_hash = _upload_to_destination(local_path, transfer, destination_connection)
                sent_files.append((local_path, location, read_remote_hash))
                transfer.log += f"Attempt {attempt}: sent {original_name} -> {location}\n"
            transfer.sent_at = datetime.now(UTC)
            db.commit()

            if _verify(sent_files):
                transfer.verified_at = datetime.now(UTC)
                transfer.log += f"Attempt {attempt}: SHA-256 checked at destination\n"
            else:
                transfer.log += f"Attempt {attempt}: destination does not allow reading, not checked\n"

        transfer.status = TransferStatus.COMPLETED
        transfer.error_message = None
        transfer.log += f"Attempt {attempt} succeeded: {len(sent_files)} file(s)\n"
        db.commit()

    # Toute erreur doit finir en nouvelle tentative ou en échec expliqué, jamais
    # en transfert bloqué sur « running ».
    except Exception as exc:
        logger.exception("Transfer %s failed on attempt %s", transfer_id, attempt)
        db.rollback()
        if transfer is None:
            raise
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
        alert_if_automatic(transfer)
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
            alert_if_automatic(transfer)
        return len(stale_transfers) + len(never_queued)
