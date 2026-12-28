"""Learns from the replies that the user really sent, if they answer an email the app knows."""
import logging
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.container import Services
from app.database import utcnow
from app.models import Email, Setting, TrainingExample
from app.services.google_auth import GoogleError, GoogleNotConnected
from app.services.replies import messages_for
from app.services.retry import TemporaryError
from app.services.senders import address_of
from app.services.text import extract_body, headers_of, own_words, people_in
from app.services.training import REPLY, SENT_STATE, forget_sent, latest_reply

log = logging.getLogger(__name__)
_FIRST_LOOK = timedelta(days=30)
_OVERLAP = timedelta(hours=1)  # Gmail may list a message a little late
_MAX_REPLY = 3000
_MAX_CANDIDATES = 5


class SentReplies:
    def __init__(self, services: Services):
        self._s = services

    def look(self) -> None:
        """Remember the new sent messages. They are read after the emails they may answer."""
        started = utcnow()
        state = self._state()
        since = datetime.fromisoformat(state["since"]) if state else started - _FIRST_LOOK
        found = self._s.gmail.list_ids(f"in:sent after:{int(since.timestamp())}")
        waiting = [list(pair) for pair in state["waiting"]] if state else []
        new = [list(pair) for pair in reversed(found) if list(pair) not in waiting]
        self._save(state, (started - _OVERLAP).isoformat(), waiting + new)

    def learn(self) -> None:
        """Messages whose conversation still has unread mail for the model wait for the next time."""
        state = self._state()
        if not state:
            return
        with self._s.sessions() as db:
            status = {}
            for thread, email_status in db.execute(select(Email.thread_id, Email.status).where(
                    Email.thread_id.in_([t for _, t in state["waiting"]]))):
                status.setdefault(thread, set()).add(email_status)
            known = set(db.scalars(select(TrainingExample.sent_id).where(
                TrainingExample.sent_id.in_([m for m, _ in state["waiting"]]))))
        later = [pair for pair in state["waiting"]
                 if status.get(pair[1], set()) & {"PENDING", "CLASSIFIED"}]
        for message_id, thread_id in state["waiting"]:
            if ([message_id, thread_id] not in later and message_id not in known
                    and "DONE" in status.get(thread_id, set())):
                self._try(message_id, thread_id, state)
        self._save(state, state["since"], later)

    def skip(self) -> None:
        """Collecting is off: what is sent now must not be collected later either."""
        with self._s.sessions.begin() as db:
            forget_sent(db)

    def _state(self) -> dict | None:
        with self._s.sessions() as db:
            return self._read(db)

    @staticmethod
    def _read(db: Session) -> dict | None:
        row = db.get(Setting, SENT_STATE)
        return row.value if row else None

    def _save(self, before: dict | None, since: str, waiting: list) -> None:
        with self._s.sessions.begin() as db:
            if self._read(db) != before:
                return  # the user removed the examples meanwhile
            db.merge(Setting(key=SENT_STATE, value={"since": since, "waiting": waiting}))

    def _try(self, message_id: str, thread_id: str, state: dict) -> None:
        try:
            self._learn(message_id, thread_id, state)
        except (GoogleNotConnected, TemporaryError):
            raise
        except Exception as problem:  # one odd message must not stop the others
            log.warning("sent email %s was not used: %s", message_id, type(problem).__name__)

    def _answered(self, sent_headers: dict[str, str], thread_id: str) -> tuple[Email, dict] | None:
        """The email that this message says it answers, and its Gmail message."""
        parent = sent_headers.get("in-reply-to", "").strip()
        if not parent:
            return None
        with self._s.sessions() as db:
            emails = list(db.scalars(select(Email).where(
                Email.thread_id == thread_id, Email.status == "DONE")
                .order_by(Email.received_at.desc()).limit(_MAX_CANDIDATES)))
        for email in emails:
            try:
                message = self._s.gmail.get_message(email.gmail_id)
            except GoogleError as error:
                if error.status != 404:
                    raise
                continue  # deleted in Gmail
            if headers_of(message["payload"]).get("message-id", "").strip() == parent:
                return email, message
        return None

    def _learn(self, message_id: str, thread_id: str, state: dict) -> None:
        sent = self._s.gmail.get_message(message_id)
        headers = headers_of(sent["payload"])
        if not (pair := self._answered(headers, thread_id)):
            return
        email, message = pair
        if address_of(email.sender) not in {a.lower() for _, a in people_in(headers, "to", "cc")}:
            return
        text = own_words(extract_body(sent["payload"]).text)
        prompt = messages_for(self._s, message)
        with self._s.sessions.begin() as db:
            if self._read(db) != state or db.scalar(select(TrainingExample.id).where(
                    TrainingExample.email_id == email.id, TrainingExample.better_from == "sent")):
                return  # the first answer counts, not "I forgot the attachment"
            row = latest_reply(db, email.id) or TrainingExample(
                kind=REPLY, email_id=email.id, model="", prompt=prompt, answer="")
            # Without a usable text, the row still tells that this email was answered.
            row.better = text if 0 < len(text) <= _MAX_REPLY else None
            row.better_from, row.sent_id = "sent", message_id
            db.add(row)
