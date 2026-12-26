import secrets
import uuid
from pathlib import PurePosixPath

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.api.web import (
    action_user,
    connection_names,
    iso,
    list_connections,
    page_user,
    templates,
)
from app.core.config import settings
from app.core.database import get_db
from app.core.security import create_access_token, hash_password, verify_password
from app.models.transfer import Transfer
from app.models.user import User
from app.services.connections import add_demo_locations
from app.services.transfers import cancel_transfer, retry_transfer, send_uploaded_file

router = APIRouter(prefix="/dashboard", include_in_schema=False)


def serialize_transfer(transfer: Transfer, names: dict[uuid.UUID, str]) -> dict:
    return {
        "id": str(transfer.id),
        "name": transfer.name or PurePosixPath(transfer.source).name or transfer.source,
        "recipient": names.get(transfer.destination_connection_id, "Lieu supprimé"),
        "source": names.get(transfer.source_connection_id, "BridgeOps"),
        "file_pattern": transfer.file_pattern,
        "file_names": transfer.file_names,
        "is_upload": transfer.is_upload,
        "file_size": transfer.file_size,
        "status": transfer.status.value,
        "error_message": transfer.error_message,
        "created_at": iso(transfer.created_at),
        "deadline_at": iso(transfer.deadline_at),
        "sent_at": iso(transfer.sent_at),
        "verified_at": iso(transfer.verified_at),
        "finished_at": iso(transfer.updated_at),
        "next_attempt_at": iso(transfer.next_attempt_at),
    }


def _get_owned_transfer(db: Session, transfer_id: uuid.UUID, user: User) -> Transfer:
    transfer = (
        db.query(Transfer).filter(Transfer.id == transfer_id, Transfer.owner_id == user.id).first()
    )
    if transfer is None:
        raise HTTPException(404, "Cet envoi n'existe plus.")
    return transfer


def _start_session(user: User, db: Session) -> RedirectResponse:
    add_demo_locations(db, user)
    response = RedirectResponse(url="/dashboard", status_code=303)
    response.set_cookie(
        key="access_token",
        value=create_access_token(subject=user.email),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24,
    )
    return response


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, error: str | None = None):
    return templates.TemplateResponse(request=request, name="login.html", context={"error": error, "guest_allowed": settings.allow_public_registration})


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request, error: str | None = None):
    if not settings.allow_public_registration:
        return RedirectResponse(url="/dashboard/login", status_code=303)
    return templates.TemplateResponse(request=request, name="register.html", context={"error": error, "guest_allowed": settings.allow_public_registration})


@router.post("/register")
def register_submit(
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    if not settings.allow_public_registration:
        raise HTTPException(403, "Inscription désactivée.")
    
    existing_user = db.query(User).filter(User.email == email).first()
    if existing_user:
        return RedirectResponse(url="/dashboard/register?error=exists", status_code=303)

    user = User(email=email, hashed_password=hash_password(password))
    db.add(user)
    db.commit()
    db.refresh(user)

    return _start_session(user, db)


@router.post("/guest")
def guest_submit(db: Session = Depends(get_db)):
    """Ouvre un compte invité jetable, pour essayer sans rien remplir."""
    if not settings.allow_public_registration:
        raise HTTPException(403, "Inscription désactivée.")

    user = User(
        email=f"invite-{uuid.uuid4().hex[:12]}@bridgeops.invalid",
        hashed_password=hash_password(secrets.token_urlsafe(32)),
    )
    db.add(user)
    db.commit()
    return _start_session(user, db)


@router.post("/login")
def login_submit(email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == email).first()
    if not user or not verify_password(password, user.hashed_password):
        return RedirectResponse(url="/dashboard/login?error=1", status_code=303)

    return _start_session(user, db)


@router.post("/logout")
def logout():
    response = RedirectResponse(url="/dashboard/login", status_code=303)
    response.delete_cookie("access_token")
    return response


@router.get("/send", response_class=HTMLResponse)
def send_page(request: Request, db: Session = Depends(get_db), user: User = Depends(page_user)):
    return templates.TemplateResponse(
        request=request,
        name="send.html",
        context={
            "user": user,
            "page": "send",
            "connections": list_connections(db, user.id),
            "max_upload_mb": settings.max_upload_mb,
        },
    )


@router.get("/transfers/{transfer_id}", response_class=HTMLResponse)
def transfer_detail_page(
    transfer_id: uuid.UUID, request: Request, db: Session = Depends(get_db), user: User = Depends(page_user)
):
    transfer = _get_owned_transfer(db, transfer_id, user)
    names = connection_names(db, user.id)
    return templates.TemplateResponse(
        request=request,
        name="transfer_detail.html",
        context={
            "user": user,
            "page": "today" if transfer.flow_id else "send",
            "transfer": transfer,
            "item": serialize_transfer(transfer, names),
            "source": names.get(transfer.source_connection_id),
        },
    )


@router.post("/api/send", status_code=201)
def send_file(
    file: UploadFile = File(...),
    connection_id: uuid.UUID = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(action_user),
):
    transfer = send_uploaded_file(db, user, connection_id, file.filename, file.file)
    return serialize_transfer(transfer, connection_names(db, user.id))


@router.get("/api/transfers")
def list_transfers(
    flow_id: uuid.UUID | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(8, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(action_user),
):
    """Les passages d'un flux ou, sans flow_id, les envois faits à la main."""
    query = db.query(Transfer).filter(Transfer.owner_id == user.id, Transfer.flow_id == flow_id)
    names = connection_names(db, user.id)
    return {
        "items": [
            serialize_transfer(item, names)
            for item in query.order_by(Transfer.created_at.desc()).offset(offset).limit(limit)
        ],
        "total": query.count(),
    }


@router.get("/api/transfers/{transfer_id}")
def get_transfer(
    transfer_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(action_user)
):
    return serialize_transfer(_get_owned_transfer(db, transfer_id, user), connection_names(db, user.id))


@router.post("/api/transfers/{transfer_id}/retry", status_code=204)
def retry(transfer_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(action_user)):
    retry_transfer(db, transfer_id, user)


@router.post("/api/transfers/{transfer_id}/cancel", status_code=204)
def cancel(transfer_id: uuid.UUID, db: Session = Depends(get_db), user: User = Depends(action_user)):
    cancel_transfer(db, transfer_id, user)
