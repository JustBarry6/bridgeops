import os
import uuid
from dataclasses import replace
from unittest.mock import patch

import paramiko
import pytest

from app.connectors.sftp import HostKeyChangedError, SftpServer


@pytest.fixture
def server() -> SftpServer:
    return SftpServer(
        host=os.environ.get("SFTP_TEST_HOST", "sftp-test"),
        port=int(os.environ.get("SFTP_TEST_PORT", "22")),
        username="testuser",
        password="testpass",
        allow_private=True,
    )


def test_round_trip(server, tmp_path):
    folder = f"upload/pytest-{uuid.uuid4().hex}/2026"
    original = tmp_path / "original.txt"
    original.write_text("bonjour")

    server.upload(str(original), folder, "rapport.txt")
    assert server.list_files(folder) == ["rapport.txt"]
    server.download(folder, "rapport.txt", str(tmp_path / "copie.txt"))
    assert (tmp_path / "copie.txt").read_text() == "bonjour"


def test_wrong_password_raises_and_keeps_no_identity(server):
    keys = []
    with pytest.raises(paramiko.AuthenticationException):
        replace(server, password="wrong", remember_key=keys.append).list_files("upload")
    assert keys == []


def test_identity_is_remembered_then_accepted(server):
    keys = []
    server.list_files("upload")
    replace(server, remember_key=keys.append).list_files("upload")
    replace(server, host_key=keys[0], remember_key=keys.append).list_files("upload")
    assert len(keys) == 1


@pytest.mark.parametrize("same_type", [True, False])
def test_password_is_never_sent_to_another_server(server, same_type):
    keys = []
    replace(server, remember_key=keys.append).list_files("upload")
    real_type = keys[0].split()[0]
    other = paramiko.RSAKey.generate(2048) if real_type == "ssh-rsa" else paramiko.ECDSAKey.generate()
    known = f"{real_type if same_type else 'ecdsa-sha2-nistp521'} {other.get_base64()}"

    with (
        patch.object(paramiko.Transport, "auth_password") as auth_password,
        pytest.raises(HostKeyChangedError),
    ):
        replace(server, host_key=known).list_files("upload")
    auth_password.assert_not_called()
