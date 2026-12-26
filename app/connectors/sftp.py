import base64
import hashlib
import io
import posixpath
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import paramiko

from app.connectors import network

CONNECT_TIMEOUT_SECONDS = 10
IDLE_TIMEOUT_SECONDS = 30


class HostKeyChangedError(Exception):
    """Le serveur ne présente plus la clé enregistrée à la première connexion."""


def key_fingerprint(host_key: str) -> str:
    """Au format affiché par ssh-keygen, pour pouvoir comparer."""
    digest = hashlib.sha256(base64.b64decode(host_key.split()[1])).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


@dataclass(frozen=True)
class SftpServer:
    host: str
    port: int
    username: str
    password: str | None = None
    private_key: str | None = None
    # Clé attendue, au format « type base64 ». None à la première connexion.
    host_key: str | None = None
    # Appelée avec la clé du serveur à la première connexion réussie.
    remember_key: Callable[[str], None] | None = None
    allow_private: bool = False

    @contextmanager
    def connect(self) -> Iterator[paramiko.SFTPClient]:
        # Sans délai maximal, un serveur muet bloquerait le worker indéfiniment.
        sock = network.connect(self.host, self.port, CONNECT_TIMEOUT_SECONDS, self.allow_private)
        transport = paramiko.Transport(sock)
        try:
            # Avant l'authentification : le mot de passe ne part jamais vers un inconnu.
            presented_key = self._check_identity(transport)
            self._authenticate(transport)
            if self.host_key is None and self.remember_key:
                self.remember_key(presented_key)
            with paramiko.SFTPClient.from_transport(transport) as sftp:
                sftp.get_channel().settimeout(IDLE_TIMEOUT_SECONDS)
                yield sftp
        finally:
            transport.close()

    def _check_identity(self, transport: paramiko.Transport) -> str:
        if self.host_key:
            # Un serveur a souvent plusieurs clés : demander celle qu'on connaît.
            known_type = self.host_key.split()[0]
            options = transport.get_security_options()
            options.key_types = [
                name for name in options.key_types
                if name == known_type or (known_type == "ssh-rsa" and name.startswith("rsa-sha2-"))
            ]
        try:
            transport.start_client(timeout=CONNECT_TIMEOUT_SECONDS)
        except paramiko.ssh_exception.IncompatiblePeer as exc:
            if self.host_key:
                raise HostKeyChangedError(f"{self.host} no longer offers its known key") from exc
            raise

        key = transport.get_remote_server_key()
        presented = f"{key.get_name()} {key.get_base64()}"
        if self.host_key and presented != self.host_key:
            raise HostKeyChangedError(f"{self.host} presented {key_fingerprint(presented)}")
        return presented

    def _authenticate(self, transport: paramiko.Transport) -> None:
        if self.private_key:
            transport.auth_publickey(self.username, paramiko.RSAKey.from_private_key(io.StringIO(self.private_key)))
        elif self.password:
            transport.auth_password(self.username, self.password)
        else:
            raise ValueError("Either 'password' or 'private_key' must be provided")

    def list_files(self, folder: str) -> list[str]:
        with self.connect() as sftp:
            return [entry.filename for entry in sftp.listdir_attr(folder or ".") if stat.S_ISREG(entry.st_mode)]

    def download(self, folder: str, name: str, local_path: str) -> None:
        with self.connect() as sftp:
            sftp.get(posixpath.join(folder, name), local_path)

    def upload(self, local_path: str, folder: str, name: str) -> None:
        with self.connect() as sftp:
            _ensure_remote_dir(sftp, folder)
            sftp.put(local_path, posixpath.join(folder, name))

    def sha256(self, folder: str, name: str) -> str:
        """Relit le fichier distant pour calculer son empreinte."""
        digest = hashlib.sha256()
        with self.connect() as sftp, sftp.open(posixpath.join(folder, name), "rb") as remote:
            remote.prefetch()
            while chunk := remote.read(32768):
                digest.update(chunk)
        return digest.hexdigest()

    def probe(self, folder: str, name: str) -> bool:
        """Dépose un petit fichier puis l'efface. Renvoie False s'il n'a pas pu être
        effacé : certains serveurs acceptent les dépôts sans autoriser la suppression."""
        with self.connect() as sftp:
            _ensure_remote_dir(sftp, folder)
            path = posixpath.join(folder, name)
            sftp.putfo(io.BytesIO(b"BridgeOps"), path, confirm=False)
            try:
                sftp.remove(path)
            except OSError:
                return False
            return True


def _ensure_remote_dir(sftp: paramiko.SFTPClient, folder: str) -> None:
    current = "/" if folder.startswith("/") else ""
    for segment in filter(None, folder.split("/")):
        current = posixpath.join(current, segment)
        try:
            sftp.stat(current)
        except FileNotFoundError:
            sftp.mkdir(current)
