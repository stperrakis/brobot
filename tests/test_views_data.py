"""The data behind the progress bar and the calendar views."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.models import CalendarProposal, Deadline
from app.scheduler.progress import Progress


@pytest.fixture
def client(world):
    return world.client()


def add(world, *rows):
    with world.services.sessions.begin() as db:
        db.add_all(rows)


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


def event(world, key, start, end):
    kind = "date" if len(start) == 10 else "dateTime"
    world.google.events[key] = {"id": key, "summary": key, "start": {kind: start},
                                "end": {kind: end}}


def test_progress_follows_the_emails(world, client):
    sync, seen = client.app.state.sync, []
    world.google.add("a")
    world.google.add("b")
    world.ollama.on_chat = lambda: seen.append(client.get("/api/progress").json())
    assert client.get("/api/progress").json()["running"] is False
    sync.run()
    assert [(p["stage"], p["done"], p["total"]) for p in seen] == [("emails", 0, 2), ("emails", 1, 2)]
    assert 0 <= seen[0]["percent"] < 50 <= seen[1]["percent"] < 100
    assert 0 < seen[1]["seconds_left"] < seen[0]["seconds_left"] <= 480
    after = client.get("/api/progress").json()
    assert after["running"] is False and after["percent"] is None


def test_progress_is_idle_again_after_a_failure(world, client):
    world.google.add("a")
    world.ollama.replies = [httpx.ConnectError("down")]
    assert client.app.state.sync.run() == "error"
    assert client.get("/api/progress").json()["stage"] == "idle"


def test_estimate_uses_only_the_time_spent_on_emails(world, client, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    sync = client.app.state.sync
    monkeypatch.setattr(sync._spam, "run", lambda *a, **k: clock.__setitem__(0, clock[0] + 900))
    world.ollama.on_chat = lambda: clock.__setitem__(0, clock[0] + 100)
    world.google.add("a")
    assert sync.seconds_per_email == 240
    sync.run()
    assert sync.seconds_per_email == 100


def test_progress_tells_that_a_check_finished_and_what_is_waiting(world, client):
    before = client.get("/api/progress").json()
    world.google.add("a")
    world.ollama.replies = [httpx.ConnectError("down")]
    client.app.state.sync.run()
    after = client.get("/api/progress").json()
    assert before["last_finished"] is None and after["last_finished"]
    assert (before["waiting"], after["waiting"]) == (0, 1)


def test_a_slow_email_never_looks_finished():
    slow = Progress("emails", done=0, total=1, since=-1e9)
    assert slow.view(60)["percent"] == 95 and slow.view(60)["seconds_left"] == 3


def test_range_has_events_deadlines_and_proposals(world, client):
    event(world, "Seminar", "2027-01-05T14:00:00+01:00", "2027-01-05T15:00:00+01:00")
    event(world, "Trip", "2027-01-05", "2027-01-08")
    add(world, Deadline(title="Paper", due_at=utc(2027, 1, 12, 22, 59), all_day=True),
        Deadline(title="Done", due_at=utc(2027, 1, 12, 22, 59), status="done"),
        CalendarProposal(google_id="p", title="Talk", start_at=utc(2027, 1, 6, 9),
                         end_at=utc(2027, 1, 6, 10)))
    client.app.state.sync.run()
    data = client.get("/api/calendar/range?start=2027-01-04&end=2027-02-01").json()
    assert [(i["kind"], i["title"], i["start"], i["end"]) for i in data["items"]] == [
        ("event", "Trip", "2027-01-05", "2027-01-07"),
        ("event", "Seminar", "2027-01-05T14:00", "2027-01-05T15:00"),
        ("proposal", "Talk", "2027-01-06T10:00", "2027-01-06T11:00"),
        ("deadline", "Paper", "2027-01-12", "2027-01-12")]
    assert data["complete"] and data["items"][0]["editable"] and world.google.writes == []


def test_events_outside_the_local_copy_cannot_be_edited(world, client):
    event(world, "Old", "2026-12-01T14:00:00+01:00", "2026-12-01T15:00:00+01:00")
    items = client.get("/api/calendar/range?start=2026-11-30&end=2027-01-04").json()["items"]
    assert items[0]["editable"] is False


def test_range_falls_back_to_the_local_copy(world, client):
    event(world, "Seminar", "2027-01-05T14:00:00+01:00", "2027-01-05T15:00:00+01:00")
    client.app.state.sync.run()
    world.google.failures = [httpx.Response(403, json={"error": {}})]
    data = client.get("/api/calendar/range?start=2027-01-04&end=2027-01-11").json()
    assert data["complete"] is False and [i["title"] for i in data["items"]] == ["Seminar"]


@pytest.mark.parametrize("query", ["start=2027-01-04&end=2027-01-04", "start=2027-01-04&end=2027-06-01",
                                   "start=2027-02-01&end=2027-01-01", "start=x&end=y", ""])
def test_bad_ranges_are_refused(client, query):
    assert client.get(f"/api/calendar/range?{query}").status_code == 422


@pytest.mark.parametrize("path", ["/api/progress", "/api/calendar/range?start=2027-01-04&end=2027-01-11"])
def test_new_pages_need_a_login(world, path):
    assert world.client(login=False).get(path).status_code == 401
