import json
import secrets
import uuid
from datetime import UTC, datetime
from pathlib import PurePosixPath

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import decrypt, encrypt
from app.core.database import get_db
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
from app.services.connections import (
    add_demo_recipients,
    get_owned_connection,
    validate_credentials,
)
from app.services.probe import probe_connection
from app.services.transfers import (
    create_transfer_for_user,
    retry_transfer,
    send_uploaded_file,
)
from app.workers.celery_app import celery_app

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


def _iso(value: datetime | None) -> str | None:
    # Les dates sont stockées en UTC sans fuseau : on le précise pour le navigateur.
    return value.replace(tzinfo=UTC).isoformat() if value else None


def _serialize_transfer(transfer: Transfer, connection_names: dict[uuid.UUID, str]) -> dict:
    return {
        "id": str(transfer.id),
        "name": transfer.name or PurePosixPath(transfer.source).name or transfer.source,
        "recipient": connection_names.get(transfer.destination_connection_id, "Azure par défaut"),
        "file_size": transfer.file_size,
        "status": transfer.status.value,
        "attempt": (transfer.retry_count or 0) + 1,
        "error_message": transfer.error_message,
        "created_at": _iso(transfer.created_at),
        "scheduled_at": _iso(transfer.scheduled_at),
        "sent_at": _iso(transfer.sent_at),
        "verified_at": _iso(transfer.verified_at),
        "next_attempt_at": _iso(transfer.next_attempt_at),
    }


def _connection_names(db: Session, owner_id: uuid.UUID) -> dict[uuid.UUID, str]:
    return {
        row.id: row.name
        for row in db.query(Connection.id, Connection.name).filter(Connection.owner_id == owner_id)
    }


def _list_connections(db: Session, owner_id: uuid.UUID) -> list[Connection]:
    return (
        db.query(Connection)
        .filter(Connection.owner_id == owner_id)
        .order_by(Connection.is_demo.desc(), Connection.created_at)
        .all()
    )


def _get_owned_transfer(db: Session, transfer_id: uuid.UUID, user: User) -> Transfer:
    transfer = (
        db.query(Transfer).filter(Transfer.id == transfer_id, Transfer.owner_id == user.id).first()
    )
    if transfer is None:
        raise HTTPException(404, "Transfer not found")
    return transfer


def _start_session(user: User) -> RedirectResponse:
    response = RedirectResponse(url="/dashboard", status_code=303)
    response.set_cookie(
        key="access_token",
        value=create_access_token(subject=user.email),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24,
    )
    return response


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str | None = None):
    return templates.TemplateResponse(request=request, name="login.html", context={"error": error, "guest_allowed": settings.allow_public_registration})


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request, error: str | None = None):
    if not settings.allow_public_registration:
        return RedirectResponse(url="/dashboard/login", status_code=303)
    return templates.TemplateResponse(request=request, name="register.html", context={"error": error, "guest_allowed": settings.allow_public_registration})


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

    return _start_session(user)


@router.post("/guest")
def guest_submit(db: Session = Depends(get_db)):
    """Ouvre un compte invité jetable, pour essayer sans rien remplir."""
    if not settings.allow_public_registration:
        raise HTTPException(403, "Inscription désactivée.")

    user = User(
        email=f"invite-{uuid.uuid4().hex[:12]}@bridgeops.invalid",
        hashed_password=hash_password(secrets.token_urlsafe(32)),
    )
    db.add(user)
    db.commit()
    return _start_session(user)


@router.post("/login")
def login_submit(email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == email).first()
    if not user or not verify_password(password, user.hashed_password):
        return RedirectResponse(url="/dashboard/login?error=1", status_code=303)

    return _start_session(user)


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

    add_demo_recipients(db, current_user)
    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={
            "user": current_user,
            "page": "home",
            "connections": _list_connections(db, current_user.id),
            "max_upload_mb": settings.max_upload_mb,
        },
    )


