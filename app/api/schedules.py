import uuid
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.api.dashboard import (
    connection_names,
    get_dashboard_user,
    list_connections,
    templates,
)
from app.core.config import settings
from app.core.database import get_db
from app.models.schedule import Schedule, ScheduleDays
from app.models.transfer import Transfer
from app.models.user import User
from app.services.schedules import (
    create_schedule,
    get_owned_schedule,
    run_now,
    set_active,
)

router = APIRouter(prefix="/dashboard/schedules", tags=["schedules"])

PAGE_URL = "/dashboard/schedules"


def _require_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = get_dashboard_user(request, db)
    if user is None:
        raise HTTPException(303, headers={"Location": "/dashboard/login"})
    return user


def _last_transfer(db: Session, schedule: Schedule) -> Transfer | None:
    return (
        db.query(Transfer)
        .filter(Transfer.schedule_id == schedule.id)
        .order_by(Transfer.created_at.desc())
        .first()
    )


def _local(value: datetime, timezone: str) -> str:
    return value.replace(tzinfo=UTC).astimezone(ZoneInfo(timezone)).strftime("%d/%m/%Y à %H:%M")


@router.get("", response_class=HTMLResponse)
def schedules_page(request: Request, db: Session = Depends(get_db), user: User = Depends(_require_user)):
    names = connection_names(db, user.id)
    schedules = db.query(Schedule).filter(Schedule.owner_id == user.id).order_by(Schedule.created_at).all()
    items = []
    for schedule in schedules:
        last = _last_transfer(db, schedule)
        items.append({
            "schedule": schedule,
            "source": names.get(schedule.source_connection_id, "BridgeOps"),
            "recipient": names.get(schedule.destination_connection_id),
            "next_run": _local(schedule.next_run_at, schedule.timezone),
            "last": last,
            "last_run": _local(last.created_at, schedule.timezone) if last else None,
        })
    return templates.TemplateResponse(
        request=request,
        name="schedules.html",
        context={
            "user": user,
            "page": "schedules",
            "items": items,
            "connections": list_connections(db, user.id),
            "local_source_root": settings.local_source_root,
            "alerts_enabled": bool(settings.smtp_host),
        },
    )


@router.post("")
def create(
    name: str = Form(..., min_length=1),
    source_connection_id: str = Form(""),
    source_folder: str = Form(""),
    file_pattern: str = Form(""),
    destination_connection_id: uuid.UUID = Form(...),
    time_of_day: time = Form(...),
    timezone: str = Form(...),
    days: ScheduleDays = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(_require_user),
):
    try:
        source_id = uuid.UUID(source_connection_id) if source_connection_id else None
    except ValueError:
        raise HTTPException(422, "La source n'est pas valide.") from None
    create_schedule(
        db,
        user,
        name=name.strip(),
        source_connection_id=source_id,
        source_folder=source_folder.strip(),
        file_pattern=file_pattern.strip(),
        destination_connection_id=destination_connection_id,
        time_of_day=time_of_day,
        timezone=timezone,
        days=days,
    )
    return RedirectResponse(PAGE_URL, status_code=303)


@router.post("/{schedule_id}/run")
def run(schedule_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(_require_user)):
    transfer = run_now(db, get_owned_schedule(db, schedule_id, user))
    return RedirectResponse(f"/dashboard/transfers/{transfer.id}", status_code=303)


@router.post("/{schedule_id}/pause")
def pause(schedule_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(_require_user)):
    set_active(db, get_owned_schedule(db, schedule_id, user), False)
    return RedirectResponse(PAGE_URL, status_code=303)


@router.post("/{schedule_id}/resume")
def resume(schedule_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(_require_user)):
    set_active(db, get_owned_schedule(db, schedule_id, user), True)
    return RedirectResponse(PAGE_URL, status_code=303)


@router.post("/{schedule_id}/delete")
def delete(schedule_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(_require_user)):
    db.delete(get_owned_schedule(db, schedule_id, user))
    db.commit()
    return RedirectResponse(PAGE_URL, status_code=303)
