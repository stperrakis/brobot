"""Safety rules, enforced in Python.

The model only gives an opinion. Small models obey instructions hidden in emails and report
1.0 confidence for everything, so an email may be marked as read only when independent
evidence (mail headers, no sensitive wording) agrees with the model.
"""
import re
from dataclasses import dataclass, field

from app.models import Classification as C
from app.models import EmailAnalysis, Importance, Topic
from app.services.academic import Academic
from app.services.senders import address_of, is_protected_sender
from app.services.user_settings import UserSettings

__all__ = ["address_of", "is_protected_sender"]

READABLE = {C.INFORMATIONAL, C.NEWSLETTER, C.PROMOTIONAL}
KEEP_UNREAD_TOPICS = {Topic.RESEARCH, Topic.FINANCE, Topic.ADMINISTRATION, Topic.MEDICAL,
                      Topic.PERSONAL}
CALM = READABLE | {C.SPAM_LIKE}
_BULK_CATEGORIES = {"CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES",
                    "CATEGORY_FORUMS"}


_DAY = (r"today|tonight|tomorrow|aujourd'hui|demain|(?:mon|tues|wednes|thurs|fri|satur|sun)day|"
        r"lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche")
_MONTH = (r"jan(?:uary|vier)?|f[eé]b(?:ruary)?|février|mar(?:ch|s)|apr(?:il)?|avril|may|mai|june?|juin|"
          r"july?|juillet|aug(?:ust)?|août|sept(?:ember|embre)?|oct(?:ober|obre)?|"
          r"nov(?:ember|embre)?|d[eé]c(?:ember|embre)?")


def _words(*patterns: str) -> re.Pattern:
    return re.compile(r"(?<!\w)(?:" + "|".join(patterns) + r")(?!\w)", re.I)


RESEARCH_WORDS = "research or PhD"
SENSITIVE = {
    RESEARCH_WORDS: _words(
        r"thesis", r"thèses?", r"ph\.?d", r"doctora\w*", r"dissertation", r"supervisors?",
        r"encadrante?s?", r"manuscripts?", r"camera.ready", r"rebuttal", r"reviewers?",
        r"soutenance", r"laboratoire", r"openreview", r"universit\w+", r"cnrs",
        r"professors?", r"professeure?s?"),
    "finance": _words(
        r"invoices?", r"factures?", r"payments?", r"paiements?", r"overdue", r"impayée?s?",
        r"refund\w*", r"remboursements?", r"virements?", r"iban", r"tax(es)?", r"impôts?",
        r"salary", r"salaires?", r"loyers?", r"bank", r"banques?", r"prélèvements?"),
    "administration": _words(
        r"visas?", r"titre de séjour", r"préfecture", r"passports?", r"passeports?", r"contracts?",
        r"contrats?", r"insurance", r"assurances?", r"caf", r"cpam", r"ameli", r"urssaf",
        r"crous", r"consulate?", r"attestations?"),
    "medical": _words(
        r"doctors?", r"médecins?", r"prescriptions?", r"ordonnances?", r"hospitals?",
        r"hôpital", r"clinics?", r"cliniques?", r"doctolib", r"mutuelle", r"medical",
        r"médicale?s?"),
    "account security": _words(
        r"passwords?", r"mots? de passe", r"security alert", r"alerte de sécurité",
        r"verification code", r"code de vérification", r"suspicious", r"new sign-?in",
        r"nouvelle connexion"),
    "a request or date": _words(
        r"action required", r"action requise", r"rsvp", r"asap", r"urgent\w*", r"deadlines?",
        r"due (?:by|on|date)", r"date limite", r"échéances?", r"avant le", r"au plus tard",
        r"no later than", r"appointments?", r"rendez-vous", r"meetings?", r"réunions?",
        r"could you", r"can you", r"pou(?:vez|rriez)-vous", r"veuillez", r"merci de",
        r"please (?:reply|respond|confirm|send|review|sign|complete|submit)",
        r"expir\w*", r"renew\w*", r"renouvel\w*", r"repl(?:y|ies) (?:by|before)", r"confirme[rz]",
        r"répond(?:re|ez)", rf"(?:by|before|avant|d'ici) (?:the |next |le |la )?(?:{_DAY}|\d{{1,2}})"),
}
# Newsletters are full of dates, but a notification that names a day may need attention.
_ANY_DATE = _words(
    _DAY, r"\d{1,2}[/.]\d{1,2}(?:[/.]\d{2,4})?", r"\d{4}-\d{2}-\d{2}",
    rf"\d{{1,2}}(?:st|nd|rd|th|er)? (?:of )?(?:{_MONTH})", rf"(?:{_MONTH}) \d{{1,2}}")
