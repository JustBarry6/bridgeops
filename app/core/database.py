from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

from app.core.config import settings

# Les colonnes DateTime stockent de l'UTC sans fuseau : la session doit être en
# UTC pour que PostgreSQL ne décale pas les dates à l'écriture.
engine = create_engine(settings.database_url, connect_args={"options": "-c timezone=utc"})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def ensure_legacy_schema_compatibility() -> None:
    with engine.begin() as connection:
        inspector = inspect(connection)
        if "transfers" not in inspector.get_table_names():
            return

        columns = {column["name"] for column in inspector.get_columns("transfers")}
        if "file_pattern" not in columns:
            connection.execute(text("ALTER TABLE transfers ADD COLUMN file_pattern TEXT"))
        if "scheduled_at" not in columns:
            connection.execute(text("ALTER TABLE transfers ADD COLUMN scheduled_at TIMESTAMP"))
        if "celery_task_id" not in columns:
            connection.execute(text("ALTER TABLE transfers ADD COLUMN celery_task_id TEXT"))
        if "heartbeat_at" not in columns:
            connection.execute(text("ALTER TABLE transfers ADD COLUMN heartbeat_at TIMESTAMP"))
        if "recovery_count" not in columns:
            connection.execute(
                text("ALTER TABLE transfers ADD COLUMN recovery_count INTEGER NOT NULL DEFAULT 0")
            )

        if engine.dialect.name == "postgresql":
            enum_types = connection.execute(
                text(
                    """
                    SELECT t.typname
                    FROM pg_type t
                    JOIN pg_enum e ON t.oid = e.enumtypid
                    GROUP BY t.typname
                    HAVING bool_or(e.enumlabel = 'queued')
                       AND bool_or(e.enumlabel = 'running')
                       AND bool_or(e.enumlabel = 'completed')
                       AND bool_or(e.enumlabel = 'failed')
                    """
                )
            ).fetchall()
            for (type_name,) in enum_types:
                quoted_type_name = connection.dialect.identifier_preparer.quote(type_name)
                for label in ("scheduled", "cancelled"):
                    connection.execute(
                        text(f"ALTER TYPE {quoted_type_name} ADD VALUE IF NOT EXISTS '{label}'")
                    )


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()