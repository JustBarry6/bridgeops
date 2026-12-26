import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.transfer import Transfer, TransferStatus
from app.models.user import User
from app.schemas.transfer import TransferCreate, TransferOut
from app.services.transfers import create_transfer_for_user, retry_transfer
from app.workers.celery_app import celery_app

router = APIRouter(prefix="/transfers", tags=["transfers"])


@router.post("", response_model=TransferOut, status_code=201)
def create_transfer(
    payload: TransferCreate,
    db: Annotated[Session, Depends(get_db)],
    current_user: User = Depends(get_current_user),
):
    return create_transfer_for_user(db, current_user, payload)


@router.get("", response_model=list[TransferOut])
def list_transfers(
    db: Annotated[Session, Depends(get_db)],
    current_user: User = Depends(get_current_user),
):
    return (
        db.query(Transfer)
        .filter(Transfer.owner_id == current_user.id)
        .order_by(Transfer.created_at.desc())
        .all()
    )


@router.get("/{transfer_id}", response_model=TransferOut)
def get_transfer(
    transfer_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    current_user: User = Depends(get_current_user),
):
    transfer = (
        db.query(Transfer)
        .filter(Transfer.id == transfer_id, Transfer.owner_id == current_user.id)
        .first()
    )
    if not transfer:
        raise HTTPException(status_code=404, detail="Transfer not found")
    return transfer


@router.post("/{transfer_id}/cancel", response_model=TransferOut)
def cancel_transfer(
    transfer_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    current_user: User = Depends(get_current_user),
):
    transfer = (
        db.query(Transfer)
        .filter(Transfer.id == transfer_id, Transfer.owner_id == current_user.id)
        .first()
    )
    if not transfer:
        raise HTTPException(status_code=404, detail="Transfer not found")
    if transfer.status != TransferStatus.SCHEDULED:
        raise HTTPException(status_code=409, detail="Only scheduled transfers can be cancelled")

    if transfer.celery_task_id:
        celery_app.control.revoke(transfer.celery_task_id)

    transfer.status = TransferStatus.CANCELLED
    db.commit()
    db.refresh(transfer)
    return transfer


@router.post("/{transfer_id}/retry", response_model=TransferOut)
def retry_failed_transfer(
    transfer_id: uuid.UUID,
    db: Annotated[Session, Depends(get_db)],
    current_user: User = Depends(get_current_user),
):
    return retry_transfer(db, transfer_id, current_user)
