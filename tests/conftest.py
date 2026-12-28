"""A fake Google and a fake Ollama. No test touches the network or a real account."""
import base64
import json
import time
from datetime import datetime, timezone
from email import message_from_bytes, policy
from urllib.parse import parse_qsl, unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Config
from app.container import build_services
from app.main import create_app
from app.scheduler.sync import SyncService
from app.security.passwords import hash_password
from app.services.google_auth import READ_SCOPES, WRITE_SCOPES

PASSWORD = "correct horse battery"
PASSWORD_HASH = hash_password(PASSWORD)
HEADERS = {"X-Requested-With": "brobot"}


class FakeGoogle:
    def __init__(self):
        self.messages: dict[str, dict] = {}
        self.labels = {"INBOX": "INBOX"}
        self.events: dict[str, dict] = {}
        self.writes: list[tuple[str, str]] = []
        self.written_to: set[str] = set()
        self.failures: list[httpx.Response] = []
        self.requests = 0
        self.reports: list = []
        self.drafts: list = []
        self.draft_ids: dict[str, str] = {}
        self.lose_answers = False
        self.refreshes = 0
        self.address = "me@gmail.com"
        self.exchanges: list[dict] = []
        self.grant = httpx.Response(400)

    def add(self, key, *, sender="News <news@weekly.example>", subject="Weekly 712",
            text="Articles about asyncio.", bulk=True, labels=("INBOX", "UNREAD"),
            extra_headers=()):
        headers = {"From": sender, "To": "me@example.org", "Subject": subject,
                   **({"List-Unsubscribe": "<https://x.example>"} if bulk else {})}
        data = base64.urlsafe_b64encode(text.encode()).decode()
        self.messages[key] = {
            "id": key, "threadId": f"t-{key}", "labelIds": list(labels),
            "internalDate": str(int(datetime(2026, 12, 28, 9, tzinfo=timezone.utc).timestamp() * 1000)),
            "payload": {"mimeType": "text/plain", "body": {"data": data},
                        "headers": [{"name": k, "value": v} for k, v in
                                    (*headers.items(), *extra_headers)]}}

    def names(self, key):
        by_id = {v: k for k, v in self.labels.items()}
        return {by_id.get(i, i) for i in self.messages[key]["labelIds"]}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        if self.failures:
            return self.failures.pop(0)
        path, method = unquote(request.url.path), request.method
        if path == "/token":
            form = dict(parse_qsl(request.content.decode()))
            if form["grant_type"] == "authorization_code":
                self.exchanges.append(form)
                return self.grant
            self.refreshes += 1
            return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})
        body = json.loads(request.content) if request.content else {}
        if method != "GET":
            self.writes.append((method, path))
        if "/calendars/" in path:
            return self._calendar(request, path, body)
        tail = path.split("/users/me/")[1].split("/")
        if tail == ["profile"]:
            return (httpx.Response(200, json={"emailAddress": self.address}) if self.address
                    else httpx.Response(403, json={"error": {}}))
        if tail == ["messages"] and method == "POST":
            key = f"report{len(self.reports)}"
            self.reports.append(message_from_bytes(base64.urlsafe_b64decode(body["raw"]),
                                                   policy=policy.default))
            self.add(key, subject=self.reports[-1]["Subject"], labels=body["labelIds"],
                     extra_headers=(("Message-ID", self.reports[-1]["Message-ID"]),))
            if self.lose_answers:
                raise httpx.ReadTimeout("lost")
            return httpx.Response(200, json={"id": key, "threadId": f"t-{key}"})
        if tail[0] == "threads":
            return httpx.Response(200, json={"messages": [
                {k: m[k] for k in ("id", "labelIds", "internalDate")}
                for m in self.messages.values() if m["threadId"] == tail[1]]})
        if tail[0] == "drafts" and len(tail) == 2:
            message_id = self.draft_ids.get(tail[1])
            if message_id not in self.messages:
                return httpx.Response(404, json={"error": {"code": 404}})
            if method == "PUT":
                self.drafts.append(message_from_bytes(
                    base64.urlsafe_b64decode(body["message"]["raw"]), policy=policy.default))
                self.messages[message_id + "+"] = {**self.messages.pop(message_id),
                                                   "id": message_id + "+"}
                message_id = self.draft_ids[tail[1]] = message_id + "+"
            return httpx.Response(200, json={"id": tail[1], "message": {"id": message_id}})
        if tail == ["drafts"] and method == "POST":
            key = f"draft{len(self.drafts)}"
            self.drafts.append(message_from_bytes(
                base64.urlsafe_b64decode(body["message"]["raw"]), policy=policy.default))
            self.add(key, labels=("DRAFT",))
            self.messages[key]["threadId"] = body["message"]["threadId"]
            self.draft_ids[f"d-{key}"] = key
            if self.lose_answers:
                raise httpx.ReadTimeout("lost")
            return httpx.Response(200, json={"id": f"d-{key}", "message": {"id": key}})
        if tail[0] == "labels":
            if method == "POST":
                self.labels[body["name"]] = f"L{len(self.labels)}"
                return httpx.Response(200, json={"id": self.labels[body["name"]]})
            return httpx.Response(200, json={"labels": [
                {"name": n, "id": i} for n, i in self.labels.items()]})
        if len(tail) == 1:
            query = request.url.params["q"]
            if query.startswith("in:sent to:"):
                wanted = query.removeprefix("in:sent to:")
                return httpx.Response(200, json={"messages": [
                    {"id": f"sent:{a}"} for a in self.written_to if wanted in a]})
            if query.startswith("rfc822msgid:"):
                return httpx.Response(200, json={"messages": [
                    {"id": m["id"], "threadId": m["threadId"]} for m in self.messages.values()
                    if {"name": "Message-ID", "value": f"<{query.partition(':')[2]}>"}
                    in m["payload"]["headers"]]})
            if query.startswith("in:sent in:inbox"):
                return httpx.Response(200, json={"messages": [
                    {"id": m["id"], "threadId": m["threadId"]}
                    for m in reversed(self.messages.values())
                    if {"SENT", "INBOX"} <= set(m["labelIds"])]})
            if query.startswith("in:sent after:"):  # newest first, like Gmail
                since = int(query.rpartition(":")[2]) * 1000
                return httpx.Response(200, json={"messages": [
                    {"id": m["id"], "threadId": m["threadId"]}
                    for m in reversed(self.messages.values())
                    if "SENT" in m["labelIds"] and int(m["internalDate"]) >= since]})
            if "in:spam" in query:
                assert request.url.params["includeSpamTrash"] == "true"
            wanted = ("UNREAD" if "is:unread" in query else
                      "SPAM" if "in:spam" in query else "INBOX")
            return httpx.Response(200, json={"messages": [
                {"id": m["id"], "threadId": m["threadId"]} for m in self.messages.values()
                if wanted in m["labelIds"]]})
        if tail[1].startswith("sent:"):
            return httpx.Response(200, json={"payload": {"headers": [
                {"name": "To", "value": f"Someone <{tail[1].removeprefix('sent:')}>"}]}})
        message = self.messages.get(tail[1])
        if message is None:
            return httpx.Response(404, json={"error": {"code": 404}})
        if len(tail) == 3:
            kept = [i for i in message["labelIds"] if i not in body["removeLabelIds"]]
            message["labelIds"] = [*kept, *(i for i in body["addLabelIds"] if i not in kept)]
        return httpx.Response(200, json=message)

    def _calendar(self, request, path, body):
        method = request.method
        event_id = path.split("/events")[1].strip("/")
        if method == "GET":
            if "updatedMin" in request.url.params:
                return httpx.Response(200, json={"items": [
                    e for e in self.events.values() if "created" in e]})
            return httpx.Response(200, json={"items": [
                e for e in self.events.values() if not e.get("hidden")]})
        if method == "POST":
            if body["id"] in self.events:
                return httpx.Response(409, json={"error": {}})
            self.events[body["id"]] = body
        elif event_id not in self.events:
            return httpx.Response(404, json={"error": {}})
        elif method == "PATCH":
            self.events[event_id] = {**self.events[event_id], **body}
        else:
            del self.events[event_id]
            return httpx.Response(204)
        return httpx.Response(200, json={})


