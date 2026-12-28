"""Tell apart the user's own academic world, calls for papers, and predatory venues."""
import re
from collections.abc import Callable
from enum import StrEnum

from app.services.senders import address_of, is_protected_sender
from app.services.user_settings import UserSettings


class Academic(StrEnum):
    NONE = "NONE"
    TRUSTED = "TRUSTED"  # a sender from the user's list
    UNCONFIRMED = "UNCONFIRMED"  # says so, but may be forged
    CALL = "CALL"  # asks for papers, speakers or editors, without warning signs
    PREDATORY = "PREDATORY"


# Many conferences send through these, so a call for papers from them is not special.
_SHARED_SYSTEMS = ["msr-cmt.org", "easychair.org", "editorialmanager.com", "manuscriptcentral.com"]
_NEEDED_SIGNS = 2


def _any(*patterns: str) -> re.Pattern:
    return re.compile(r"(?<!\w)(?:" + "|".join(patterns) + r")(?!\w)", re.I)


_ASKS_FOR_WORK = _any(
    r"calls? for (?:papers|abstracts|chapters|submissions|articles|editors|reviewers|speakers)",
    r"(?:submit|contribute|submitting|contributing|publish|submission of) (?:your|an?|the)\b"
    r"(?: [\w/-]+){0,3} ?(?:papers?|manuscripts?|articles?|abstracts?|chapters?)",
    r"(?:invit\w+|welcome|pleasure for)(?: you)? to (?:submit|contribute|publish|speak|present|join)",
    r"cfp", r"looking forward to your submission", r"special issues?", r"editorial board",
    r"editors'? board", r"editors’ board", r"guest editors?", r"feature papers?",
    r"keynote speakers?", r"abstract submission", r"publication chance",
    r"appel à (?:communications|contributions|articles)")
_WARNING_SIGNS = _any(
    r"esteemed", r"eminent", r"distinguished (?:researcher|scholar|professor|colleague)",
    r"(?:your|academic) expertise", r"valuable (?:contribution|research|work)",
    r"greetings (?:of|for) the day", r"warm greetings",
    r"dear (?:dr|prof(?:essor)?|doctor|researcher|scholar|author)s?",
    r"impact factor", r"citescore", r"scopus", r"ei compendex", r"index copernicus",
    r"article processing charges?", r"apc", r"waivers?",
    r"(?:fast|rapid|quick)(?:[- ]track)? (?:publication|review|peer[- ]review)",
    r"publication chance", r"guaranteed publication", r"editors['’]? board",
    r"join (?:our|the) (?:editor|review)\w*", r"suggest a special issue",
    r"your (?:published|recent|previous) (?:paper|article|work|publication)")


_ABOUT_OWN_PAPER = _any(
    r"(?:manuscript|submission|paper) (?:id|number|no\.?|#) ?\w*", r"camera.ready",
    r"(?:major|minor) revisions?", r"revised (?:version|manuscript|paper)",
    r"reviewers?['’]? comments",
    r"(?:decision|update) (?:on|about|regarding|notification for) (?:your|the|submission|manuscript)",
    r"your (?:[\w-]+ ){0,2}(?:paper|submission|manuscript|abstract|article) "
    r"(?:[\w#:-]+ ){0,4}?(?:accepted|rejected|received|under review)")
_VENUE_DOMAIN = re.compile(r"conf(?:erence)?s?[\d.-]|conference|congress|summit|journal|publish", re.I)
# Everyone can write to a mailing list such as ML-news, so its posts are calls, not invitations.
_LIST_HOSTS = ["googlegroups.com"]
_MAX_CHARS = 20_000  # hostile emails can be huge


def is_about_own_paper(text: str) -> bool:
    return bool(_ABOUT_OWN_PAPER.search(text[:_MAX_CHARS]))


def _is_predatory(sender: str, subject: str, text: str) -> bool:
    signs = {match[0].lower() for match in _WARNING_SIGNS.finditer(text)}
    from_venue = bool(_VENUE_DOMAIN.search(address_of(sender).rsplit("@", 1)[-1]))
    marked = subject.strip().upper().startswith("[SPAM]")  # by the mail relay
    return len(signs) + from_venue + marked >= _NEEDED_SIGNS


def _joined_list(headers: dict[str, str], settings: UserSettings,
                 confirms: Callable[[str], bool]) -> bool:
    """Any sender can add this header, so the list itself must be known and confirmed."""
    match = re.search(r"mailto:([\w.+-]+@[\w.-]+)", headers.get("list-post", ""), re.I)
    return bool(match) and is_protected_sender(
        match[1], [*_LIST_HOSTS, *settings.academic_senders]) and confirms(match[1])


def academic_kind(sender: str, headers: dict[str, str], text: str, settings: UserSettings, *,
                  confirms: Callable[[str], bool]) -> Academic:
    """`confirms`: whether the mail servers confirmed the domain of an address."""
    text = text[:_MAX_CHARS]
    listed = is_protected_sender(sender, settings.academic_senders)
    asks = bool(_ASKS_FOR_WORK.search(text)) and not is_about_own_paper(text)
    on_list = _joined_list(headers, settings, confirms)
    if listed and not confirms(address_of(sender)):
        return Academic.CALL if on_list and asks else Academic.UNCONFIRMED
    open_to_all = on_list or is_protected_sender(sender, _SHARED_SYSTEMS)
    if listed and not (asks and open_to_all):
        return Academic.TRUSTED
    if not asks:
        # Something about a paper of the user, from a journal that is not in the list.
        return Academic.CALL if _ASKS_FOR_WORK.search(text) else Academic.NONE
    if (open_to_all or is_protected_sender(sender, settings.protected_senders)
            or not _is_predatory(sender, headers.get("subject", ""), text)):
        return Academic.CALL
    return Academic.PREDATORY
