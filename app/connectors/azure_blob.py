import hashlib
from pathlib import Path

from azure.core.exceptions import AzureError
from azure.storage.blob import BlobServiceClient, ContentSettings

from app.core.config import settings

AZURITE_COMPATIBLE_API_VERSION = "2023-11-03"


def _get_blob_service_client(connection_string: str) -> BlobServiceClient:
    return BlobServiceClient.from_connection_string(
        connection_string,
        api_version=AZURITE_COMPATIBLE_API_VERSION,
        # Les nouvelles tentatives sont gérées par le worker, qui les rend visibles.
        retry_total=1,
        connection_timeout=10,
        read_timeout=30,
    )


def _ensure_container(client: BlobServiceClient, container_name: str):
    container_client = client.get_container_client(container_name)
    if not container_client.exists():
        container_client.create_container()
    return container_client


def _file_md5(path: Path) -> str:
    hash_md5 = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            hash_md5.update(chunk)
    return hash_md5.hexdigest()


def upload_file(
    source_path: str,
    container_name: str,
    transfer_id: str,
    connection_string: str | None = None,
) -> tuple[str, str]:
    path = Path(source_path)
    if not path.exists():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    connection_string = connection_string or settings.azure_storage_connection_string
    blob_name = f"{transfer_id}_{path.name}"

    client = _get_blob_service_client(connection_string)
    container_client = _ensure_container(client, container_name)
    blob_client = container_client.get_blob_client(blob_name)
    local_hash = _file_md5(path)

    with open(path, "rb") as data:
        blob_client.upload_blob(
            data, overwrite=True, validate_content=True,
            content_settings=ContentSettings(content_type="application/octet-stream"),
        )

    return blob_name, local_hash


def download_file(
    container_name: str,
    blob_name: str,
    local_path: str,
    connection_string: str | None = None,
) -> None:
    connection_string = connection_string or settings.azure_storage_connection_string
    client = _get_blob_service_client(connection_string)
    blob_client = client.get_container_client(container_name).get_blob_client(blob_name)

    with open(local_path, "wb") as f:
        f.write(blob_client.download_blob().readall())


def list_files(
    container_name: str,
    prefix: str = "",
    connection_string: str | None = None,
) -> list[str]:
    connection_string = connection_string or settings.azure_storage_connection_string
    client = _get_blob_service_client(connection_string)
    container_client = client.get_container_client(container_name)

    return [blob.name for blob in container_client.list_blobs(name_starts_with=prefix or None)]


def file_sha256(container_name: str, blob_name: str, connection_string: str | None = None) -> str:
    """Relit le blob pour calculer son empreinte."""
    client = _get_blob_service_client(connection_string or settings.azure_storage_connection_string)
    digest = hashlib.sha256()
    for chunk in client.get_blob_client(container_name, blob_name).download_blob().chunks():
        digest.update(chunk)
    return digest.hexdigest()


def probe(container_name: str, blob_name: str, connection_string: str) -> bool:
    """Dépose un petit blob puis l'efface. Renvoie False s'il n'a pas pu être effacé."""
    container_client = _ensure_container(_get_blob_service_client(connection_string), container_name)
    blob_client = container_client.get_blob_client(blob_name)
    blob_client.upload_blob(b"BridgeOps")
    try:
        blob_client.delete_blob()
    except AzureError:
        return False
    return True
