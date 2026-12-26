import fnmatch
import json
import os
import posixpath
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import paramiko
from azure.core.exceptions import AzureError
from celery.utils.log import get_task_logger
from sqlalchemy import func

from app.connectors.azure_blob import download_file as download_from_azure_blob
from app.connectors.azure_blob import list_files as list_azure_files
from app.connectors.azure_blob import upload_file as upload_to_azure_blob
from app.connectors.sftp import download_file as download_from_sftp
from app.connectors.sftp import list_files as list_sftp_files
from app.connectors.sftp import upload_file as upload_to_sftp
from app.core.config import settings
from app.core.crypto import decrypt
from app.core.database import SessionLocal
from app.core.paths import resolve_local_source, resolve_within
from app.models.connection import Connection, ConnectionType
from app.models.transfer import Transfer, TransferStatus
from app.workers.celery_app import celery_app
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
        return str(resolve_local_source(transfer.source))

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
            raise FileNotFoundError(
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
            raise FileNotFoundError(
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
        raise FileNotFoundError(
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


def _upload_to_destination(local_path: str, transfer: Transfer, connection: Connection | None) -> str:
    if connection is None:
        blob_name, file_hash = upload_to_azure_blob(
            source_path=local_path, container_name=transfer.destination, transfer_id=str(transfer.id),
        )
        return f"Uploaded to blob '{blob_name}' (md5={file_hash}) [default connection]"

    credentials = json.loads(decrypt(connection.encrypted_credentials))

    if connection.type == ConnectionType.SFTP:
        remote_path = transfer.destination
        if transfer.file_pattern:
            remote_path = posixpath.join(transfer.destination.rstrip("/"), os.path.basename(local_path))
        upload_to_sftp(
            source_path=local_path,
            remote_path=remote_path,
            host=credentials["host"],
            port=int(credentials["port"]),
            username=credentials["username"],
            password=credentials.get("password"),
            private_key=credentials.get("private_key"),
        )
        return f"Uploaded via SFTP to '{remote_path}' using connection '{connection.name}'"

    blob_name, file_hash = upload_to_azure_blob(
        source_path=local_path,
        container_name=transfer.destination,
        transfer_id=str(transfer.id),
        connection_string=credentials["connection_string"],
    )
    return f"Uploaded to blob '{blob_name}' (md5={file_hash}) using connection '{connection.name}'"


@celery_app.task(name="execute_transfer", bind=True, max_retries=MAX_RETRIES)
def execute_transfer(self, transfer_id: str):
    db = SessionLocal()
    attempt = self.request.retries + 1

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
        transfer.log += f"Attempt {attempt} started\n"
        db.commit()

        if settings.simulate_failure and attempt == 1:
            raise SimulatedFailure("Simulated network timeout")

        source_connection = None
        if transfer.source_connection_id:
            source_connection = db.query(Connection).filter(
                Connection.id == transfer.source_connection_id
            ).first()
            if not source_connection:
                raise ValueError(f"Source connection {transfer.source_connection_id} not found")

        destination_connection = None
        if transfer.destination_connection_id:
            destination_connection = db.query(Connection).filter(
                Connection.id == transfer.destination_connection_id
            ).first()
            if not destination_connection:
                raise ValueError(f"Destination connection {transfer.destination_connection_id} not found")

        with transfer_heartbeat(transfer.id), tempfile.TemporaryDirectory() as tmpdir:
            source_files = _resolve_source_files(transfer, source_connection, tmpdir)
            uploaded_files = []
            for local_path, original_name in source_files:
                result_message = _upload_to_destination(local_path, transfer, destination_connection)
                uploaded_files.append(original_name)
                transfer.log += f"Attempt {attempt}: processed {original_name} -> {result_message}\n"
            result_message = f"Transferred {len(uploaded_files)} file(s): {', '.join(uploaded_files)}"

        transfer.status = TransferStatus.COMPLETED
        transfer.log += f"Attempt {attempt} succeeded: {result_message}\n"
        db.commit()

    except (
        SimulatedFailure,
        ValueError,
        FileNotFoundError,
        PermissionError,
        OSError,
        json.JSONDecodeError,
        KeyError,
        TypeError,
        paramiko.SSHException,
        AzureError,
    ) as exc:
        if attempt <= MAX_RETRIES:
            countdown = RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1))
            transfer.log += f"Attempt {attempt} failed: {exc}. Retrying in {countdown}s...\n"
            transfer.status = TransferStatus.QUEUED
            db.commit()
            raise self.retry(exc=exc, countdown=countdown)
        else:
            transfer.log += f"Attempt {attempt} failed: {exc}. No more retries — marking as failed.\n"
            transfer.status = TransferStatus.FAILED
            db.commit()
    finally:
        db.close()


@celery_app.task(name="recover_stale_transfers")
def recover_stale_transfers() -> int:
    """Relance les transferts restés « running » alors que leur worker est mort."""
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

        for transfer in stale_transfers:
            # Borne le nombre de reprises : un fichier qui fait planter le worker
            # à chaque fois ne doit pas tourner en boucle.
            if transfer.recovery_count >= MAX_RECOVERIES:
                transfer.status = TransferStatus.FAILED
                transfer.log += "Worker lost again. No more recoveries — marking as failed.\n"
                continue

            transfer.recovery_count += 1
            transfer.status = TransferStatus.QUEUED
            transfer.log += f"Worker lost. Recovery {transfer.recovery_count}/{MAX_RECOVERIES} queued\n"
            # Envoi avant le commit : le verrou de ligne fait attendre le worker
            # jusqu'au commit, et un plantage ici laisse le transfert « running »,
            # donc récupérable au passage suivant.
            transfer.celery_task_id = execute_transfer.delay(str(transfer.id)).id

        db.commit()
        return len(stale_transfers)
