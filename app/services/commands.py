"""Instructions that the user sends to themselves in an email without a subject.

The model only translates the text into a list of actions. This file decides what exists and
checks every value. Not possible by email: approving, changing or removing calendar events,
leaving dry-run mode, and anything that sends, removes or archives an email.
"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.models import CalendarProposal, Task
from app.models.analysis import ollama_schema
from app.services.ollama import OllamaClient
from app.services.reports import event_text, overview_text, plain
from app.services.task_extractor import (
    checked_moment, new_google_id, next_midnight, parse_moment,
)
from app.services.text import extract_body, headers_of, people_in, without_signature
from app.services.user_settings import UserSettings, load_settings, save_settings

MAX_CHARS = 600
_MAX_NOTE = 200
_DEFAULT_LENGTH = timedelta(hours=1)
_SENDER = re.compile(r"(?:[\w.+-]+@)?[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.I)
_INBOUND = frozenset({"authentication-results", "arc-authentication-results", "received-spf",
                      "delivered-to", "return-path", "x-received"})
_THREAD = frozenset({"in-reply-to", "references"})
_FOREIGN = re.compile(r"^>|forwarded message|message (?:transféré|réexpédié)|original message|"
                      r"message d'origine|^on .{5,200} wrote:|^le .{5,200} a écrit", re.I)
# "From: ...", "Objet : ...", "Από: ...": two such lines are the top of a forwarded email.
_HEADER_LINE = re.compile(r"\*?[^\W\d_]{1,20}\*?\s?:\*?\s*\S")
_HEADER_BLOCK = 2
_HOURS = re.compile(r"\b(hours?|heures?|half|demi)", re.I)


class Kind(StrEnum):
    STATUS = "STATUS"
    PAUSE = "PAUSE"
    RESUME = "RESUME"
    SET_INTERVAL = "SET_INTERVAL"
    REMEMBER = "REMEMBER"
    ACADEMIC_SENDER = "ACADEMIC_SENDER"
    PROTECT_SENDER = "PROTECT_SENDER"
    ADD_TASK = "ADD_TASK"
    TASK_DONE = "TASK_DONE"
    ADD_EVENT = "ADD_EVENT"
    UNKNOWN = "UNKNOWN"


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind
    text: str | None = None
    number: int | None = None
    start: str | None = None
    end: str | None = None


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actions: list[Action] = Field(min_length=1, max_length=4)


PROMPT = """You turn a short message from the owner of an email assistant into JSON actions. \
Leave out fields that are not needed. Never add an action that was not asked for.
STATUS: the owner asks a question about their emails, calendar, tasks or deadlines.
PAUSE / RESUME: stop or continue checking emails.
SET_INTERVAL: how often to check, number = minutes.
REMEMBER: a preference about which emails matter or do not matter.
ACADEMIC_SENDER / PROTECT_SENDER: text = the address or domain.
ADD_TASK: something the owner must do, text = the task. TASK_DONE: number = the task number.
ADD_EVENT: a meeting or appointment with a date, text = title, start and end = YYYY-MM-DDTHH:MM.
UNKNOWN: anything else, like deleting, sending, answering or approving.

