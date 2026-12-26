import hashlib
from pathlib import Path

from azure.core.exceptions import AzureError
from azure.storage.blob import BlobServiceClient, ContainerClient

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


def endpoint(connection_string: str) -> str:
    return _get_blob_service_client(connection_string).url


def _ensure_container(client: BlobServiceClient, container_name: str) -> ContainerClient:
    container_client = client.get_container_client(container_name)
    if not container_client.exists():
        container_client.create_container()
    return container_client


def upload_file(source_path: str, container_name: str, blob_name: str, connection_string: str) -> None:
    path = Path(source_path)
    if not path.exists():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    container_client = _ensure_container(_get_blob_service_client(connection_string), container_name)
    with open(path, "rb") as data:
        container_client.upload_blob(blob_name, data, overwrite=True, validate_content=True)


def download_file(container_name: str, blob_name: str, local_path: str, connection_string: str) -> None:
    blob_client = _get_blob_service_client(connection_string).get_blob_client(container_name, blob_name)
    with open(local_path, "wb") as f:
        blob_client.download_blob().readinto(f)


def list_files(container_name: str, prefix: str, connection_string: str) -> list[str]:
    container_client = _get_blob_service_client(connection_string).get_container_client(container_name)
    return [blob.name for blob in container_client.list_blobs(name_starts_with=prefix or None)]


def file_sha256(container_name: str, blob_name: str, connection_string: str) -> str:
    """Relit le blob pour calculer son empreinte."""
    client = _get_blob_service_client(connection_string)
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
