"""Un emplacement où prendre et déposer des fichiers, quel que soit son type.

`folder` désigne toujours un dossier : un chemin en SFTP, « conteneur » ou
« conteneur/préfixe » dans Azure.
"""

import json
import posixpath
from typing import Protocol

from app.connectors import azure_blob, sftp
from app.core.crypto import decrypt
from app.models.connection import Connection, ConnectionType


class Location(Protocol):
    def list_files(self, folder: str) -> list[str]: ...
    def download(self, folder: str, name: str, local_path: str) -> None: ...
    def upload(self, local_path: str, folder: str, name: str) -> None: ...
    def sha256(self, folder: str, name: str) -> str: ...
    def probe(self, folder: str, name: str) -> bool: ...


class SftpLocation:
    def __init__(self, credentials: dict[str, str]):
        self._server = {
            "host": credentials["host"],
            "port": int(credentials["port"]),
            "username": credentials["username"],
            "password": credentials.get("password"),
            "private_key": credentials.get("private_key"),
        }

    def list_files(self, folder: str) -> list[str]:
        return sftp.list_files(folder or ".", **self._server)

    def download(self, folder: str, name: str, local_path: str) -> None:
        sftp.download_file(posixpath.join(folder, name), local_path, **self._server)

    def upload(self, local_path: str, folder: str, name: str) -> None:
        sftp.upload_file(local_path, posixpath.join(folder, name), **self._server)

    def sha256(self, folder: str, name: str) -> str:
        return sftp.file_sha256(posixpath.join(folder, name), **self._server)

    def probe(self, folder: str, name: str) -> bool:
        return sftp.probe(folder, name, **self._server)


class AzureLocation:
    def __init__(self, credentials: dict[str, str]):
        self._connection_string = credentials["connection_string"]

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


def build_location(type_: ConnectionType, credentials: dict[str, str]) -> Location:
    return SftpLocation(credentials) if type_ == ConnectionType.SFTP else AzureLocation(credentials)


def open_location(connection: Connection) -> Location:
    return build_location(connection.type, json.loads(decrypt(connection.encrypted_credentials)))
