"""Finds and carries out the instructions that the user emails to themselves."""
import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.container import Services
from app.database import utcnow
from app.models import Email, Setting
from app.services import audit
from app.services.commands import (
    MAX_CHARS, Instruction, execute, is_command, not_done, own_words, translate,
)
from app.services.google_auth import GoogleError, GoogleNotConnected
from app.services.ollama import OllamaTimeout, OllamaUnavailable
from app.services.reports import note, reports_on
from app.services.retry import TemporaryError
from app.services.user_settings import UserSettings, load_settings

log = logging.getLogger(__name__)
_SINCE = "commands_since"
_MAX_AGE = timedelta(days=7)
_FAILED = not_done("something went wrong with this message. The log on the Pi says more.")


def _oldest(row: Setting) -> datetime:
    return max(datetime.fromisoformat(row.value), utcnow() - _MAX_AGE)


class RemoteControl:
    def __init__(self, services: Services):
        self._s = services
        self._others: set[str] = set()  # own emails that are no instructions
        self.on_interval: Callable[[int], None] = lambda minutes: None

    def run(self, settings: UserSettings) -> None:
        since = self._start(settings.remote_commands)
        if not since:
            return
        found = self._s.gmail.list_ids(f"in:sent in:inbox after:{int(since.timestamp())}")
        with self._s.sessions() as db:
            done = set(db.scalars(select(Email.gmail_id).where(
                Email.gmail_id.in_([m for m, _ in found]), Email.status != "PENDING")))
        for message_id, _ in reversed(found):  # oldest first, as they were written
            if message_id in done | self._others:
                continue
            try:
                self._look_at(message_id, since)
            except (GoogleNotConnected, TemporaryError, OllamaUnavailable):
                raise  # an outage: try again at the next sync
            except Exception:  # tried again at the next sync, but the others go on
                log.exception("own email %s could not be read", message_id)

    def claims(self, message: dict) -> bool:
        """Whether this email is an instruction. Then it must not be analysed like others."""
        with self._s.sessions() as db:
            row = db.get(Setting, _SINCE)
            enabled = load_settings(db, self._s.config.ollama_model).remote_commands
        return bool(enabled and row) and self._read(message, _oldest(row)) is not None

    def _read(self, message: dict, since: datetime) -> Instruction | None:
        received = datetime.fromtimestamp(int(message["internalDate"]) / 1000, timezone.utc)
        if received < since or not is_command(message, self._s.gmail.own_address()):
            return None
        text = own_words(message["payload"])
        return Instruction(text, received, self._s.config.tz) if text else None

    def _start(self, enabled: bool) -> datetime | None:
        """Old notes to oneself must never run, so only emails after the switch-on count."""
        with self._s.sessions.begin() as db:
            row = db.get(Setting, _SINCE)
            if not enabled:
                if row:
                    db.delete(row)
                return None
            if not row:
                now = utcnow()
                db.add(Setting(key=_SINCE, value=now.isoformat()))
                return now
            return _oldest(row)

    def _look_at(self, message_id: str, since: datetime) -> None:
        try:
            message = self._s.gmail.get_message(message_id)
        except GoogleError as error:
            if error.status != 404:
                raise
            return  # removed meanwhile
        said = self._read(message, since)
        if not said:
            self._others.add(message_id)
            return
        try:
            self._carry_out(message, said)
        except (GoogleNotConnected, TemporaryError, OllamaUnavailable):
            raise
        except Exception:
            log.exception("instruction %s failed", message_id)
            self._finish(message, said, lambda db, model: [_FAILED])

    def _carry_out(self, message: dict, said: Instruction) -> None:
        if len(said.text) > MAX_CHARS:
            answer = not_done(f"please write at most {MAX_CHARS} characters.")
            self._finish(message, said, lambda db, model: [answer])
            return
        with self._s.sessions() as db:
            before = load_settings(db, self._s.config.ollama_model)
        try:
            actions = translate(self._s.ollama, before.ollama_model, said.text, said.received,
                                said.tz)
        except OllamaTimeout:
            actions = []
        self._finish(message, said, lambda db, model: execute(db, actions, said, model))
        with self._s.sessions() as db:
            minutes = load_settings(db, self._s.config.ollama_model).interval_minutes
        if minutes != before.interval_minutes:
            self.on_interval(minutes)

    def _finish(self, message: dict, said: Instruction, act: Callable) -> None:
        """The changes and the mark "done" are saved together, so nothing runs twice."""
        with self._s.sessions.begin() as db:
            row = db.scalar(select(Email).where(Email.gmail_id == message["id"]))
            if not row:
                row = Email(gmail_id=message["id"], thread_id=message["threadId"])
                db.add(row)
            row.status, row.processed_at = "COMMAND", utcnow()
            answers = act(db, self._s.config.ollama_model)
            db.flush()
            settings = load_settings(db, self._s.config.ollama_model)
            if reports_on(self._s, settings):
                note(db, "answer", f"answer-{message['id']}",
                     f"You wrote: {said.text[:300]}\n\n" + "\n\n".join(a.text for a in answers))
            audit.record(db, "user", "email_instruction", message["id"],
                         results=[{"action": a.kind, "done": a.done} for a in answers])
