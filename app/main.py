"""Application entry point: .venv/bin/python -m app.main"""
import hashlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api import auth, calendar, clocks, dashboard, emails, google, spam, todo, training
from app.api.deps import require_login
from app.config import get_config
from app.container import Services, build_services
from app.scheduler.jobs import SyncScheduler
from app.scheduler.sync import SyncService
from app.security.headers import SecurityMiddleware
from app.security.sessions import LoginLimiter
from app.services.gmail import WriteBlocked
from app.services.google_auth import GoogleError, GoogleNotConnected
from app.services.retry import TemporaryError
from app.services.user_settings import load_settings

STATIC = Path(__file__).parent / "static"


def _error(status: int):
    async def handler(_request: Request, error: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status)
    return handler


async def _invalid_input(_request: Request, error: RequestValidationError) -> JSONResponse:
    """FastAPI's own answer repeats the input, which may be a Google secret."""
    return JSONResponse({"detail": [
        {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in error.errors()]}, 422)


def page_version() -> str:
    """Changes with every page file, so that open pages notice an update."""
    files = sorted(path for path in STATIC.iterdir() if path.is_file())
    return hashlib.sha256(b"".join(path.read_bytes() for path in files)).hexdigest()[:16]


def create_app(services: Services, *, start_scheduler: bool = True) -> FastAPI:
    sync = SyncService(services)
    with services.sessions() as db:
        interval = load_settings(db, services.config.ollama_model).interval_minutes
    scheduler = SyncScheduler(sync, interval)
    sync.remote.on_interval = scheduler.set_interval

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_scheduler:
            scheduler.start()
        yield
        if start_scheduler:
            scheduler.stop()

    app = FastAPI(title="BroBot", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.services, app.state.sync, app.state.scheduler = services, sync, scheduler
    app.state.limiter, app.state.version = LoginLimiter(), page_version()
    app.add_exception_handler(RequestValidationError, _invalid_input)
    app.add_exception_handler(WriteBlocked, _error(409))
    app.add_exception_handler(GoogleNotConnected, _error(409))
    app.add_exception_handler(GoogleError, _error(502))
    app.add_exception_handler(TemporaryError, _error(503))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=services.config.host_list)
    app.add_middleware(SecurityMiddleware)

    app.include_router(auth.router)
    private = APIRouter(prefix="/api", dependencies=[Depends(require_login)])
    for module in (emails, calendar, clocks, dashboard, google, spam, todo, training):
        private.include_router(module.router)
    app.include_router(private)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # These log full request addresses, or a line for every job.
    for name in ("httpx", "httpcore", "apscheduler"):
        logging.getLogger(name).setLevel(logging.WARNING)
    config = get_config()
    uvicorn.run(create_app(build_services(config)), host=config.bind_host, port=config.bind_port,
                access_log=False, server_header=False, timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
