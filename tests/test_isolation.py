"""Deux comptes ne doivent rien voir ni toucher l'un de l'autre."""

import re
import uuid

import pytest
from fastapi.testclient import TestClient

from app.api import auth, connections, dashboard, flows, locations, transfers
from app.connectors.location import is_inside, open_location
from app.core.config import settings
from app.core.paths import PathNotAllowedError
from app.main import app
from app.models.connection import Connection
from app.models.flow import Flow
from app.models.transfer import Transfer, TransferStatus
from app.models.user import User

ROUTERS = [module.router for module in (auth, connections, dashboard, flows, locations, transfers)]
ACCOUNT = {"email": "intrus@example.com", "password": "motdepasse123"}


@pytest.fixture
def owned(guest, places, demo, db_session, dispatched) -> dict[str, object]:
    """Ce que possède le premier compte."""
    sent = guest.post(
        "/dashboard/api/send", data={"connection_id": str(demo["sftp"].id)}, files={"file": ("secret.txt", b"x")}
    ).json()
    guest.post("/dashboard/flows", data=flow_form(places["sftp"], places["azure_blob"], name="Envoi secret"))
    flow = db_session.query(Flow).filter(Flow.name == "Envoi secret").one()
    guest.post(f"/dashboard/flows/{flow.id}/run")
    return {
        "transfer": db_session.get(Transfer, uuid.UUID(sent["id"])),
        "run": db_session.query(Transfer).filter(Transfer.flow_id == flow.id).one(),
        "flow": flow,
        "place": places["sftp"],
        "demo": demo["sftp"],
    }


@pytest.fixture
def intruder(owned, client) -> TestClient:
    """Un second compte, connecté à la fois au site et à l'API."""
    other = TestClient(app)
    other.post("/auth/register", json=ACCOUNT)
    token = other.post(
        "/auth/login", data={"username": ACCOUNT["email"], "password": ACCOUNT["password"]}
    ).json()["access_token"]
    other.headers.update({"Authorization": f"Bearer {token}"})
    login = other.post("/dashboard/login", data=ACCOUNT)
    assert "Aujourd'hui" in login.text
    return other


@pytest.fixture
def intruder_demo(intruder, db_session) -> Connection:
    user = db_session.query(User).filter(User.email == ACCOUNT["email"]).one()
    return db_session.query(Connection).filter(Connection.owner_id == user.id, Connection.type == "sftp").one()


def flow_form(source, destination, **changes) -> dict:
    return {
        "name": "Vol",
        "source_connection_id": str(source.id),
        "destination_connection_id": str(destination.id),
        "source_folder": "a",
        "destination_folder": "b",
        "trigger": "manual",
        "timezone": "UTC",
    } | changes


def routes_with_an_id() -> list[tuple[str, str]]:
    """Lues dans l'application : une route ajoutée plus tard est testée d'office."""
    return sorted(
        (method.upper(), path)
        for path, methods in all_paths().items()
        for method in methods
        if re.search(r"\{\w+_id\}", path)
    )


def all_paths() -> dict[str, set[str]]:
    paths: dict[str, set[str]] = {}
    for router in ROUTERS:
        for route in router.routes:
            paths.setdefault(route.path, set()).update(route.methods)
    return paths




def test_the_list_of_routes_is_complete():
    assert len(routes_with_an_id()) >= 17


@pytest.mark.parametrize(("method", "path"), routes_with_an_id())
def test_no_route_opens_someone_else_data(intruder, owned, intruder_demo, db_session, method, path):
    before = {name: vars(item).copy() for name, item in owned.items() if db_session.refresh(item) is None}
    form = flow_form(intruder_demo, intruder_demo) | {"sftp_host": "example.com", "sftp_port": "22"}

    for item in owned.values():
        url = re.sub(r"\{\w+_id\}", str(item.id), path)
        response = intruder.request(method, url, data=form if method == "POST" else None)
        assert response.status_code == 404, response.text

    for name, item in owned.items():
        db_session.refresh(item)
        assert {k: v for k, v in vars(item).items() if k[0] != "_"} == {
            k: v for k, v in before[name].items() if k[0] != "_"
        }


def test_lists_only_show_own_data(intruder, owned):
    flow_id = owned["flow"].id
    for url in (
        "/dashboard", "/dashboard/flows", "/dashboard/flows/new", "/dashboard/locations", "/dashboard/send",
        "/dashboard/api/today", "/dashboard/api/transfers", f"/dashboard/api/transfers?flow_id={flow_id}",
        "/transfers", "/connections",
    ):
        page = intruder.get(url)
        assert page.status_code == 200
        for secret in ("secret", "Lieu sftp", *(str(item.id) for item in owned.values())):
            if secret not in url:
                assert secret not in page.text.replace(f"flow_id={flow_id}", ""), url


