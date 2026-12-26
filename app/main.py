from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.api.auth import router as auth_router
from app.api.connections import router as connections_router
from app.api.dashboard import router as dashboard_router
from app.api.schedules import router as schedules_router
from app.api.transfers import router as transfers_router
from app.core.database import Base, engine, ensure_legacy_schema_compatibility
from app.models import connection, schedule, transfer, user  # noqa: F401

app = FastAPI(title="BridgeOps")

Base.metadata.create_all(bind=engine)
ensure_legacy_schema_compatibility()

app.mount("/static", StaticFiles(directory="app/static"), name="static")

app.include_router(auth_router)
app.include_router(transfers_router)
app.include_router(connections_router)
app.include_router(dashboard_router)
app.include_router(schedules_router)


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/dashboard")


@app.get("/health")
def health():
    return {"status": "ok"}