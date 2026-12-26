import fnmatch
import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.connectors.azure_blob import list_files as list_azure_files
from app.connectors.sftp import list_files as list_sftp_files
from app.core.config import settings
from app.core.crypto import decrypt, encrypt
from app.core.database import get_db
from app.core.paths import resolve_local_source
from app.core.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.models.connection import Connection, ConnectionType
from app.models.transfer import Transfer, TransferStatus
from app.models.user import User
from app.schemas.transfer import TransferCreate
from app.services.connections import get_owned_connection, validate_credentials
from app.services.transfers import create_transfer_for_user
from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/dashboard", tags=["dashboard"])
templates = Jinja2Templates(directory="app/templates")


def _get_dashboard_user(request: Request, db: Session) -> User | None:
    """
    Variante non-bloquante de get_current_user pour les pages HTML :
    renvoie None plutôt que de lever une 401, pour permettre une redirection
    propre vers la page de connexion.
    """
    token = request.cookies.get("access_token")
    if not token:
        return None
    email = decode_access_token(token)
    if not email:
        return None
    return db.query(User).filter(User.email == email).first()


def _decrypt_credentials(connection: Connection) -> dict[str, str]:
    return json.loads(decrypt(connection.encrypted_credentials))


def _local_source_items(source: str, file_pattern: str | None) -> list[str]:
    path = resolve_local_source(source)
    if path.is_dir():
        files = [item.name for item in sorted(path.iterdir()) if item.is_file()]
        if file_pattern:
            return [name for name in files if fnmatch.fnmatch(name, file_pattern)]
        return files

    if path.exists():
        return [path.name]

    return []


def _source_items(transfer: Transfer, connection: Connection | None) -> list[str]:
    if connection is None:
        return _local_source_items(transfer.source, transfer.file_pattern)

    credentials = _decrypt_credentials(connection)

    if connection.type == ConnectionType.SFTP:
        if not transfer.file_pattern:
            return [Path(transfer.source).name or transfer.source]

        remote_dir = transfer.source.rstrip("/") or "."
        files = list_sftp_files(
            remote_dir=remote_dir,
            host=credentials["host"],
            port=int(credentials["port"]),
            username=credentials["username"],
            password=credentials.get("password"),
            private_key=credentials.get("private_key"),
        )
        return [name for name in sorted(files) if fnmatch.fnmatch(name, transfer.file_pattern)]

    container_name, _, prefix = transfer.source.partition("/")
    if not transfer.file_pattern:
        return [prefix.rsplit("/", 1)[-1] if prefix else transfer.source]

    blob_names = list_azure_files(
        container_name=container_name,
        prefix=prefix,
        connection_string=credentials["connection_string"],
    )
    items: list[str] = []
    for blob_name in blob_names:
        relative_name = blob_name[len(prefix):].lstrip("/") if prefix else blob_name
        if fnmatch.fnmatch(relative_name, transfer.file_pattern):
            items.append(relative_name)
    return sorted(items)


def _destination_items(transfer: Transfer, connection: Connection | None, source_items: list[str]) -> list[str]:
    if connection is None:
        blob_names = list_azure_files(
            container_name=transfer.destination,
            connection_string=settings.azure_storage_connection_string,
        )
        prefix = f"{transfer.id}_"
        return sorted(
            blob_name[len(prefix):]
            for blob_name in blob_names
            if blob_name.startswith(prefix)
        )

    credentials = _decrypt_credentials(connection)

    if connection.type == ConnectionType.SFTP:
        if not transfer.file_pattern:
            return [transfer.destination]

        remote_dir = transfer.destination.rstrip("/") or "."
        files = list_sftp_files(
            remote_dir=remote_dir,
            host=credentials["host"],
            port=int(credentials["port"]),
            username=credentials["username"],
            password=credentials.get("password"),
            private_key=credentials.get("private_key"),
        )
        if source_items:
            return sorted(name for name in files if name in source_items)
        return sorted(files)

    blob_names = list_azure_files(
        container_name=transfer.destination,
        connection_string=credentials["connection_string"],
    )
    prefix = f"{transfer.id}_"
    return sorted(
        blob_name[len(prefix):]
        for blob_name in blob_names
        if blob_name.startswith(prefix)
    )


