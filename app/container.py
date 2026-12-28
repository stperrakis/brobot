"""Builds the shared services once, at startup."""
from dataclasses import dataclass

import httpx
from sqlalchemy.orm import sessionmaker

from app.config import Config
from app.database import init_schema, make_engine, make_session_factory
from app.services.calendar import CalendarClient
from app.services.gmail import GmailClient
from app.services.google_auth import GoogleApi, GoogleAuth
from app.services.google_connect import GoogleConnect
from app.services.ollama import OllamaClient


@dataclass(frozen=True)
class Services:
    config: Config
    sessions: sessionmaker
    auth: GoogleAuth
    connect: GoogleConnect
    gmail: GmailClient
    calendar: CalendarClient
    ollama: OllamaClient

    @property
    def live(self) -> bool:
        """Changes need DRY_RUN=false and a Google authorization that allows them."""
        return not self.config.dry_run and self.auth.can_write()


def build_services(config: Config, *, google_transport: httpx.BaseTransport | None = None,
                   ollama_transport: httpx.BaseTransport | None = None,
                   **retry_options) -> Services:
    engine = make_engine(config.data_dir / "assistant.db")
    init_schema(engine)
    http = httpx.Client(timeout=30, transport=google_transport)
    auth = GoogleAuth(config.secrets_dir, http)
    api = GoogleApi(auth, http, **retry_options)

    def can_write() -> bool:
        return not config.dry_run and auth.can_write()

    return Services(
        config=config, sessions=make_session_factory(engine), auth=auth,
        connect=GoogleConnect(auth, http),
        gmail=GmailClient(api, can_write, auth.can_report),
        calendar=CalendarClient(api, config.calendar_id, config.tz, can_write),
        ollama=OllamaClient(config.ollama_url, timeout=config.ollama_timeout,
                            threads=config.ollama_threads, num_ctx=config.ollama_num_ctx,
                            transport=ollama_transport))
