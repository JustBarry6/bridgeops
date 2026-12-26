import smtplib
import ssl
import uuid
from email.message import EmailMessage

from celery.utils.log import get_task_logger
from kombu.exceptions import OperationalError

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.transfer import Transfer
from app.models.user import User
from app.workers.celery_app import celery_app

logger = get_task_logger(__name__)


def alert_if_automatic(transfer: Transfer) -> None:
    """Prévient par e-mail de l'échec d'un envoi automatique. Pour un envoi
    manuel, l'utilisateur est déjà devant l'écran."""
    if transfer.schedule_id is None or not settings.smtp_host:
        return
    try:
        send_failure_alert.delay(str(transfer.id))
    except OperationalError:
        logger.exception("Could not queue the alert for transfer %s", transfer.id)


def build_alert(transfer: Transfer, recipient: str) -> EmailMessage:
    name = " ".join(transfer.name.split())  # un en-tête ne peut pas contenir de retour à la ligne
    message = EmailMessage()
    message["Subject"] = f"BridgeOps : « {name} » n'a pas pu être envoyé"
    message["From"] = settings.alert_sender
    message["To"] = recipient
    message.set_content(
        f"L'envoi automatique « {name} » a échoué.\n\n"
        f"Raison : {transfer.error_message}\n\n"
        f"Voir le détail et réessayer : {settings.public_url}/dashboard/transfers/{transfer.id}\n"
    )
    return message


@celery_app.task(
    name="send_failure_alert",
    autoretry_for=(smtplib.SMTPException, OSError),
    retry_backoff=30,
    max_retries=5,
)
def send_failure_alert(transfer_id: str) -> None:
    with SessionLocal() as db:
        transfer = db.get(Transfer, uuid.UUID(transfer_id))
        if transfer is None:
            return
        message = build_alert(transfer, db.get(User, transfer.owner_id).email)

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=ssl.create_default_context())
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message)
