import json
import logging
import socket
import uuid
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.connectors import azure_blob
from app.connectors.location import build_location
from app.connectors.network import AddressNotAllowedError, check_azure_endpoint, resolve
from app.connectors.sftp import key_fingerprint
from app.core.config import settings
from app.core.crypto import encrypt
from app.models.connection import Connection, ConnectionType
from app.models.user import User
from app.workers.errors import Stage, explain

logger = logging.getLogger(__name__)

DEFAULT_AZURE_CONTAINER = "bridgeops"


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


def check_address(name: str, type_: ConnectionType, credentials: dict[str, str]) -> None:
    """Refuse une adresse interdite dès l'enregistrement. Elle est vérifiée à nouveau
    à chaque connexion, car un nom peut changer d'adresse."""
    if settings.allow_private_hosts:
        return
    try:
        if type_ == ConnectionType.AZURE_BLOB:
            check_azure_endpoint(azure_blob.endpoint(credentials["connection_string"]))
        else:
            resolve(credentials["host"], int(credentials["port"]), allow_private=False)
    except socket.gaierror:
        pass  # Un serveur éteint ou pas encore en ligne peut être enregistré.
    except (AddressNotAllowedError, ValueError) as exc:
        raise HTTPException(422, explain(exc, Stage.DESTINATION, name).message) from exc


def add_demo_locations(db: Session, user: User) -> None:
    """Ajoute une seule fois les emplacements de démo : si l'utilisateur les
    supprime, ils ne reviennent pas."""
    if not settings.demo_locations or user.demo_locations_added:
        return

    # Deux pages ouvertes en même temps ne doivent pas les créer en double.
    db.refresh(user, with_for_update=True)
    if not user.demo_locations_added:
        # Le serveur de démo est partagé : chaque compte a son propre dossier.
        private_name = f"compte-{user.id}"
        locations = [
            ("Boutique", ConnectionType.SFTP, f"upload/{private_name}", {
                "host": settings.demo_sftp_host,
                "port": str(settings.demo_sftp_port),
                "username": settings.demo_sftp_username,
                "password": settings.demo_sftp_password,
            }),
            ("Siège", ConnectionType.AZURE_BLOB, private_name, {
                "connection_string": settings.demo_azure_connection_string,
            }),
        ]
        for name, type_, default_path, credentials in locations:
            db.add(Connection(
                name=name,
                type=type_,
                default_path=default_path,
                encrypted_credentials=encrypt(json.dumps(credentials)),
                owner_id=user.id,
                is_demo=True,
            ))
        user.demo_locations_added = True
    db.commit()


def default_folder(connection: Connection) -> str:
    """Dossier utilisé quand l'utilisateur n'en précise pas."""
    if connection.default_path:
        return connection.default_path
    return DEFAULT_AZURE_CONTAINER if connection.type == ConnectionType.AZURE_BLOB else ""


@dataclass(frozen=True)
class ConnectionTest:
    ok: bool
    message: str


def try_connection(
    name: str,
    type_: ConnectionType,
    credentials: dict[str, str],
    folder: str | None,
    host_key: str | None = None,
) -> ConnectionTest:
    """Essaie comme le ferait un envoi : dépose un petit fichier, puis l'efface."""
    new_keys: list[str] = []
    filename = f"bridgeops-test-{uuid.uuid4().hex}.txt"
    try:
        if not folder and type_ == ConnectionType.AZURE_BLOB:
            folder = DEFAULT_AZURE_CONTAINER
        location = build_location(
            type_,
            credentials,
            host_key=host_key,
            remember_key=new_keys.append,
            allow_private=settings.allow_private_hosts,
        )
        cleaned = location.probe(folder or "", filename)
    except Exception as exc:
        logger.exception("Connection test failed")
        return ConnectionTest(False, explain(exc, Stage.DESTINATION, name).message)

    if not cleaned:
        return ConnectionTest(
            True, f"La connexion marche, mais le fichier de test {filename} n'a pas pu être effacé."
        )
    message = "La connexion marche : un fichier de test a été déposé, puis effacé."
    if new_keys:
        message += f" Empreinte du serveur, à comparer si on te l'a donnée : {key_fingerprint(new_keys[0])}"
    return ConnectionTest(True, message)
