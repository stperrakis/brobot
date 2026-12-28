"""Academic emails: own senders matter, calls are only labelled, predatory venues are not wanted."""
import time

import pytest

from app.models import EmailClassification, SpamCheck, Task
from app.services.academic import Academic, academic_kind
from app.services.spam import is_verified, looks_like_account_scam
from app.services.user_settings import UserSettings
from tests.test_sync import put_setting, rows

OWN_SENDER = "Ana <ana@jmlr.org>"
NEURIPS = "NeurIPS 2026 <neurips2026-notifications@openreview.net>"
SETTINGS = UserSettings()
PREDATORY = ("Dear Dr. Martin, greetings of the day! We invite you to submit your research paper "
             "to our journal, indexed in Scopus.")
CALL = "Call for papers: 3rd workshop on graphs at IJCAI 2027. Submit your paper by 3 May."


def gmail(domain, result="pass"):
    return ("Authentication-Results", f"mx.google.com; dmarc={result} header.from={domain}")


def relayed(check="dmarc=pass header.from=openreview.net", relay="relay.renater.fr", arc="pass"):
    """As Gmail receives it from the mail relay of a French university."""
    return [
        ("ARC-Seal", "i=2; a=rsa-sha256; t=1; cv=pass; d=google.com; s=arc; b=abc"),
        ("ARC-Authentication-Results", "i=2; mx.google.com; dmarc=fail header.from=openreview.net"),
        ("Authentication-Results", f"mx.google.com; dkim=neutral header.i=@openreview.net; arc={arc} "
         "(i=1 dmarc=pass fromdomain=openreview.net); dmarc=fail (p=REJECT) header.from=openreview.net"),
        ("ARC-Seal", f"i=1; a=rsa-sha256; cv=none; d={relay}; s=x; b=abc"),
        ("ARC-Authentication-Results", f"i=1; fx21.security-mail.net; spf=pass; {check}")]


def verified(headers, address="x@openreview.net"):
    return is_verified({"headers": [{"name": k, "value": v} for k, v in headers]}, address)


def kind(sender, text, *, subject="Hello", confirmed=True, **headers):
    return academic_kind(sender, {"subject": subject, **headers}, text, SETTINGS,
                         confirms=lambda _address: confirmed)


def sync_one(world, **message):
    world.google.add("a", **message)
    assert world.sync.run() == "ok"
    return rows(world, EmailClassification)[0]


def test_own_relay_can_confirm_a_sender():
    assert verified(relayed())


@pytest.mark.parametrize("headers", [
    relayed(relay="evil.example"), relayed(arc="fail"),
    relayed("dmarc=fail header.from=openreview.net"), relayed("dmarc=pass header.from=evil.example"),
    relayed('spf=pass smtp.mailfrom="x; dmarc=pass header.from=openreview.net"@evil.example'),
    # A real seal of the relay, reused by an attacker who seals the changed email again.
    [("ARC-Seal", "i=3; cv=pass; d=google.com; s=a; b=c"), *relayed(arc="pass (i=2)")[2:],
     ("ARC-Seal", "i=2; cv=pass; d=evil.example; s=a; b=c")],
    [*relayed(), ("ARC-Seal", "i=1; cv=none; d=evil.example; s=a; b=c")]])
def test_other_relays_and_failed_checks_confirm_nothing(headers):
    assert not verified(headers)


@pytest.mark.parametrize("sender, text, expected", [
    (OWN_SENDER, "The lab meets in room 3", Academic.TRUSTED),
    (OWN_SENDER, "Submit your paper to our special issue", Academic.TRUSTED),
    (NEURIPS, "Dear author, submit your camera-ready paper", Academic.TRUSTED),
    ("CMT <noreply@msr-cmt.org>", "Submission (149) has been edited", Academic.TRUSTED),
    ("CMT <noreply@msr-cmt.org>", CALL, Academic.CALL),
    ("E <noreply@easychair.org>", "Join our editorial board", Academic.CALL),
    ("E <noreply@easychair.org>", "Your paper 12 was accepted. Submit the camera-ready paper",
     Academic.TRUSTED),
    ("X <x@icxyz.example>", "CFP: ICXYZ 2027", Academic.CALL),
    ("X <x@world-conference2027.example>", "Dear Dr. Martin, invitation to speak",
     Academic.PREDATORY),
    ("Bea <bea@mail.example>", "Are you free for lunch?", Academic.NONE),
    ("X <x@workshop.example>", CALL, Academic.CALL),
    ("X <x@journal.example>", PREDATORY, Academic.PREDATORY),
    ("X <x@journal.example>", "Dear Dr. Martin, decision on your manuscript: please submit your "
     "revised manuscript. Impact factor 9.", Academic.CALL)])
