"""Writes the waiting draft replies, one after the other."""
import logging
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.container import Services
from app.models import Draft, Email
from app.services import audit, training
from app.services.google_auth import GoogleNotConnected
from app.services.ollama import OllamaUnavailable
from app.services.replies import (
    Envelope, drafts_in, envelope_of, messages_for, was_answered, write_reply,
)
from app.services.retry import TemporaryError
from app.services.text import headers_of
from app.services.user_settings import UserSettings

log = logging.getLogger(__name__)


class _Changed(Exception):
    """The user asked for another draft meanwhile. That request is handled on its own."""


class DraftWriter:
    def __init__(self, services: Services):
        self._s = services

    def run(self, settings: UserSettings, *, has_time: Callable[[], bool] = lambda: True,
            on_start: Callable[[], None] = lambda: None, only_requested: bool = False) -> None:
        """Outages are raised, and the drafts wait for the next check."""
        tried: set[int] = set()
        while has_time() and (draft := self._next(tried, only_requested)):
            tried.add(draft.id)
            on_start()
            try:
                self._one(draft, settings)
            except (GoogleNotConnected, TemporaryError, OllamaUnavailable):
                raise
            except _Changed:
                log.info("draft for email %s was requested again", draft.email_id)
            except Exception as problem:  # one bad email must not stop the others
                log.error("draft for email %s failed: %s", draft.email_id, type(problem).__name__)
                self._set_failed(draft)

    def _next(self, tried: set[int], only_requested: bool) -> Draft | None:
        # In dry run, a finished text stays in the dashboard until Gmail may be changed.
        waiting = ("QUEUED", "READY", "SAVING") if self._s.live else ("QUEUED",)
        query = select(Draft).where(Draft.status.in_(waiting), Draft.id.not_in(tried))
        if only_requested:
            query = query.where(Draft.origin == "user", Draft.status == "QUEUED")
        with self._s.sessions() as db:
            return db.scalar(query.order_by(Draft.origin.desc(), Draft.id).limit(1))

    def _one(self, draft: Draft, settings: UserSettings) -> None:
        with self._s.sessions() as db:
            email = db.get(Email, draft.email_id)
        message = self._s.gmail.get_message(email.gmail_id)
        received = datetime.fromtimestamp(int(message["internalDate"]) / 1000, timezone.utc)
        by_user = draft.origin == "user"
        if draft.status == "SAVING" or not by_user:
            thread = self._s.gmail.thread_state(email.thread_id)
            if draft.status == "SAVING" and set(drafts_in(thread)) - set(draft.earlier_drafts):
                self._update(draft, "draft_saved", status="SAVED")  # only the answer was lost
                return
            started = draft.status != "SAVING" and drafts_in(thread)
            if not by_user and (started or was_answered(thread, received)):
                self._update(draft, "draft_not_needed", status="NOT_NEEDED")
                return
        envelope = envelope_of(headers_of(message["payload"]))
        if draft.status == "QUEUED":
            draft = self._write(draft, message, envelope, settings)
        if draft.text and self._s.live:
            self._save(draft, email, envelope)

    def _write(self, draft: Draft, message: dict, envelope: Envelope,
               settings: UserSettings) -> Draft:
        prompt = messages_for(self._s, message)
        text, raw = write_reply(self._s.ollama, settings.ollama_model, prompt)
        recipients = ", ".join(address for _, address in envelope.to)
        written = self._update(draft, "draft_written" if text else "draft_failed",
                               status="READY" if text else "FAILED", text=text,
                               recipients=recipients)
        if text and settings.collect_training:
            training.record(self._s.sessions, training.REPLY, draft.email_id,
                            settings.ollama_model, prompt, raw)
        return written

    def _save(self, draft: Draft, email: Email, envelope: Envelope) -> None:
        earlier = drafts_in(self._s.gmail.thread_state(email.thread_id))
        saving = self._update(draft, None, status="SAVING", earlier_drafts=earlier,
                              gmail_draft_id=None, gmail_message_id=None)
        draft_id, message_id = self._s.gmail.add_draft(envelope, saving.text, email.thread_id)
        self._update(saving, "draft_saved", status="SAVED", gmail_draft_id=draft_id,
                     gmail_message_id=message_id)

    def _update(self, draft: Draft, action: str | None, **values) -> Draft:
        """Only if nobody changed the draft since it was read."""
        with self._s.sessions.begin() as db:
            changed = db.execute(update(Draft).where(
                Draft.id == draft.id, Draft.status == draft.status,
                Draft.updated_at == draft.updated_at).values(**values)).rowcount
            if not changed:
                raise _Changed
            row = db.get(Draft, draft.id)
            if action:
                self._record(db, row, action)
        return row

    def _set_failed(self, draft: Draft) -> None:
        """Whatever step it was in, but not if the user asked for a new draft meanwhile."""
        with self._s.sessions.begin() as db:
            row = db.get(Draft, draft.id)
            if row.status == "QUEUED" and row.updated_at != draft.updated_at:
                return
            row.status = "FAILED"
            self._record(db, row, "draft_failed")

    def _record(self, db: Session, row: Draft, action: str) -> None:
        audit.record(db, "assistant", action, db.get(Email, row.email_id).gmail_id,
                     dry_run=not self._s.live)
