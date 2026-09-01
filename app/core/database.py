from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import declarative_base, sessionmaker

from app.core.config import settings

engine = create_engine(settings.database_url)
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


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()