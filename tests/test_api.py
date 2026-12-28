import pytest
from sqlalchemy import select

from app.models import Email
from tests.conftest import HEADERS, PASSWORD
from tests.test_sync import ACTION, ACTION_TEXT

EVENT = {"title": "Lunch", "start": "2027-01-05T14:00", "end": "2027-01-05T15:00"}


@pytest.fixture
def client(world):
    return world.client()


def busy(world, start="2027-01-05T14:30:00+01:00", end="2027-01-05T15:30:00+01:00", **extra):
    world.google.events["busy"] = {"id": "busy", "summary": "Seminar", "start": {"dateTime": start},
                                   "end": {"dateTime": end}, **extra}


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/overview"), ("GET", "/api/emails"), ("GET", "/api/settings"),
    ("GET", "/api/audit"), ("GET", "/api/calendar/events"), ("POST", "/api/sync"),
    ("DELETE", "/api/calendar/events/x"), ("PUT", "/api/settings")])
def test_everything_needs_a_login(world, method, path):
    assert world.client(login=False).request(method, path, json={}).status_code == 401


def test_wrong_password_and_rate_limit(world):
    client = world.client(login=False)
    codes = [client.post("/api/login", json={"password": "x"}).status_code for _ in range(9)]
    assert codes == [401] * 8 + [429]
    assert client.post("/api/login", json={"password": PASSWORD}).status_code == 429


def test_logout_ends_the_session_on_the_server(client):
    cookie = client.cookies["pa_session"]
    client.post("/api/logout")
    client.cookies.set("pa_session", cookie)
    assert client.get("/api/overview").status_code == 401


def test_forged_requests_unknown_hosts_and_headers(client):
    assert client.post("/api/logout", headers={"X-Requested-With": ""}).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400
    page = client.get("/")
    assert page.status_code == 200 and "script-src 'self'" in page.headers["content-security-policy"]


def test_secrets_are_not_exposed(world, client):
    world.google.add("a")
    world.sync.run()
    pages = "".join(client.get(p).text for p in
                    ("/api/overview", "/api/settings", "/api/audit", "/api/emails"))
    for secret in ("refresh", "client_secret", "scrypt", PASSWORD):
        assert secret not in pages


def test_overview_search_and_filter(world, client):
    world.google.add("a", subject="100% off")
    world.google.add("b", subject="Other")
    world.sync.run()
    assert client.get("/api/overview").json()["processed"] == 2
    assert client.get("/api/emails", params={"q": "100%"}).json()["total"] == 1
    assert client.get("/api/emails", params={"q": "_"}).json()["total"] == 0
    assert client.get("/api/emails", params={"classification": "URGENT"}).json()["total"] == 0
    assert client.get("/api/emails", params={"classification": "x"}).status_code == 422


def test_correction_read_state_and_protection(world, client):
    world.google.add("a")
    world.sync.run()
    path = f"/api/emails/{client.get('/api/emails').json()['items'][0]['id']}"
    assert client.post(f"{path}/read", json={"read": False}).json()["is_unread"] is True
    assert "UNREAD" in world.google.names("a")
    fixed = client.put(f"{path}/classification", json={"classification": "IMPORTANT"}).json()
    assert fixed["classification"] == "IMPORTANT" and fixed["ai_classification"] == "NEWSLETTER"
    assert "AI/Important" in world.google.names("a")
    assert client.put(f"{path}/protection", json={"protected": True}).json()["protected"]
    writes = len(world.google.writes)
    client.put(f"{path}/classification", json={"classification": "URGENT"})
    assert len(world.google.writes) == writes


def test_manual_change_is_refused_in_dry_run(dry_world):
    dry_world.google.add("a")
    dry_world.sync.run()
    client = dry_world.client()
    response = client.post("/api/emails/1/read", json={"read": True})
    assert response.status_code == 409 and "dry-run" in response.json()["detail"]
    assert client.get("/api/emails").json()["items"][0]["is_unread"] is True


def test_proposal_from_email_edit_approve_once(world, client):
    world.google.add("a", text=ACTION_TEXT, bulk=False)
    world.ollama.answer = ACTION
    world.sync.run()
    proposal = client.get("/api/calendar/proposals").json()[0]
    assert proposal["start"] == "2027-01-05T14:30" and proposal["email_subject"] == "Weekly 712"
    path = f"/api/calendar/proposals/{proposal['id']}"
    edited = client.patch(path, json={**EVENT, "recurrence": "RRULE:FREQ=WEEKLY",
                                      "reminder_minutes": 15})
    assert edited.status_code == 200 and world.google.events == {}
    assert client.post(f"{path}/approve", json={}).json()["status"] == "CREATED"
    (event,) = world.google.events.values()
    assert event["start"] == {"dateTime": "2027-01-05T14:00:00+01:00", "timeZone": "Europe/Paris"}
    assert event["recurrence"] == ["RRULE:FREQ=WEEKLY"] and "attendees" not in event
    assert event["reminders"]["overrides"] == [{"method": "popup", "minutes": 15}]
    assert client.post(f"{path}/approve", json={}).status_code == 409
    assert len(world.google.events) == 1


def test_rejected_proposal_is_never_created(world, client):
    path = f"/api/calendar/proposals/{client.post('/api/calendar/proposals', json=EVENT).json()['id']}"
    assert client.post(f"{path}/reject").status_code == 200
    assert client.post(f"{path}/approve", json={}).status_code == 409
    assert world.google.events == {}


