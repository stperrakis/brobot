"""The few Gmail operations this app needs. There is no code to send, delete or archive."""
import base64
import re
from collections.abc import Callable
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr, getaddresses
from typing import TYPE_CHECKING
from urllib.parse import quote

from app.services.google_auth import GoogleApi, GoogleError

if TYPE_CHECKING:
    from app.services.replies import Envelope

_URL = "https://gmail.googleapis.com/gmail/v1/users/me"
AI_LABELS = ("AI/Important", "AI/Action-Required", "AI/Deadlines", "AI/Review", "AI/Processed",
             "AI/Academic")
MAX_LISTED = 5000


class WriteBlocked(Exception):
    """A change was attempted in dry-run mode, or one this app must never make."""


class GmailClient:
    def __init__(self, api: GoogleApi, can_write: Callable[[], bool],
                 can_report: Callable[[], bool]):
        self._api = api
        self._can_write = can_write
        self._can_report = can_report
        self._own_address: str | None = None
        self._label_ids: dict[str, str] = {}

    def list_ids(self, query: str, *, spam: bool = False) -> list[tuple[str, str]]:
        """(message id, thread id), newest first."""
        found: list[tuple[str, str]] = []
        page: str | None = None
        while len(found) < MAX_LISTED:
            params = {"q": query, "maxResults": 500, **({"pageToken": page} if page else {}),
                      **({"includeSpamTrash": "true"} if spam else {})}
            reply = self._api.request("GET", f"{_URL}/messages", params=params)
            found += [(m["id"], m["threadId"]) for m in reply.get("messages", [])]
            page = reply.get("nextPageToken")
            if not page:
                break
        return found

    def has_written_to(self, address: str) -> bool:
        """Whether the user ever sent an email to this address."""
        if not re.fullmatch(r"[\w.+-]+@[\w.-]+", address):
            return False  # it comes from an email: never let it change the search
        reply = self._api.request("GET", f"{_URL}/messages", params={
            "q": f"in:sent to:{address}", "maxResults": 5})
        # The search also finds similar addresses, so compare the real recipients.
        return any(address.lower() in self._recipients(m["id"])
                   for m in reply.get("messages", []))

    def _recipients(self, message_id: str) -> set[str]:
        message = self._api.request("GET", f"{_URL}/messages/{quote(message_id, safe='')}", params={
            "format": "metadata", "metadataHeaders": ["To", "Cc", "Bcc"]})
        values = [h["value"] for h in message.get("payload", {}).get("headers", [])
                  if h["name"].lower() in {"to", "cc", "bcc"}]
        return {found.lower() for _, found in getaddresses(values)}

    def get_message(self, message_id: str) -> dict:
        return self._api.request("GET", f"{_URL}/messages/{quote(message_id, safe='')}",
                                 params={"format": "full"})

    def own_address(self) -> str:
        if not self._own_address:
            self._own_address = self._api.request("GET", f"{_URL}/profile")["emailAddress"]
        return self._own_address

    def add_report(self, subject: str, body: str, message_id: str) -> dict:
        """Place a message in the user's own inbox. Nothing is sent, to anyone."""
        if not self._can_report():
            raise WriteBlocked("Google does not allow reports yet")
        message = EmailMessage()
        message["From"] = formataddr(("BroBot", self.own_address()))
        message["To"], message["Subject"] = self.own_address(), subject
        message["Message-ID"] = f"<{message_id}>"
        message.set_content(body)
        return self._api.request("POST", f"{_URL}/messages", body={
            "raw": base64.urlsafe_b64encode(message.as_bytes()).decode(),
            "labelIds": ["INBOX", "UNREAD"]}, retry=False)

    def thread_state(self, thread_id: str) -> list[dict]:
        """Labels and time of every message in a conversation, without its content."""
        reply = self._api.request("GET", f"{_URL}/threads/{quote(thread_id, safe='')}",
                                  params={"format": "minimal"})
        return [{"id": m["id"], "labels": set(m.get("labelIds", [])),
                 "at": datetime.fromtimestamp(int(m["internalDate"]) / 1000, timezone.utc)}
                for m in reply.get("messages", [])]

    def _draft_body(self, envelope: "Envelope", text: str, thread_id: str) -> dict:
        if not self._can_write():
            raise WriteBlocked("dry-run mode: Gmail was not changed")
        if not envelope.to:
            raise ValueError("this email has no address to reply to")
        message = EmailMessage()
        message["From"] = self.own_address()
        message["To"] = ", ".join(formataddr(person) for person in envelope.to)
        message["Subject"] = envelope.subject
        if envelope.in_reply_to:
            message["In-Reply-To"] = envelope.in_reply_to
            message["References"] = envelope.references
        message.set_content(text)
        return {"message": {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode(),
                            "threadId": thread_id}}

    def add_draft(self, envelope: "Envelope", text: str, thread_id: str) -> tuple[str, str]:
        """Save an unsent reply in Gmail's Drafts. Only the user can send it, in Gmail.

        Returns the ids of the draft and of its message.
        """
        reply = self._api.request("POST", f"{_URL}/drafts", retry=False,
                                  body=self._draft_body(envelope, text, thread_id))
        return reply["id"], reply["message"]["id"]

    def change_draft(self, draft_id: str, message_id: str, envelope: "Envelope", text: str,
                     thread_id: str) -> str:
        """New text for a draft of this app, unless the user changed or sent it in Gmail."""
        body = self._draft_body(envelope, text, thread_id)
        url = f"{_URL}/drafts/{quote(draft_id, safe='')}"
        try:
            current = self._api.request("GET", url, params={"format": "minimal"})
        except GoogleError as error:
            if error.status != 404:
                raise
            raise WriteBlocked("This draft is no longer in Gmail. You may have sent it.") from error
        if current["message"]["id"] != message_id:
            raise WriteBlocked("You changed this draft in Gmail, so please continue there.")
        return self._api.request("PUT", url, body=body)["message"]["id"]

    def get_labels(self, message_id: str) -> set[str]:
        reply = self._api.request("GET", f"{_URL}/messages/{quote(message_id, safe='')}",
                                  params={"format": "minimal"})
        return set(reply.get("labelIds", []))

    def _ai_label_ids(self) -> dict[str, str]:
        if len(self._label_ids) < len(AI_LABELS):
            existing = {label["name"]: label["id"] for label in
                        self._api.request("GET", f"{_URL}/labels").get("labels", [])}
            for name in AI_LABELS:
                if name not in existing:
                    created = self._api.request("POST", f"{_URL}/labels", body={
                        "name": name, "labelListVisibility": "labelShow",
                        "messageListVisibility": "show"})
                    existing[name] = created["id"]
            self._label_ids = {name: existing[name] for name in AI_LABELS}
        return self._label_ids

    def modify(self, message_id: str, *, ai_labels: set[str] | None = None,
               unread: bool | None = None) -> None:
        """Set the AI labels and/or the unread state. Nothing else can be changed."""
        if not self._can_write():
            raise WriteBlocked("dry-run mode: Gmail was not changed")
        if ai_labels and not ai_labels <= set(AI_LABELS):
            raise WriteBlocked("only AI/ labels may be changed")
        add: list[str] = []
        remove: list[str] = []
        if ai_labels is not None:
            for name, label_id in self._ai_label_ids().items():
                (add if name in ai_labels else remove).append(label_id)
        if unread is not None:
            (add if unread else remove).append("UNREAD")
        try:
            self._api.request("POST", f"{_URL}/messages/{quote(message_id, safe='')}/modify",
                              body={"addLabelIds": add, "removeLabelIds": remove})
        except GoogleError:
            self._label_ids = {}  # a label may have been deleted in Gmail; look them up again
            raise