class FakeOllama:
    def __init__(self):
        self.replies: list = []
        self.answer: dict = {}
        self.prompts: list[str] = []
        self.system_prompts: list[str] = []
        self.on_chat = lambda: None

    def __call__(self, request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:3b"}]})
        body = json.loads(request.content)
        if "messages" not in body:
            return httpx.Response(200, json={})
        self.prompts.append(body["messages"][-1]["content"])
        self.system_prompts.append(body["messages"][0]["content"])
        self.on_chat()
        reply = self.replies.pop(0) if self.replies else model_answer(**self.answer)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(200, json={"message": {"content": reply}})


def model_answer(**changes) -> str:
    base = dict(summary="Weekly news", topic="other", action_required=False, reply_required=False,
                deadline=None, suggested_task=None, event_title=None, event_start=None,
                event_end=None, event_location=None, classification="NEWSLETTER",
                importance="low", confidence=0.99, explanation="Periodic articles")
    return json.dumps({**base, **changes})


class World:
    def __init__(self, folder, *, dry_run=False, scopes=WRITE_SCOPES):
        self.google, self.ollama = FakeGoogle(), FakeOllama()
        secrets = folder / "secrets"
        secrets.mkdir()
        (secrets / "credentials.json").write_text(json.dumps(
            {"installed": {"client_id": "id", "client_secret": "secret"}}))
        self.token_path = secrets / "token.json"
        self.token_path.write_text(json.dumps({
            "access_token": "old", "refresh_token": "refresh", "scope": " ".join(scopes),
            "expires_at": time.time() + 3600}))
        config = Config(_env_file=None, dry_run=dry_run, data_dir=folder / "data",
                        secrets_dir=secrets, dashboard_password_hash=PASSWORD_HASH,
                        allowed_hosts="testserver")
        self.sleeps: list[float] = []
        self.services = build_services(
            config, google_transport=httpx.MockTransport(self.google),
            ollama_transport=httpx.MockTransport(self.ollama), sleep=self.sleeps.append)
        self.sync = SyncService(self.services)

    def client(self, login=True) -> TestClient:
        client = TestClient(create_app(self.services, start_scheduler=False), headers=HEADERS)
        if login:
            assert client.post("/api/login", json={"password": PASSWORD}).status_code == 200
        return client


@pytest.fixture
def make_world(tmp_path):
    return lambda **options: World(tmp_path, **options)


@pytest.fixture
def world(make_world):
    return make_world()


@pytest.fixture
def dry_world(make_world):
    return make_world(dry_run=True, scopes=READ_SCOPES)
