"""Un emplacement où prendre et déposer des fichiers, quel que soit son type.

`folder` désigne toujours un dossier : un chemin en SFTP, « conteneur » ou
« conteneur/préfixe » dans Azure.
"""

import json
import posixpath
from collections.abc import Callable
from typing import Protocol

from app.connectors import azure_blob
from app.connectors.network import check_azure_endpoint
from app.connectors.sftp import SftpServer
from app.core.config import settings
from app.core.crypto import decrypt
from app.core.paths import PathNotAllowedError
from app.models.connection import Connection, ConnectionType


class Location(Protocol):
    def list_files(self, folder: str) -> list[str]: ...
    def download(self, folder: str, name: str, local_path: str) -> None: ...
    def upload(self, local_path: str, folder: str, name: str) -> None: ...
    def sha256(self, folder: str, name: str) -> str: ...
    def probe(self, folder: str, name: str) -> bool: ...


class AzureLocation:
    def __init__(self, connection_string: str):
        self._connection_string = connection_string

    @staticmethod
    def _split(folder: str) -> tuple[str, str]:
        container, _, prefix = folder.strip("/").partition("/")
        return container, prefix

    def list_files(self, folder: str) -> list[str]:
        container, prefix = self._split(folder)
        start = f"{prefix}/" if prefix else ""
        return [
            name.removeprefix(start)
            for name in azure_blob.list_files(container, start, self._connection_string)
        ]

    def download(self, folder: str, name: str, local_path: str) -> None:
        container, prefix = self._split(folder)
        azure_blob.download_file(container, posixpath.join(prefix, name), local_path, self._connection_string)

    def upload(self, local_path: str, folder: str, name: str) -> None:
        container, prefix = self._split(folder)
        azure_blob.upload_file(local_path, container, posixpath.join(prefix, name), self._connection_string)

    def sha256(self, folder: str, name: str) -> str:
        container, prefix = self._split(folder)
        return azure_blob.file_sha256(container, posixpath.join(prefix, name), self._connection_string)

    def probe(self, folder: str, name: str) -> bool:
        container, prefix = self._split(folder)
        return azure_blob.probe(container, posixpath.join(prefix, name), self._connection_string)


def is_inside(root: str, folder: str) -> bool:
    root_parts, parts = root.strip("/").split("/"), folder.strip("/").split("/")
    return ".." not in parts and parts[: len(root_parts)] == root_parts


class ConfinedLocation:
    """Un lieu d'exemple. Tous les comptes partagent le même serveur : chacun reste
    dans son dossier, quel que soit le chemin demandé."""

    def __init__(self, location: Location, root: str):
        self._location = location
        self._root = root

    def _check(self, folder: str) -> str:
        if not is_inside(self._root, folder):
            raise PathNotAllowedError(f"{folder!r} is outside {self._root!r}")
        return folder

    def list_files(self, folder: str) -> list[str]:
        return self._location.list_files(self._check(folder))

    def download(self, folder: str, name: str, local_path: str) -> None:
        self._location.download(self._check(folder), name, local_path)

    def upload(self, local_path: str, folder: str, name: str) -> None:
        self._location.upload(local_path, self._check(folder), name)

    def sha256(self, folder: str, name: str) -> str:
        return self._location.sha256(self._check(folder), name)

    def probe(self, folder: str, name: str) -> bool:
        return self._location.probe(self._check(folder), name)


def build_location(
    type_: ConnectionType,
    credentials: dict[str, str],
    *,
    host_key: str | None = None,
    remember_key: Callable[[str], None] | None = None,
    allow_private: bool = False,
) -> Location:
    if type_ == ConnectionType.AZURE_BLOB:
        connection_string = credentials["connection_string"]
        if not allow_private:
            check_azure_endpoint(azure_blob.endpoint(connection_string))
        return AzureLocation(connection_string)
    return SftpServer(
        host=credentials["host"],
        port=int(credentials["port"]),
        username=credentials["username"],
        password=credentials.get("password"),
        private_key=credentials.get("private_key"),
        host_key=host_key,
        remember_key=remember_key,
        allow_private=allow_private,
    )


def open_location(connection: Connection) -> Location:
    credentials = json.loads(decrypt(connection.encrypted_credentials))
    if connection.is_demo:
        # Le serveur d'exemple est interne, et change de clé quand son conteneur est recréé.
        return ConfinedLocation(
            build_location(connection.type, credentials, allow_private=True), connection.default_path
        )

    def remember_key(host_key: str) -> None:
        connection.host_key = host_key

    return build_location(
        connection.type,
        credentials,
        host_key=connection.host_key,
        remember_key=remember_key,
        allow_private=settings.allow_private_hosts,
    )
