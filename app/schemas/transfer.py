import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.transfer import TransferStatus


class TransferCreate(BaseModel):
    """`source` et `destination` sont des dossiers : un chemin en SFTP,
    « conteneur » ou « conteneur/préfixe » dans Azure."""

    name: str | None = None
    source_connection_id: uuid.UUID
    source: str
    file_pattern: str = Field(default="*", min_length=1)
    destination_connection_id: uuid.UUID
    destination: str


class TransferOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str | None = None
    flow_id: uuid.UUID | None = None
    source_connection_id: uuid.UUID | None = None
    destination_connection_id: uuid.UUID | None = None
    source: str
    file_pattern: str | None = None
    destination: str
    status: TransferStatus
    retry_count: int
    planned_at: datetime | None = None
    deadline_at: datetime | None = None
    sent_at: datetime | None = None
    verified_at: datetime | None = None
    error_message: str | None = None
    log: str
    created_at: datetime
    updated_at: datetime
