from app.core.database import SessionLocal
from app.services.flows import alert_late_runs, look_again_for_files, start_due_flows
from app.workers.celery_app import celery_app


@celery_app.task(name="plan")
def plan() -> None:
    """Le planificateur : appelé toutes les quelques secondes par Celery Beat."""
    with SessionLocal() as db:
        start_due_flows(db)
        look_again_for_files(db)
        alert_late_runs(db)
