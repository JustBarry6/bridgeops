from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

from app.core.config import settings

# Les colonnes DateTime stockent de l'UTC sans fuseau : la session doit être en
# UTC pour que PostgreSQL ne décale pas les dates à l'écriture.
engine = create_engine(settings.database_url, connect_args={"options": "-c timezone=utc"})
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# Colonnes ajoutées après la première version, pour les bases déjà créées.
ADDED_COLUMNS = {
    "users": {"demo_recipients_added": "BOOLEAN NOT NULL DEFAULT FALSE"},
    "connections": {
        "default_path": "TEXT",
        "host_key": "TEXT",
        "is_demo": "BOOLEAN NOT NULL DEFAULT FALSE",
    },
    "transfers": {
        "file_pattern": "TEXT",
        "scheduled_at": "TIMESTAMP",
        "celery_task_id": "TEXT",
        "heartbeat_at": "TIMESTAMP",
        "recovery_count": "INTEGER NOT NULL DEFAULT 0",
        "is_upload": "BOOLEAN NOT NULL DEFAULT FALSE",
        "file_size": "BIGINT",
        "file_names": "JSON",
        "sent_at": "TIMESTAMP",
        "verified_at": "TIMESTAMP",
        "next_attempt_at": "TIMESTAMP",
        "error_message": "TEXT",
        "flow_id": "UUID REFERENCES flows(id) ON DELETE SET NULL",
        "parent_run_id": "UUID REFERENCES transfers(id)",
        "planned_at": "TIMESTAMP",
        "deadline_at": "TIMESTAMP",
        "late_alerted_at": "TIMESTAMP",
    },
}


def ensure_legacy_schema_compatibility() -> None:
    with engine.begin() as connection:
        tables = inspect(connection).get_table_names()
        for table, columns in ADDED_COLUMNS.items():
            if table not in tables:
                continue
            for name, definition in columns.items():
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {definition}"))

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
                for label in ("scheduled", "cancelled", "waiting"):
                    connection.execute(
                        text(f"ALTER TYPE {quoted_type_name} ADD VALUE IF NOT EXISTS '{label}'")
                    )


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()