def test_kinds(sender, text, expected):
    assert kind(sender, text) == expected


def test_mailing_lists_and_unconfirmed_senders():
    on_list = {"list-post": "<mailto:ml-news@googlegroups.com>"}
    own_list = {"list-post": "<mailto:all@journal.example>"}
    assert kind("X <x@journal.example>", PREDATORY, **own_list) == Academic.PREDATORY
    assert kind("X <x@journal.example>", PREDATORY, confirmed=False, **on_list) == Academic.PREDATORY
    assert kind("C <chair@neurips.cc>", CALL, confirmed=False, **on_list) == Academic.UNCONFIRMED
    assert kind("X <x@workshop.example>", PREDATORY, **on_list) == Academic.CALL
    assert kind("ACL <announcements@aclweb.org>", CALL, **on_list) == Academic.CALL
    assert kind(OWN_SENDER, "The lab meets in room 3", confirmed=False) == Academic.UNCONFIRMED


@pytest.mark.parametrize("answer, expected, label", [
    ({"classification": "NEWSLETTER"}, "IMPORTANT", "AI/Important"),
    ({"classification": "IMPORTANT", "action_required": True}, "ACTION_REQUIRED",
     "AI/Action-Required"),
    ({"classification": "INFORMATIONAL", "reply_required": True}, "REPLY_REQUIRED",
     "AI/Action-Required"),
    ({"classification": "URGENT"}, "URGENT", "AI/Important")])
def test_own_academic_senders_are_important(world, answer, expected, label):
    world.ollama.answer = answer
    result = sync_one(world, sender=OWN_SENDER, extra_headers=[gmail("jmlr.org")])
    assert (result.classification, result.academic, result.importance) == (expected, True, "high")
    assert {"UNREAD", "AI/Academic", "AI/Important", label} <= world.google.names("a")


def test_forged_academic_sender_is_not_promoted(world):
    result = sync_one(world, sender=OWN_SENDER, extra_headers=[gmail("jmlr.org", "fail")])
    assert not result.academic and result.classification == "NEWSLETTER" and result.needs_review
    assert "UNREAD" in world.google.names("a") and "AI/Academic" not in world.google.names("a")


def test_predatory_invitation_is_spam_like_and_makes_no_task(world):
    world.ollama.answer = {"classification": "ACTION_REQUIRED", "action_required": True,
                           "suggested_task": "Submit", "topic": "research_academic"}
    result = sync_one(world, sender="J <x@journal.example>", text=PREDATORY)
    assert (result.classification, result.academic) == ("SPAM_LIKE", False)
    assert rows(world, Task) == []
    assert "UNREAD" in world.google.names("a") and "AI/Action-Required" not in world.google.names("a")


def test_call_posted_on_a_real_mailing_list(world):
    header = ("Authentication-Results", 'mx.google.com; dkim=pass header.i=@googlegroups.com '
              'header.b="ab/c"; dmarc=fail (p=NONE) header.from=aclweb.org')
    result = sync_one(world, sender="ACL <announcements@aclweb.org>", text=CALL, extra_headers=[
        header, ("List-Post", "<https://groups.google.com/x>, <mailto:ml-news@googlegroups.com>")])
    assert result.academic and result.classification == "NEWSLETTER"
    assert not verified([header], "announcements@aclweb.org")
    assert not verified([header], "x@lists.aclweb.org")


def test_someone_you_wrote_to_is_never_predatory(world):
    world.google.written_to.add("x@journal.example")
    assert sync_one(world, sender="J <x@journal.example>", text=PREDATORY).academic


def test_research_topic_is_academic_without_being_important(world):
    world.ollama.answer = {"topic": "research_academic"}
    result = sync_one(world, text=CALL)
    assert result.academic and result.classification == "NEWSLETTER"


