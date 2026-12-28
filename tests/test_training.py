"""Editable drafts and the examples that are collected for fine-tuning."""
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from app.main import page_version
from app.models import (
    AuditLog, CalendarProposal, Deadline, Draft, Email, Task, TrainingExample,
)
from app.services.text import own_words
from tests.test_drafts import QUESTION, answers, ask, choose, draft_id, draft_of
from tests.test_sync import ACTION, ACTION_TEXT, put_setting, rows

ANA = "Ana <ana@mail.example>"


def lines(client, name):
    reply = client.get(f"/api/training/{name}.jsonl")
    assert reply.status_code == 200 and "attachment" in reply.headers["content-disposition"]
    return [json.loads(line) for line in reply.text.splitlines()]


def assistant(line) -> dict:
    assert [m["role"] for m in line["messages"]][0] == "system"
    assert line["messages"][-1]["role"] == "assistant"
    return json.loads(line["messages"][-1]["content"])


def edit(world, client, text, key="a"):
    return client.put(f"/api/emails/{draft_id(world, key)}/draft", json={"text": text})


def sent(world, key="mine", *, to=ANA, text="Tuesday is fine.", thread="t-a", answers_to="a"):
    """A message from the user that answers one email of a conversation."""
    parent = next((h["value"] for h in world.google.messages[answers_to]["payload"]["headers"]
                   if h["name"] == "Message-ID"), "<none>")
    world.google.add(key, sender="Me <me@gmail.com>", text=text, bulk=False, labels=("SENT",),
                     extra_headers=(("In-Reply-To", parent),))
    message = world.google.messages[key]
    message |= {"threadId": thread, "internalDate": str(int(time.time() * 1000))}
    next(h for h in message["payload"]["headers"] if h["name"] == "To")["value"] = to


@pytest.fixture
def drafted(world):
    ask(world)
    answers(world, "Hello [yes / no]")
    world.sync.run()
    return world


def test_an_edit_also_changes_the_draft_in_gmail(drafted):
    client = drafted.client()
    assert edit(drafted, client, "Hello, yes!").json()["text"] == "Hello, yes!"
    assert edit(drafted, client, "Hello, no!").status_code == 200, "a second change also works"
    assert [d.get_content().strip() for d in drafted.google.drafts] == [
        "Hello [yes / no]", "Hello, yes!", "Hello, no!"]
    assert drafted.google.drafts[-1]["To"] == "Ana <ana@mail.example>"
    assert len([m for m in drafted.google.messages.values() if "DRAFT" in m["labelIds"]]) == 1
    assert "Hello" not in str([r.detail for r in rows(drafted, AuditLog)])


@pytest.mark.parametrize("ids, message", [({"d-draft0": "other"}, "changed this draft in Gmail"),
                                          ({}, "no longer in Gmail")])
def test_changes_made_in_gmail_are_never_overwritten(drafted, ids, message):
    drafted.google.draft_ids = ids
    drafted.google.add("other", labels=("DRAFT",))
    reply = edit(drafted, drafted.client(), "Mine")
    assert reply.status_code == 409 and message in reply.json()["detail"]
    assert len(drafted.google.drafts) == 1 and draft_of(drafted).text == "Hello [yes / no]"


def test_an_edit_in_dry_run_stays_in_the_dashboard(dry_world):
    ask(dry_world)
    answers(dry_world, "Hello")
    dry_world.sync.run()
    client = dry_world.client()
    assert edit(dry_world, client, "Better").json()["status"] == "READY"
    assert dry_world.google.writes == []
    assert edit(dry_world, client, "  \n ").status_code == 422


def test_an_edit_before_the_draft_reaches_gmail_is_used(drafted):
    with drafted.services.sessions.begin() as db:
        db.merge(draft_of(drafted)).status = "FAILED"
    assert edit(drafted, drafted.client(), "Mine").json()["status"] == "READY"
    drafted.sync.run()
    assert "Mine" in drafted.google.drafts[-1].get_content()


def test_a_draft_that_is_not_ready_cannot_be_edited(world):
    ask(world, bulk=True)
    world.sync.run()
    client = world.client()
    assert edit(world, client, "x").status_code == 404
    client.post(f"/api/emails/{draft_id(world)}/draft")
    assert edit(world, client, "x").status_code == 409


