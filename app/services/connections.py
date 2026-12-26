import json
import uuid

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import encrypt
from app.models.connection import Connection, ConnectionType
from app.models.user import User


def get_owned_connection(db: Session, connection_id: uuid.UUID | None, owner_id: uuid.UUID) -> Connection | None:
    if not connection_id:
        return None

    return (
        db.query(Connection)
        .filter(Connection.id == connection_id, Connection.owner_id == owner_id)
        .first()
    )


REQUIRED_CREDENTIAL_FIELDS = {
    ConnectionType.SFTP: {"host", "port", "username"},
    ConnectionType.AZURE_BLOB: {"connection_string"},
}


def validate_credentials(type_: ConnectionType, credentials: dict) -> None:
    missing = REQUIRED_CREDENTIAL_FIELDS[type_] - credentials.keys()
    if missing:
        raise HTTPException(422, f"Missing credential fields for {type_.value}: {missing}")
    if type_ == ConnectionType.SFTP and not (
        credentials.get("password") or credentials.get("private_key")
    ):
        raise HTTPException(422, "SFTP requires either 'password' or 'private_key'")


def add_demo_recipients(db: Session, user: User) -> None:
    """Ajoute une seule fois les destinataires de démo : si l'utilisateur les
    supprime, ils ne reviennent pas."""
    if not settings.demo_recipients or user.demo_recipients_added:
        return

    # Deux pages ouvertes en même temps ne doivent pas les créer en double.
    db.refresh(user, with_for_update=True)
    if not user.demo_recipients_added:
        # Le serveur de démo est partagé : chaque compte a son propre dossier.
        private_name = f"compte-{user.id}"
        recipients = [
            ("Serveur de démo", ConnectionType.SFTP, f"upload/{private_name}", {
                "host": settings.demo_sftp_host,
                "port": str(settings.demo_sftp_port),
                "username": settings.demo_sftp_username,
                "password": settings.demo_sftp_password,
            }),
            ("Cloud de démo", ConnectionType.AZURE_BLOB, private_name, {
                "connection_string": settings.azure_storage_connection_string,
            }),
        ]
        for name, type_, default_path, credentials in recipients:
            db.add(Connection(
                name=name,
                type=type_,
                default_path=default_path,
                encrypted_credentials=encrypt(json.dumps(credentials)),
                owner_id=user.id,
                is_demo=True,
            ))
        user.demo_recipients_added = True
    db.commit()