@pytest.mark.parametrize("message, expected", [
    ({"sender": NEURIPS, "text": "Submit your final camera-ready", "extra_headers": relayed()},
     "LIKELY_OK"),
    ({"sender": NEURIPS, "text": "Pay here", "extra_headers": relayed(relay="evil.example")}, "MAYBE"),
    ({"sender": "J <x@journal.example>", "text": PREDATORY,
      "extra_headers": [gmail("journal.example")]}, "SPAM"),
    ({"sender": "J <x@journal.example>", "text": "Our special issue is open.",
      "extra_headers": [gmail("journal.example")]}, "SPAM"),
    ({"sender": "Help <y@univ.example>", "text": "Απαιτείται επαλήθευση ασφάλειας λογαριασμού",
      "extra_headers": [gmail("univ.example")]}, "SPAM")])
def test_spam_folder(world, message, expected):
    world.google.add("s", bulk=False, labels=("SPAM", "UNREAD"), **message)
    world.sync.run()
    assert rows(world, SpamCheck)[0].verdict == expected
    assert world.ollama.prompts == [] and world.google.writes == []


def test_ordinary_account_words_are_not_a_scam():
    assert looks_like_account_scam("Please verify your mailbox today")
    assert not looks_like_account_scam("I took this into account in the paper")


def test_mark_and_filter_in_the_dashboard(world):
    sync_one(world)
    client = world.client()
    email = client.get("/api/emails").json()["items"][0]
    assert email["academic"] is False
    assert client.put(f"/api/emails/{email['id']}/academic", json={"academic": True}).json()["academic"]
    assert "AI/Academic" in world.google.names("a")
    assert client.get("/api/emails?academic=true").json()["total"] == 1
    client.put(f"/api/emails/{email['id']}/academic", json={"academic": False})
    assert "AI/Academic" not in world.google.names("a")
    assert client.get("/api/emails?academic=true").json()["total"] == 0


def test_academic_senders_can_be_changed(world):
    put_setting(world, "academic_senders", ["weekly.example"])
    result = sync_one(world, extra_headers=[gmail("weekly.example")])
    assert result.academic and result.classification == "IMPORTANT"


def test_a_journal_decision_in_spam_is_read_by_the_model(world):
    world.ollama.answer = {"classification": "ACTION_REQUIRED"}
    world.google.add("s", bulk=False, labels=("SPAM",), sender="J <x@journal.example>",
                     text="Decision on your manuscript: submit the revised manuscript.",
                     extra_headers=[gmail("journal.example")])
    world.sync.run()
    assert rows(world, SpamCheck)[0].verdict == "MAYBE"


@pytest.mark.parametrize("text", [
    "Dear Dr. Martin, your paper has been accepted for the Special Issue on X, indexed in Scopus. "
    "Please pay the article processing charge.",
    "Dear Professor Martin, I would like to invite you to submit a paper to our workshop. Anne",
    "Decision on submission TPAMI-2026-11: Dear Dr. Martin, major revision for the special issue. "
    "We are in Scopus.",
    "Dear authors, Paper #12 was accepted: your submission 12 is accepted. Keynote speakers are "
    "announced. Proceedings in Scopus."])
def test_genuine_academic_emails_are_never_predatory(text):
    assert kind("A <a@lab.example>", text) == Academic.CALL


def test_a_correction_does_not_hide_work_from_the_university(world):
    from tests.test_preferences import correct, result_of, sync_one as add
    university = {"sender": "No reply <noreply@jmlr.org>",
                "extra_headers": [gmail("jmlr.org")]}
    add(world, "a", **university)
    correct(world, "a", "PROMOTIONAL")
    add(world, "b", text="University sports news", **university)
    assert result_of(world, "b").classification == "PROMOTIONAL"
    world.ollama.answer = {"action_required": True, "suggested_task": "Submit the thesis"}
    add(world, "c", text="Submit your thesis to the jury", **university)
    assert result_of(world, "c").classification == "ACTION_REQUIRED"
    assert [t.title for t in rows(world, Task)] == ["Submit the thesis"]


@pytest.mark.parametrize("piece", ["suspend", "dear dr ", "submit your a-", "verify your ", "your paper ",
                                   "επαλήθευσ", "invit", "a-/", "account ", "call for "])
def test_rules_stay_fast_on_hostile_text(piece):
    started = time.perf_counter()
    text = piece * (1_000_000 // len(piece))
    kind("X <x@journal.example>", text)
    looks_like_account_scam(text)
    assert time.perf_counter() - started < 1
