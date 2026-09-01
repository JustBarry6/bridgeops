import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.transfer import TransferStatus


class TransferCreate(BaseModel):
    name: str | None = None
    source_connection_id: uuid.UUID | None = None
    destination_connection_id: uuid.UUID | None = None
    source: str
    file_pattern: str | None = None
    destination: str


class TransferOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str | None = None
    source_connection_id: uuid.UUID | None = None
    destination_connection_id: uuid.UUID | None = None
    source: str
    file_pattern: str | None = None
    destination: str
    status: TransferStatus
    retry_count: int
    log: str
    created_at: datetime
    updated_at: datetime