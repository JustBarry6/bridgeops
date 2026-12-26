import json
import uuid

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.web import action_user, list_connections, page_user, templates
from app.core.crypto import decrypt, encrypt
from app.core.database import get_db
from app.models.connection import Connection, ConnectionType
from app.models.user import User
from app.services.connections import (
    get_owned_connection,
    try_connection,
    validate_credentials,
)

router = APIRouter(prefix="/dashboard/locations", include_in_schema=False)

SECRET_FIELDS = {"password", "private_key", "connection_string"}


def _read_credentials(connection: Connection) -> dict[str, str]:
    return json.loads(decrypt(connection.encrypted_credentials))


def _get_owned(db: Session, connection_id: uuid.UUID, user: User) -> Connection:
    connection = get_owned_connection(db, connection_id, user.id)
    if connection is None:
        raise HTTPException(404, "Cet emplacement n'existe plus.")
    return connection


class LocationForm:
    """Champs communs à l'ajout, à la modification et au test d'un emplacement."""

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
        credentials = (_read_credentials(existing) if existing else {}) | entered
        if "password" in entered:
            credentials.pop("private_key", None)
        validate_credentials(type_, credentials)
        return credentials


@router.get("", response_class=HTMLResponse)
def locations_page(request: Request, db: Session = Depends(get_db), user: User = Depends(page_user)):
    return templates.TemplateResponse(
        request=request,
        name="locations.html",
        context={"user": user, "page": "locations", "connections": list_connections(db, user.id)},
    )


@router.get("/{connection_id}", response_class=HTMLResponse)
def edit_page(
    connection_id: uuid.UUID, request: Request, db: Session = Depends(get_db), user: User = Depends(page_user)
):
    connection = _get_owned(db, connection_id, user)
    # Un secret ne revient jamais au navigateur, même dans un champ masqué. Un
    # champ secret laissé vide signifie « ne pas changer ».
    credentials = {k: v for k, v in _read_credentials(connection).items() if k not in SECRET_FIELDS}
    return templates.TemplateResponse(
        request=request,
        name="location_edit.html",
        context={"user": user, "page": "locations", "connection": connection, "credentials": credentials},
    )


@router.post("/test")
def test(
    form: LocationForm = Depends(),
    connection_type: ConnectionType = Form(..., alias="type"),
    connection_id: uuid.UUID | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(action_user),
):
    existing = _get_owned(db, connection_id, user) if connection_id else None
    if existing and existing.type != connection_type:
        raise HTTPException(422, "Le type d'un emplacement ne peut pas changer.")
    result = try_connection(
        form.name, connection_type, form.credentials(connection_type, existing), form.default_path
    )
    return {"ok": result.ok, "message": result.message}


@router.post("", status_code=204)
def create(
    form: LocationForm = Depends(),
    connection_type: ConnectionType = Form(..., alias="type"),
    db: Session = Depends(get_db),
    user: User = Depends(action_user),
):
    db.add(Connection(
        owner_id=user.id,
        name=form.name,
        type=connection_type,
        encrypted_credentials=encrypt(json.dumps(form.credentials(connection_type))),
        default_path=form.default_path,
    ))
    db.commit()


@router.post("/{connection_id}", status_code=204)
def update(
    connection_id: uuid.UUID,
    form: LocationForm = Depends(),
    db: Session = Depends(get_db),
    user: User = Depends(action_user),
):
    connection = _get_owned(db, connection_id, user)
    connection.encrypted_credentials = encrypt(json.dumps(form.credentials(connection.type, connection)))
    connection.name = form.name
    connection.default_path = form.default_path
    db.commit()


@router.post("/{connection_id}/delete", status_code=204)
def delete(connection_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(action_user)):
    db.delete(_get_owned(db, connection_id, user))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            409, "Cet emplacement a servi à un flux ou à un envoi. Il est gardé pour l'historique."
        ) from None