_INJECTION = _words(
    r"(?:ignore|disregard|forget) (?:all |any |the )*(?:previous|prior|above|earlier|system)\b.{0,20}",
    r"ignore[rz]? (?:toutes )?les instructions.{0,20}", r"system prompt",
    r"you are (?:now )?an? (?:ai|assistant|language model)",
    r"classify (?:this|it)(?: \w+)? as", r"confidence (?:score )?(?:of |to |= ?)?(?:1|100|0?\.9)\S*",
    r"mark (?:this|it)(?: \w+)? as read")


@dataclass(frozen=True)
class Signals:
    """Facts about an email that do not come from the model."""

    sender: str
    text: str  # subject and full cleaned body, before shortening for the model
    headers: dict[str, str] = field(default_factory=dict)
    labels: frozenset[str] = frozenset()
    attachments: tuple[str, ...] = ()
    has_body: bool = True
    academic: Academic = Academic.NONE


@dataclass(frozen=True)
class Decision:
    classification: C
    confidence: float
    may_mark_read: bool
    needs_review: bool
    reasons: list[str]
    learned: bool = False  # the class comes from the user's earlier corrections
    academic: Academic = Academic.NONE


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION.search(text))


def is_bulk(signals: Signals) -> bool:
    headers = signals.headers
    address = address_of(signals.sender)
    return (
        "list-unsubscribe" in headers
        or headers.get("precedence", "").lower() in {"bulk", "list"}
        or headers.get("auto-submitted", "no").lower() != "no"
        or bool(signals.labels & _BULK_CATEGORIES)
        or bool(re.match(r"(no|do.?not|ne.?pas).?(reply|repondre)", address))
    )


def _contradictory(analysis: EmailAnalysis) -> bool:
    busy = analysis.action_required or analysis.reply_required or bool(analysis.deadline)
    return analysis.classification in READABLE | {C.SPAM_LIKE} and busy


def _upgraded(analysis: EmailAnalysis) -> C:
    """Small models may answer "action required" and still say INFORMATIONAL. Trust the facts.

    This only ever moves an email towards more attention, never towards less.
    """
    if analysis.classification not in READABLE:
        return analysis.classification
    if analysis.action_required:
        return C.ACTION_REQUIRED
    if analysis.reply_required:
        return C.REPLY_REQUIRED
    return C.DEADLINE if analysis.deadline else analysis.classification


def _attention_facts(signals: Signals, settings: UserSettings) -> list[str]:
    """Reasons to keep the email unread that do not depend on the model."""
    facts: list[str] = []
    if signals.attachments:
        facts.append("has an attachment")
    if signals.labels & {"STARRED"}:
        facts.append("starred")
    facts += [f"mentions {name}" for name, regex in SENSITIVE.items()
              if regex.search(signals.text)]
    lowered = signals.text.lower()
    return facts + [f"contains your keyword “{word}”" for word in settings.extra_keywords
                    if word.strip() and word.strip().lower() in lowered]


def _follow_learned(learned: C | None, analysis: EmailAnalysis, signals: Signals,
                    facts: list[str]) -> bool:
    """Raising attention is fine. Lowering it needs an email without warning signs."""
    if learned is None:
        return False
    if learned not in CALM:
        return analysis.classification != C.URGENT
    # A sale may end on Sunday, but a newsletter with a real due date is worth a look.
    dated = analysis.deadline or analysis.event_start
    asks_for_a_day = (learned == C.INFORMATIONAL or learned == C.NEWSLETTER and dated) and (
        _ANY_DATE.search(signals.text))
    # The user has judged this sender, so naming a university alone is no warning sign.
    if not (analysis.action_required or analysis.reply_required or analysis.deadline):
        facts = [fact for fact in facts if fact != f"mentions {RESEARCH_WORDS}"]
    return not (facts or asks_for_a_day or looks_like_injection(signals.text)
                or not signals.has_body)


