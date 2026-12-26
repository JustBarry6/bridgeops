import uuid
from datetime import UTC, datetime, time

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.api.dashboard import serialize_transfer
from app.api.web import (
    action_user,
    connection_names,
    iso,
    known_timezone,
    list_connections,
    page_user,
    templates,
)
from app.core.config import settings
from app.core.database import get_db
from app.models.flow import Flow, FlowDays, FlowTrigger
from app.models.user import User
from app.services.board import BoardRow, day_board
from app.services.connections import default_folder
from app.services.example import load_example
from app.services.flows import (
    FlowInput,
    delete_flow,
    get_owned_flow,
    run_now,
    save_flow,
    set_active,
)

router = APIRouter(prefix="/dashboard", include_in_schema=False)


class FlowForm:
    def __init__(
        self,
        name: str = Form(..., min_length=1),
        source_connection_id: uuid.UUID = Form(...),
        source_folder: str = Form(""),
        file_pattern: str = Form(""),
        destination_connection_id: uuid.UUID = Form(...),
        destination_folder: str = Form(""),
        trigger: FlowTrigger = Form(...),
        time_of_day: time | None = Form(None),
        days: FlowDays | None = Form(None),
        after_flow_id: uuid.UUID | None = Form(None),
        deadline: time | None = Form(None),
        timezone: str = Form(...),
    ):
        self.data = FlowInput(
            name=name.strip(),
            source_connection_id=source_connection_id,
            source_folder=source_folder.strip(),
            file_pattern=file_pattern.strip(),
            destination_connection_id=destination_connection_id,
            destination_folder=destination_folder.strip(),
            trigger=trigger,
            time_of_day=time_of_day,
            days=days,
            after_flow_id=after_flow_id,
            deadline=deadline,
            timezone=timezone,
        )


def _user_flows(db: Session, user: User) -> list[Flow]:
    return db.query(Flow).filter(Flow.owner_id == user.id).order_by(Flow.created_at).all()


@router.get("", response_class=HTMLResponse)
def today_page(request: Request, user: User = Depends(page_user)):
    return templates.TemplateResponse(
        request=request, name="today.html", context={"user": user, "page": "today"}
    )


@router.get("/flows", response_class=HTMLResponse)
def flows_page(request: Request, db: Session = Depends(get_db), user: User = Depends(page_user)):
    flows = _user_flows(db, user)
    return templates.TemplateResponse(
        request=request,
        name="flows.html",
        context={
            "user": user,
            "page": "flows",
            "flows": flows,
            "flow_names": {flow.id: flow.name for flow in flows},
            "names": connection_names(db, user.id),
            "alerts_enabled": bool(settings.smtp_host),
        },
    )


def _form_context(db: Session, user: User, flow: Flow | None) -> dict:
    return {
        "user": user,
        "page": "flows",
        "flow": flow,
        "connections": list_connections(db, user.id),
        "other_flows": [other for other in _user_flows(db, user) if flow is None or other.id != flow.id],
    }


@router.get("/flows/new", response_class=HTMLResponse)
def new_flow_page(request: Request, db: Session = Depends(get_db), user: User = Depends(page_user)):
    return templates.TemplateResponse(
        request=request, name="flow_edit.html", context=_form_context(db, user, None)
    )


@router.get("/flows/{flow_id}", response_class=HTMLResponse)
def flow_page(
    flow_id: uuid.UUID, request: Request, db: Session = Depends(get_db), user: User = Depends(page_user)
):
    flow = get_owned_flow(db, flow_id, user)
    return templates.TemplateResponse(
        request=request, name="flow_edit.html", context=_form_context(db, user, flow)
    )


@router.post("/flows", status_code=204)
def create(form: FlowForm = Depends(), db: Session = Depends(get_db), user: User = Depends(action_user)):
    save_flow(db, user, form.data)


@router.post("/flows/example", status_code=204)
def example(timezone: str = Form(...), db: Session = Depends(get_db), user: User = Depends(action_user)):
    load_example(db, user, known_timezone(timezone))


@router.post("/flows/{flow_id}", status_code=204)
def update(
    flow_id: uuid.UUID,
    form: FlowForm = Depends(),
    db: Session = Depends(get_db),
    user: User = Depends(action_user),
):
    save_flow(db, user, form.data, get_owned_flow(db, flow_id, user))


@router.post("/flows/{flow_id}/run", status_code=204)
def run(flow_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(action_user)):
    run_now(db, get_owned_flow(db, flow_id, user))


@router.post("/flows/{flow_id}/pause", status_code=204)
def pause(flow_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(action_user)):
    set_active(db, get_owned_flow(db, flow_id, user), False)


@router.post("/flows/{flow_id}/resume", status_code=204)
def resume(flow_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(action_user)):
    set_active(db, get_owned_flow(db, flow_id, user), True)


@router.post("/flows/{flow_id}/delete", status_code=204)
def delete(flow_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(action_user)):
    delete_flow(db, get_owned_flow(db, flow_id, user))


@router.get("/api/today")
def today(
    timezone: str = Query("UTC"), db: Session = Depends(get_db), user: User = Depends(action_user)
):
    locations = {connection.id: connection for connection in list_connections(db, user.id)}
    names = {connection_id: connection.name for connection_id, connection in locations.items()}

    def serialize(row: BoardRow) -> dict:
        flow, source = row.flow, locations[row.flow.source_connection_id]
        return {
            "id": str(flow.id),
            "name": flow.name,
            "depth": row.depth,
            "state": row.state.value,
            "trigger": flow.trigger.value,
            "previous_name": row.previous_name,
            "source": source.name,
            "destination": names[flow.destination_connection_id],
            "next_run_at": iso(flow.next_run_at) if flow.is_active else None,
            "run": serialize_transfer(row.run, names) if row.run else None,
            "source_id": str(source.id),
            # La page peut déposer un fichier d'exemple à la place d'un vrai.
            "accepts_example": source.is_demo and flow.source_folder == default_folder(source),
        }

    return {
        "now": datetime.now(UTC).isoformat(),
        "rows": [serialize(row) for row in day_board(db, user, known_timezone(timezone))],
    }
