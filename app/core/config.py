from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env")

    database_url: str
    redis_url: str
    azure_storage_connection_string: str = "UseDevelopmentStorage=true"
    jwt_secret_key: str = "change-me"
    fernet_key: str = "change-me"
    simulate_failure: bool = False
    allow_public_registration: bool = True

    # Seul dossier du serveur dont les fichiers peuvent servir de source locale.
    local_source_root: str = "sample-files"

    # Un transfert « running » sans signal depuis stale_after_seconds est
    # considéré comme abandonné (worker tué, machine redémarrée...).
    heartbeat_interval_seconds: int = 10
    stale_after_seconds: int = 60
    recovery_check_interval_seconds: int = 30


settings = Settings()