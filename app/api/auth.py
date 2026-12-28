from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.deps import Db, ServicesDep
from app.security.passwords import verify_password
from app.security.sessions import COOKIE, create_session, end_session, is_valid
from app.services import audit
from app.services.user_settings import load_settings

router = APIRouter(prefix="/api")


class Login(BaseModel):
    password: str = Field(max_length=200)


@router.get("/session")
def session_state(request: Request, db: Db, services: ServicesDep) -> dict:
    return {"logged_in": is_valid(db, request.cookies.get(COOKIE)),
            "timezone": services.config.timezone,
            "name": load_settings(db, services.config.ollama_model).assistant_name}


@router.post("/login")
def login(body: Login, request: Request, response: Response, services: ServicesDep) -> dict:
    config = services.config
    if not config.dashboard_password_hash:
        raise HTTPException(503, "No password is set. Run: python -m scripts.set_password")
    limiter = request.app.state.limiter
    if not limiter.allow():
        raise HTTPException(429, "Too many attempts. Wait 10 minutes.")
    accepted = verify_password(body.password, config.dashboard_password_hash)
    # Own transaction: the failed attempt must stay recorded although we answer 401.
    with services.sessions.begin() as db:
        audit.record(db, "user", "login" if accepted else "login_failed",
                     request.client.host if request.client else "")
        token = create_session(db, config.session_hours) if accepted else ""
    if not accepted:
        raise HTTPException(401, "Wrong password")
    limiter.reset()
    response.set_cookie(COOKIE, token, max_age=config.session_hours * 3600, httponly=True,
                        samesite="strict", secure=config.cookie_secure)
    return {"logged_in": True}


@router.post("/logout")
def logout(request: Request, response: Response, db: Db) -> dict:
    end_session(db, request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE)
    return {"logged_in": False}