def test_only_emails_the_user_judged_are_exported(world):
    world.google.add("a")
    world.google.add("b")
    world.sync.run()
    client = world.client()
    assert lines(client, "sorting") == []
    client.put(f"/api/emails/{draft_id(world)}/classification", json={"classification": "IMPORTANT"})
    choose(world, client, "high")
    line = lines(client, "sorting")[0]
    answer = assistant(line)
    assert (answer["classification"], answer["importance"], line["source"]) == (
        "IMPORTANT", "high", "corrected")
    assert "Articles about asyncio." in line["messages"][1]["content"]
    data = client.get("/api/training").json()
    assert (data["collected"], data["sorting"], data["replies"], data["actions"]) == (2, 1, 0, 5)


def test_a_learned_importance_is_no_judgement(world):
    world.google.add("a")
    world.sync.run()
    client = world.client()
    choose(world, client, "high")
    world.google.add("b")
    world.sync.run()
    assert len(lines(client, "sorting")) == 1


def test_lowering_a_class_removes_the_facts_that_do_not_fit(world):
    ask(world, text=ACTION_TEXT)
    world.ollama.answer = ACTION
    world.sync.run()
    client = world.client()
    client.put(f"/api/emails/{draft_id(world)}/classification", json={"classification": "NEWSLETTER"})
    answer = assistant(lines(client, "sorting")[0])
    assert (answer["action_required"], answer["deadline"], answer["suggested_task"]) == (False, None, None)


def test_calendar_and_task_decisions_teach_the_facts(world):
    ask(world, text=ACTION_TEXT)
    world.ollama.answer = ACTION
    world.sync.run()
    client = world.client()
    with world.services.sessions.begin() as db:
        proposal = db.query(CalendarProposal).one()
        proposal.title, proposal.status = "Better title", "CREATED"
        db.query(Task).one().status = "dismissed"
    answer = assistant(lines(client, "sorting")[0])
    assert (answer["event_title"], answer["event_start"]) == ("Better title", "2027-01-05T14:30")
    assert answer["suggested_task"] is None and answer["deadline"] == "2027-01-08"
    with world.services.sessions.begin() as db:
        db.query(CalendarProposal).one().status = "REJECTED"
    assert assistant(lines(client, "sorting")[0])["event_start"] is None


def test_a_finished_task_confirms_the_answer(world):
    ask(world, text=ACTION_TEXT)
    world.ollama.answer = {**ACTION, "event_title": None, "event_start": None}
    world.sync.run()
    with world.services.sessions.begin() as db:
        db.query(Task).one().status = "done"
    line = lines(world.client(), "sorting")[0]
    assert line["source"] == "confirmed" and assistant(line)["suggested_task"] == "Send chapter 2"


def test_edited_and_sent_replies_are_collected(drafted):
    client = drafted.client()
    assert lines(client, "replies") == [], "an unchanged draft says nothing"
    edit(drafted, client, "Hello, yes!")
    line = lines(client, "replies")[0]
    assert (assistant(line)["reply"], line["source"]) == ("Hello, yes!", "edited")
    assert QUESTION in line["messages"][-2]["content"]
    sent(drafted, text="Tuesday is fine.\n\nOn Monday 28 Dec 2026 Ana wrote:\n> Could we meet")
    drafted.sync.run()
    drafted.sync.run()
    line, = lines(client, "replies")
    assert (assistant(line)["reply"], line["source"]) == ("Tuesday is fine.", "sent")
    edit(drafted, client, "Later change")
    assert assistant(lines(client, "replies")[0])["reply"] == "Tuesday is fine."


def test_replies_without_a_draft_are_examples_too(world):
    ask(world, bulk=True)
    world.sync.run()
    sent(world)
    sent(world, "forward", to="Someone else <x@y.example>")
    sent(world, "other", thread="t-unknown")
    world.sync.run()
    line, = lines(world.client(), "replies")
    assert assistant(line) == {"questions": [], "reply": "Tuesday is fine."}
    assert QUESTION in line["messages"][-2]["content"]


def second_question(world):
    world.google.add("b", sender=ANA, text="And could you bring the slides?", bulk=False,
                     extra_headers=(("Message-ID", "<2@mail.example>"),))
    world.google.messages["b"] |= {"threadId": "t-a", "internalDate": "1798463300000"}


def test_a_reply_belongs_to_the_email_it_answers(world):
    ask(world, bulk=True)
    world.sync.run()
    second_question(world)
    sent(world, text="Yes, I will bring them.", answers_to="b")
    sent(world, "mine2", text="Tuesday is fine.")
    world.sync.run()
    pairs = {assistant(line)["reply"]: line["messages"][-2]["content"]
             for line in lines(world.client(), "replies")}
    assert "slides" in pairs["Yes, I will bring them."] and QUESTION in pairs["Tuesday is fine."]