def _build_transfer_snapshot(transfer: Transfer, db: Session) -> dict:
    source_connection = get_owned_connection(db, transfer.source_connection_id, transfer.owner_id)
    destination_connection = get_owned_connection(db, transfer.destination_connection_id, transfer.owner_id)

    source_items = _source_items(transfer, source_connection)
    destination_items = _destination_items(transfer, destination_connection, source_items)

    return {
        "source_connection": source_connection,
        "destination_connection": destination_connection,
        "source_items": source_items,
        "destination_items": destination_items,
        "matched_items": sorted(set(source_items) & set(destination_items)),
    }


def _serialize_connection(connection: Connection) -> dict:
    return {
        "id": str(connection.id),
        "name": connection.name,
        "type": connection.type.value,
        "created_at": connection.created_at.isoformat() if connection.created_at else None,
    }


def _serialize_transfer(transfer: Transfer, db: Session) -> dict:
    # Resolve connection names for a more readable "source -> destination" label in the UI
    source_conn_name = None
    dest_conn_name = None
    if transfer.source_connection_id:
        sc = db.query(Connection).filter(Connection.id == transfer.source_connection_id).first()
        source_conn_name = sc.name if sc else None
    if transfer.destination_connection_id:
        dc = db.query(Connection).filter(Connection.id == transfer.destination_connection_id).first()
        dest_conn_name = dc.name if dc else None

    return {
        "id": str(transfer.id),
        "name": transfer.name,
        "source": transfer.source,
        "destination": transfer.destination,
        "source_connection_name": source_conn_name,
        "destination_connection_name": dest_conn_name,
        "scheduled_at": transfer.scheduled_at.isoformat() if transfer.scheduled_at else None,
        "status": transfer.status.value,
        "retry_count": transfer.retry_count,
        "created_at": transfer.created_at.isoformat() if transfer.created_at else None,
    }


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str | None = None):
    return templates.TemplateResponse(request=request, name="login.html", context={"request": request, "error": error})


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request, error: str | None = None):
    if not settings.allow_public_registration:
        return RedirectResponse(url="/dashboard/login", status_code=303)
    return templates.TemplateResponse(request=request, name="register.html", context={"request": request, "error": error})


