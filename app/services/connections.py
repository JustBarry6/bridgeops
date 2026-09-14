import uuid

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.connection import Connection, ConnectionType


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