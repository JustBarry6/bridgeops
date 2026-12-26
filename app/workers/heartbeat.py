import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime

from celery.utils.log import get_task_logger
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.transfer import Transfer

logger = get_task_logger(__name__)


def _beat(transfer_id: uuid.UUID) -> None:
    with SessionLocal() as db:
        db.execute(
            update(Transfer).where(Transfer.id == transfer_id).values(heartbeat_at=datetime.now(UTC))
        )
        db.commit()


@contextmanager
def transfer_heartbeat(transfer_id: uuid.UUID):
    """Signale régulièrement en base que le transfert est toujours pris en charge.

    Si le worker meurt, le signal s'arrête et `recover_stale_transfers` peut
    distinguer un transfert abandonné d'un transfert simplement long.
    """
    stop = threading.Event()

    def run() -> None:
        while not stop.wait(settings.heartbeat_interval_seconds):
            try:
                _beat(transfer_id)
            except SQLAlchemyError:
                logger.exception("Heartbeat failed for transfer %s", transfer_id)

    thread = threading.Thread(target=run, name=f"heartbeat-{transfer_id}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