def test_someone_else_places_and_flows_cannot_be_used(intruder, owned, intruder_demo, dispatched):
    dispatched.reset_mock()
    mine, theirs = intruder_demo, owned["place"]
    folder = {"source_folder": "", "destination_folder": ""}
    for form in (
        flow_form(theirs, mine, **folder),
        flow_form(mine, theirs, **folder),
        flow_form(mine, mine, source_folder=f"{mine.default_path}/a", destination_folder="",
                  trigger="after", after_flow_id=str(owned["flow"].id)),
    ):
        assert intruder.post("/dashboard/flows", data=form).status_code == 404
    send = intruder.post(
        "/dashboard/api/send", data={"connection_id": str(theirs.id)}, files={"file": ("a.txt", b"x")}
    )
    assert send.status_code == 404
    test = intruder.post(
        "/dashboard/locations/test", data={"type": "sftp", "name": "x", "connection_id": str(theirs.id)}
    )
    assert test.status_code == 404
    dispatched.assert_not_called()


def test_pages_require_an_account(owned):
    anonymous = TestClient(app, follow_redirects=False)
    for method, path in routes_with_an_id():
        url = re.sub(r"\{\w+_id\}", str(owned["transfer"].id), path)
        response = anonymous.request(method, url, data=flow_form(owned["place"], owned["place"]))
        assert response.status_code in (303, 401), (method, path)


@pytest.mark.parametrize("folder", ["", "upload", "{theirs}", "{mine}/../{their_name}", "/{theirs}", "{mine}x"])
def test_shared_demo_server_keeps_accounts_apart(intruder, owned, intruder_demo, dispatched, folder):
    theirs, mine = owned["demo"].default_path, intruder_demo.default_path
    folder = folder.format(theirs=theirs, mine=mine, their_name=theirs.split("/")[-1])
    assert not is_inside(mine, folder)

    location = open_location(intruder_demo)
    for action in (
        lambda: location.list_files(folder),
        lambda: location.download(folder, "secret.txt", "/dev/null"),
        lambda: location.upload("/dev/null", folder, "x"),
        lambda: location.sha256(folder, "secret.txt"),
        lambda: location.probe(folder, "x"),
    ):
        with pytest.raises(PathNotAllowedError):
            action()

    if folder:  # vide, le dossier du compte est utilisé
        form = flow_form(intruder_demo, intruder_demo, source_folder=folder, destination_folder="")
        assert intruder.post("/dashboard/flows", data=form).status_code == 422


def test_api_cannot_leave_the_demo_folder_either(intruder, owned, intruder_demo, db_session, run_worker, dispatched):
    created = intruder.post("/transfers", json={
        "source_connection_id": str(intruder_demo.id),
        "source": owned["demo"].default_path,
        "destination_connection_id": str(intruder_demo.id),
        "destination": f"{intruder_demo.default_path}/vol",
    })
    transfer = run_worker(uuid.UUID(created.json()["id"]))
    assert transfer.status == TransferStatus.FAILED
    assert "en dehors du dossier autorisé" in transfer.error_message


def test_demo_place_cannot_be_redirected(intruder, owned, intruder_demo, db_session):
    form = {
        "type": "sftp", "name": "x", "sftp_host": "example.com", "sftp_port": "22",
        "default_path": owned["demo"].default_path,
    }
    url = f"/dashboard/locations/{intruder_demo.id}"
    assert intruder.get(url).status_code == 403
    assert intruder.post(url, data=form).status_code == 403
    test = intruder.post("/dashboard/locations/test", data=form | {"connection_id": str(intruder_demo.id)})
    assert test.status_code == 403


def test_demo_server_cannot_be_added_as_an_ordinary_place(intruder, owned, monkeypatch):
    """Ses identifiants sont publics : ajouté à la main, il ouvrirait les dossiers de tous."""
    monkeypatch.setattr(settings, "demo_sftp_host", "localhost")
    result = intruder.post("/dashboard/locations/test", data={
        "type": "sftp",
        "name": "Démo",
        "sftp_host": settings.demo_sftp_host,
        "sftp_port": "2222",
        "sftp_user": settings.demo_sftp_username,
        "sftp_pass": settings.demo_sftp_password,
        "default_path": owned["demo"].default_path,
    }).json()
    assert result["ok"] is False
    assert "n'est pas autorisée" in result["message"]
