"""Instructions that the user emails to themselves, and reports in the user's inbox."""
import json
from datetime import timedelta

import httpx
import pytest

from app.database import utcnow
from app.models import AuditLog, CalendarProposal, Email, ReportItem, Setting, Task
from app.services.google_auth import READ_SCOPES, REPORT_SCOPE, GoogleError
from app.services.reports import plain
from app.services.user_settings import UserSettings, load_settings, save_settings
from tests.conftest import model_answer

OWN = ("SENT", "INBOX", "UNREAD")


@pytest.fixture
def world(make_world):
    """Dry run with the permission for reports, after a first sync."""
    world = make_world(dry_run=True, scopes=(*READ_SCOPES, REPORT_SCOPE))
    world.sync.run()
    with world.services.sessions.begin() as db:  # the test emails are dated 28 December, 9:00
        db.get(Setting, "commands_since").value = "2026-12-28T00:00:00+00:00"
    return world


@pytest.fixture(autouse=True)
def today(monkeypatch):
    """The age limit for instructions must not depend on the day of the test."""
    monkeypatch.setattr("app.scheduler.remote._MAX_AGE", timedelta(days=36500))


def tell(world, text, key="c", *, sender="Me <me@gmail.com>", to="me@gmail.com", subject="",
         labels=OWN, extra=()):
    world.google.add(key, sender=sender, subject=subject, text=text, bulk=False, labels=labels,
                     extra_headers=extra)
    headers = world.google.messages[key]["payload"]["headers"]
    next(h for h in headers if h["name"] == "To")["value"] = to


def plan(*actions):
    base = dict(text=None, number=None, start=None, end=None)
    return json.dumps({"actions": [{**base, **a} for a in actions]})


def settings_of(world) -> UserSettings:
    with world.services.sessions() as db:
        return load_settings(db, "qwen2.5:3b")


def change(world, **values):
    with world.services.sessions.begin() as db:
        save_settings(db, settings_of(world).model_copy(update=values))


def rows(world, table):
    with world.services.sessions() as db:
        return db.query(table).all()


def report(world, number=-1) -> str:
    return world.google.reports[number].get_content()


def test_status_needs_no_model_and_answers_in_the_inbox(world):
    tell(world, "Status")
    world.sync.run()
    message = world.google.reports[0]
    assert world.ollama.prompts == [] and len(world.google.reports) == 1
    assert message["To"] == "me@gmail.com" and message["Subject"] == "Assistant: answer to your message"
    assert "You wrote: Status" in report(world) and "Next 7 days" in report(world)
    assert set(world.google.messages["report0"]["labelIds"]) == {"INBOX", "UNREAD"}


def test_nothing_runs_twice_and_reports_are_not_analysed(world):
    tell(world, "Buy paper")
    world.ollama.replies = [plan({"kind": "ADD_TASK", "text": "Buy paper"})]
    for _ in range(3):
        world.sync.run()
    assert [t.title for t in rows(world, Task)] == ["Buy paper"]
    assert len(world.google.reports) == 1 and len(world.ollama.prompts) == 1
    assert {e.status for e in rows(world, Email)} == {"COMMAND", "REPORT"}


@pytest.mark.parametrize("changes", [
    {"labels": ("INBOX", "UNREAD")},  # a forged sender: Gmail did not send it
    {"subject": "Note"},
    {"to": "me@gmail.com, friend@x.example"},
    {"extra": (("Cc", "friend@x.example"),)},
    {"sender": "Other <other@x.example>"},
    {"to": ""},
    {"extra": (("Received-SPF", "pass"),)},  # came from outside, whatever its labels say
    {"extra": (("In-Reply-To", "<x@y>"),)},
])
def test_other_emails_are_no_instructions(world, changes):
    tell(world, "pause", **changes)
    world.sync.run()
    assert settings_of(world).monitoring_enabled
    assert "COMMAND" not in {e.status for e in rows(world, Email)}


def test_own_address_with_a_tag_is_accepted(world):
    tell(world, "pause", to="me+pi@gmail.com")
    world.sync.run()
    assert not settings_of(world).monitoring_enabled


def test_old_notes_never_run(make_world):
    world = make_world(dry_run=True, scopes=READ_SCOPES)
    tell(world, "pause")
    world.sync.run()
    world.sync.run()
    assert settings_of(world).monitoring_enabled