@router.get("/recipients", response_class=HTMLResponse)
def recipients_page(request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    return templates.TemplateResponse(
        request=request,
        name="recipients.html",
        context={
            "user": current_user,
            "page": "recipients",
            "connections": _list_connections(db, current_user.id),
            "error": request.query_params.get("error"),
        },
    )


@router.get("/advanced", response_class=HTMLResponse)
def advanced_page(request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    return templates.TemplateResponse(
        request=request,
        name="advanced.html",
        context={
            "user": current_user,
            "page": "advanced",
            "connections": _list_connections(db, current_user.id),
            "local_source_root": settings.local_source_root,
        },
    )


@router.get("/transfers/{transfer_id}", response_class=HTMLResponse)
def transfer_detail_page(transfer_id: uuid.UUID, request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    transfer = _get_owned_transfer(db, transfer_id, current_user)
    return templates.TemplateResponse(
        request=request,
        name="transfer_detail.html",
        context={
            "user": current_user,
            "transfer": transfer,
            "item": _serialize_transfer(transfer, _connection_names(db, current_user.id)),
        },
    )


@router.post("/api/send", status_code=201)
def dashboard_send_file(
    request: Request,
    file: UploadFile = File(...),
    connection_id: uuid.UUID = Form(...),
    db: Session = Depends(get_db),
):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        raise HTTPException(401, "Ta session a expiré. Reconnecte-toi.")

    transfer = send_uploaded_file(db, current_user, connection_id, file.filename, file.file)
    return _serialize_transfer(transfer, _connection_names(db, current_user.id))


@router.post("/api/transfers/{transfer_id}/retry")
def dashboard_retry_transfer(transfer_id: uuid.UUID, request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        raise HTTPException(401, "Ta session a expiré. Reconnecte-toi.")

    transfer = retry_transfer(db, transfer_id, current_user)
    return _serialize_transfer(transfer, _connection_names(db, current_user.id))


@router.get("/api/transfers/{transfer_id}")
def dashboard_transfer(transfer_id: uuid.UUID, request: Request, db: Session = Depends(get_db)):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        raise HTTPException(401, "Not authenticated")
    transfer = _get_owned_transfer(db, transfer_id, current_user)
    return _serialize_transfer(transfer, _connection_names(db, current_user.id))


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

    names = _connection_names(db, current_user.id)
    return {
        "items": [_serialize_transfer(item, names) for item in items],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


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
            raise HTTPException(422, "Cette date n'est pas valide.") from None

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
        raise HTTPException(422, "La date doit être dans le futur.") from None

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
        raise HTTPException(409, "Cet envoi a déjà démarré ou est terminé.")

    if transfer.celery_task_id:
        celery_app.control.revoke(transfer.celery_task_id)

    transfer.status = TransferStatus.CANCELLED
    db.commit()

    return RedirectResponse(url="/dashboard", status_code=303)


class RecipientForm:
    """Champs communs à l'ajout, à la modification et au test d'un destinataire."""

    def __init__(
        self,
        name: str = Form(..., min_length=1),
        sftp_host: str = Form(""),
        sftp_port: str = Form(""),
        sftp_user: str = Form(""),
        sftp_pass: str = Form(""),
        azure_conn_string: str = Form(""),
        default_path: str = Form(""),
    ):
        self.name = name.strip()
        self.default_path = default_path.strip() or None
        self._sftp = {
            "host": sftp_host.strip(),
            "port": sftp_port.strip(),
            "username": sftp_user.strip(),
            "password": sftp_pass,
        }
        self._azure = {"connection_string": azure_conn_string.strip()}

    def credentials(self, type_: ConnectionType, existing: Connection | None = None) -> dict[str, str]:
        """Un champ laissé vide garde la valeur déjà enregistrée."""
        fields = self._sftp if type_ == ConnectionType.SFTP else self._azure
        entered = {key: value for key, value in fields.items() if value}
        credentials = (_decrypt_credentials(existing) if existing else {}) | entered
        if "password" in entered:
            credentials.pop("private_key", None)
        validate_credentials(type_, credentials)
        return credentials


@router.post("/api/connections/test")
def dashboard_test_connection(
    request: Request,
    form: RecipientForm = Depends(),
    connection_type: ConnectionType = Form(..., alias="type"),
    connection_id: uuid.UUID | None = Form(None),
    db: Session = Depends(get_db),
):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        raise HTTPException(401, "Ta session a expiré. Reconnecte-toi.")

    existing = None
    if connection_id:
        existing = get_owned_connection(db, connection_id, current_user.id)
        if not existing or existing.type != connection_type:
            raise HTTPException(404, "Ce destinataire n'existe plus.")

    result = probe_connection(
        form.name, connection_type, form.credentials(connection_type, existing), form.default_path
    )
    return {"ok": result.ok, "message": result.message}


@router.post("/connections")
def dashboard_create_connection(
    request: Request,
    form: RecipientForm = Depends(),
    connection_type: ConnectionType = Form(..., alias="type"),
    db: Session = Depends(get_db),
):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    db.add(Connection(
        owner_id=current_user.id,
        name=form.name,
        type=connection_type,
        encrypted_credentials=encrypt(json.dumps(form.credentials(connection_type))),
        default_path=form.default_path,
    ))
    db.commit()

    return RedirectResponse(url="/dashboard/recipients", status_code=303)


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
        context={"user": current_user, "page": "recipients", "connection": connection, "credentials": non_secret_credentials},
    )


@router.post("/connections/{connection_id}/edit")
def connection_edit_submit(
    connection_id: uuid.UUID,
    request: Request,
    form: RecipientForm = Depends(),
    db: Session = Depends(get_db),
):
    current_user = _get_dashboard_user(request, db)
    if not current_user:
        return RedirectResponse(url="/dashboard/login", status_code=303)

    connection = get_owned_connection(db, connection_id, current_user.id)
    if not connection:
        raise HTTPException(404, "Connection not found")

    connection.encrypted_credentials = encrypt(json.dumps(form.credentials(connection.type, connection)))
    connection.name = form.name
    connection.default_path = form.default_path
    db.commit()

    return RedirectResponse(url="/dashboard/recipients", status_code=303)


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
            return RedirectResponse(url="/dashboard/recipients?error=connection_in_use", status_code=303)

    return RedirectResponse(url="/dashboard/recipients", status_code=303)