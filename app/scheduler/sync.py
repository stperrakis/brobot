"""One synchronization: find new emails, classify them one by one, apply safe actions."""
import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from functools import partial

from sqlalchemy import delete, func, select, update

from app.container import Services
from app.database import utcnow
from app.models import (
    Deadline, Draft, Email, EmailClassification, Importance, LoginSession, ProcessingHistory, Setting,
    SpamCheck,
)
from app.scheduler.drafts import DraftWriter
from app.scheduler.progress import Progress
from app.scheduler.remote import RemoteControl
from app.scheduler.sent import SentReplies
from app.scheduler.spam_check import SpamChecker
from app.services import audit, training
from app.services.account import remember_account
from app.services.academic import Academic, academic_kind
from app.services.calendar import UPCOMING, Event
from app.services.classifier import (
    EmailContent, build_messages, classify, fallback_analysis,
)
from app.services.gmail import MAX_LISTED, WriteBlocked
from app.services.google_auth import GoogleError, GoogleNotConnected
from app.services.ollama import OllamaTimeout, OllamaUnavailable
from app.services.policy import (
    Signals, address_of, ai_labels, decide, is_bulk, is_protected_sender,
)
from app.services.preferences import (
    is_academic, learned_class, learned_importance, matching_facts,
)
from app.services.replies import deserves_draft
from app.services.reports import (
    is_own_report, note_email, note_events, replace_calendar_copy, reports_on, send_reports,
)
from app.services.retry import TemporaryError
from app.services.spam import is_verified
from app.services.task_extractor import store_extraction
from app.services.text import extract_body, headers_of, people_in, strip_noise
from app.services.user_settings import UserSettings, load_settings

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
MAX_CATCH_UP = timedelta(days=30)
TRACK_UNREAD = timedelta(days=60)
MAX_CALENDAR_GAP = timedelta(days=20)
_CALENDAR_CHECKED = "calendar_checked_at"
HISTORY_DAYS = 90
# Start no new email after this share of the interval, so that runs do not pile up.
TIME_SHARE = 0.8
USUAL_SECONDS_PER_EMAIL = 240.0
SPEED_SAMPLE = 10  # recent emails that the time estimate is based on