@router.post("/register")
def register_submit(
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    if not settings.allow_public_registration:
        raise HTTPException(403, "Inscription désactivée.")
    
    existing_user = db.query(User).filter(User.email == email).first()
    if existing_user:
        return RedirectResponse(url="/dashboard/register?error=exists", status_code=303)

    user = User(email=email, hashed_password=hash_password(password))
    db.add(user)
    db.commit()
    db.refresh(user)

    token = create_access_token(subject=user.email)
    response = RedirectResponse(url="/dashboard", status_code=303)
    response.set_cookie(
        key="access_token", value=token, httponly=True, samesite="lax", max_age=60 * 60 * 24,
    )
    return response


@router.post("/login")
def login_submit(email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == email).first()
    if not user or not verify_password(password, user.hashed_password):
        return RedirectResponse(url="/dashboard/login?error=1", status_code=303)

    token = create_access_token(subject=user.email)
    response = RedirectResponse(url="/dashboard", status_code=303)
    response.set_cookie(
        key="access_token", value=token, httponly=True, samesite="lax", max_age=60 * 60 * 24,
    )
    return response


@router.post("/logout")
def logout():
    response = RedirectResponse(url="/dashboard/login", status_code=303)
    response.delete_cookie("access_token")
    return response


@router.get("", response_class=HTMLResponse)
def dashboard_home(request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    connections = db.query(Connection).filter(Connection.owner_id == current_user.id).all()
    return templates.TemplateResponse(
        request=request, name="dashboard.html",
        context={
            "request": request, "user": current_user, "connections": connections,
            "error": request.query_params.get("error"),
        },
    )


@router.get("/transfers/{transfer_id}", response_class=HTMLResponse)
def transfer_detail_page(transfer_id: uuid.UUID, request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    transfer = (
        db.query(Transfer)
        .filter(Transfer.id == transfer_id, Transfer.owner_id == current_user.id)
        .first()
    )
    if not transfer:
        raise HTTPException(404, "Transfer not found")

    try:
        snapshot = _build_transfer_snapshot(transfer, db)
    except Exception as exc:
        logger.exception("Could not build snapshot for transfer %s", transfer.id)
        snapshot = {
            "source_connection": None, "destination_connection": None,
            "source_items": [], "destination_items": [], "matched_items": [],
            "error": str(exc),
        }

    return templates.TemplateResponse(
        request=request,
        name="transfer_detail.html",
        context={"request": request, "transfer": transfer, "snapshot": snapshot},
    )


@router.get("/api/stats")
def dashboard_stats(request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        raise HTTPException(401, "Not authenticated")

    base_query = db.query(Transfer).filter(Transfer.owner_id == current_user.id)
    today = datetime.now(UTC).date()

    transfers_today = base_query.filter(func.date(Transfer.created_at) == today).count()
    running = base_query.filter(Transfer.status == TransferStatus.RUNNING).count()
    completed = base_query.filter(Transfer.status == TransferStatus.COMPLETED).count()
    failed = base_query.filter(Transfer.status == TransferStatus.FAILED).count()

    completed_transfers = base_query.filter(Transfer.status == TransferStatus.COMPLETED).all()
    if completed_transfers:
        durations = [(t.updated_at - t.created_at).total_seconds() for t in completed_transfers]
        avg_duration = round(sum(durations) / len(durations), 1)
    else:
        avg_duration = None

    return {
        "transfers_today": transfers_today,
        "running": running,
        "completed": completed,
        "failed": failed,
        "avg_duration_seconds": avg_duration,
    }


@router.get("/api/transfers")
def dashboard_transfers(
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(8, ge=1, le=100),
    db: Session = Depends(get_db),
):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        raise HTTPException(401, "Not authenticated")

    base_query = db.query(Transfer).filter(Transfer.owner_id == current_user.id)
    total = base_query.count()
    items = (
        base_query
        .order_by(Transfer.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return {
        "items": [_serialize_transfer(item, db) for item in items],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


@router.get("/api/connections")
def dashboard_connections(
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(6, ge=1, le=100),
    db: Session = Depends(get_db),
):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        raise HTTPException(401, "Not authenticated")

    base_query = db.query(Connection).filter(Connection.owner_id == current_user.id)
    total = base_query.count()
    items = (
        base_query
        .order_by(Connection.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return {
        "items": [_serialize_connection(item) for item in items],
        "total": total,
        "offset": offset,
        "limit": limit,
    }

# ==========================================
# NOUVELLES ROUTES INTERACTIVES
# ==========================================


@router.post("/transfers")
def dashboard_create_transfer(
    request: Request,
    name: str | None = Form(None),
    source: str = Form(...),
    file_pattern: str | None = Form(None),
    destination: str = Form(...),
    source_connection_id: str = Form(""),
    destination_connection_id: str = Form(""),
    scheduled_at: str | None = Form(None),
    db: Session = Depends(get_db),
):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    parsed_scheduled_at = None
    if scheduled_at:
        try:
            parsed_scheduled_at = datetime.fromisoformat(scheduled_at)
        except ValueError:
            return RedirectResponse(url="/dashboard?error=invalid_schedule", status_code=303)

    try:
        payload = TransferCreate(
            name=name.strip() if name else None,
            source=source,
            file_pattern=file_pattern.strip() if file_pattern else None,
            destination=destination,
            source_connection_id=uuid.UUID(source_connection_id) if source_connection_id else None,
            destination_connection_id=uuid.UUID(destination_connection_id) if destination_connection_id else None,
            scheduled_at=parsed_scheduled_at,
        )
        create_transfer_for_user(db, current_user, payload)
    except (ValidationError, ValueError):
        return RedirectResponse(url="/dashboard?error=invalid_schedule", status_code=303)

    return RedirectResponse(url="/dashboard", status_code=303)


@router.post("/transfers/{transfer_id}/cancel")
def dashboard_cancel_transfer(transfer_id: uuid.UUID, request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    transfer = db.query(Transfer).filter(
        Transfer.id == transfer_id, Transfer.owner_id == current_user.id
    ).first()
    if not transfer:
        raise HTTPException(404, "Transfer not found")

    if transfer.status != TransferStatus.SCHEDULED:
        return RedirectResponse(url="/dashboard?error=cannot_cancel", status_code=303)

    if transfer.celery_task_id:
        celery_app.control.revoke(transfer.celery_task_id)

    transfer.status = TransferStatus.CANCELLED
    db.commit()

    return RedirectResponse(url="/dashboard", status_code=303)


@router.post("/connections")
def dashboard_create_connection(
    request: Request,
    name: str = Form(...),
    connection_type: str = Form(..., alias="type"),
    sftp_host: str | None = Form(None),
    sftp_port: str | None = Form(None),
    sftp_user: str | None = Form(None),
    sftp_pass: str | None = Form(None),
    azure_conn_string: str | None = Form(None),
    db: Session = Depends(get_db),
):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    try:
        type_enum = ConnectionType(connection_type)
    except ValueError:
        raise HTTPException(422, f"Unknown connection type: {connection_type}")

    if type_enum == ConnectionType.SFTP:
        credentials = {"host": sftp_host, "port": sftp_port, "username": sftp_user, "password": sftp_pass}
    else:
        credentials = {"connection_string": azure_conn_string}

    credentials = {k: v for k, v in credentials.items() if v}
    validate_credentials(type_enum, credentials)

    encrypted_creds = encrypt(json.dumps(credentials))
    new_connection = Connection(
        owner_id=current_user.id, name=name, type=type_enum, encrypted_credentials=encrypted_creds,
    )
    db.add(new_connection)
    db.commit()

    return RedirectResponse(url="/dashboard", status_code=303)


@router.get("/connections/{connection_id}/edit", response_class=HTMLResponse)
def connection_edit_page(connection_id: uuid.UUID, request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    connection = get_owned_connection(db, connection_id, current_user.id)
    if not connection:
        raise HTTPException(404, "Connection not found")

    # On ne renvoie jamais un secret (mot de passe, chaîne de connexion) au
    # navigateur, même pré-rempli dans un formulaire — seuls les champs non
    # sensibles sont pré-remplis. Un champ secret laissé vide au submit
    # signifie "ne pas changer".
    credentials = _decrypt_credentials(connection)
    non_secret_credentials = {
        k: v for k, v in credentials.items() if k not in ("password", "private_key", "connection_string")
    }

    return templates.TemplateResponse(
        request=request,
        name="connection_edit.html",
        context={"request": request, "connection": connection, "credentials": non_secret_credentials},
    )


@router.post("/connections/{connection_id}/edit")
def connection_edit_submit(
    connection_id: uuid.UUID,
    request: Request,
    name: str = Form(...),
    sftp_host: str | None = Form(None),
    sftp_port: str | None = Form(None),
    sftp_user: str | None = Form(None),
    sftp_pass: str | None = Form(None),
    azure_conn_string: str | None = Form(None),
    db: Session = Depends(get_db),
):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    connection = get_owned_connection(db, connection_id, current_user.id)
    if not connection:
        raise HTTPException(404, "Connection not found")

    existing_credentials = _decrypt_credentials(connection)

    if connection.type == ConnectionType.SFTP:
        updated = {
            "host": sftp_host or existing_credentials.get("host"),
            "port": sftp_port or existing_credentials.get("port"),
            "username": sftp_user or existing_credentials.get("username"),
            "password": sftp_pass or existing_credentials.get("password"),
        }
    else:
        updated = {
            "connection_string": azure_conn_string or existing_credentials.get("connection_string"),
        }

    validate_credentials(connection.type, updated)

    connection.name = name
    connection.encrypted_credentials = encrypt(json.dumps(updated))
    db.commit()

    return RedirectResponse(url="/dashboard", status_code=303)


@router.post("/connections/{connection_id}/delete")
def dashboard_delete_connection(connection_id: uuid.UUID, request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    connection = db.query(Connection).filter(
        Connection.id == connection_id, Connection.owner_id == current_user.id
    ).first()

    if connection:
        try:
            db.delete(connection)
            db.commit()
        except IntegrityError:
            db.rollback()
            return RedirectResponse(url="/dashboard?error=connection_in_use", status_code=303)

    return RedirectResponse(url="/dashboard", status_code=303)