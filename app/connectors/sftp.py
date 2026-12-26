import hashlib
import io
import posixpath
import socket
import stat
from pathlib import Path

import paramiko

CONNECT_TIMEOUT_SECONDS = 10
IDLE_TIMEOUT_SECONDS = 30


def _connect(host, port, username, password=None, private_key=None) -> paramiko.Transport:
    # Sans délai maximal, un serveur muet bloquerait le worker indéfiniment.
    transport = paramiko.Transport(socket.create_connection((host, port), timeout=CONNECT_TIMEOUT_SECONDS))
    try:
        _authenticate(transport, username, password, private_key)
    except BaseException:
        transport.close()
        raise
    return transport


def _open_sftp(transport: paramiko.Transport) -> paramiko.SFTPClient:
    sftp = paramiko.SFTPClient.from_transport(transport)
    sftp.get_channel().settimeout(IDLE_TIMEOUT_SECONDS)
    return sftp


def _authenticate(transport, username, password, private_key) -> None:
    if private_key:
        pkey = paramiko.RSAKey.from_private_key(io.StringIO(private_key))
        transport.connect(username=username, pkey=pkey)
    elif password:
        transport.connect(username=username, password=password)
    else:
        raise ValueError("Either 'password' or 'private_key' must be provided")


def _ensure_remote_dir(sftp: paramiko.SFTPClient, remote_dir: str) -> None:
    path = remote_dir.strip()
    if not path:
        return

    normalized = path.lstrip("/")
    if not normalized:
        return

    current = "/" if path.startswith("/") else ""
    for segment in normalized.split("/"):
        if not segment:
            continue
        current = posixpath.join(current, segment) if current else segment
        try:
            sftp.stat(current)
        except FileNotFoundError:
            sftp.mkdir(current)


def upload_file(
    source_path: str,
    remote_path: str,
    host: str,
    port: int,
    username: str,
    password: str | None = None,
    private_key: str | None = None,
) -> None:
    local_path = Path(source_path)
    if not local_path.exists():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    transport = _connect(host, port, username, password, private_key)
    try:
        sftp = _open_sftp(transport)
        try:
            remote_dir = posixpath.dirname(remote_path)
            _ensure_remote_dir(sftp, remote_dir)
            sftp.put(str(local_path), remote_path)
        finally:
            sftp.close()
    finally:
        transport.close()


def download_file(
    remote_path: str,
    local_path: str,
    host: str,
    port: int,
    username: str,
    password: str | None = None,
    private_key: str | None = None,
) -> None:
    transport = _connect(host, port, username, password, private_key)
    try:
        sftp = _open_sftp(transport)
        try:
            sftp.get(remote_path, local_path)
        finally:
            sftp.close()
    finally:
        transport.close()


def list_files(
    remote_dir: str,
    host: str,
    port: int,
    username: str,
    password: str | None = None,
    private_key: str | None = None,
) -> list[str]:
    transport = _connect(host, port, username, password, private_key)
    try:
        sftp = _open_sftp(transport)
        try:
            entries = sftp.listdir_attr(remote_dir)
            return [entry.filename for entry in entries if stat.S_ISREG(entry.st_mode)]
        finally:
            sftp.close()
    finally:
        transport.close()


def file_sha256(
    remote_path: str,
    host: str,
    port: int,
    username: str,
    password: str | None = None,
    private_key: str | None = None,
) -> str:
    """Relit le fichier distant pour calculer son empreinte."""
    transport = _connect(host, port, username, password, private_key)
    try:
        digest = hashlib.sha256()
        with _open_sftp(transport) as sftp, sftp.open(remote_path, "rb") as remote:
            remote.prefetch()
            while chunk := remote.read(32768):
                digest.update(chunk)
        return digest.hexdigest()
    finally:
        transport.close()


def probe(
    remote_dir: str,
    filename: str,
    host: str,
    port: int,
    username: str,
    password: str | None = None,
    private_key: str | None = None,
) -> bool:
    """Dépose un petit fichier puis l'efface. Renvoie False s'il n'a pas pu être
    effacé : certains serveurs acceptent les dépôts sans autoriser la suppression."""
    transport = _connect(host, port, username, password, private_key)
    try:
        with _open_sftp(transport) as sftp:
            _ensure_remote_dir(sftp, remote_dir)
            remote_path = posixpath.join(remote_dir.strip(), filename)
            sftp.putfo(io.BytesIO(b"BridgeOps"), remote_path, confirm=False)
            try:
                sftp.remove(remote_path)
            except OSError:
                return False
            return True
    finally:
        transport.close()
