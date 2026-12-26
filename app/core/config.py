import os
import secrets
import tempfile
from collections.abc import Callable
from pathlib import Path

from cryptography.fernet import Fernet
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _load_or_create_secret(path: Path, generate: Callable[[], str]) -> str:
    """Lit un secret local, ou le crée. L'API et le worker peuvent démarrer en
    même temps : le lien garantit qu'un seul des deux secrets est retenu."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent)  # créé en mode 0600
        try:
            with os.fdopen(fd, "w") as tmp:
                tmp.write(generate())
            os.link(tmp_name, path)
        except FileExistsError:
            pass
        finally:
            os.unlink(tmp_name)
    return path.read_text().strip()


def _is_placeholder(value: str) -> bool:
    return value in ("", "change-me") or value.startswith("<")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    redis_url: str
    azure_storage_connection_string: str = "UseDevelopmentStorage=true"

    # Laissés vides, ces deux secrets sont générés dans data_dir au premier démarrage.
    jwt_secret_key: str = ""
    fernet_key: str = ""

    simulate_failure: bool = False
    allow_public_registration: bool = True

    # Fichiers propres à l'application : secrets générés et fichiers déposés.
    data_dir: Path = Path("data")
    max_upload_mb: int = 100

    # Seul dossier du serveur dont les fichiers peuvent servir de source locale.
    local_source_root: str = "sample-files"

    # Destinataires prêts à l'emploi, ajoutés une fois à chaque compte.
    demo_recipients: bool = True
    demo_sftp_host: str = "sftp-test"
    demo_sftp_port: int = 22
    demo_sftp_username: str = "testuser"
    demo_sftp_password: str = "testpass"

    # Alertes par e-mail. Sans smtp_host, elles sont désactivées.
    smtp_host: str = ""
    smtp_port: int = 1025
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_starttls: bool = False
    alert_sender: str = "bridgeops@localhost"
    # Adresse de BridgeOps, pour les liens des e-mails.
    public_url: str = "http://localhost:8000"

    schedule_check_interval_seconds: int = 30

    # Un transfert « running » sans signal depuis stale_after_seconds est
    # considéré comme abandonné (worker tué, machine redémarrée...).
    heartbeat_interval_seconds: int = 10
    stale_after_seconds: int = 60
    recovery_check_interval_seconds: int = 30

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @model_validator(mode="after")
    def generate_missing_secrets(self):
        if _is_placeholder(self.jwt_secret_key):
            self.jwt_secret_key = _load_or_create_secret(
                self.data_dir / "jwt_secret", lambda: secrets.token_urlsafe(48)
            )
        if _is_placeholder(self.fernet_key):
            self.fernet_key = _load_or_create_secret(
                self.data_dir / "fernet_key", lambda: Fernet.generate_key().decode()
            )
        return self


settings = Settings()