def test_a_reply_waits_until_its_email_was_read(world):
    ask(world, bulk=True)
    sent(world)
    object.__setattr__(world.services.config, "max_emails_per_sync", 0)
    world.sync.run()
    assert lines(world.client(), "replies") == []
    object.__setattr__(world.services.config, "max_emails_per_sync", 5)
    world.google.messages["mine"]["labelIds"] = ["ARCHIVE"]  # not listed a second time
    world.sync.run()
    assert len(lines(world.client(), "replies")) == 1


def test_a_second_message_does_not_replace_the_answer(world):
    ask(world, bulk=True)
    world.sync.run()
    sent(world)
    sent(world, "more", text="Sorry, I forgot the attachment.")
    for _ in range(3):
        world.sync.run()
        line, = lines(world.client(), "replies")
        assert assistant(line)["reply"] == "Tuesday is fine."


def test_an_unusable_first_answer_is_not_replaced_by_the_next(world):
    ask(world, bulk=True)
    world.sync.run()
    sent(world, text="long " * 1000)
    sent(world, "more", text="Sorry, I forgot the attachment.")
    world.sync.run()
    assert lines(world.client(), "replies") == []


def test_a_deleted_email_does_not_hide_the_answered_one(world):
    ask(world, bulk=True)
    world.sync.run()
    second_question(world)
    world.sync.run()
    sent(world)
    del world.google.messages["b"]
    world.sync.run()
    assert len(lines(world.client(), "replies")) == 1


def test_examples_removed_during_a_check_do_not_come_back(world, monkeypatch):
    ask(world, bulk=True)
    world.sync.run()
    sent(world)
    client, get = world.client(), world.services.gmail.get_message

    def meanwhile(key):
        if key == "mine":
            assert client.delete("/api/training").status_code == 200
        return get(key)
    monkeypatch.setattr(world.services.gmail, "get_message", meanwhile)
    world.google.messages["mine"]["internalDate"] = str(int(time.time() - 60) * 1000)
    world.sync.run()
    world.sync.run()
    assert rows(world, TrainingExample) == []


def test_switching_off_and_on_between_two_checks_skips_what_was_sent(world):
    ask(world, bulk=True)
    world.sync.run()
    client = world.client()
    settings = client.get("/api/settings").json()
    client.put("/api/settings", json={**settings, "collect_training": False})
    sent(world)
    world.google.messages["mine"]["internalDate"] = str(int(time.time() - 60) * 1000)
    client.put("/api/settings", json={**settings, "collect_training": True})
    world.sync.run()
    assert lines(client, "replies") == []


def test_an_odd_sent_email_does_not_stop_the_sync(world):
    ask(world, bulk=True)
    world.sync.run()
    sent(world, "odd")
    world.google.messages["odd"]["payload"] = {"mimeType": "text/plain"}
    world.google.messages["odd"]["payload"]["headers"] = "broken"
    sent(world)
    assert world.sync.run() == "ok"
    assert len(lines(world.client(), "replies")) == 1


