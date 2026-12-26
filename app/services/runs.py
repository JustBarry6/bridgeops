"""Création des passages d'un flux. Séparé de services.flows pour que les tâches
Celery puissent enchaîner les flux sans import circulaire."""

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.models.flow import Flow, FlowDays, FlowTrigger
from app.models.transfer import Transfer, TransferStatus

# Lancé ou relancé à la main, un flux laisse le temps de déposer le fichier attendu.
MANUAL_WAIT = timedelta(minutes=15)


def next_occurrence(after: datetime, at: time, timezone: str, days: FlowDays = FlowDays.EVERY_DAY) -> datetime:
    """Première fois, strictement après `after`, où il est `at` heure locale. En UTC."""
    zone = ZoneInfo(timezone)
    day = after.astimezone(zone).date()
    while True:
        candidate = datetime.combine(day, at, tzinfo=zone).astimezone(UTC)
        if candidate > after and (days == FlowDays.EVERY_DAY or day.weekday() < 5):
            return candidate
        day += timedelta(days=1)


def as_utc(value: datetime) -> datetime:
    """Les dates en base sont en UTC, sans fuseau."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def new_run(db: Session, flow: Flow, planned_at: datetime | None, parent: Transfer | None = None) -> Transfer:
    """`planned_at` est l'heure prévue du début de la chaîne. Un lancement manuel
    n'en a pas : il n'est jamais en retard, et attend son fichier quelques minutes."""
    deadline_at = None
    if planned_at is None:
        deadline_at = datetime.now(UTC) + MANUAL_WAIT
    elif flow.deadline:
        deadline_at = next_occurrence(as_utc(planned_at), flow.deadline, flow.timezone)
    run = Transfer(
        name=flow.name,
        flow_id=flow.id,
        parent_run_id=parent.id if parent else None,
        planned_at=planned_at,
        deadline_at=deadline_at,
        source_connection_id=flow.source_connection_id,
        source=flow.source_folder,
        file_pattern=flow.file_pattern,
        destination_connection_id=flow.destination_connection_id,
        destination=flow.destination_folder,
        owner_id=flow.owner_id,
        status=TransferStatus.QUEUED,
    )
    db.add(run)
    return run


def start_following_flows(db: Session, run: Transfer) -> list[Transfer]:
    """Crée les passages des flux qui attendaient celui-ci."""
    if run.flow_id is None:
        return []
    following = (
        db.query(Flow)
        .filter(Flow.after_flow_id == run.flow_id, Flow.trigger == FlowTrigger.AFTER, Flow.is_active)
        .order_by(Flow.created_at)
        .all()
    )
    return [new_run(db, flow, run.planned_at, parent=run) for flow in following]


def blocked_flows(db: Session, flow_id) -> list[Flow]:
    """Tous les flux qui ne partiront pas tant que `flow_id` n'est pas arrivé."""
    blocked, to_visit = [], [flow_id]
    while to_visit:
        children = (
            db.query(Flow)
            .filter(Flow.after_flow_id == to_visit.pop(), Flow.is_active)
            .order_by(Flow.created_at)
            .all()
        )
        blocked += children
        to_visit += [child.id for child in children]
    return blocked
