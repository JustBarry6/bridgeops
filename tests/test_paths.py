import uuid

import pytest

from app.core.config import settings
from app.core.paths import PathNotAllowedError, resolve_local_source, resolve_within
from app.models.connection import Connection, ConnectionType
from app.models.transfer import Transfer
from app.workers import tasks


@pytest.fixture
def source_root(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    (root / "ok.txt").write_text("ok")
    (tmp_path / "secret.txt").write_text("secret")
    monkeypatch.setattr(settings, "local_source_root", str(root))
    return root


def test_file_inside_root_is_allowed(source_root):
    assert resolve_local_source(source_root / "ok.txt") == (source_root / "ok.txt").resolve()


def test_paths_outside_root_are_rejected(source_root):
    (source_root / "link.txt").symlink_to(source_root.parent / "secret.txt")
    for path in ("/etc/passwd", source_root / "../secret.txt", source_root / "link.txt", f"{source_root}-other/a"):
        with pytest.raises(PathNotAllowedError):
            resolve_local_source(path)


def test_file_pattern_cannot_escape_root(source_root, tmp_path):
    transfer = Transfer(id=uuid.uuid4(), source=str(source_root), file_pattern="../*.txt", destination="out")
    with pytest.raises(PathNotAllowedError):
        tasks._resolve_source_files(transfer, None, str(tmp_path))


def test_remote_blob_name_cannot_write_outside_tmpdir(tmp_path, monkeypatch):
    monkeypatch.setattr(tasks, "decrypt", lambda _: '{"connection_string": "x"}')
    monkeypatch.setattr(tasks, "list_azure_files", lambda **_: ["../evil.txt"])
    downloads = []
    monkeypatch.setattr(tasks, "download_from_azure_blob", lambda **kwargs: downloads.append(kwargs))
    connection = Connection(type=ConnectionType.AZURE_BLOB, encrypted_credentials="x")
    transfer = Transfer(id=uuid.uuid4(), source="container", file_pattern="*", destination="out")

    with pytest.raises(PathNotAllowedError):
        tasks._resolve_source_files(transfer, connection, str(tmp_path / "work"))
    assert downloads == []


def test_resolve_within_accepts_nested_path(tmp_path):
    assert resolve_within(tmp_path, tmp_path / "a/b.txt") == (tmp_path / "a/b.txt").resolve()


@pytest.mark.parametrize("source", ["/etc/passwd", ".env", "sample-files/../.env"])
def test_api_rejects_source_outside_root(authenticated_client, source):
    response = authenticated_client.post("/transfers", json={"source": source, "destination": "transfers"})
    assert response.status_code == 422