Examples, all sent on Monday 2026-03-02:
"what is planned this week?" {"actions":[{"kind":"STATUS"}]}
"any urgent mails?" {"actions":[{"kind":"STATUS"}]}
"look every 20 minutes and remind me to call Paul" \
{"actions":[{"kind":"SET_INTERVAL","number":20},{"kind":"ADD_TASK","text":"Call Paul"}]}
"mails from shops are not important" {"actions":[{"kind":"REMEMBER"}]}
"réunion avec Luc demain à 15h" \
{"actions":[{"kind":"ADD_EVENT","text":"Réunion avec Luc","start":"2026-03-03T15:00"}]}
"do not change mails from x@y.org" {"actions":[{"kind":"PROTECT_SENDER","text":"x@y.org"}]}
"uni.edu is academic" {"actions":[{"kind":"ACADEMIC_SENDER","text":"uni.edu"}]}
"I finished task 4" {"actions":[{"kind":"TASK_DONE","number":4}]}
"no more checks for now" {"actions":[{"kind":"PAUSE"}]}
"remove old mails" {"actions":[{"kind":"UNKNOWN"}]}"""
_SCHEMA = ollama_schema(Plan)
_WORDS = {
    "status": Kind.STATUS, "report": Kind.STATUS, "rapport": Kind.STATUS, "statut": Kind.STATUS,
    "pause": Kind.PAUSE, "stop": Kind.PAUSE, "resume": Kind.RESUME, "start": Kind.RESUME,
    "continue": Kind.RESUME, "reprendre": Kind.RESUME,
}


def _account(address: str) -> str:
    return re.sub(r"\+[^@]*@", "@", address.strip().lower())


def is_command(message: dict, own_address: str) -> bool:
    """Only an email that this Gmail account really sent, to itself alone, without a subject.

    Gmail sets the label SENT itself, and adds the _INBOUND headers to everything that came from
    outside. A forged "From" fails both checks. Replies and forwards may contain text of others.
    """
    headers = headers_of(message["payload"])
    if not headers.keys().isdisjoint(_INBOUND | _THREAD):
        return False
    addresses = {_account(address) for _, address in people_in(headers, "from", "to", "cc", "bcc")}
    return ({"SENT", "INBOX"} <= set(message.get("labelIds", []))
            and not headers.get("subject", "").strip()
            and bool(people_in(headers, "to")) and addresses == {_account(own_address)})


def own_words(payload: dict) -> str:
    """What the user wrote. Empty if the email may contain text of somebody else."""
    if _has_attached_email(payload):
        return ""
    body = extract_body(payload)
    lines = [line.strip() for line in body.everything.split("\n")]
    if any(_FOREIGN.search(line) for line in lines):
        return ""
    if sum(bool(_HEADER_LINE.match(line)) for line in set(lines)) >= _HEADER_BLOCK:
        return ""
    return without_signature(body.text)


def _has_attached_email(part: dict) -> bool:
    return part.get("mimeType", "").startswith("message/") or any(
        map(_has_attached_email, part.get("parts", [])))


def translate(client: OllamaClient, model: str, text: str, received: datetime,
              tz: ZoneInfo) -> list[Action]:
    """Empty if the model gives no valid answer. May raise OllamaUnavailable."""
    word = _WORDS.get(text.lower().strip(" .!?\n"))
    if word:
        return [Action(kind=word)]
    sent = received.astimezone(tz).strftime("%A %Y-%m-%d %H:%M")
    reply = client.chat_json(model, [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": f"Sent: {sent}\n\n{text}"}], _SCHEMA)
    try:
        return Plan.model_validate_json(reply).actions
    except ValidationError:
        return []


@dataclass(frozen=True)
class Instruction:
    text: str
    received: datetime
    tz: ZoneInfo


class Refused(Exception):
    """The reason, in words for the user."""


def _change(db: Session, settings: UserSettings, **changes) -> None:
    save_settings(db, UserSettings(**{**settings.model_dump(), **changes}))


def _says(text: str, number: int) -> bool:
    return bool(re.search(rf"(?<!\d){number}(?!\d)", text))


def _interval(db, settings, action, said) -> str:
    minutes = action.number or 0
    if not _says(said.text, minutes) and not _HOURS.search(said.text):
        raise Refused("I did not find the number of minutes in your message.")
    if not 5 <= minutes <= 1440:
        raise Refused("The time between checks must be 5 to 1440 minutes.")
    _change(db, settings, interval_minutes=minutes)
    return f"I check your emails every {minutes} minutes now."


def _remember(db, settings, action, said) -> str:
    """Keeps the user's own words. The model could turn them around."""
    words = " ".join(said.text.split())
    if len(words) > _MAX_NOTE:
        raise Refused(f"Please write a preference in at most {_MAX_NOTE} characters.")
    if words in settings.about_me:
        return "I already knew that."
    notes = f"{settings.about_me}\n{words}".strip()
    if len(notes) > 500:
        raise Refused("Your notes are full. Please shorten “What matters to you” in the settings.")
    _change(db, settings, about_me=notes)
    return f"Remembered: “{words}”"