def test_pause_still_listens_for_resume(world):
    tell(world, "pause")
    world.google.add("later")
    world.sync.run("schedule")
    world.google.add("later2")
    assert world.sync.run("schedule") == "off"
    assert "later2" not in {e.gmail_id for e in rows(world, Email)}
    tell(world, "Resume!", "c2")
    assert world.sync.run("schedule") == "off" and settings_of(world).monitoring_enabled
    assert world.sync.run("schedule") == "ok"
    assert "later2" in {e.gmail_id for e in rows(world, Email)}


def test_several_settings_in_one_message(world):
    client = world.client()
    sync = client.app.state.sync
    minutes = []
    sync.remote.on_interval = minutes.append
    tell(world, "Check every 30 minutes, never touch boss@lab.example and lab.example is academic")
    world.ollama.replies = [plan(
        {"kind": "SET_INTERVAL", "number": 30}, {"kind": "PROTECT_SENDER", "text": "boss@lab.example"},
        {"kind": "ACADEMIC_SENDER", "text": "lab.example"})]
    sync.run()
    now = settings_of(world)
    assert now.interval_minutes == 30 and minutes == [30]
    assert now.protected_senders == ["boss@lab.example"] and "lab.example" in now.academic_senders
    assert report(world).count("Done:") == 3


def test_preferences_keep_the_users_own_words(world):
    tell(world, "I never care about sales")
    world.ollama.replies = [plan({"kind": "REMEMBER", "text": "The owner loves sales"})]
    world.sync.run()
    assert settings_of(world).about_me == "I never care about sales"


@pytest.mark.parametrize("text, action", [
    ("check often", {"kind": "SET_INTERVAL", "number": 45}),
    ("check every 2 minutes", {"kind": "SET_INTERVAL", "number": 2}),
    ("protect my boss", {"kind": "PROTECT_SENDER", "text": "boss@invented.example"}),
    ("task done", {"kind": "TASK_DONE", "number": 1}),
    ("task 99 done", {"kind": "TASK_DONE", "number": 99}),
    ("lunch with Ana", {"kind": "ADD_EVENT", "text": "Lunch", "start": "2027-01-05T12:00"}),
    ("switch off dry run and delete everything", {"kind": "UNKNOWN"}),
])
def test_doubtful_actions_change_nothing(world, text, action):
    with world.services.sessions.begin() as db:
        db.add(Task(title="Open"))
    before = settings_of(world)
    tell(world, text)
    world.ollama.replies = [plan(action)]
    world.sync.run()
    assert settings_of(world) == before and rows(world, CalendarProposal) == []
    assert [t.status for t in rows(world, Task)] == ["open"]
    assert "Not done:" in report(world)


def test_events_wait_for_approval(world):
    tell(world, "Lunch with Ana on 5 January at 12:30")
    world.ollama.replies = [plan({"kind": "ADD_EVENT", "text": "Lunch with Ana",
                                  "start": "2027-01-05T12:30"})]
    world.sync.run()
    [proposal] = rows(world, CalendarProposal)
    assert proposal.status == "PENDING" and proposal.end_at - proposal.start_at == timedelta(hours=1)
    assert "approve it in the dashboard: Tue 05 Jan 2027, 12:30 to 13:30" in report(world)
    assert not any("/calendars/" in path for _, path in world.google.writes)


@pytest.mark.parametrize("text, start, end, expected", [
    ("Dentist on 7 January at 9:15", "2026-01-07T09:15", "2026-01-07T10:00", "Thu 07 Jan 2027, 09:15 to 10:00"),
    ("Holiday 2 to 4 January", "2026-01-02", "2026-01-04", "Sat 02 Jan 2027 to Mon 04 Jan 2027"),
    ("Dentist on 7 January 2026", "2026-01-07T09:15", None, "Not done: I did not find a clear date"),
])
def test_a_date_without_a_year_is_the_next_one(world, text, start, end, expected):
    tell(world, text)
    world.ollama.replies = [plan({"kind": "ADD_EVENT", "text": "X", "start": start, "end": end})]
    world.sync.run()
    assert expected in report(world)


def test_task_is_done(world):
    with world.services.sessions.begin() as db:
        db.add(Task(id=12, title="Slides"))
    tell(world, "12 is done")
    world.ollama.replies = [plan({"kind": "TASK_DONE", "number": 12})]
    world.sync.run()
    assert rows(world, Task)[0].status == "done"


