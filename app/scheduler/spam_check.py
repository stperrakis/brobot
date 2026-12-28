"""Look for real emails in the Spam folder. This only reads: moving them stays with the user."""
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from functools import partial

from sqlalchemy import delete, select

from app.container import Services
from app.database import utcnow
from app.models import SpamCheck
from app.services import audit
from app.services.academic import academic_kind, is_about_own_paper
from app.services.classifier import EmailContent, classify, fallback_analysis
from app.services.gmail import MAX_LISTED
from app.services.google_auth import GoogleError, GoogleNotConnected
from app.services.ollama import OllamaTimeout, OllamaUnavailable
from app.services.policy import (
    Signals, address_of, is_bulk, is_protected_sender, looks_like_injection,
)
from app.services.retry import TemporaryError
from app.services.spam import (
    SPAM, UNREADABLE, Verdict, is_forwarded, is_verified, judge, judge_answer,
    looks_like_account_scam,
)
from app.services.text import extract_body, headers_of, strip_noise
from app.services.user_settings import UserSettings

log = logging.getLogger(__name__)
_QUERY = "in:spam newer_than:30d"  # Gmail deletes spam after 30 days
_MAX_PER_RUN = 50


class SpamChecker:
    def __init__(self, services: Services):
        self._s = services

    def run(self, settings: UserSettings, has_time: Callable[[], bool]) -> None:
        """`has_time` is asked before each use of the slow model."""
        found = self._s.gmail.list_ids(_QUERY, spam=True)
        ids = {message_id for message_id, _ in found}
        with self._s.sessions.begin() as db:
            known = set(db.scalars(select(SpamCheck.gmail_id)))
            if len(found) < MAX_LISTED and known - ids:  # rescued or deleted in Gmail
                db.execute(delete(SpamCheck).where(SpamCheck.gmail_id.in_(known - ids)))
        used_model = False
        try:
            for message_id in [m for m, _ in found if m not in known][:_MAX_PER_RUN]:
                used_model |= self._check(message_id, settings, has_time)
        finally:
            if used_model:
                self._s.ollama.unload(settings.ollama_model)

    def _check(self, message_id: str, settings: UserSettings,
               has_time: Callable[[], bool]) -> bool:
        """Returns whether the model was used. One broken email must not block the others."""
        try:
            message = self._s.gmail.get_message(message_id)
            return self._judge(message, settings, has_time)
        except (GoogleNotConnected, TemporaryError, OllamaUnavailable):
            raise  # an outage: try everything again at the next sync
        except GoogleError as error:
            if error.status == 404:  # deleted meanwhile
                return False
            if error.status in (401, 403):
                raise
            problem: Exception = error
        except Exception as error:
            problem = error
        log.error("spam email %s could not be checked", message_id, exc_info=problem)
        self._store(SpamCheck(
            gmail_id=message_id, thread_id=message_id, sender="unknown sender",
            subject="(email that could not be read)", received_at=utcnow(),
            verdict=UNREADABLE.verdict, reason=UNREADABLE.reason))
        return False

    def _store(self, row: SpamCheck) -> None:
        with self._s.sessions.begin() as db:
            db.add(row)
            if row.verdict != SPAM:
                audit.record(db, "assistant", "possible_real_email_in_spam", row.gmail_id,
                             verdict=row.verdict)

    def _judge(self, message: dict, settings: UserSettings,
               has_time: Callable[[], bool]) -> bool:
        payload, headers = message["payload"], headers_of(message["payload"])
        sender, recipient = headers.get("from", ""), headers.get("to", "")
        subject, address = headers.get("subject", "(no subject)"), address_of(sender)
        body, verified = extract_body(payload), is_verified(payload, address)
        text = f"{subject}\n{body.everything}"
        verdict = judge(
            known=is_protected_sender(sender, settings.protected_senders)
            or self._s.gmail.has_written_to(address),
            own_address=address in {address_of(recipient),
                                    headers.get("delivered-to", "").strip().lower()},
            verified=verified, forwarded=is_forwarded(payload),
            bulk=is_bulk(Signals(sender=sender, text="", headers=headers)),
            injection=looks_like_injection(text),
            academic=academic_kind(sender, headers, text, settings,
                                   confirms=partial(is_verified, payload)),
            own_paper=is_about_own_paper(text), account_scam=looks_like_account_scam(text))
        received = datetime.fromtimestamp(int(message["internalDate"]) / 1000, timezone.utc)
        needs_model = verdict is None
        if needs_model:
            if not has_time():
                return False  # not stored, so the next sync tries again
            verdict = self._ask_model(EmailContent(
                sender, recipient, subject, received, strip_noise(body.text), body.attachments),
                settings, verified)
        self._store(SpamCheck(
            gmail_id=message["id"], thread_id=message["threadId"], sender=sender,
            subject=subject, received_at=received, verdict=verdict.verdict,
            reason=verdict.reason))
        return needs_model

    def _ask_model(self, content: EmailContent, settings: UserSettings,
                   verified: bool) -> Verdict:
        try:
            analysis = classify(self._s.ollama, settings.ollama_model, content,
                                tz=self._s.config.tz, max_chars=self._s.config.max_body_chars,
                                about_me=settings.about_me)
        except OllamaTimeout:
            return UNREADABLE
        if analysis == fallback_analysis():
            return UNREADABLE
        return judge_answer(analysis.classification, analysis.summary, verified=verified)
