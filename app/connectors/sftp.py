import io
import posixpath
import stat
from pathlib import Path

import paramiko


def _connect(host, port, username, password=None, private_key=None) -> paramiko.Transport:
    transport = paramiko.Transport((host, port))
    if private_key:
        pkey = paramiko.RSAKey.from_private_key(io.StringIO(private_key))
        transport.connect(username=username, pkey=pkey)
    elif password:
        transport.connect(username=username, password=password)
    else:
        raise ValueError("Either 'password' or 'private_key' must be provided")
    return transport


def _ensure_remote_dir(sftp: paramiko.SFTPClient, remote_dir: str) -> None:
    path = remote_dir.strip()
    if not path:
        return

    normalized = path.lstrip("/")
    if not normalized:
        return

    current = ""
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
        sftp = paramiko.SFTPClient.from_transport(transport)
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
        sftp = paramiko.SFTPClient.from_transport(transport)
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
        sftp = paramiko.SFTPClient.from_transport(transport)
        try:
            entries = sftp.listdir_attr(remote_dir)
            return [entry.filename for entry in entries if stat.S_ISREG(entry.st_mode)]
        finally:
            sftp.close()
    finally:
        transport.close()