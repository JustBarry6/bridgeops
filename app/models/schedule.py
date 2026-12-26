import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Text, Time
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID

from app.core.database import Base


class ScheduleDays(str, enum.Enum):
    EVERY_DAY = "every_day"
    WEEKDAYS = "weekdays"


class Schedule(Base):
    """Envoi répété : chaque passage crée un Transfer ordinaire."""

    __tablename__ = "schedules"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(Text, nullable=False)
    source_connection_id = Column(UUID(as_uuid=True), ForeignKey("connections.id"), nullable=True)
    source = Column(Text, nullable=False)
    file_pattern = Column(Text, nullable=False)
    destination_connection_id = Column(UUID(as_uuid=True), ForeignKey("connections.id"), nullable=False)

    # L'heure est locale : « 8 h » doit rester 8 h après un changement d'heure.
    time_of_day = Column(Time, nullable=False)
    timezone = Column(Text, nullable=False)
    days = Column(
        SAEnum(ScheduleDays, values_callable=lambda e: [i.value for i in e]),
        nullable=False,
    )
    next_run_at = Column(DateTime, nullable=False, index=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=lambda: datetime.now(UTC))

    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
