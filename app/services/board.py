"""La journée vue d'un coup d'œil : ce qui est prévu, en cours, arrivé, en retard ou bloqué."""

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from enum import Enum
from zoneinfo import ZoneInfo

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.flow import Flow, FlowTrigger
from app.models.transfer import Transfer, TransferStatus
from app.models.user import User
from app.services.runs import as_utc

ACTIVE = (TransferStatus.QUEUED, TransferStatus.RUNNING, TransferStatus.WAITING)


class RowState(str, Enum):
    PLANNED = "planned"
    AFTER = "after"  # attend l'arrivée du flux précédent
    WAITING = "waiting"  # attend son fichier
    RUNNING = "running"
    LATE = "late"
    ARRIVED = "arrived"
    FAILED = "failed"
    BLOCKED = "blocked"  # le flux précédent a échoué
    IDLE = "idle"  # rien aujourd'hui
    PAUSED = "paused"


@dataclass
class BoardRow:
    flow: Flow
    depth: int
    state: RowState
    run: Transfer | None
    previous_name: str | None
    chain_started_at: datetime | None  # dernier passage de ce flux ou, à défaut, de ceux d'avant


def _run_state(run: Transfer, now: datetime) -> RowState:
    if run.status == TransferStatus.COMPLETED:
        return RowState.ARRIVED
    if run.status == TransferStatus.FAILED:
        return RowState.FAILED
    if run.status == TransferStatus.WAITING:
        return RowState.WAITING
    if run.status in ACTIVE:
        late = run.planned_at and run.deadline_at and as_utc(run.deadline_at) < now
        return RowState.LATE if late else RowState.RUNNING
    return RowState.IDLE  # annulé


def _state_without_run(flow: Flow, parent: BoardRow | None, now: datetime, day_end: datetime) -> RowState:
    if not flow.is_active:
        return RowState.PAUSED
    if flow.trigger == FlowTrigger.TIME:
        return RowState.PLANNED if as_utc(flow.next_run_at) < day_end else RowState.IDLE
    if parent is None:
        return RowState.IDLE
    if parent.state in (RowState.FAILED, RowState.BLOCKED):
        return RowState.BLOCKED
    if parent.state in (RowState.PAUSED, RowState.IDLE, RowState.ARRIVED):
        return RowState.IDLE
    return RowState.AFTER


def _latest_run(flow: Flow, runs: list[Transfer], parent: BoardRow | None) -> Transfer | None:
    """`runs` est trié du plus récent au plus ancien."""
    latest = next((run for run in runs if run.flow_id == flow.id), None)
    # Un passage plus vieux que la chaîne en cours ne dit rien d'elle.
    if latest and parent and parent.chain_started_at and latest.created_at < parent.chain_started_at:
        return None
    return latest


def day_board(db: Session, user: User, timezone: str, now: datetime | None = None) -> list[BoardRow]:
    now = now or datetime.now(UTC)
    zone = ZoneInfo(timezone)
    today = now.astimezone(zone).date()
    day_start = datetime.combine(today, time(0), tzinfo=zone).astimezone(UTC)
    day_end = datetime.combine(today + timedelta(days=1), time(0), tzinfo=zone).astimezone(UTC)

    flows = db.query(Flow).filter(Flow.owner_id == user.id).order_by(Flow.created_at).all()
    runs = (
        db.query(Transfer)
        .filter(
            Transfer.owner_id == user.id,
            Transfer.flow_id.is_not(None),
            or_(Transfer.created_at >= day_start.replace(tzinfo=None), Transfer.status.in_(ACTIVE)),
        )
        .order_by(Transfer.created_at.desc())
        .all()
    )

    rows: list[BoardRow] = []

    def add(flow: Flow, parent: BoardRow | None) -> None:
        run = _latest_run(flow, runs, parent)
        state = _run_state(run, now) if run else _state_without_run(flow, parent, now, day_end)
        row = BoardRow(
            flow=flow,
            depth=parent.depth + 1 if parent else 0,
            state=state,
            run=run,
            previous_name=parent.flow.name if parent else None,
            chain_started_at=run.created_at if run else parent and parent.chain_started_at,
        )
        rows.append(row)
        for child in flows:
            if child.after_flow_id == flow.id:
                add(child, row)

    # Les départs à heure fixe d'abord, dans l'ordre de la journée.
    roots = [flow for flow in flows if flow.after_flow_id is None]
    for flow in sorted(roots, key=lambda flow: (flow.time_of_day is None, flow.time_of_day or time(0))):
        add(flow, None)
    return rows
