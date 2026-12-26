import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, field_validator

from app.models.transfer import TransferStatus


class TransferCreate(BaseModel):
    name: str | None = None
    source_connection_id: uuid.UUID | None = None
    destination_connection_id: uuid.UUID | None = None
    source: str
    file_pattern: str | None = None
    destination: str
    scheduled_at: datetime | None = None

    @field_validator("scheduled_at")
    @classmethod
    def scheduled_at_must_be_future(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return value
        compare_value = value if value.tzinfo else value.replace(tzinfo=UTC)
        if compare_value <= datetime.now(UTC):
            raise ValueError("scheduled_at must be in the future")
        return value


class TransferOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str | None = None
    source_connection_id: uuid.UUID | None = None
    destination_connection_id: uuid.UUID | None = None
    source: str
    file_pattern: str | None = None
    destination: str
    scheduled_at: datetime | None = None
    status: TransferStatus
    retry_count: int
    sent_at: datetime | None = None
    verified_at: datetime | None = None
    error_message: str | None = None
    log: str
    created_at: datetime
    updated_at: datetime