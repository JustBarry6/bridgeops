from celery import Celery

from app.core.config import settings

celery_app = Celery(
    "bridgeops",
    broker=settings.redis_url,
    backend=settings.redis_url,
)

# Chargé par le worker seulement : ce module dépend des services, qui dépendent des tâches.
celery_app.conf.imports = ("app.workers.schedules",)

celery_app.conf.beat_schedule = {
    "run-due-schedules": {
        "task": "run_due_schedules",
        "schedule": settings.schedule_check_interval_seconds,
        "options": {"expires": settings.schedule_check_interval_seconds},
    },
    "recover-stale-transfers": {
        "task": "recover_stale_transfers",
        "schedule": settings.recovery_check_interval_seconds,
        # Inutile d'empiler les vérifications si aucun worker n'est disponible.
        "options": {"expires": settings.recovery_check_interval_seconds},
    },
}

# Importé ici pour que Celery enregistre les tâches au démarrage du worker.
from app.workers import tasks  # noqa: F401