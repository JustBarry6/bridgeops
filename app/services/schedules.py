import posixpath
import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.paths import PathNotAllowedError, resolve_local_source
from app.models.connection import Connection
from app.models.schedule import Schedule, ScheduleDays
from app.models.transfer import Transfer, TransferStatus
from app.models.user import User
from app.services.connections import get_owned_connection
from app.services.transfers import dispatch, recipient_destination


def next_run(after: datetime, time_of_day: time, days: ScheduleDays, timezone: str) -> datetime:
    """Premier passage strictement après `after`, renvoyé en UTC."""
    zone = ZoneInfo(timezone)
    day = after.astimezone(zone).date()
    while True:
        candidate = datetime.combine(day, time_of_day, tzinfo=zone).astimezone(UTC)
        working_day = day.weekday() < 5
        if candidate > after and (days == ScheduleDays.EVERY_DAY or working_day):
            return candidate
        day += timedelta(days=1)


def _source_folder(connection: Connection | None, folder: str) -> str:
    if connection is not None:
        return folder or connection.default_path or ""
    source = posixpath.join(settings.local_source_root, folder)
    try:
        resolve_local_source(source)
    except PathNotAllowedError as exc:
        raise HTTPException(422, "Ce dossier est en dehors du dossier autorisé.") from exc
    return source


def create_schedule(
    db: Session,
    user: User,
    *,
    name: str,
    source_connection_id: uuid.UUID | None,
    source_folder: str,
    file_pattern: str,
    destination_connection_id: uuid.UUID,
    time_of_day: time,
    timezone: str,
    days: ScheduleDays,
) -> Schedule:
    source_connection = get_owned_connection(db, source_connection_id, user.id)
    if source_connection_id and source_connection is None:
        raise HTTPException(404, "La source n'existe plus.")
    if get_owned_connection(db, destination_connection_id, user.id) is None:
        raise HTTPException(404, "Ce destinataire n'existe plus.")

    try:
        next_run_at = next_run(datetime.now(UTC), time_of_day, days, timezone)
    except (KeyError, ValueError, OSError) as exc:  # fuseau inconnu ou mal formé
        raise HTTPException(422, "Ce fuseau horaire n'est pas reconnu.") from exc

    schedule = Schedule(
        name=name,
        source_connection_id=source_connection_id,
        source=_source_folder(source_connection, source_folder),
        file_pattern=file_pattern or "*",
        destination_connection_id=destination_connection_id,
        time_of_day=time_of_day,
        timezone=timezone,
        days=days,
        next_run_at=next_run_at,
        owner_id=user.id,
    )
    db.add(schedule)
    db.commit()
    return schedule


def get_owned_schedule(db: Session, schedule_id: uuid.UUID, user: User) -> Schedule:
    schedule = (
        db.query(Schedule).filter(Schedule.id == schedule_id, Schedule.owner_id == user.id).first()
    )
    if schedule is None:
        raise HTTPException(404, "Cet envoi automatique n'existe plus.")
    return schedule


def _add_transfer(db: Session, schedule: Schedule) -> Transfer:
    recipient = db.get(Connection, schedule.destination_connection_id)
    transfer = Transfer(
        name=schedule.name,
        source_connection_id=schedule.source_connection_id,
        source=schedule.source,
        file_pattern=schedule.file_pattern,
        destination_connection_id=recipient.id,
        destination=recipient_destination(recipient),
        schedule_id=schedule.id,
        owner_id=schedule.owner_id,
        status=TransferStatus.QUEUED,
    )
    db.add(transfer)
    return transfer


def run_now(db: Session, schedule: Schedule) -> Transfer:
    transfer = _add_transfer(db, schedule)
    db.commit()
    dispatch(db, transfer)
    return transfer


def set_active(db: Session, schedule: Schedule, active: bool) -> None:
    schedule.is_active = active
    if active:
        # Ne pas rattraper les passages manqués pendant la pause.
        schedule.next_run_at = next_run(
            datetime.now(UTC), schedule.time_of_day, schedule.days, schedule.timezone
        )
    db.commit()


def run_due(db: Session) -> int:
    """Lance les envois dont l'heure est passée. Après un arrêt de BridgeOps, un
    envoi manqué est rattrapé une seule fois, même si plusieurs jours ont passé."""
    now = datetime.now(UTC)
    count = 0
    while True:
        # Un verrou par envoi : deux planificateurs ne lancent pas deux fois le même.
        schedule = (
            db.query(Schedule)
            .filter(Schedule.is_active, Schedule.next_run_at <= now.replace(tzinfo=None))
            .order_by(Schedule.next_run_at)
            .with_for_update(skip_locked=True)
            .first()
        )
        if schedule is None:
            db.commit()
            return count

        # Le transfert et la date suivante sont enregistrés ensemble : un arrêt
        # brutal ne peut ni perdre ni doubler un passage.
        transfer = _add_transfer(db, schedule)
        schedule.next_run_at = next_run(now, schedule.time_of_day, schedule.days, schedule.timezone)
        db.commit()
        dispatch(db, transfer)
        count += 1
