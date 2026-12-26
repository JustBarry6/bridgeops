import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, time

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.connectors.location import is_inside
from app.models.connection import Connection
from app.models.flow import Flow, FlowDays, FlowTrigger
from app.models.transfer import Transfer, TransferStatus
from app.models.user import User
from app.services.connections import default_folder, get_owned_connection
from app.services.runs import new_run, next_occurrence
from app.services.transfers import dispatch
from app.workers.alerts import send_late_alert


@dataclass(frozen=True)
class FlowInput:
    name: str
    source_connection_id: uuid.UUID
    source_folder: str
    file_pattern: str
    destination_connection_id: uuid.UUID
    destination_folder: str
    trigger: FlowTrigger
    timezone: str
    after_flow_id: uuid.UUID | None = None
    time_of_day: time | None = None
    days: FlowDays | None = None
    deadline: time | None = None


def get_owned_flow(db: Session, flow_id: uuid.UUID, user: User) -> Flow:
    flow = db.query(Flow).filter(Flow.id == flow_id, Flow.owner_id == user.id).first()
    if flow is None:
        raise HTTPException(404, "Cet envoi n'existe plus.")
    return flow


def _owned_location(db: Session, connection_id: uuid.UUID, user: User) -> Connection:
    connection = get_owned_connection(db, connection_id, user.id)
    if connection is None:
        raise HTTPException(404, "Ce lieu n'existe plus.")
    return connection


def save_flow(db: Session, user: User, data: FlowInput, flow: Flow | None = None) -> Flow:
    source = _owned_location(db, data.source_connection_id, user)
    destination = _owned_location(db, data.destination_connection_id, user)
    source_folder = data.source_folder or default_folder(source)
    destination_folder = data.destination_folder or default_folder(destination)
    if source.id == destination.id and source_folder.strip("/") == destination_folder.strip("/"):
        raise HTTPException(422, "Le départ et l'arrivée sont le même dossier.")

    for location, folder in ((source, source_folder), (destination, destination_folder)):
        if location.is_demo and not is_inside(location.default_path, folder):
            raise HTTPException(422, f"« {location.name} » est un lieu d'exemple : laisse son dossier vide.")

    try:
        now = datetime.now(UTC)
        next_occurrence(now, time(0), data.timezone)
    except (KeyError, ValueError, OSError) as exc:  # fuseau inconnu ou mal formé
        raise HTTPException(422, "Ce fuseau horaire n'est pas reconnu.") from exc

    previous = None
    if data.trigger == FlowTrigger.TIME and data.time_of_day is None:
        raise HTTPException(422, "Indique l'heure de départ.")
    if data.trigger == FlowTrigger.AFTER:
        if data.after_flow_id is None:
            raise HTTPException(422, "Choisis l'envoi à attendre.")
        previous = get_owned_flow(db, data.after_flow_id, user)
        if flow is not None:
            _refuse_loop(db, flow, previous)

    flow = flow or Flow(owner_id=user.id)
    flow.name = data.name
    flow.source_connection_id = source.id
    flow.source_folder = source_folder
    flow.file_pattern = data.file_pattern or "*"
    flow.destination_connection_id = destination.id
    flow.destination_folder = destination_folder
    flow.trigger = data.trigger
    flow.timezone = data.timezone
    flow.deadline = data.deadline if data.trigger != FlowTrigger.MANUAL else None
    flow.after_flow_id = flow.time_of_day = flow.days = flow.next_run_at = None

    if data.trigger == FlowTrigger.TIME:
        flow.time_of_day = data.time_of_day
        flow.days = data.days or FlowDays.EVERY_DAY
        flow.next_run_at = next_occurrence(now, flow.time_of_day, flow.timezone, flow.days)
    elif previous is not None:
        flow.after_flow_id = previous.id

    db.add(flow)
    db.commit()
    return flow


def _refuse_loop(db: Session, flow: Flow, previous: Flow | None) -> None:
    while previous is not None:
        if previous.id == flow.id:
            raise HTTPException(422, "Ces envois s'attendraient l'un l'autre sans jamais partir.")
        previous = db.get(Flow, previous.after_flow_id) if previous.after_flow_id else None


def delete_flow(db: Session, flow: Flow) -> None:
    child = db.query(Flow).filter(Flow.after_flow_id == flow.id).first()
    if child:
        raise HTTPException(409, f"« {child.name} » part après cet envoi. Modifie-le d'abord.")
    db.delete(flow)
    db.commit()


def set_active(db: Session, flow: Flow, active: bool) -> None:
    flow.is_active = active
    if active and flow.trigger == FlowTrigger.TIME:
        # Ne pas rattraper les passages manqués pendant la pause.
        flow.next_run_at = next_occurrence(datetime.now(UTC), flow.time_of_day, flow.timezone, flow.days)
    db.commit()


def run_now(db: Session, flow: Flow) -> Transfer:
    run = new_run(db, flow, planned_at=None)
    db.commit()
    dispatch(db, run)
    return run


def start_due_flows(db: Session) -> int:
    """Lance les flux dont l'heure est passée. Après un arrêt de BridgeOps, un
    passage manqué est rattrapé une seule fois, même si plusieurs jours ont passé."""
    now = datetime.now(UTC)
    count = 0
    while True:
        # Un verrou par flux : deux planificateurs ne lancent pas deux fois le même.
        flow = (
            db.query(Flow)
            .filter(Flow.trigger == FlowTrigger.TIME, Flow.is_active, Flow.next_run_at <= now.replace(tzinfo=None))
            .order_by(Flow.next_run_at)
            .with_for_update(skip_locked=True)
            .first()
        )
        if flow is None:
            db.commit()
            return count

        # Le passage et la date suivante sont enregistrés ensemble : un arrêt
        # brutal ne peut ni perdre ni doubler un envoi.
        run = new_run(db, flow, planned_at=flow.next_run_at)
        flow.next_run_at = next_occurrence(now, flow.time_of_day, flow.timezone, flow.days)
        db.commit()
        dispatch(db, run)
        count += 1


def look_again_for_files(db: Session) -> None:
    """Relance les passages qui attendent un fichier."""
    now = datetime.now(UTC).replace(tzinfo=None)
    waiting = (
        db.query(Transfer)
        .filter(Transfer.status == TransferStatus.WAITING, Transfer.next_attempt_at <= now)
        .with_for_update(skip_locked=True)
        .all()
    )
    for run in waiting:
        run.status = TransferStatus.QUEUED
        run.celery_task_id = None
    db.commit()
    for run in waiting:
        dispatch(db, run)


def alert_late_runs(db: Session) -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    late = (
        db.query(Transfer)
        .filter(
            Transfer.status.in_([TransferStatus.QUEUED, TransferStatus.RUNNING]),
            Transfer.planned_at.is_not(None),
            Transfer.deadline_at < now,
            Transfer.late_alerted_at.is_(None),
        )
        .with_for_update(skip_locked=True)
        .all()
    )
    for run in late:
        # Envoi avant l'enregistrement : mieux vaut une alerte en double qu'une alerte perdue.
        send_late_alert(run)
        run.late_alerted_at = now
    db.commit()
