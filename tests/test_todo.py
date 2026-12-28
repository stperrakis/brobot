"""The to-do list in the side bar."""
from datetime import datetime, timedelta, timezone

import pytest

from app.models import Deadline, Email, Task
from tests.test_sync import ACTION, ACTION_TEXT


def add(world, *rows):
    with world.services.sessions.begin() as db:
        db.add_all(rows)


def todo(client):
    return [(i["title"], i["day"], i["time"], i["overdue"]) for i in client.get("/api/todo").json()]


def test_task_and_deadline_of_one_email_are_one_item(world):
    world.google.add("a", text=ACTION_TEXT, bulk=False)
    world.ollama.answer = ACTION
    world.sync.run()
    client = world.client()
    item, = client.get("/api/todo").json()
    assert (item["task_id"], item["deadline_id"], item["title"]) == (1, 1, "Send chapter 2")
    assert (item["day"], item["time"]) == ("2027-01-08", None), "a whole day has no time"
    client.put("/api/tasks/1/status", json={"status": "done"})
    item, = client.get("/api/todo").json()
    assert (item["task_id"], item["deadline_id"]) == (None, 1)
    client.put("/api/deadlines/1/status", json={"status": "done"})
    assert client.get("/api/todo").json() == []
    client.put("/api/tasks/1/status", json={"status": "open"})
    assert len(client.get("/api/todo").json()) == 1, "a wrong click can be undone"


def test_days_are_local_and_sorted_with_undated_last(world):
    late = datetime(2099, 1, 4, 23, 30, tzinfo=timezone.utc)  # already the 5th in Paris
    add(world, Task(title="undated"), Task(title="late", due_at=late),
        Task(title="early", due_at=late - timedelta(days=1)),
        Task(title="old", due_at=datetime(2026, 1, 1, 9, tzinfo=timezone.utc)))
    assert todo(world.client()) == [
        ("old", "2026-01-01", "10:00", True), ("early", "2099-01-04", "00:30", False),
        ("late", "2099-01-05", "00:30", False), ("undated", None, None, False)]


def test_same_title_from_other_emails_stays_separate(world):
    due = datetime(2099, 1, 4, 12, tzinfo=timezone.utc)
    add(world, *(Email(gmail_id=key, thread_id=key) for key in "ab"))
    add(world, Task(title="Reply", email_id=1, due_at=due), Task(title="Reply", email_id=2),
        Deadline(title="Reply", email_id=1, due_at=due), Deadline(title="Reply", due_at=due))
    items = world.client().get("/api/todo").json()
    assert sorted((i["task_id"], i["deadline_id"]) for i in items if i["task_id"]) == [(1, 1), (2, None)]
    assert len(items) == 3


def test_a_long_list_keeps_what_is_due_first(world):
    add(world, Task(title="due", due_at=datetime(2099, 1, 4, tzinfo=timezone.utc)),
        *(Task(title=f"undated {i}") for i in range(210)))
    items = todo(world.client())
    assert len(items) == 200 and items[0][0] == "due"


@pytest.mark.parametrize("method, path", [("GET", "/api/todo"), ("PUT", "/api/tasks/1/status")])
def test_the_list_needs_a_login(world, method, path):
    assert world.client(login=False).request(method, path, json={}).status_code == 401