def test_collecting_never_stops_the_emails(world, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("database is locked")
    ask(world)
    answers(world, "Hello")
    monkeypatch.setattr("app.scheduler.sent.SentReplies._state", broken)
    monkeypatch.setattr("app.services.training.TrainingExample", broken)
    assert world.sync.run() == "partial"
    assert draft_of(world).status == "SAVED" and rows(world, Email)[0].status == "DONE"


@pytest.mark.parametrize("quoted", [
    "On Mon, 28 Dec 2026 at 10:00, Ana <\nana@mail.example> wrote:\n\n> Could we",
    "Le lun. 28 déc. 2026 à 10:00, Ana\n<ana@mail.example> a écrit :\nCould we",
    "Στις Δευ 28 Δεκ 2026 στις 10:00, ο χρήστης Ana\n<ana@mail.example> έγραψε:\n> Could we",
    "Am Mo., 28. Dez. 2026 schrieb Ana <ana@mail.example>:\n\n> Could we",
    "From: Ana <ana@mail.example>\nSent: Monday\nTo: Me\n\nCould we",
    "Από: Ana <ana@mail.example>\nΣτάλθηκε: Δευτέρα\n\nCould we",
    "________________________________\nVon: Ana\n\nCould we", "> Could we", "--\nMe\nLab"])
def test_quoted_mail_is_no_part_of_the_answer(quoted):
    assert own_words(f"Hi Ana,\n\nOn Tuesday I can come:\nat 14:00.\n\n{quoted}") == (
        "Hi Ana,\n\nOn Tuesday I can come:\nat 14:00.")


def test_a_reminder_for_a_deadline_is_no_event(world):
    ask(world, text=ACTION_TEXT)
    world.ollama.answer = {**ACTION, "event_title": None, "event_start": None}
    world.sync.run()
    client = world.client()
    deadline = rows(world, Deadline)[0]
    assert client.post(f"/api/calendar/proposals/from-deadline/{deadline.id}").status_code == 201
    with world.services.sessions.begin() as db:
        db.query(CalendarProposal).one().status = "CREATED"
    assert lines(client, "sorting") == []


@pytest.mark.parametrize("days, end", [(1, None), (3, "2027-01-07")])
def test_the_last_day_of_an_event_is_included(world, days, end):
    ask(world, text=ACTION_TEXT)
    world.ollama.answer = ACTION
    world.sync.run()
    with world.services.sessions.begin() as db:
        proposal = db.query(CalendarProposal).one()
        proposal.start_at = datetime(2027, 1, 4, 23, tzinfo=timezone.utc)
        proposal.end_at = proposal.start_at + timedelta(days=days)
        proposal.all_day, proposal.status = True, "CREATED"
    answer = assistant(lines(world.client(), "sorting")[0])
    assert (answer["event_start"], answer["event_end"]) == ("2027-01-05", end)


def test_an_edit_does_not_overwrite_a_newer_request(drafted, monkeypatch):
    client = drafted.client()
    change = drafted.services.gmail.change_draft

    def meanwhile(*args):
        with drafted.services.sessions.begin() as db:
            db.query(Draft).filter_by(email_id=draft_id(drafted)).one().status = "QUEUED"
        return change(*args)
    monkeypatch.setattr(drafted.services.gmail, "change_draft", meanwhile)
    assert edit(drafted, client, "Mine").status_code == 409
    assert (draft_of(drafted).status, draft_of(drafted).text) == ("QUEUED", "Hello [yes / no]")


def test_an_older_gmail_draft_is_shown_but_not_editable(drafted):
    client = drafted.client()
    url = f"/api/emails/{draft_id(drafted)}/draft"
    assert client.get(url).json()["editable"] is True
    with drafted.services.sessions.begin() as db:
        db.merge(draft_of(drafted)).gmail_draft_id = None
    assert client.get(url).json()["editable"] is False
    assert "in Gmail" in edit(drafted, client, "x").json()["detail"]


def test_nothing_is_collected_when_switched_off(world):
    put_setting(world, "collect_training", False)
    ask(world)
    answers(world, "Hello")
    world.sync.run()
    sent(world)
    world.google.messages["mine"]["internalDate"] = str(int(time.time() - 3600) * 1000)
    world.sync.run()
    assert rows(world, TrainingExample) == []
    client = world.client()
    edit(world, client, "Better")
    put_setting(world, "collect_training", True)
    world.sync.run()
    assert rows(world, TrainingExample) == [], "what was sent meanwhile stays out"


def test_examples_can_be_removed(drafted):
    client, before = drafted.client(), len(rows(drafted, Email))
    assert client.delete("/api/training").json()["removed"] == 2
    assert client.get("/api/training").json()["collected"] == 0
    assert len(rows(drafted, Email)) == before


def test_actions_name_the_sender_but_not_the_text(world):
    world.google.add("a")
    world.sync.run()
    client = world.client()
    choose(world, client, "low")
    action = [line for line in lines(client, "actions") if line["action"] == "choose_importance"][0]
    assert action["sender"].startswith("News") and action["ai_classification"] == "NEWSLETTER"
    assert action["detail"] == {"importance": "low"}


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/training"), ("GET", "/api/training/replies.jsonl"), ("DELETE", "/api/training"),
    ("PUT", "/api/emails/1/draft")])
def test_training_data_needs_a_login(world, method, path):
    assert world.client(login=False).request(method, path, json={}).status_code == 401


def test_unknown_files_are_refused(world):
    assert world.client().get("/api/training/secrets.jsonl").status_code == 422


def test_open_pages_can_notice_an_update(world):
    assert world.client().get("/api/progress").json()["version"] == page_version()


def test_a_useless_answer_is_no_example(world):
    ask(world)
    world.ollama.replies = ["no json", "no json"]
    world.sync.run()
    assert rows(world, TrainingExample) == []
