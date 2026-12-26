import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Text
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import UUID

from app.core.database import Base


class ConnectionType(str, enum.Enum):
    SFTP = "sftp"
    AZURE_BLOB = "azure_blob"


class Connection(Base):
    __tablename__ = "connections"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(Text, nullable=False)
    type = Column(
        SAEnum(ConnectionType, values_callable=lambda e: [i.value for i in e]),
        nullable=False,
    )
    # JSON chiffré : {host, port, username, password|private_key} pour SFTP,
    # {connection_string} pour Azure Blob.
    encrypted_credentials = Column(Text, nullable=False)
    # Où ranger les fichiers envoyés : dossier SFTP ou conteneur Azure.
    default_path = Column(Text, nullable=True)
    # Clé publique du serveur SFTP, enregistrée à la première connexion.
    host_key = Column(Text, nullable=True)
    is_demo = Column(Boolean, nullable=False, default=False, server_default="false")
    created_at = Column(DateTime, default=lambda: datetime.now(UTC))

    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)