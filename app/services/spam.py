"""Rules to find real emails in the Spam folder. Scammers must not be able to pass them."""
import re
from dataclasses import dataclass

from app.models import Classification as C
from app.services.academic import Academic

SPAM, MAYBE, LIKELY_OK = "SPAM", "MAYBE", "LIKELY_OK"
_SAFE_QUOTED = re.compile(r'(?<=\s)(?:header\.b|smtp\.mailfrom)="[\w.+/=@-]*"(?=\s*(?:;|$)|\s)')
_COMMENT = re.compile(r"\([^()]*\)")
# RENATER carries the email of French universities.
_TRUSTED_RELAYS = {"relay.renater.fr"}
_MAX_CHARS = 20_000  # hostile emails can be huge
_ACCOUNT_SCAM = re.compile(
    r"(?<!\w)(?:(?:verify|confirm|validate|update|suspend\w*|unlock)\W+(?:\w+\W+){0,3}(?:account|mailbox|password)|"
    r"(?:account|mailbox) (?:verification|security|suspen\w+|will be)|"
    r"(?:vérifi\w+|valid\w+|suspen\w+)\W+(?:\w+\W+){0,3}(?:compte|messagerie|boîte)|"
    r"(?:επαλήθευσ\w+|επιβεβαί\w+|ασφάλει\w+)\W+(?:\w+\W+){0,3}λογαριασμ\w+)", re.I)
_STILL_SPAM = {C.SPAM_LIKE, C.PROMOTIONAL, C.NEWSLETTER}


@dataclass(frozen=True)
class Verdict:
    verdict: str
    reason: str


def _belongs(domain: str, verified: str) -> bool:
    return bool(verified) and (domain == verified or domain.endswith("." + verified))


def _gmail_results(payload: dict) -> list[str]:
    """Gmail's own checks, such as "dmarc=pass header.from=x.org". Empty if anything is odd."""
    header = next((h["value"] for h in payload.get("headers", [])
                   if h["name"].lower() == "authentication-results"), "")
    server, *results = _parts(header)
    # Gmail puts its own header first; a later one may be forged.
    return results if server == "mx.google.com" else []


def _parts(header: str) -> list[str]:
    """Split a result header at its semicolons. [""] if anything in it is odd."""
    # A sender can only smuggle in brackets or semicolons inside a quoted address. So quotes are
    # accepted only around plain characters; any other quote makes the whole header untrusted.
    header = _SAFE_QUOTED.sub("", header)
    if '"' in header or "\\" in header:
        return [""]
    clean = _COMMENT.sub("", header).lower()
    return [""] if re.search(r"[()]", clean) else [part.strip() for part in clean.split(";")]


def _relay_results(payload: dict) -> list[str]:
    """The sender check made by the user's own mail relay before it passed the email to Gmail.

    Only used when Gmail confirmed the chain of seals, and only for the last relay before Gmail:
    anybody can add seals of their own.
    """
    if not any(result.startswith("arc=pass") for result in _gmail_results(payload)):
        return []
    seals: dict[int, str] = {}
    checks: dict[int, list[str]] = {}
    for header in payload.get("headers", []):
        name, value = header["name"].lower(), header["value"]
        number = re.search(r"(?:^|;)\s*i=(\d{1,2})\s*;", value)
        if name not in {"arc-seal", "arc-authentication-results"} or not number:
            continue
        step = int(number[1])
        if step in (seals if name == "arc-seal" else checks):
            return []
        if name == "arc-seal":
            domain = re.search(r"(?:^|;)\s*d=([\w.-]+)\s*(?:;|$)", value)
            seals[step] = domain[1].lower() if domain else ""
        else:
            checks[step] = _parts(value)[2:]  # after "i=1" and the server name
    last = max(seals, default=0)
    if seals.get(last) != "google.com" or seals.get(last - 1) not in _TRUSTED_RELAYS:
        return []
    return checks.get(last - 1, [])


def is_verified(payload: dict, address: str) -> bool:
    """Whether Gmail or the user's own mail relay confirmed the sender's domain."""
    domain = address.rsplit("@", 1)[-1].lower()
    return _confirms(_gmail_results(payload), domain) or _confirms(_relay_results(payload), domain)


def _confirms(results: list[str], domain: str) -> bool:
    """By DMARC, or by a DKIM signature of that domain."""
    dmarc = [result for result in results if result.startswith("dmarc=")]
    if len(dmarc) > 1:
        return False
    if dmarc and not re.match(r"dmarc=(?:pass|none)\b", dmarc[0]):
        # On a mailing list the author's domain fails, but the list itself can still be real.
        author = re.search(r"\bheader\.from=([\w.-]+)", dmarc[0])
        if not author or _belongs(domain, author[1]) or _belongs(author[1], domain):
            return False
    for result in results:
        match = (re.match(r"dmarc=pass\b.*\bheader\.from=([\w.-]+)", result, re.S)
                 or re.match(r"dkim=pass\b.*\bheader\.i=[^\s@]*@([\w.-]+)", result, re.S))
        if match and _belongs(domain, match[1]):
            return True
    return False


def is_forwarded(payload: dict) -> bool:
    """Came through another mailbox or list. That breaks the sender check of honest emails too."""
    return any(result.startswith("arc=pass") for result in _gmail_results(payload))


def looks_like_account_scam(text: str) -> bool:
    return bool(_ACCOUNT_SCAM.search(text[:_MAX_CHARS]))


def judge(*, known: bool, own_address: bool, verified: bool, forwarded: bool, bulk: bool,
          injection: bool, academic: Academic = Academic.NONE,
          own_paper: bool = False, account_scam: bool = False) -> Verdict | None:
    """None means that the rules cannot tell and the model should read it."""
    if injection:
        return Verdict(SPAM, "contains text that tries to instruct the assistant")
    if own_address and not verified:
        return Verdict(SPAM, "pretends to be sent by you")
    if academic == Academic.TRUSTED:
        return Verdict(LIKELY_OK, "from one of your academic senders, and the sender is confirmed")
    if known and verified:
        return Verdict(LIKELY_OK, "you know this sender, and the sender is confirmed")
    if known or academic == Academic.UNCONFIRMED:
        return Verdict(MAYBE, "you know this sender, but it may be forged: "
                              "check it before you click anything")
    if academic == Academic.PREDATORY or academic == Academic.CALL and not own_paper:
        return Verdict(SPAM, "asks for papers or speakers, from a venue you never wrote to")
    if account_scam:
        return Verdict(SPAM, "asks you to confirm an account, a common scam")
    if not verified and not forwarded:
        return Verdict(SPAM, "unknown sender whose domain could not be confirmed")
    if bulk:
        return Verdict(SPAM, "bulk email from a sender you never wrote to")
    return None


UNREADABLE = Verdict(MAYBE, "could not be analysed, so please check it yourself")


def judge_answer(classification: C, summary: str, *, verified: bool) -> Verdict:
    if classification in _STILL_SPAM:
        return Verdict(SPAM, summary)
    sender = "unknown sender" if verified else "unknown sender, not confirmed"
    return Verdict(MAYBE, f"{sender}, but it looks personal: {summary}")
