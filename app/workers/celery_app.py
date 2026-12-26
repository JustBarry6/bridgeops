from celery import Celery

from app.core.config import settings

celery_app = Celery(
    "bridgeops",
    broker=settings.redis_url,
    backend=settings.redis_url,
)

celery_app.conf.beat_schedule = {
    "recover-stale-transfers": {
        "task": "recover_stale_transfers",
        "schedule": settings.recovery_check_interval_seconds,
        # Inutile d'empiler les vérifications si aucun worker n'est disponible.
        "options": {"expires": settings.recovery_check_interval_seconds},
    },
}

# Importé ici pour que Celery enregistre les tâches au démarrage du worker.
from app.workers import tasks  # noqa: F401