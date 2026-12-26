from app.core.database import SessionLocal
from app.services.schedules import run_due
from app.workers.celery_app import celery_app


@celery_app.task(name="run_due_schedules")
def run_due_schedules() -> int:
    with SessionLocal() as db:
        return run_due(db)
