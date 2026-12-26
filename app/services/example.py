import posixpath
import tempfile
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.connectors.location import open_location
from app.models.connection import Connection, ConnectionType
from app.models.flow import Flow, FlowDays, FlowTrigger
from app.models.user import User
from app.services.connections import default_folder
from app.services.flows import FlowInput, run_now, save_flow
from app.services.runs import new_run
from app.services.transfers import dispatch
from app.workers.errors import Stage, explain

WAITING_MINUTES = 15


def load_example(db: Session, user: User, timezone: str) -> None:
    """Crée la journée d'une boutique fictive : une chaîne de trois flux, lancée
    tout de suite, et un flux qui attend une facture."""
    demo = {
        connection.type: connection
        for connection in db.query(Connection).filter(Connection.owner_id == user.id, Connection.is_demo)
    }
    if len(demo) < 2:
        raise HTTPException(409, "L'exemple a besoin des deux emplacements de démo, et l'un d'eux a été supprimé.")
    if db.query(Flow).filter(Flow.owner_id == user.id).first():
        raise HTTPException(409, "Tu as déjà des flux.")

    server, cloud = demo[ConnectionType.SFTP], demo[ConnectionType.AZURE_BLOB]
    inbox, archive = default_folder(server), default_folder(cloud)
    today = datetime.now(UTC).date().isoformat()
    try:
        location = open_location(server)
        for folder, name, content in (
            ("caisse", f"ventes-{today}.csv", "article,quantite\nlampe,3\nchaise,5\n"),
            ("entrepot", f"stock-{today}.csv", "article,reste\nlampe,12\nchaise,2\n"),
            ("rapports", f"rapport-{today}.csv", "indicateur,valeur\nventes,8\nruptures,1\n"),
        ):
            with tempfile.NamedTemporaryFile("w", suffix=".csv") as file:
                file.write(content)
                file.flush()
                location.upload(str(Path(file.name)), posixpath.join(inbox, folder), name)
    except Exception as exc:
        raise HTTPException(503, explain(exc, Stage.DESTINATION, server.name).message) from exc

    def flow(name: str, folder: str, pattern: str, target: str, **trigger) -> Flow:
        return save_flow(db, user, FlowInput(
            name=name,
            source_connection_id=server.id,
            source_folder=posixpath.join(inbox, folder).rstrip("/"),
            file_pattern=pattern,
            destination_connection_id=cloud.id,
            destination_folder=posixpath.join(archive, target),
            timezone=timezone,
            **trigger,
        ))

    sales = flow(
        "Ventes du jour", "caisse", "ventes-*.csv", "ventes",
        trigger=FlowTrigger.TIME, time_of_day=time(6), days=FlowDays.EVERY_DAY, deadline=time(7),
    )
    stock = flow(
        "Stock de l'entrepôt", "entrepot", "stock-*.csv", "stock",
        trigger=FlowTrigger.AFTER, after_flow_id=sales.id,
    )
    flow(
        "Rapport pour la direction", "rapports", "rapport-*.csv", "rapports",
        trigger=FlowTrigger.AFTER, after_flow_id=stock.id, deadline=time(8),
    )
    invoices = flow(
        "Factures fournisseurs", "", "facture*.csv", "factures",
        trigger=FlowTrigger.TIME, time_of_day=time(9), days=FlowDays.WEEKDAYS, deadline=time(10),
    )

    run_now(db, sales)
    now = datetime.now(UTC)
    waiting = new_run(db, invoices, planned_at=now)
    waiting.deadline_at = now + timedelta(minutes=WAITING_MINUTES)
    db.commit()
    dispatch(db, waiting)