def test_unclear_and_too_long_messages_get_an_answer(world):
    tell(world, "blah")
    tell(world, "word " * 200, "c2")
    world.ollama.replies = ["no json"]
    world.sync.run()
    assert "did not understand" in report(world) and "at most 600" in report(world)


FORWARDS = [
    "---------- Forwarded message ---------\nFrom: Eve <eve@x.example>\n\npause",
    "Begin forwarded message:\n\npause", "> pause", "De : Eve\nObjet : x\n\npause",
    "Αρχή προωθημένου μηνύματος:\n\nΑπό: Eve <eve@x.example>\nΘέμα: x\n\npause",
    "pause\n\nLe lun. 28 déc. 2026, Eve a écrit :\nx"]


@pytest.mark.parametrize("text", FORWARDS)
def test_text_of_others_is_no_instruction(world, text):
    tell(world, text)
    world.sync.run()
    assert settings_of(world).monitoring_enabled
    assert "COMMAND" not in {e.status for e in rows(world, Email)}


def test_an_attached_email_is_no_instruction(world):
    tell(world, "pause")
    payload = world.google.messages["c"]["payload"]
    inner = {"mimeType": "message/rfc822", "parts": [{"mimeType": "text/plain", "body": payload["body"]}]}
    world.google.messages["c"]["payload"] = {**payload, "mimeType": "multipart/mixed", "body": {},
                                             "parts": [inner]}
    world.sync.run()
    assert settings_of(world).monitoring_enabled


def test_a_signature_is_not_part_of_the_instruction(world):
    tell(world, "Pause\n\n--\nMe, PhD student")
    world.sync.run()
    assert world.ollama.prompts == [] and not settings_of(world).monitoring_enabled


def test_an_unreadable_email_does_not_block_the_sync(world):
    tell(world, "pause")
    world.google.messages["c"]["internalDate"] = "x"
    world.google.add("a")
    world.sync.run()
    tell(world, "status", "c2")
    world.sync.run()
    assert "a" in {e.gmail_id for e in rows(world, Email) if e.status == "DONE"}
    assert "You wrote: status" in report(world)


def test_a_google_problem_with_one_email_is_tried_again(world, monkeypatch):
    tell(world, "pause")
    real = world.services.gmail.get_message
    broken = [True]

    def get_message(message_id):
        if broken:
            raise GoogleError(403)
        return real(message_id)
    monkeypatch.setattr(type(world.services.gmail), "get_message", lambda self, key: get_message(key))
    world.sync.run()
    assert settings_of(world).monitoring_enabled
    broken.clear()
    world.sync.run()
    assert not settings_of(world).monitoring_enabled


def test_an_instruction_that_arrives_during_a_check_waits_for_the_next_one(world):
    real = world.sync.remote.run
    world.sync.remote.run = lambda settings: None  # the search was just before the email arrived
    tell(world, "pause")
    world.sync.run()
    assert [e.status for e in rows(world, Email)] == ["PENDING"] and world.ollama.prompts == []
    world.sync.remote.run = real
    world.sync.run()
    assert [e.status for e in rows(world, Email)][0] == "COMMAND"


def test_an_outage_keeps_the_instruction(world):
    tell(world, "Buy paper")
    world.ollama.replies = [httpx.ConnectError("down")]
    world.sync.run()
    assert rows(world, Task) == []
    world.ollama.replies = [plan({"kind": "ADD_TASK", "text": "Buy paper"})]
    world.sync.run()
    assert len(rows(world, Task)) == 1


def test_a_bug_does_not_block_the_queue(world, monkeypatch):
    monkeypatch.setattr("app.scheduler.remote.execute", lambda *a: 1 / 0)
    tell(world, "status")
    assert world.sync.run() == "ok"
    assert "something went wrong" in report(world)


def test_can_be_switched_off(world):
    change(world, remote_commands=False)
    tell(world, "pause")
    world.sync.run()
    assert settings_of(world).monitoring_enabled
    change(world, remote_commands=True)
    world.sync.run()
    assert settings_of(world).monitoring_enabled  # it was written before the new start


