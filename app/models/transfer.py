import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    Text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID

from app.core.database import Base
from app.models.flow import Flow  # noqa: F401
from app.models.user import User  # noqa: F401


class TransferStatus(str, enum.Enum):
    SCHEDULED = "scheduled"  # ancien envoi unique programmé, remplacé par les flux
    WAITING = "waiting"  # le fichier à envoyer n'est pas encore là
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
    # Fichier déposé depuis le navigateur : source est alors un chemin de uploads_dir.
    is_upload = Column(Boolean, nullable=False, default=False, server_default="false")
    file_size = Column(BigInteger, nullable=True)
    file_pattern = Column(Text, nullable=True)
    # Noms des fichiers trouvés par le dernier essai.
    file_names = Column(JSON, nullable=True)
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
    sent_at = Column(DateTime, nullable=True)
    verified_at = Column(DateTime, nullable=True)
    next_attempt_at = Column(DateTime, nullable=True)
    # Explication de l'échec destinée à l'utilisateur ; le détail technique va dans log.
    error_message = Column(Text, nullable=True)
    log = Column(Text, default="")
    created_at = Column(DateTime, default=lambda: datetime.now(UTC))
    updated_at = Column(DateTime, default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC))

    # Renseignés quand le transfert est le passage d'un flux.
    flow_id = Column(UUID(as_uuid=True), ForeignKey("flows.id", ondelete="SET NULL"), nullable=True, index=True)
    parent_run_id = Column(UUID(as_uuid=True), ForeignKey("transfers.id"), nullable=True)
    planned_at = Column(DateTime, nullable=True)
    deadline_at = Column(DateTime, nullable=True)
    late_alerted_at = Column(DateTime, nullable=True)
    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)