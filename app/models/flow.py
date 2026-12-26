import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Text,
    Time,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID

from app.core.database import Base


class FlowTrigger(str, enum.Enum):
    TIME = "time"  # à une heure donnée
    AFTER = "after"  # quand les fichiers d'un autre flux sont arrivés
    MANUAL = "manual"


class FlowDays(str, enum.Enum):
    EVERY_DAY = "every_day"
    WEEKDAYS = "weekdays"


def _enum(type_):
    return SAEnum(type_, values_callable=lambda e: [i.value for i in e])


class Flow(Base):
    """Ce qui doit partir, quand, vers où, et jusqu'à quelle heure au plus tard.
    Chaque passage d'un flux est un Transfer."""

    __tablename__ = "flows"
    __table_args__ = (
        CheckConstraint(
            "trigger <> 'time' OR (time_of_day IS NOT NULL AND days IS NOT NULL AND next_run_at IS NOT NULL)",
            name="time_trigger_is_complete",
        ),
        CheckConstraint("(trigger = 'after') = (after_flow_id IS NOT NULL)", name="after_trigger_is_complete"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(Text, nullable=False)
    source_connection_id = Column(UUID(as_uuid=True), ForeignKey("connections.id"), nullable=False)
    source_folder = Column(Text, nullable=False)
    file_pattern = Column(Text, nullable=False)
    destination_connection_id = Column(UUID(as_uuid=True), ForeignKey("connections.id"), nullable=False)
    destination_folder = Column(Text, nullable=False)

    trigger = Column(_enum(FlowTrigger), nullable=False)
    after_flow_id = Column(UUID(as_uuid=True), ForeignKey("flows.id"), nullable=True, index=True)
    # Les heures sont locales : « 8 h » doit rester 8 h après un changement d'heure.
    timezone = Column(Text, nullable=False)
    time_of_day = Column(Time, nullable=True)
    days = Column(_enum(FlowDays), nullable=True)
    next_run_at = Column(DateTime, nullable=True, index=True)
    # Heure limite d'arrivée. Avant elle, un fichier absent est attendu ; après, c'est un retard.
    deadline = Column(Time, nullable=True)

    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=lambda: datetime.now(UTC))
    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False, index=True)