def _sender(field: str, answer: str):
    def add(db, settings, action, said) -> str:
        sender = (action.text or "").strip().lower().lstrip("@")
        if not _SENDER.fullmatch(sender) or sender not in said.text.lower():
            raise Refused("Please write the full address or domain, for example name@example.org.")
        senders = getattr(settings, field)
        if sender not in senders:
            _change(db, settings, **{field: [*senders, sender]})
        return answer.format(sender)
    return add


def _add_task(db, settings, action, said) -> str:
    task = Task(title=plain(action.text or said.text)[:200])
    db.add(task)
    db.flush()
    return f"New task #{task.id}: {task.title}"


def _task_done(db, settings, action, said) -> str:
    task = db.get(Task, action.number or 0)
    if not task or task.status != "open" or not _says(said.text, task.id):
        raise Refused("I did not find this open task. Send “status” to see the numbers.")
    task.status = "done"
    return f"Task #{task.id} is done: {plain(task.title)}"


def _coming(value: str | None, said: Instruction) -> str | None:
    """"7 January", written in December, is next year. The model often keeps the current year."""
    year = str(said.received.astimezone(said.tz).year)
    moment = parse_moment(value, said.tz)
    past = moment and moment.at < said.received - timedelta(days=1)
    if not past or not value.startswith(year) or year in said.text:
        return value
    return value.replace(year, str(int(year) + 1), 1)


def _add_event(db, settings, action, said) -> str:
    start = checked_moment(_coming(action.start, said), text=said.text, received=said.received, tz=said.tz)
    if not start:
        raise Refused("I did not find a clear date for the event.")
    end = parse_moment(_coming(action.end, said), said.tz)
    if end and (end.all_day != start.all_day or end.at < start.at):
        end = None
    if start.all_day:
        end_at = next_midnight(end.at if end else start.at, said.tz)
    else:
        end_at = end.at if end and end.at > start.at else start.at + _DEFAULT_LENGTH
    proposal = CalendarProposal(
        google_id=new_google_id(), title=plain(action.text or "Event")[:200], start_at=start.at,
        end_at=end_at, all_day=start.all_day, participants=[], reminder_minutes=30)
    db.add(proposal)
    db.flush()
    return f"Prepared, please approve it in the dashboard: {event_text(proposal, said.tz)}"


def _status(db, settings, action, said) -> str:
    return overview_text(db, said.tz)


def _pause(db, settings, action, said) -> str:
    _change(db, settings, monitoring_enabled=False)
    return "Paused. I still look for your instructions. Send “resume” to continue."


def _resume(db, settings, action, said) -> str:
    _change(db, settings, monitoring_enabled=True)
    return "I check your emails again."


_HANDLERS = {
    Kind.STATUS: _status, Kind.PAUSE: _pause, Kind.RESUME: _resume, Kind.SET_INTERVAL: _interval,
    Kind.REMEMBER: _remember, Kind.ADD_TASK: _add_task, Kind.TASK_DONE: _task_done,
    Kind.ADD_EVENT: _add_event,
    Kind.ACADEMIC_SENDER: _sender("academic_senders", "Emails from {} are always academic now."),
    Kind.PROTECT_SENDER: _sender("protected_senders", "I never change emails from {} now."),
}


@dataclass(frozen=True)
class Answer:
    kind: str
    done: bool
    text: str


def not_done(reason: str, kind: str = Kind.UNKNOWN) -> Answer:
    return Answer(kind, False, f"Not done: {reason}")


def execute(db: Session, actions: list[Action], said: Instruction, model: str) -> list[Answer]:
    """One answer for each action. Changes are saved with the caller's transaction."""
    answers = []
    for action in actions:
        handler = _HANDLERS.get(action.kind)
        try:
            if not handler:
                raise Refused("I cannot do that by email. Please use the dashboard.")
            db.flush()
            result = handler(db, load_settings(db, model), action, said)
            answers.append(Answer(action.kind, True, f"Done: {result}"))
        except Refused as reason:
            answers.append(not_done(str(reason), action.kind))
    return answers or [not_done("I did not understand your message.")]
