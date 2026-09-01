import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.connection import Connection
from app.models.transfer import Transfer
from app.models.user import User
from app.schemas.transfer import TransferCreate, TransferOut
from app.workers.tasks import execute_transfer

router = APIRouter(prefix="/transfers", tags=["transfers"])


def _get_owned_connection(db: Session, connection_id: uuid.UUID, owner_id: uuid.UUID) -> Connection:
    connection = (
        db.query(Connection)
        .filter(Connection.id == connection_id, Connection.owner_id == owner_id)
        .first()
    )
    if not connection:
        raise HTTPException(404, f"Connection {connection_id} not found")
    return connection


@router.post("", response_model=TransferOut, status_code=201)
def create_transfer(
    payload: TransferCreate,
    db: Annotated[Session, Depends(get_db)],
    current_user: User = Depends(get_current_user),
):
    normalized_file_pattern = payload.file_pattern.strip() if payload.file_pattern else None

    if payload.source_connection_id:
        _get_owned_connection(db, payload.source_connection_id, current_user.id)
    if payload.destination_connection_id:
        _get_owned_connection(db, payload.destination_connection_id, current_user.id)

    transfer = Transfer(
        name=payload.name,
        source=payload.source,
        file_pattern=normalized_file_pattern,
        destination=payload.destination,
        source_connection_id=payload.source_connection_id,
        destination_connection_id=payload.destination_connection_id,
        owner_id=current_user.id,
    )
    db.add(transfer)
    db.commit()
    db.refresh(transfer)

    execute_transfer.delay(str(transfer.id))

    return transfer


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