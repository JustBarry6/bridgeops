from pathlib import Path

from app.core.config import settings


class PathNotAllowedError(ValueError):
    """Le chemin demandé sort du dossier autorisé."""


def resolve_within(root: str | Path, candidate: str | Path) -> Path:
    """Résout `candidate` (liens symboliques et « .. » compris) et refuse tout
    chemin situé hors de `root`."""
    resolved = Path(candidate).resolve()
    if not resolved.is_relative_to(Path(root).resolve()):
        raise PathNotAllowedError(f"Path outside the allowed directory: {candidate}")
    return resolved


def resolve_local_source(source: str | Path) -> Path:
    resolved = resolve_within(settings.local_source_root, source)
    # Même si local_source_root est très large, data_dir contient les secrets et
    # les fichiers déposés par les autres utilisateurs.
    if resolved.is_relative_to(settings.data_dir.resolve()):
        raise PathNotAllowedError(f"Path outside the allowed directory: {source}")
    return resolved


def resolve_upload(source: str | Path) -> Path:
    return resolve_within(settings.uploads_dir, source)
