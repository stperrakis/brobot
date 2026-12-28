"""What the user's corrections say about a sender."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Classification, Email, EmailAnalysis, EmailClassification, Importance, Topic
from app.services.academic import Academic
from app.services.policy import CALM, Decision, address_of

# A bulk sender always sends the same kind of email. A person does not.
_NEEDED_BULK, _NEEDED_PERSON = 1, 2
_LOOK_BACK = 50


def _latest_choices(db: Session, sender: str, choice, chosen_at, *also) -> list[str]:
    """What the user chose for emails from exactly this address, newest first."""
    address = address_of(sender)
    if not address:
        return []
    rows = db.execute(
        select(Email.sender, choice).join(EmailClassification)
        .where(choice.is_not(None), *also, Email.sender.icontains(address, autoescape=True))
        .order_by(chosen_at.desc().nulls_last(), Email.received_at.desc(), Email.id.desc())
        .limit(_LOOK_BACK))
    return [value for other, value in rows if address_of(other) == address]


def learned_class(db: Session, sender: str, *, bulk: bool) -> Classification | None:
    """The class of the latest corrections for this address, if they agree."""
    needed = _NEEDED_BULK if bulk else _NEEDED_PERSON
    latest = _latest_choices(db, sender, EmailClassification.user_classification,
                             EmailClassification.corrected_at)[:needed]
    if len(latest) < needed or len(set(latest)) > 1:
        return None
    return Classification(latest[0])


def learned_importance(db: Session, sender: str) -> Importance | None:
    """The user's last choice for this address. One is enough: it never hides an email."""
    latest = _latest_choices(db, sender, EmailClassification.chosen_importance,
                             EmailClassification.importance_chosen_at,
                             # Without a time, it is only a copy of an earlier choice.
                             EmailClassification.importance_chosen_at.is_not(None))
    return Importance(latest[0]) if latest else None


def matching_facts(analysis: EmailAnalysis, decision: Decision) -> EmailAnalysis:
    """Make the stored facts agree with a class that was not chosen by the model."""
    predatory = decision.academic == Academic.PREDATORY and not decision.learned
    changes: dict = {}
    if decision.learned:
        changes["explanation"] = ("Filed like your earlier correction for this sender. "
                                  + analysis.explanation)
    if decision.academic == Academic.TRUSTED:
        changes["importance"] = Importance.HIGH
    if predatory or decision.learned and decision.classification in CALM:
        changes |= {"action_required": False, "reply_required": False, "deadline": None,
                    "suggested_task": None, "event_start": None, "importance": Importance.LOW}
    return analysis.model_copy(update=changes)


def is_academic(analysis: EmailAnalysis, kind: Academic) -> bool:
    if kind in {Academic.PREDATORY, Academic.UNCONFIRMED}:
        return False
    return kind != Academic.NONE or analysis.topic == Topic.RESEARCH
