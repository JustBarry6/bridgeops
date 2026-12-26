import hashlib
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.crypto import encrypt
from app.core.database import Base, engine, get_db
from app.main import app
from app.models.connection import Connection
from app.models.transfer import Transfer
from app.models.user import User
from app.workers import tasks


@pytest.fixture(scope="session", autouse=True)
def setup_database():
    Base.metadata.create_all(bind=engine)
    yield


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")


@pytest.fixture
def db_session():
    """
    Isole chaque test dans une transaction annulée à la fin, même si le code
    testé appelle db.commit() (ce qui est le cas de nos endpoints). On utilise
    un SAVEPOINT imbriqué relancé après chaque commit — pattern recommandé
    par la documentation SQLAlchemy pour les tests d'intégration.
    """
    connection = engine.connect()
    transaction = connection.begin()
    session = sessionmaker(bind=connection)()
    session.begin_nested()

    @event.listens_for(session, "after_transaction_end")
    def restart_savepoint(sess, trans):
        if trans.nested and not trans._parent.nested:
            sess.begin_nested()

    yield session

    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def client(db_session):
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def authenticated_client(client):
    client.post("/auth/register", json={"email": "pytest@example.com", "password": "testpassword123"})
    response = client.post(
        "/auth/login",
        data={"username": "pytest@example.com", "password": "testpassword123"},
    )
    token = response.json()["access_token"]
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


@pytest.fixture
def guest(client):
    """Un navigateur connecté avec un compte invité."""
    assert client.post("/dashboard/guest").status_code == 200
    return client


@pytest.fixture
def guest_user(guest, db_session) -> User:
    return db_session.query(User).order_by(User.created_at.desc()).first()


@pytest.fixture
def demo(guest_user, db_session) -> dict[str, Connection]:
    """Les deux emplacements de démo du compte invité, par type."""
    connections = db_session.query(Connection).filter(Connection.owner_id == guest_user.id, Connection.is_demo)
    return {connection.type.value: connection for connection in connections}


@pytest.fixture
def places(guest_user, db_session) -> dict[str, Connection]:
    """Deux lieux ordinaires, ajoutés par l'utilisateur."""
    places = {}
    for type_ in ("sftp", "azure_blob"):
        places[type_] = Connection(
            name=f"Lieu {type_}", type=type_, encrypted_credentials=encrypt("{}"), owner_id=guest_user.id
        )
    db_session.add_all(places.values())
    db_session.commit()
    return places


@pytest.fixture
def dispatched():
    """Remplace la file Celery et garde les identifiants mis en file."""
    with patch.object(tasks.execute_transfer, "delay") as delay:
        delay.return_value.id = "fake-task-id"
        yield delay


@pytest.fixture
def run_worker(db_session, monkeypatch):
    """Exécute un transfert comme le ferait le worker, dans la transaction du test."""
    monkeypatch.setattr(
        tasks,
        "SessionLocal",
        sessionmaker(bind=db_session.connection(), join_transaction_mode="create_savepoint"),
    )

    def run(transfer_id, retries: int = 0) -> Transfer:
        tasks.execute_transfer.push_request(retries=retries)
        try:
            tasks.execute_transfer.run(str(transfer_id))
        finally:
            tasks.execute_transfer.pop_request()
        db_session.expire_all()
        return db_session.get(Transfer, transfer_id)

    return run


class FakeLocation:
    """Un emplacement en mémoire, dont on choisit les pannes."""

    def __init__(self):
        self.files: dict[tuple[str, str], bytes] = {}
        self.upload_error: Exception | None = None
        self.read_error: Exception | None = None
        self.corrupt = False

    def list_files(self, folder):
        return [name for file_folder, name in self.files if file_folder == folder]

    def download(self, folder, name, local_path):
        with open(local_path, "wb") as f:
            f.write(self.files[folder, name])

    def upload(self, local_path, folder, name):
        if self.upload_error:
            raise self.upload_error
        with open(local_path, "rb") as f:
            self.files[folder, name] = f.read()

    def sha256(self, folder, name):
        if self.read_error:
            raise self.read_error
        return hashlib.sha256(self.files[folder, name] + (b"x" if self.corrupt else b"")).hexdigest()


@pytest.fixture
def storage(monkeypatch) -> FakeLocation:
    location = FakeLocation()
    monkeypatch.setattr(tasks, "open_location", lambda _: location)
    return location