def test_conflict_needs_a_second_confirmation(world, client):
    busy(world)
    path = f"/api/calendar/proposals/{client.post('/api/calendar/proposals', json=EVENT).json()['id']}"
    refused = client.post(f"{path}/approve", json={})
    assert refused.status_code == 409 and refused.json()["detail"]["conflicts"] == ["Seminar"]
    assert len(world.google.events) == 1
    assert client.post(f"{path}/approve", json={"allow_conflicts": True}).status_code == 200


@pytest.mark.parametrize("extra", [
    {"transparency": "transparent"}, {"status": "cancelled"},
    {"start": {"dateTime": "2027-01-05T15:00:00+01:00"}}])
def test_free_cancelled_and_adjacent_events_do_not_conflict(world, client, extra):
    busy(world, **extra) if "start" not in extra else busy(world, start=extra["start"]["dateTime"])
    path = f"/api/calendar/proposals/{client.post('/api/calendar/proposals', json=EVENT).json()['id']}"
    assert client.post(f"{path}/approve", json={}).status_code == 200


def test_dry_run_approval_creates_nothing(dry_world):
    client = dry_world.client()
    path = f"/api/calendar/proposals/{client.post('/api/calendar/proposals', json=EVENT).json()['id']}"
    assert client.post(f"{path}/approve", json={}).json()["status"] == "APPROVED"
    assert dry_world.google.writes == []


def test_all_day_event_keeps_its_dates(world, client):
    body = {"title": "Trip", "start": "2027-03-27", "end": "2027-03-28"}
    created = client.post("/api/calendar/proposals", json=body).json()
    assert (created["start"], created["end"]) == ("2027-03-27", "2027-03-28")
    client.post(f"/api/calendar/proposals/{created['id']}/approve", json={})
    (event,) = world.google.events.values()
    assert event["start"] == {"date": "2027-03-27"} and event["end"] == {"date": "2027-03-29"}


@pytest.mark.parametrize("change", [
    {"end": "2027-01-05T13:00"}, {"end": "2027-01-05"}, {"start": "soon"}, {"title": ""},
    {"recurrence": "RRULE:FREQ=WEEKLY\nATTENDEE:x"}])
def test_invalid_events_are_refused(client, change):
    assert client.post("/api/calendar/proposals", json={**EVENT, **change}).status_code == 422


def test_update_and_confirmed_delete(world, client):
    busy(world)
    world.sync.run()
    assert client.patch("/api/calendar/events/busy", json=EVENT).status_code == 200
    assert world.google.events["busy"]["summary"] == "Lunch"
    assert client.delete("/api/calendar/events/busy").status_code == 400
    assert "busy" in world.google.events
    assert client.delete("/api/calendar/events/busy?confirm=true").status_code == 200
    assert world.google.events == {}


def test_settings_are_validated_saved_and_used(world, client):
    settings = client.get("/api/settings").json()
    assert settings["interval_minutes"] == 10 and settings["confidence_threshold"] == 0.95
    assert client.put("/api/settings", json={**settings, "confidence_threshold": 0.2}).status_code == 422
    assert client.put("/api/settings", json={**settings, "interval_minutes": 30}).status_code == 200
    assert client.get("/api/settings").json()["interval_minutes"] == 30
    job = client.app.state.scheduler._scheduler.get_jobs()[0]
    assert job.trigger.interval.total_seconds() == 1800


def test_name_and_signature_of_the_page(world, client):
    assert client.get("/api/session").json()["name"] == "BroBot"
    settings = client.get("/api/settings").json()
    changed = {**settings, "assistant_name": "R2", "page_signature": "Ana <b>"}
    assert client.put("/api/settings", json=changed).status_code == 200
    overview = client.get("/api/overview").json()
    assert (overview["name"], overview["signature"]) == ("R2", "Ana <b>")
    before_login = world.client(login=False).get("/api/session").json()
    assert before_login["name"] == "R2" and "signature" not in before_login
    for wrong in ({"assistant_name": " "}, {"assistant_name": "x" * 31}, {"page_signature": "x" * 101}):
        assert client.put("/api/settings", json={**settings, **wrong}).status_code == 422


def test_tasks_deadlines_and_notifications(world, client):
    world.google.add("a", text=ACTION_TEXT, bulk=False)
    world.ollama.answer = {**ACTION, "classification": "URGENT"}
    world.sync.run()
    keys = {n["key"] for n in client.get("/api/notifications").json()}
    assert {"email-1", "proposal-1"} <= keys
    assert client.post("/api/calendar/proposals/from-deadline/1").json()["start"] == "2027-01-08"
    assert client.put("/api/tasks/1/status", json={"status": "done"}).status_code == 200
    assert client.put("/api/deadlines/1/status", json={"status": "done"}).status_code == 200
    assert client.get("/api/todo").json() == []


def test_database_survives_a_restart(world):
    world.google.add("a")
    world.sync.run()
    from app.container import build_services
    again = build_services(world.services.config)
    with again.sessions() as db:
        assert db.scalar(select(Email)).status == "DONE"


def test_password_hash_roundtrip():
    from app.security.passwords import hash_password, verify_password
    stored = hash_password("secret password")
    assert verify_password("secret password", stored) and not verify_password("no", stored)
    assert not verify_password("x", "") and HEADERS


def test_created_event_is_recorded_even_if_the_refresh_fails(world, client, monkeypatch):
    from app.services.google_auth import GoogleError
    path = f"/api/calendar/proposals/{client.post('/api/calendar/proposals', json=EVENT).json()['id']}"

    def fail(*args):
        raise GoogleError(500)

    monkeypatch.setattr(type(world.services.calendar), "upcoming", fail)
    assert client.post(f"{path}/approve", json={}).json()["status"] == "CREATED"
    assert client.get("/api/calendar/proposals").json() == []
