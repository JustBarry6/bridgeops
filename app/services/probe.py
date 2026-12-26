"""Essaie une connexion comme le ferait un envoi : dépose un petit fichier, puis l'efface."""

import logging
import uuid
from dataclasses import dataclass

from app.connectors.azure_blob import probe as probe_azure
from app.connectors.sftp import probe as probe_sftp
from app.models.connection import ConnectionType
from app.services.transfers import DEFAULT_AZURE_CONTAINER
from app.workers.errors import Stage, explain

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    message: str


def probe_connection(
    name: str, type_: ConnectionType, credentials: dict[str, str], default_path: str | None
) -> ProbeResult:
    filename = f"bridgeops-test-{uuid.uuid4().hex}.txt"
    try:
        if type_ == ConnectionType.SFTP:
            cleaned = probe_sftp(
                default_path or "",
                filename,
                host=credentials["host"],
                port=int(credentials["port"]),
                username=credentials["username"],
                password=credentials.get("password"),
                private_key=credentials.get("private_key"),
            )
        else:
            cleaned = probe_azure(
                default_path or DEFAULT_AZURE_CONTAINER, filename, credentials["connection_string"]
            )
    except Exception as exc:
        logger.exception("Connection test failed")
        return ProbeResult(False, explain(exc, Stage.DESTINATION, name).message)

    if not cleaned:
        return ProbeResult(
            True, f"La connexion marche, mais le fichier de test {filename} n'a pas pu être effacé."
        )
    return ProbeResult(True, "La connexion marche : un fichier de test a été déposé, puis effacé.")
