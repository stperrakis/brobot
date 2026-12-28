"""Google OAuth tokens and authenticated requests, without the large Google SDK."""
import json
import os
import threading
import time
from pathlib import Path

import httpx

from app.services.retry import TemporaryError, with_retry

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
_SCOPE = "https://www.googleapis.com/auth/"
READ_SCOPES = (_SCOPE + "gmail.readonly", _SCOPE + "calendar.events.readonly")
REPORT_SCOPE = _SCOPE + "gmail.insert"  # may add messages to this mailbox, cannot send
WRITE_SCOPES = (_SCOPE + "gmail.modify", _SCOPE + "calendar.events")
_RATE_REASONS = {"rateLimitExceeded", "userRateLimitExceeded", "backendError"}


class GoogleNotConnected(Exception):
    """No usable authorization: the user must connect Google again."""


class GoogleError(Exception):
    def __init__(self, status: int, reason: str = ""):
        super().__init__(f"Google API error {status} {reason}".strip())
        self.status = status


def write_private(path: Path, content: str) -> None:
    """Atomic write, readable only by the current user."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(content)
    os.replace(temporary, path)


def client_from(data: object) -> tuple[str, str]:
    """Client ID and secret from the content of the file that Google offers."""
    try:
        client = data["installed"]["client_id"], data["installed"]["client_secret"]
    except (KeyError, TypeError) as error:
        raise GoogleNotConnected("This is not the JSON file of a “Desktop app” client") from error
    if not all(isinstance(value, str) and value for value in client):
        raise GoogleNotConnected("This is not the JSON file of a “Desktop app” client")
    return client


def read_client_secrets(path: Path) -> tuple[str, str]:
    try:
        return client_from(json.loads(path.read_text()))
    except FileNotFoundError as error:
        raise GoogleNotConnected("Choose the JSON file from Google first") from error
    except ValueError as error:
        raise GoogleNotConnected("credentials.json is damaged") from error


class GoogleAuth:
    def __init__(self, secrets_dir: Path, http: httpx.Client):
        self._credentials = secrets_dir / "credentials.json"
        self._token_path = secrets_dir / "token.json"
        self._http = http
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            return json.loads(self._token_path.read_text())
        except FileNotFoundError as error:
            raise GoogleNotConnected("Google is not connected yet") from error
        except ValueError as error:
            raise GoogleNotConnected("token.json is damaged; connect Google again") from error

    def _granted(self) -> set[str]:
        try:
            return set(self._load().get("scope", "").split())
        except GoogleNotConnected:
            return set()

    def can_write(self) -> bool:
        return self._granted().issuperset(WRITE_SCOPES)

    def can_report(self) -> bool:
        return not self._granted().isdisjoint({REPORT_SCOPE, WRITE_SCOPES[0]})

    def has_client(self) -> bool:
        return self._credentials.exists()

    def client(self) -> tuple[str, str]:
        return read_client_secrets(self._credentials)

    def save(self, token: dict, client: tuple[str, str] | None) -> None:
        """A new connection, with a new client if there is one."""
        with self._lock:  # or a refresh of the old token could overwrite the new one
            if client:
                write_private(self._credentials, json.dumps(
                    {"installed": {"client_id": client[0], "client_secret": client[1]}}))
            write_private(self._token_path, json.dumps(token))

    def is_connected(self) -> bool:
        return self._token_path.exists()

    def access_token(self, *, force_refresh: bool = False) -> str:
        with self._lock:
            token = self._load()
            if not force_refresh and token.get("expires_at", 0) > time.time() + 60:
                return token["access_token"]
            client_id, client_secret = read_client_secrets(self._credentials)
            fresh = with_retry(lambda: self._refresh(client_id, client_secret,
                                                     token["refresh_token"]))
            updated = {**token, "access_token": fresh["access_token"],
                       "expires_at": time.time() + fresh.get("expires_in", 3600),
                       "scope": fresh.get("scope", token.get("scope", "")),
                       "refresh_token": fresh.get("refresh_token", token["refresh_token"])}
            write_private(self._token_path, json.dumps(updated))
            return updated["access_token"]

    def _refresh(self, client_id: str, client_secret: str, refresh_token: str) -> dict:
        try:
            response = self._http.post(TOKEN_URL, data={
                "client_id": client_id, "client_secret": client_secret,
                "refresh_token": refresh_token, "grant_type": "refresh_token"})
        except httpx.TransportError as error:
            raise TemporaryError(f"network error: {type(error).__name__}") from error
        if response.status_code == 429 or response.status_code >= 500:
            raise TemporaryError(f"Google sign-in returned {response.status_code}")
        if response.status_code != 200:
            raise GoogleNotConnected("Google access expired or was revoked; connect it again")
        return response.json()


class GoogleApi:
    """Sends requests, refreshes the token on 401 and retries temporary failures."""

    def __init__(self, auth: GoogleAuth, http: httpx.Client, **retry_options):
        self._auth = auth
        self._http = http
        self._retry_options = retry_options

    def request(self, method: str, url: str, *, params: dict | None = None,
                body: dict | None = None, retry: bool = True) -> dict:
        """Without `retry` for additions that Google would make twice if its answer was lost."""
        refreshed = False

        def send() -> dict:
            nonlocal refreshed
            response = self._send_once(method, url, params, body, self._auth.access_token())
            if response.status_code == 401 and not refreshed:
                refreshed = True
                token = self._auth.access_token(force_refresh=True)
                response = self._send_once(method, url, params, body, token)
            return _parse(response)

        return with_retry(send, **self._retry_options) if retry else send()

    def _send_once(self, method, url, params, body, token) -> httpx.Response:
        try:
            return self._http.request(method, url, params=params, json=body,
                                      headers={"Authorization": f"Bearer {token}"})
        except httpx.TransportError as error:
            raise TemporaryError(f"network error: {type(error).__name__}") from error


def _parse(response: httpx.Response) -> dict:
    if response.is_success:
        return response.json() if response.content else {}
    try:
        errors = response.json()["error"].get("errors") or [{}]
        reason = str(errors[0].get("reason", ""))
    except (ValueError, KeyError, AttributeError, TypeError):
        reason = ""
    status = response.status_code
    if status == 429 or status >= 500 or (status == 403 and reason in _RATE_REASONS):
        wait = response.headers.get("retry-after", "")
        raise TemporaryError(f"Google API returned {status}", float(wait) if wait.isdigit() else None)
    if status == 401:
        raise GoogleNotConnected("Google rejected the authorization; connect it again")
    raise GoogleError(status, reason)
