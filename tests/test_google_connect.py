"""Connecting the Google account from the dashboard."""
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import AuditLog
from app.services.google_auth import READ_SCOPES, REPORT_SCOPE, WRITE_SCOPES
from app.services.google_connect import WAIT_SECONDS
from tests.conftest import HEADERS, PASSWORD
from tests.test_sync import rows

FILE = {"installed": {"client_id": "new-123.apps.googleusercontent.com", "client_secret": "s3cret",
                      "project_id": "p", "redirect_uris": ["http://localhost"]}}


def browser(world, host="localhost:8010"):
    object.__setattr__(world.services.config, "allowed_hosts", "localhost,pi.example")
    client = TestClient(create_app(world.services, start_scheduler=False), headers=HEADERS,
                        base_url=f"http://{host}")
    assert client.post("/api/login", json={"password": PASSWORD}).status_code == 200
    return client


def begin(client, access="read", file=FILE) -> dict:
    reply = client.post("/api/google/connect", json={"access": access, "client": file})
    assert reply.status_code == 200, reply.text
    return {k: v[0] for k, v in parse_qs(urlsplit(reply.json()["url"]).query).items()}


def allow(world, scopes=READ_SCOPES, **more):
    world.google.grant = httpx.Response(200, json={
        "access_token": "fresh", "refresh_token": "r2", "expires_in": 3600,
        "scope": " ".join(scopes), **more})


def finish(client, state, code="the-code"):
    return client.post("/api/google/finish", json={"state": state, "code": code})


def files(world) -> tuple[str, str]:
    folder = world.token_path.parent
    return (folder / "credentials.json").read_text(), world.token_path.read_text()


def test_file_and_sign_in_connect_the_account(world):
    world.token_path.unlink()
    (world.token_path.parent / "credentials.json").unlink()
    client = browser(world)
    assert client.get("/api/google").json() == {"has_client": False, "dry_run": False, "access": None}
    asked = begin(client)
    assert asked["redirect_uri"] == "http://localhost:8010/" and asked["scope"].split() == [*READ_SCOPES]
    assert asked["code_challenge_method"] == "S256" and "s3cret" not in str(asked)
    allow(world)
    assert finish(client, asked["state"]).json() == {"address": "me@gmail.com", "access": "read"}
    sent = world.google.exchanges[0]
    assert (sent["client_secret"], sent["code"]) == ("s3cret", "the-code") and sent["code_verifier"]
    credentials, token = map(json.loads, files(world))
    assert credentials["installed"]["client_secret"] == "s3cret" and token["refresh_token"] == "r2"
    for name in ("credentials.json", "token.json"):
        assert (world.token_path.parent / name).stat().st_mode & 0o777 == 0o600
    assert client.get("/api/google").json()["access"] == "read"
    log = str([(r.action, r.target, r.detail) for r in rows(world, AuditLog)])
    assert "connect_google" in log and "s3cret" not in log and "r2" not in log


@pytest.mark.parametrize("access, scopes", [("reports", (*READ_SCOPES, REPORT_SCOPE)),
                                            ("live", WRITE_SCOPES)])
def test_more_permissions_use_the_saved_file(world, access, scopes):
    before = files(world)[0]
    client = browser(world)
    asked = begin(client, access, None)
    assert asked["client_id"] == "id" and set(asked["scope"].split()) == set(scopes)
    allow(world, scopes)
    assert finish(client, asked["state"]).status_code == 200
    assert files(world)[0] == before and client.get("/api/google").json()["access"] == access


@pytest.mark.parametrize("file", [{}, {"web": FILE["installed"]}, {"installed": []},
    {"installed": {"client_id": "x", "client_secret": 5}},
    {"installed": {"client_id": "evil.example", "client_secret": "s"}}])
def test_other_files_are_refused(world, file):
    before = files(world)
    reply = browser(world).post("/api/google/connect", json={"access": "read", "client": file})
    assert reply.status_code == 409 and files(world) == before