class SyncService:
    def __init__(self, services: Services):
        self._s = services
        self._spam = SpamChecker(services)
        self.remote = RemoteControl(services)
        self._drafts = DraftWriter(services)
        self._sent = SentReplies(services)
        self._lock = threading.Lock()
        self.progress = Progress()
        self.last_finished: datetime | None = None
        self._email_seconds: tuple[float, ...] = ()

    @property
    def seconds_per_email(self) -> float:
        """The recent average, so that the estimate fits the model and the hardware."""
        if not self._email_seconds:
            return USUAL_SECONDS_PER_EMAIL
        return max(1.0, sum(self._email_seconds) / len(self._email_seconds))

    @property
    def running(self) -> bool:
        return self._lock.locked()

    def run(self, trigger: str = "schedule") -> str:
        """Returns the status: ok, partial, error, off, busy or not_connected."""
        if not self._lock.acquire(blocking=False):
            return "busy"
        try:
            return self._run(trigger)
        finally:
            self.progress, self.last_finished = Progress(), utcnow()
            self._lock.release()

    def _run(self, trigger: str) -> str:
        with self._s.sessions() as db:
            settings = load_settings(db, self._s.config.ollama_model)
        off = trigger == "schedule" and not settings.monitoring_enabled
        if not self._s.auth.is_connected():
            return "off" if off else "not_connected"
        if off:
            self._follow_instructions(settings)  # otherwise "resume" could never arrive
            self._send_reports(settings)
            self._write_drafts(settings, only_requested=True)
            self._s.ollama.unload(settings.ollama_model)
            return "off"
        with self._s.sessions.begin() as db:
            run = ProcessingHistory(trigger=trigger)
            db.add(run)
            db.flush()
            run_id = run.id
        counts = {"discovered": 0, "processed": 0, "failed": 0}
        error: str | None = None
        try:
            if trigger == "manual":
                self._requeue_failed()
            self.progress = Progress("calendar")
            problems = [self._refresh_calendar(settings)]
            self.progress = Progress("commands")
            problems += [self._follow_instructions(settings), self._send_reports(settings)]
            with self._s.sessions() as db:  # an instruction may have changed them
                settings = load_settings(db, self._s.config.ollama_model)
            self.progress = Progress("mailbox")
            # Before the inbox, so that every email that was answered is already known.
            collect = settings.collect_training
            problems.append(self._extra(
                "Sent replies", self._sent.look if collect else self._sent.skip))
            counts["discovered"] = self._discover()
            self._refresh_unread()
            problems.append(self._extra("Account", partial(remember_account, self._s)))
            stop_at = time.monotonic() + settings.interval_minutes * 60 * TIME_SHARE
            try:
                self._process_pending(settings, counts, stop_at)
                problems.append(self._write_drafts(
                    settings, has_time=lambda: time.monotonic() < stop_at))
            finally:
                self._s.ollama.unload(settings.ollama_model)
            if collect:
                problems.append(self._extra("Sent replies", self._sent.learn))
            problems += [self._check_spam(settings, stop_at),
                         self._send_reports(settings)]
            error = "; ".join(p for p in problems if p) or None
            status = "partial" if counts["failed"] or error else "ok"
        except (GoogleError, GoogleNotConnected, TemporaryError, OllamaUnavailable) as problem:
            status, error = "error", str(problem)
            log.error("sync stopped: %s", problem)
        except Exception as problem:  # keep the scheduler alive, but never hide the failure
            status, error = "error", f"unexpected {type(problem).__name__}, see the log"
            log.exception("sync failed")
        with self._s.sessions.begin() as db:
            run = db.get(ProcessingHistory, run_id)
            run.finished_at, run.status, run.error = utcnow(), status, error
            run.discovered, run.processed = counts["discovered"], counts["processed"]
            run.failed = counts["failed"]
            db.execute(delete(ProcessingHistory).where(
                ProcessingHistory.started_at < utcnow() - timedelta(days=HISTORY_DAYS)))
            db.execute(delete(LoginSession).where(LoginSession.expires_at < utcnow()))
        return status

    def write_drafts(self) -> None:
        """Write the drafts the user asked for, without a whole synchronization."""
        if not self._lock.acquire(blocking=False):
            return  # the running synchronization writes them
        try:
            with self._s.sessions() as db:
                settings = load_settings(db, self._s.config.ollama_model)
            try:
                self._write_drafts(settings, only_requested=True)
            finally:
                self._s.ollama.unload(settings.ollama_model)
        except Exception:  # keep the scheduler alive; the drafts wait for the next check
            log.exception("drafts failed")
        finally:
            self.progress, self.last_finished = Progress(), utcnow()
            self._lock.release()

    def _write_drafts(self, settings: UserSettings, **options) -> str | None:
        """Returns an error text. After an outage, the drafts are tried again at the next check."""
        def show() -> None:
            self.progress = Progress("drafts")

        try:
            self._drafts.run(settings, on_start=show, **options)
        except (GoogleNotConnected, TemporaryError, OllamaUnavailable) as problem:
            log.error("drafts: %s", problem)
            return f"Drafts: {problem}"
        return None

    def _requeue_failed(self) -> None:
        with self._s.sessions.begin() as db:
            db.execute(update(Email).where(Email.status == "FAILED")
                       .values(status="PENDING", attempts=0))

    def _refresh_unread(self) -> None:
        """Notice emails that were read or marked unread in Gmail itself."""
        since = utcnow() - TRACK_UNREAD
        found = self._s.gmail.list_ids(f"is:unread after:{int(since.timestamp())}")
        if len(found) >= MAX_LISTED:
            return  # incomplete list
        unread = {message_id for message_id, _ in found}
        with self._s.sessions.begin() as db:
            for email in db.scalars(select(Email).where(Email.status == "DONE",
                                                        Email.received_at > since)):
                if email.is_unread != (email.gmail_id in unread):
                    email.is_unread = not email.is_unread

    def _follow_instructions(self, settings: UserSettings) -> str | None:
        """Returns an error text. Instructions are tried again at the next sync."""
        try:
            self.remote.run(settings)
        except (GoogleError, GoogleNotConnected, TemporaryError, OllamaUnavailable) as problem:
            log.error("instructions: %s", problem)
            return f"Instructions: {problem}"
        return None

    def _send_reports(self, settings: UserSettings) -> str | None:
        """Returns an error text. What was not reported stays in the queue."""
        if not reports_on(self._s, settings):
            return None
        try:
            send_reports(self._s)
        except (GoogleError, GoogleNotConnected, TemporaryError, WriteBlocked) as problem:
            log.error("report: %s", problem)
            return f"Report: {problem}"
        return None

    def _extra(self, name: str, step: Callable[[], None]) -> str | None:
        """Returns an error text. These steps must not stop the email part."""
        try:
            step()
        except (GoogleError, GoogleNotConnected, TemporaryError) as problem:
            log.error("%s: %s", name, problem)
            return f"{name}: {problem}"
        except Exception as problem:
            log.error("%s: %s", name, type(problem).__name__)
            return f"{name}: unexpected {type(problem).__name__}"
        return None

    def _new_events(self) -> list[Event]:
        with self._s.sessions() as db:
            checked = db.get(Setting, _CALENDAR_CHECKED)
        if not checked:
            return []
        # Google refuses this question for changes that are too long ago.
        return self._s.calendar.created_since(
            max(datetime.fromisoformat(checked.value), utcnow() - MAX_CALENDAR_GAP))

    def _refresh_calendar(self, settings: UserSettings) -> str | None:
        """Returns an error text. A calendar problem must not stop the email part."""
        until = utcnow() + UPCOMING
        try:
            events = self._s.calendar.upcoming(until)
            new = self._new_events() if reports_on(self._s, settings) else []
        except (GoogleError, TemporaryError) as problem:
            log.error("calendar: %s", problem)
            return f"Calendar: {problem}"
        with self._s.sessions.begin() as db:
            replace_calendar_copy(db, events, until, tz=self._s.config.tz,
                                  report=reports_on(self._s, settings))
            note_events(db, new, self._s.config.tz)
            db.merge(Setting(key=_CALENDAR_CHECKED, value=(until - UPCOMING).isoformat()))
        return None

    def _discover(self) -> int:
        """Remember every new message id first, so that nothing is lost if we stop early."""
        with self._s.sessions() as db:
            last_ok = db.scalar(select(ProcessingHistory.started_at).where(
                ProcessingHistory.status.in_(("ok", "partial")))
                .order_by(ProcessingHistory.started_at.desc()).limit(1))
        since = utcnow() - timedelta(days=self._s.config.lookback_days)
        if last_ok:  # catch up after a long power cut
            since = max(min(since, last_ok - timedelta(hours=1)), utcnow() - MAX_CATCH_UP)
        found = self._s.gmail.list_ids(f"in:inbox after:{int(since.timestamp())}")
        with self._s.sessions.begin() as db:
            ids = [message_id for message_id, _ in found]
            known = set(db.scalars(select(Email.gmail_id).where(Email.gmail_id.in_(ids))))
            new = [(m, t) for m, t in found if m not in known]
            # Oldest first, so that ids grow with time.
            db.add_all(Email(gmail_id=m, thread_id=t) for m, t in reversed(new))
        return len(new)

    def _check_spam(self, settings: UserSettings, stop_at: float) -> str | None:
        """Returns an error text. The inbox was already done, so a problem here is not fatal."""
        if not settings.check_spam:
            with self._s.sessions.begin() as db:
                db.execute(delete(SpamCheck))  # old suggestions would never be updated
            return None
        self.progress = Progress("spam")
        try:
            self._spam.run(settings, has_time=lambda: time.monotonic() < stop_at)
        except (GoogleError, TemporaryError, OllamaUnavailable) as problem:
            log.error("spam check: %s", problem)
            return f"Spam check: {problem}"
        return None

    def _process_pending(self, settings: UserSettings, counts: dict[str, int],
                         stop_at: float) -> None:
        waiting = Email.status.in_(("PENDING", "CLASSIFIED"))
        with self._s.sessions() as db:
            total = db.scalar(select(func.count(Email.id)).where(waiting))
            ids = list(db.scalars(
                select(Email.id).where(waiting)
                .order_by(Email.id.desc()).limit(self._s.config.max_emails_per_sync)))
        for position, email_id in enumerate(ids):
            self._write_drafts(settings, only_requested=True)  # the user is waiting for these
            if time.monotonic() > stop_at:
                break
            self.progress = Progress("emails", done=position, total=total)
            started = time.monotonic()
            done = self._process_one(email_id, settings)
            if done:
                seconds = time.monotonic() - started
                self._email_seconds = (*self._email_seconds, seconds)[-SPEED_SAMPLE:]
            counts["processed" if done else "failed"] += 1

    def _process_one(self, email_id: int, settings: UserSettings) -> bool:
        """Outages stop the whole run and are not counted as failures of this email."""
        try:
            with self._s.sessions() as db:
                email = db.get(Email, email_id)
            if email.status == "PENDING" and not self._classify(email, settings):
                return True
            self._apply(email_id)
            return True
        except GoogleError as error:
            if error.status == 404:
                self._set_missing(email_id)
                return True
            return self._record_failure(email_id, error)
        except (GoogleNotConnected, TemporaryError, OllamaUnavailable):
            raise
        except Exception as problem:
            return self._record_failure(email_id, problem)

    def _set_missing(self, email_id: int) -> None:
        """The message was deleted in Gmail."""
        with self._s.sessions.begin() as db:
            db.get(Email, email_id).status = "MISSING"

    def _record_failure(self, email_id: int, problem: Exception) -> bool:
        log.error("email %s could not be processed", email_id, exc_info=problem)
        with self._s.sessions.begin() as db:
            email = db.get(Email, email_id)
            email.attempts += 1
            if email.attempts >= MAX_ATTEMPTS:
                email.status = "FAILED"  # "Sync now" tries it again
            audit.record(db, "assistant", "processing_failed", email.gmail_id,
                         error=type(problem).__name__, attempt=email.attempts)
        return False

    def _is_ours(self, message: dict) -> bool:
        """An instruction, which stays in the queue for the next check, or a copy of a report."""
        with self._s.sessions.begin() as db:
            if is_own_report(db, headers_of(message["payload"])):
                row = db.scalar(select(Email).where(Email.gmail_id == message["id"]))
                row.status = "REPORT"
                return True
        return self.remote.claims(message)

    def _classify(self, email: Email, settings: UserSettings) -> bool:
        """False if this is no email for the model."""
        config = self._s.config
        message = self._s.gmail.get_message(email.gmail_id)
        if self._is_ours(message):
            return False
        headers = headers_of(message["payload"])
        subject = headers.get("subject", "(no subject)")
        sender, recipient = headers.get("from", ""), headers.get("to", "")
        received = datetime.fromtimestamp(int(message["internalDate"]) / 1000, timezone.utc)
        content = extract_body(message["payload"])
        body, attachments = strip_noise(content.text), content.attachments
        labels = frozenset(message.get("labelIds", []))

        email_content = EmailContent(sender, recipient, subject, received, body, attachments)
        try:
            analysis = classify(
                self._s.ollama, settings.ollama_model, email_content, tz=config.tz,
                max_chars=config.max_body_chars, about_me=settings.about_me)
        except OllamaTimeout:
            analysis = fallback_analysis()  # do not let one email block the queue
        said = analysis  # before the rules and the user's choices change it
        # The policy reads everything, including quoted and hidden text the model did not see.
        everything = f"{subject}\n{content.everything}"
        kind = academic_kind(sender, headers, everything, settings,
                             confirms=partial(is_verified, message["payload"]))
        if kind == Academic.PREDATORY and self._s.gmail.has_written_to(address_of(sender)):
            kind = Academic.CALL
        signals = Signals(
            sender=sender, text=everything, headers=headers, labels=labels,
            attachments=attachments, has_body=bool(body.strip()), academic=kind)
        with self._s.sessions() as db:
            learned = learned_class(db, sender, bulk=is_bulk(signals))
            chosen = learned_importance(db, sender)
        decision = decide(analysis, signals, settings, learned, chosen)
        analysis = matching_facts(analysis, decision)

        with self._s.sessions.begin() as db:
            row = db.get(Email, email.id)
            row.sender, row.recipient, row.subject = sender, recipient, subject
            row.received_at, row.is_unread = received, "UNREAD" in labels
            people = [name or address for name, address in people_in(headers, "from", "to", "cc")]
            store_extraction(db, row, analysis, text=f"{subject}\n{body}",
                             participants=people[:20], tz=config.tz)
            db.add(EmailClassification(
                email_id=row.id, classification=decision.classification, topic=analysis.topic,
                academic=is_academic(analysis, kind),
                importance=analysis.importance, chosen_importance=chosen,
                model_confidence=analysis.confidence,
                confidence=decision.confidence, action_required=analysis.action_required,
                reply_required=analysis.reply_required, needs_review=decision.needs_review,
                may_mark_read=decision.may_mark_read, summary=analysis.summary,
                explanation=analysis.explanation, reasons=decision.reasons,
                model=settings.ollama_model))
            if deserves_draft(analysis, decision, signals, message["payload"], settings,
                              chosen or analysis.importance):
                db.add(Draft(email_id=row.id, origin="assistant"))
            if reports_on(self._s, settings):
                note_email(db, row, decision.classification, analysis.summary, config.tz)
            row.status = "CLASSIFIED"
            audit.record(db, "assistant", "classified", row.gmail_id,
                         classification=decision.classification, confidence=decision.confidence)
        if settings.collect_training and said != fallback_analysis():
            training.record(
                self._s.sessions, training.SORTING, email.id, settings.ollama_model,
                build_messages(email_content, config.tz, config.max_body_chars, settings.about_me),
                said.model_dump_json())
        return True

    def _apply(self, email_id: int) -> None:
        """Label the email and maybe mark it read, using the newest settings and protection."""
        live = self._s.live
        with self._s.sessions() as db:
            settings = load_settings(db, self._s.config.ollama_model)
            email = db.get(Email, email_id)
            protected = is_protected(email, settings)
            labels = labels_for(db, email)
            wants_read = (email.result.may_mark_read and settings.auto_mark_read and
                          email.is_unread and not email.result.user_classification
                          and email.result.chosen_importance != Importance.HIGH)
        mark_read = False
        if protected:
            action, detail = "skipped_protected", {}
        else:
            if wants_read:
                # The user may have starred or read it while the model was working.
                current = self._s.gmail.get_labels(email.gmail_id)
                mark_read = "UNREAD" in current and "STARRED" not in current
            if live:
                self._s.gmail.modify(email.gmail_id, ai_labels=labels,
                                     unread=False if mark_read else None)
            action, detail = "labelled", {"labels": sorted(labels), "marked_read": mark_read}
        with self._s.sessions.begin() as db:
            row = db.get(Email, email_id)
            row.status, row.processed_at = "DONE", utcnow()
            if mark_read and live:
                row.is_unread = False
            audit.record(db, "assistant", action, row.gmail_id, dry_run=not live, **detail)


def is_protected(email: Email, settings: UserSettings) -> bool:
    return email.protected or is_protected_sender(email.sender, settings.protected_senders)


def labels_for(db, email: Email) -> set[str]:
    result = email.result
    has_deadline = db.scalar(select(Deadline.id).where(Deadline.email_id == email.id).limit(1))
    corrected = result.user_classification is not None
    labels = ai_labels(
        result.effective, importance=result.effective_importance,
        action=result.action_required and not corrected, deadline=has_deadline is not None,
        needs_review=result.needs_review and not corrected, academic=result.academic)
    # A choice of the user counts more than the class, but urgent stays urgent.
    lowered = result.chosen_importance in {Importance.LOW, Importance.MEDIUM}
    return labels - {"AI/Important"} if lowered and result.effective != "URGENT" else labels
