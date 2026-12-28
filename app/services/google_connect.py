"""Signing in to Google in the browser, for the dashboard and for scripts.google_auth."""
import base64
import hashlib
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx

from app.services.google_auth import (
    AUTH_URL, READ_SCOPES, REPORT_SCOPE, TOKEN_URL, WRITE_SCOPES, GoogleAuth, GoogleNotConnected,
    client_from,
)
from app.services.retry import TemporaryError

SCOPES = {"read": READ_SCOPES, "reports": (*READ_SCOPES, REPORT_SCOPE), "live": WRITE_SCOPES}
WAIT_SECONDS = 600
_CLIENT_ID = re.compile(r"[\w.-]{5,200}\.apps\.googleusercontent\.com")
_PROFILE = "https://gmail.googleapis.com/gmail/v1/users/me/profile"


@dataclass(frozen=True)
class SignIn:
    """One attempt. The verifier proves to Google that the same program finishes it."""

    client: tuple[str, str] = field(repr=False)
    access: str
    redirect: str
    new_client: bool = False
    state: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(64), repr=False)
    expires: float = field(default_factory=lambda: time.monotonic() + WAIT_SECONDS)

    def url(self) -> str:
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest())
        return AUTH_URL + "?" + urlencode({
            "client_id": self.client[0], "redirect_uri": self.redirect, "response_type": "code",
            "scope": " ".join(SCOPES[self.access]), "state": self.state, "access_type": "offline",
            "prompt": "consent", "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256"})


def exchange(http: httpx.Client, attempt: SignIn, code: str) -> dict:
    """The token for token.json."""
    reply = _send(lambda: http.post(TOKEN_URL, data={
        "client_id": attempt.client[0], "client_secret": attempt.client[1], "code": code,
        "code_verifier": attempt.verifier, "grant_type": "authorization_code",
        "redirect_uri": attempt.redirect}))
    if reply.status_code != 200:
        raise GoogleNotConnected(
            "Google refused the sign-in. Try again. If it happens again, download a new JSON file "
            "from Google and choose it here.")
    token = reply.json()
    if (not set(SCOPES[attempt.access]) <= set(token.get("scope", "").split())
            or "refresh_token" not in token):
        raise GoogleNotConnected("Some permissions were not ticked. Try again and tick every box.")
    return {"access_token": token["access_token"], "refresh_token": token["refresh_token"],
            "expires_at": time.time() + token.get("expires_in", 3600), "scope": token["scope"]}


def _send(request: Callable[[], httpx.Response]) -> httpx.Response:
    try:
        reply = request()
    except httpx.TransportError as error:
        raise TemporaryError(f"network error: {type(error).__name__}") from error
    if reply.status_code == 429 or reply.status_code >= 500:
        raise TemporaryError(f"Google returned {reply.status_code}. Try again in a minute.")
    return reply


class GoogleConnect:
    """Nothing is saved before everything worked, so a failed attempt breaks no connection."""

    def __init__(self, auth: GoogleAuth, http: httpx.Client):
        self._auth, self._http = auth, http
        self._attempt: SignIn | None = None
        self._lock = threading.Lock()

    def begin(self, access: str, redirect: str, uploaded: object = None) -> SignIn:
        """The user continues at its url(). `uploaded` is the content of the JSON file."""
        client = self._auth.client() if uploaded is None else client_from(uploaded)
        if uploaded is not None and not _CLIENT_ID.fullmatch(client[0]):
            raise GoogleNotConnected("This file has no valid Google client ID")
        attempt = SignIn(client, access, redirect, new_client=uploaded is not None)
        with self._lock:
            self._attempt = attempt
        return attempt

    def finish(self, state: str, code: str, known_address: str | None) -> tuple[str, str]:
        """(address, access) of the account that is connected now."""
        with self._lock:
            attempt = self._attempt
            if (attempt is None or time.monotonic() > attempt.expires
                    or not secrets.compare_digest(state.encode(), attempt.state.encode())):
                raise GoogleNotConnected("This sign-in is no longer valid. Please start it again.")
            self._attempt = None
        token = exchange(self._http, attempt, code)
        address = self._address(token["access_token"])
        if known_address and address.lower() != known_address.lower():
            raise GoogleNotConnected(
                f"The assistant already works with {known_address}. Nothing was changed. "
                "Try again and choose that account.")
        self._auth.save(token, attempt.client if attempt.new_client else None)
        return address, attempt.access

    def _address(self, access_token: str) -> str:
        reply = _send(lambda: self._http.get(
            _PROFILE, headers={"Authorization": f"Bearer {access_token}"}))
        if reply.status_code != 200:
            raise GoogleNotConnected("Gmail could not be opened. Enable the Gmail API in your Google "
                                     "project (step 2 of “Connect Google” in docs/google.md).")
        return reply.json()["emailAddress"]
