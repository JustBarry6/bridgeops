import smtplib
import ssl
import uuid
from datetime import UTC
from email import policy
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from celery.utils.log import get_task_logger
from kombu.exceptions import OperationalError

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.flow import Flow
from app.models.transfer import Transfer
from app.models.user import User
from app.services.runs import blocked_flows
from app.workers.celery_app import celery_app

logger = get_task_logger(__name__)


def send_failure_alert(run: Transfer) -> None:
    _queue_alert(run, "failed")


def send_late_alert(run: Transfer) -> None:
    _queue_alert(run, "late")


def _queue_alert(run: Transfer, kind: str) -> None:
    # Pour un envoi fait à la main, l'utilisateur est déjà devant l'écran.
    if run.flow_id is None or not settings.smtp_host:
        return
    try:
        send_alert.delay(str(run.id), kind)
    except OperationalError:
        logger.exception("Could not queue the alert for transfer %s", run.id)


def build_alert(run: Transfer, kind: str, recipient: str, timezone: str, blocked: list[str]) -> EmailMessage:
    name = " ".join(run.name.split())  # un en-tête ne peut pas contenir de retour à la ligne
    if kind == "late":
        deadline = run.deadline_at.replace(tzinfo=UTC).astimezone(ZoneInfo(timezone)).strftime("%H:%M")
        subject = f"« {name} » est en retard"
        lines = [f"« {name} » devait être arrivé avant {deadline}. Il est toujours en cours."]
        if run.error_message:
            lines.append(f"Dernier problème : {run.error_message}")
    else:
        subject = f"« {name} » n'est pas arrivé"
        lines = [f"« {name} » a échoué.", f"Raison : {run.error_message}"]
    if blocked:
        lines.append(f"En attente à cause de lui : {', '.join(blocked)}.")
    lines.append(f"Voir le détail et réessayer : {settings.public_url}/dashboard/transfers/{run.id}")

    # Un objet coupé sur deux lignes s'affiche avec un espace en trop dans certaines messageries.
    message = EmailMessage(policy=policy.default.clone(max_line_length=998))
    message["Subject"] = f"BridgeOps : {subject}"
    message["From"] = settings.alert_sender
    message["To"] = recipient
    message.set_content("\n\n".join(lines) + "\n", cte="quoted-printable")
    return message


@celery_app.task(
    name="send_alert",
    autoretry_for=(smtplib.SMTPException, OSError),
    retry_backoff=30,
    max_retries=5,
)
def send_alert(transfer_id: str, kind: str) -> None:
    with SessionLocal() as db:
        run = db.get(Transfer, uuid.UUID(transfer_id))
        flow = db.get(Flow, run.flow_id) if run and run.flow_id else None
        if flow is None:  # flux supprimé entre-temps
            return
        blocked = [blocked_flow.name for blocked_flow in blocked_flows(db, flow.id)]
        message = build_alert(run, kind, db.get(User, run.owner_id).email, flow.timezone, blocked)

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=ssl.create_default_context())
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message)