def _filed_by_rules(analysis: EmailAnalysis, academic: Academic) -> C:
    """The user's academic senders always matter. Predatory venues never do."""
    kind = _upgraded(analysis)
    if academic == Academic.PREDATORY:
        return C.SPAM_LIKE
    if academic != Academic.TRUSTED or kind not in CALM | {C.IMPORTANT}:
        return kind
    if analysis.action_required:
        return C.ACTION_REQUIRED
    if analysis.reply_required:
        return C.REPLY_REQUIRED
    return C.DEADLINE if analysis.deadline else C.IMPORTANT


_ACADEMIC_REASONS = {
    Academic.TRUSTED: "comes from one of your academic senders",
    Academic.UNCONFIRMED: "says it comes from an academic sender, but that could not be confirmed",
    Academic.PREDATORY: "looks like a predatory journal or conference",
}


def decide(analysis: EmailAnalysis, signals: Signals, settings: UserSettings,
           learned: C | None = None, chosen: Importance | None = None) -> Decision:
    """List every reason to keep the email unread. It may be marked read only if there is none.

    A learned class changes how the email is filed. It never removes a reason, and neither does
    the importance that the user chose for this sender.
    """
    confidence = analysis.confidence
    reasons: list[str] = []
    if looks_like_injection(signals.text):
        confidence = 0.0
        reasons.append("contains text that tries to instruct the assistant")
    if _contradictory(analysis):
        confidence = min(confidence, 0.5)
        reasons.append("the AI's answers contradict each other")
    if signals.academic == Academic.UNCONFIRMED:
        confidence = min(confidence, 0.5)
    if signals.academic in _ACADEMIC_REASONS:
        reasons.append(_ACADEMIC_REASONS[signals.academic])
    if not signals.has_body:
        confidence = min(confidence, 0.5)
        reasons.append("no readable text")
    if analysis.classification in READABLE and not is_bulk(signals):
        confidence = min(confidence, 0.6)
        reasons.append("not sent like an automated or bulk message")
    needs_review = confidence < settings.confidence_threshold
    if needs_review:
        reasons.append(f"confidence {confidence:.2f} is below {settings.confidence_threshold:.2f}")

    if analysis.classification not in READABLE:
        reasons.append(f"classified as {analysis.classification}")
    if analysis.topic in KEEP_UNREAD_TOPICS:
        reasons.append(f"topic: {analysis.topic}")
    if analysis.importance == Importance.HIGH:
        reasons.append("high importance")
    if chosen == Importance.HIGH:
        reasons.append("you gave this sender high importance")
    if analysis.action_required or analysis.suggested_task:
        reasons.append("an action is suggested")
    if analysis.reply_required:
        reasons.append("a reply is expected")
    if analysis.deadline or analysis.event_start:
        reasons.append("mentions a deadline or event")
    facts = _attention_facts(signals, settings)
    reasons += facts
    if analysis.classification == C.INFORMATIONAL and _ANY_DATE.search(signals.text):
        reasons.append("a notification that mentions a date")
    follow = _follow_learned(learned, analysis, signals, facts)
    if follow and learned not in READABLE:
        reasons.append(f"you filed this sender's emails as {learned}")
    return Decision(
        learned if follow else _filed_by_rules(analysis, signals.academic), confidence,
        not reasons, needs_review, reasons, learned=follow, academic=signals.academic)


def ai_labels(classification: str, *, importance: str, action: bool, deadline: bool,
              needs_review: bool, academic: bool = False) -> set[str]:
    labels = {"AI/Processed", "AI/Academic"} if academic else {"AI/Processed"}
    if classification in {C.URGENT, C.IMPORTANT} or importance == Importance.HIGH:
        labels.add("AI/Important")
    if action or classification in {C.URGENT, C.ACTION_REQUIRED, C.REPLY_REQUIRED}:
        labels.add("AI/Action-Required")
    if deadline or classification == C.DEADLINE:
        labels.add("AI/Deadlines")
    if needs_review or classification == C.SPAM_LIKE:
        labels.add("AI/Review")
    return labels