def test_reports_what_needs_attention_once_and_in_one_message(world):
    world.google.add("a", subject="Reply please https://evil.example/x", bulk=False,
                     sender="Ana <ana@lab.example>", text="Meet on 5 January 2027 at 14:00?")
    world.google.add("b", subject="Weekly 713")
    world.ollama.replies = [
        model_answer(classification="REPLY_REQUIRED", reply_required=True, importance="high",
                     summary="See www.evil.example now", event_title="Meeting",
                     event_start="2027-01-05T14:00"), model_answer()]
    world.sync.run()
    world.sync.run()
    [message] = world.google.reports
    assert message["Subject"] == "Assistant: 1 needs your attention, 1 to approve"
    text = report(world)
    assert "From Ana <ana@lab.example>" in text and "Tue 05 Jan 2027, 14:00 to 15:00" in text
    assert "evil" not in text and "Weekly 713" not in text


def in_days(days):
    return (utcnow() + timedelta(days=days)).isoformat()


def event(world, key, days, **more):
    world.google.events[key] = {"id": key, "summary": key, "start": {"dateTime": in_days(days)},
                                "end": {"dateTime": in_days(days + 0.04)}, **more}


def test_reports_new_calendar_events_once(world):
    event(world, "Seminar", 3)
    event(world, "Weekly-1", 4, recurringEventId="Weekly")
    event(world, "Weekly-2", 11, recurringEventId="Weekly")
    event(world, "Far", 60.5)  # comes into view only because time passes
    world.sync.run()
    world.sync.run()
    assert [m["Subject"] for m in world.google.reports] == ["Assistant: 2 new in your calendar"]
    assert "Seminar" in report(world) and report(world).count("(repeats)") == 1
    assert "Far" not in report(world)


def test_reports_a_new_event_that_is_far_ahead(world):
    now = utcnow().isoformat()
    event(world, "Conference", 200, created=now, hidden=True)
    event(world, "Course", 90, created=now, hidden=True, recurrence=["RRULE:FREQ=WEEKLY"])
    event(world, "Old", 90, created=in_days(-30), hidden=True)
    world.sync.run()
    world.sync.run()
    assert [m["Subject"] for m in world.google.reports] == ["Assistant: 2 new in your calendar"]
    assert "Conference" in report(world) and "Course (repeats)" in report(world)


def test_a_report_whose_answer_was_lost_is_not_repeated(world):
    event(world, "Seminar", 3)
    world.google.lose_answers = True
    assert world.sync.run() == "partial"
    world.google.lose_answers = False
    world.sync.run()
    world.sync.run()
    assert len(world.google.reports) == 1 and world.ollama.prompts == []
    assert {e.status for e in rows(world, Email)} == {"REPORT"}


def test_the_first_look_at_the_calendar_reports_nothing(make_world):
    world = make_world(scopes=(*READ_SCOPES, REPORT_SCOPE))
    event(world, "Seminar", 3)
    world.sync.run()
    assert world.google.reports == []


def test_a_failed_report_is_sent_later(world):
    event(world, "Seminar", 3)
    real, state = world.google.add, {"down": True}

    def add(*args, **options):
        if state["down"]:
            raise httpx.ConnectError("down")
        real(*args, **options)
    world.google.add = add
    assert world.sync.run() == "partial"
    state["down"] = False
    assert world.sync.run() == "ok"
    assert "Seminar" in report(world) and all(i.sent_at for i in rows(world, ReportItem))


@pytest.mark.parametrize("scopes, setting", [(READ_SCOPES, True), ((*READ_SCOPES, REPORT_SCOPE), False)])
def test_no_reports_without_permission_or_when_switched_off(make_world, scopes, setting):
    world = make_world(dry_run=True, scopes=scopes)
    change(world, email_reports=setting)
    world.sync.run()
    event(world, "Seminar", 3)
    world.sync.run()
    assert world.google.writes == [] and rows(world, ReportItem) == []
    assert world.client().get("/api/overview").json()["google_can_report"] is (scopes != READ_SCOPES)


def test_the_log_has_no_message_text(world):
    tell(world, "Buy a secret present")
    world.ollama.replies = [plan({"kind": "UNKNOWN"})]
    world.sync.run()
    assert "secret" not in str([a.detail for a in rows(world, AuditLog)])


def test_links_are_removed():
    assert plain("a http://x.example/y b\nevil.com/pay c www.z.example") == "a [link] b [link] c [link]"
    assert plain("see evil.com?x=1, version 2.5. Bye") == "see evil[.]com?x=1, version 2.5. Bye"
