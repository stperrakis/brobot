import base64
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.services.task_extractor import checked_moment, parse_moment
from app.services.text import extract_body, html_to_text, strip_noise

PARIS = ZoneInfo("Europe/Paris")
RECEIVED = datetime(2026, 12, 28, 9, tzinfo=timezone.utc)


def part(mime, text, charset="utf-8", **extra):
    data = base64.urlsafe_b64encode(text.encode(charset)).decode().rstrip("=")
    return {"mimeType": mime, "body": {"data": data},
            "headers": [{"name": "Content-Type", "value": f"{mime}; charset={charset}"}], **extra}


def test_html_is_cleaned_and_hidden_text_removed():
    html = ("<head><style>p{}</style></head><p>Hello&nbsp;<b>you</b></p><script>x()</script>"
            "<div style='display: none'>secret <div>more</div> text</div><p>Bye</p>")
    assert html_to_text(html) == "Hello you\n\nBye"


def test_quotes_signature_and_long_links_are_removed():
    text = "Yes, fine.\n> old\nsee https://x.example/" + "a" * 60 + "\n-- \nBob\nCEO"
    assert strip_noise(text) == "Yes, fine.\nsee [link]"
    assert strip_noise("Ok\nLe lun. 3 mai 2027 à 10:00, Ana a écrit :\n> bla") == "Ok"


def test_message_with_only_a_quote_is_not_emptied():
    assert strip_noise("> only quoted") == "> only quoted"


def test_multipart_prefers_real_text_and_lists_attachments():
    payload = {"mimeType": "multipart/mixed", "parts": [
        part("text/plain", "View in browser"), part("text/html", "<p>" + "Real content. " * 20),
        {"mimeType": "application/pdf", "filename": "facture.pdf", "body": {}}]}
    body = extract_body(payload)
    assert body.text.startswith("Real content.") and body.attachments == ("facture.pdf",)


def test_legacy_charset():
    assert extract_body(part("text/plain", "Déjà reçu", "latin-1")).text == "Déjà reçu"


def test_naive_times_are_paris_time_in_winter_and_summer():
    assert parse_moment("2027-01-08T14:30", PARIS).at.hour == 13
    assert parse_moment("2027-07-08T14:30", PARIS).at.hour == 12
    assert parse_moment("2027-07-08T14:30Z", PARIS).at.hour == 14


def test_date_only_is_all_day_and_starts_at_local_midnight():
    moment = parse_moment("2027-01-08", PARIS)
    assert moment.all_day and moment.at == datetime(2027, 1, 7, 23, tzinfo=timezone.utc)


def test_invalid_dates_are_ignored():
    for value in (None, "", "next Friday", "2027-02-30", "2027-13-01T10:00"):
        assert parse_moment(value, PARIS) is None


def check(value, text):
    return checked_moment(value, text=text, received=RECEIVED, tz=PARIS)


def test_dates_must_appear_in_the_email_and_be_plausible():
    assert check("2027-01-08", "by Friday 8 January")
    assert check("2026-12-29", "see you tomorrow")
    assert check("2027-01-08", "nothing about dates") is None
    assert check("2020-01-08", "on 8 January") is None
    late = (RECEIVED + timedelta(days=900)).date().isoformat()
    assert check(late, "tomorrow") is None


def test_policy_text_includes_what_the_model_does_not_see():
    stub = "Your mail client cannot display this message properly."
    body = extract_body({"mimeType": "multipart/alternative", "parts": [
        part("text/plain", stub),
        part("text/html", "<p>Pay the overdue invoice</p><p hidden>secret</p>")]})
    assert all(text in body.everything for text in (stub, "overdue invoice", "secret"))


def test_unclosed_hidden_element_does_not_swallow_the_message():
    body = extract_body(part("text/html", "<p style='display:none'>x<p>Please pay by Friday " * 2))
    assert "Please pay" in body.text


def test_invitation_without_filename_counts_as_attachment():
    payload = {"mimeType": "multipart/mixed", "parts": [
        part("text/plain", "Hello"), part("text/calendar", "BEGIN:VCALENDAR")]}
    assert extract_body(payload).attachments == ("invitation",)


@pytest.mark.parametrize("charset", ["idna", "undefined", "no-such-charset"])
def test_unusable_charset_does_not_break_reading(charset):
    data = base64.urlsafe_b64encode(b"caf\xe9 au lait").decode()
    part = {"mimeType": "text/plain", "body": {"data": data},
            "headers": [{"name": "Content-Type", "value": f"text/plain; charset={charset}"}]}
    assert "au lait" in extract_body(part).text
