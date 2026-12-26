import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID

from app.core.database import Base
from app.models.user import User  # noqa: F401


class TransferStatus(str, enum.Enum):
    SCHEDULED = "scheduled"
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class Transfer(Base):
    __tablename__ = "transfers"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(Text, nullable=True)
    source_connection_id = Column(UUID(as_uuid=True), ForeignKey("connections.id"), nullable=True)
    destination_connection_id = Column(UUID(as_uuid=True), ForeignKey("connections.id"), nullable=True)
    source = Column(Text, nullable=False)
    file_pattern = Column(Text, nullable=True)
    destination = Column(Text, nullable=False)
    scheduled_at = Column(DateTime, nullable=True)
    celery_task_id = Column(Text, nullable=True)
    status = Column(
        SAEnum(TransferStatus, values_callable=lambda e: [i.value for i in e]),
        default=TransferStatus.QUEUED,
        nullable=False,
    )
    retry_count = Column(Integer, default=0)
    heartbeat_at = Column(DateTime, nullable=True)
    recovery_count = Column(Integer, nullable=False, default=0, server_default="0")
    priority = Column(Integer, default=0)
    log = Column(Text, default="")
    created_at = Column(DateTime, default=lambda: datetime.now(UTC))
    updated_at = Column(DateTime, default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))

    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)