@pytest.mark.parametrize("grant", [
    httpx.Response(400, json={"error": "invalid_grant"}), httpx.Response(503),
    httpx.Response(200, json={"access_token": "x", "refresh_token": "y", "scope": READ_SCOPES[0]}),
    httpx.Response(200, json={"access_token": "x", "scope": " ".join(READ_SCOPES)})])
def test_a_failed_sign_in_keeps_the_old_connection(world, grant):
    before = files(world)
    client = browser(world)
    state = begin(client)["state"]
    world.google.grant = grant
    reply = finish(client, state)
    assert reply.status_code in {409, 503} and "s3cret" not in reply.text
    assert files(world) == before


def test_another_account_is_refused(world):
    client = browser(world)
    before, state = files(world), begin(client)["state"]
    world.services.gmail.own_address()
    allow(world)
    world.google.address = "other@gmail.com"
    reply = finish(client, state)
    assert reply.status_code == 409 and "me@gmail.com" in reply.json()["detail"]
    assert files(world) == before


def test_the_account_is_known_after_the_old_sign_in_expired(world):
    assert world.sync.run() == "ok"
    world.token_path.unlink()
    world.services.gmail._own_address = None
    client = browser(world)
    state = begin(client)["state"]
    allow(world)
    world.google.address = "other@gmail.com"
    assert finish(client, state).status_code == 409 and not world.token_path.exists()


def test_the_command_line_has_the_same_checks(world, monkeypatch, capsys):
    from scripts import google_auth as script
    monkeypatch.setattr(script, "build_services", lambda config: world.services)
    monkeypatch.setattr(script, "get_config", lambda: None)
    monkeypatch.setattr(script, "wait_for_code", lambda state: "code")
    monkeypatch.setattr("sys.argv", ["google_auth", "--reports"])
    allow(world, (*READ_SCOPES, REPORT_SCOPE))
    script.main()
    assert "Google is connected." in capsys.readouterr().out and world.services.auth.can_report()
    before, world.google.address = files(world), "other@gmail.com"
    with pytest.raises(SystemExit, match="already works with"):
        script.main()
    assert files(world) == before


@pytest.mark.parametrize("path, body", [
    ("connect", {"access": "read", "client": ["s3cret"]}),
    ("finish", {"state": "x", "code": "s3cret" * 400})])
def test_a_refused_input_is_not_repeated(world, path, body):
    reply = browser(world).post(f"/api/google/{path}", json=body)
    assert reply.status_code == 422 and "s3cret" not in reply.text


def test_a_sign_in_works_once_and_not_forever(world, monkeypatch):
    client = browser(world)
    assert finish(client, "made-up").status_code == 409
    state = begin(client)["state"]
    allow(world)
    assert finish(client, "é wrong").status_code == 409
    assert finish(client, state).status_code == 200
    assert finish(client, state).status_code == 409
    state = begin(client)["state"]
    late = time.monotonic() + WAIT_SECONDS + 1
    monkeypatch.setattr("app.services.google_connect.time.monotonic", lambda: late)
    assert finish(client, state).status_code == 409
    assert len(world.google.exchanges) == 1


def test_google_only_returns_to_this_computer(world):
    client = browser(world, "pi.example:8000")
    reply = client.post("/api/google/connect", json={"access": "read", "client": FILE})
    assert reply.status_code == 409 and "localhost" in reply.json()["detail"]


def test_a_disabled_gmail_api_is_explained(world):
    client = browser(world)
    state = begin(client)["state"]
    world.services.gmail.own_address()
    allow(world)
    before = files(world)
    world.google.address = None  # answers 403
    reply = finish(client, state)
    assert reply.status_code == 409 and "Gmail API" in reply.json()["detail"]
    assert files(world) == before


@pytest.mark.parametrize("method, path", [("GET", "/api/google"), ("POST", "/api/google/connect"),
                                          ("POST", "/api/google/finish")])
def test_connecting_needs_a_login(world, method, path):
    assert world.client(login=False).request(method, path, json={}).status_code == 401
