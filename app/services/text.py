"""Turn a Gmail message payload into short, clean text."""
import base64
import re
from dataclasses import dataclass
from email.message import Message
from email.utils import getaddresses
from html.parser import HTMLParser

_SKIP = {"script", "style", "head", "title", "template", "noscript"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
         "track", "wbr"}
_BLOCK = {"p", "div", "br", "tr", "li", "table", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}
_HIDDEN_STYLE = re.compile(r"display:none|visibility:hidden")
_QUOTE_START = re.compile(
    r"^(on .{5,200} wrote:|le .{5,200} a écrit\s*:|-{2,}\s*(original message|message d'origine|"
    r"forwarded message|message transféré).*)$", re.I)
_SIGNATURE = re.compile(r"^(--\s?|sent from my .{2,40}|envoyé de(puis)? mon .{2,40}|"
                        r"get outlook for .{2,20})$", re.I)
# In a sent email: quoted mail also starts with a line that was wrapped, or with Outlook's headers.
_QUOTE_INTRO = re.compile(
    r"^(on .{5,300} wrote:|le .{5,300} a écrit\s*:|στις .{5,300} έγραψ.{1,20}:|"
    r"from: .{3,300} (sent|date): .*|de : .{3,300} (envoyé|date) : .*|"
    r"από: .{3,300} (στάλθηκε|ημερομηνία): .*|_{10,})$", re.I)
_INTRO_LINES = 3
_MIN_PLAIN_CHARS = 40


class _TextExtractor(HTMLParser):
    def __init__(self, keep_hidden: bool) -> None:
        super().__init__(convert_charrefs=True)
        self._keep_hidden = keep_hidden
        self.parts: list[str] = []
        self._hidden_tag: str | None = None
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        if self._hidden_tag:
            self._depth += tag == self._hidden_tag
            return
        attributes = dict(attrs)
        style = re.sub(r"\s", "", (attributes.get("style") or "").lower())
        hidden = tag in _SKIP or not self._keep_hidden and (
            "hidden" in attributes or _HIDDEN_STYLE.search(style))
        if hidden and tag not in _VOID:
            self._hidden_tag, self._depth = tag, 1
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self._hidden_tag:
            self._depth -= tag == self._hidden_tag
            if self._depth == 0:
                self._hidden_tag = None
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._hidden_tag:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str, keep_hidden: bool = False) -> str:
    parser = _TextExtractor(keep_hidden)
    parser.feed(html)
    parser.close()
    return normalize("".join(parser.parts))


def normalize(text: str) -> str:
    text = re.sub(r"[\u200b-\u200f\u2060\ufeff\u00ad\u034f]", "", text).replace("\r", "")
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def without_signature(text: str) -> str:
    """The lines above a signature or a quoted email."""
    lines = text.split("\n")
    end = next((i for i, line in enumerate(lines)
                if _QUOTE_START.match(line) or _SIGNATURE.match(line)), len(lines))
    return normalize("\n".join(lines[:end]))


def own_words(text: str) -> str:
    """What the user wrote in a sent email, without anything that it quotes."""
    lines = without_signature(text).split("\n")
    end = next((i for i, line in enumerate(lines) if line.startswith(">") or any(
        _QUOTE_INTRO.match(" ".join(lines[i:i + n])) for n in range(1, _INTRO_LINES + 1))),
        len(lines))
    kept = normalize("\n".join(lines[:end])).split("\n\n")
    # An introduction in another language: "Ana <ana@mail.example> schrieb:"
    if end < len(lines) and kept[-1].endswith(":") and "@" in kept[-1]:
        kept = kept[:-1]
    return "\n\n".join(kept)


def strip_noise(text: str) -> str:
    """Drop quoted replies, signatures and long links. Falls back to the input if all is lost."""
    kept: list[str] = []
    for line in text.split("\n"):
        if _QUOTE_START.match(line) or _SIGNATURE.match(line):
            break
        if not line.startswith(">"):
            kept.append(re.sub(r"https?://\S{40,}", "[link]", line))
    return normalize("\n".join(kept)) or text


def _decode(part: dict) -> str:
    data = part.get("body", {}).get("data", "")
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        header = Message()
        header["Content-Type"] = headers_of(part).get("content-type", "text/plain")
        try:
            return raw.decode(header.get_content_charset() or "latin-1", errors="replace")
        except (LookupError, UnicodeError):
            return raw.decode("latin-1")


def headers_of(part: dict) -> dict[str, str]:
    return {h["name"].lower(): h["value"] for h in part.get("headers", [])}


def people_in(headers: dict[str, str], *names: str) -> list[tuple[str, str]]:
    """(name, address) of everyone in these headers. One empty value would hide all others."""
    values = [headers[name] for name in names if headers.get(name, "").strip()]
    return [(name, address) for name, address in getaddresses(values) if address]


@dataclass(frozen=True)
class Body:
    text: str  # what a person would read, for the model
    everything: str  # plain and HTML versions with hidden parts, for the safety policy
    attachments: tuple[str, ...]


def extract_body(payload: dict) -> Body:
    plain: list[str] = []
    html: list[str] = []
    attachments: list[str] = []

    def walk(part: dict) -> None:
        mime = part.get("mimeType", "")
        if part.get("filename"):
            if not mime.startswith("image/"):
                attachments.append(part["filename"][:100])
        elif mime == "text/calendar":
            attachments.append("invitation")
        elif mime == "text/plain":
            plain.append(_decode(part))
        elif mime == "text/html":
            html.append(_decode(part))
        for child in part.get("parts", []):
            walk(child)

    walk(payload)
    plain_text = normalize("\n".join(plain))
    html_source = "\n".join(html)
    html_text, html_all = html_to_text(html_source), html_to_text(html_source, keep_hidden=True)
    # A broken "hidden" element can swallow the rest of the message.
    if len(html_text) < len(html_all) // 4:
        html_text = html_all
    # Some senders put only "view this in your browser" in the plain-text part.
    stub = html_text and len(plain_text) < max(_MIN_PLAIN_CHARS, len(html_text) // 2)
    return Body(html_text if stub else plain_text or html_text, f"{plain_text}\n{html_all}",
                tuple(attachments))
