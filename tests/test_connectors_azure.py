import hashlib
import uuid

import pytest

from app.connectors.location import AzureLocation
from app.core.config import settings


@pytest.fixture
def azure() -> AzureLocation:
    return AzureLocation({"connection_string": settings.demo_azure_connection_string})


@pytest.mark.parametrize("subfolder", ["", "/2026/12"])
def test_round_trip_on_azurite(azure, tmp_path, subfolder):
    folder = f"pytest-{uuid.uuid4().hex}{subfolder}"
    original = tmp_path / "original.txt"
    original.write_text("bonjour")

    azure.upload(str(original), folder, "rapport.txt")
    assert azure.list_files(folder) == ["rapport.txt"]

    azure.download(folder, "rapport.txt", str(tmp_path / "copie.txt"))
    assert (tmp_path / "copie.txt").read_text() == "bonjour"
    assert azure.sha256(folder, "rapport.txt") == hashlib.sha256(b"bonjour").hexdigest()

    assert azure.probe(folder, "test.txt") is True
    assert azure.list_files(folder) == ["rapport.txt"]
