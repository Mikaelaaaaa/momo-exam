"""The static front end and password login (D16). Handlers read request.app.state.settings and .throttle."""
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

from q2 import audit
from q2.auth import SESSION_COOKIE, issue_token, same_origin
from q2.passwords import DUMMY_HASH, verify_password

INDEX_HTML = Path(__file__).resolve().parent / "static" / "index.html"
SESSION_SECONDS = 3600

router = APIRouter()


class LoginBody(BaseModel):
    username: str
    password: str


def lock_minutes(throttle):
    return throttle.lock_seconds // 60


@router.get("/")
def index():
    """Serve src/q2/static/index.html, which renders card text with textContent only."""
    return FileResponse(INDEX_HTML, media_type="text/html")


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response):
    """{"name"} and the q2_session cookie holding a JWT for the user. 403 when an Origin header is sent and does not
    match Host; 429 while the username is locked; 401 with one body whether the user is unknown or the password wrong.
    An unknown username is verified against DUMMY_HASH so it takes as long as a known one.
    Notes login {account, outcome} for the audit line, never the password: outcome is ok, wrong_credentials,
    locked_out (this failure locked the account) or rejected_locked (tried while locked)."""
    settings, throttle = request.app.state.settings, request.app.state.throttle
    if "origin" in request.headers and not same_origin(request.headers["origin"], request.headers.get("host")):
        raise HTTPException(403, "來源不符")
    if throttle.locked(body.username):
        audit.note(request, login={"account": body.username, "outcome": "rejected_locked"})
        raise HTTPException(429, f"嘗試次數過多，請 {lock_minutes(throttle)} 分鐘後再試")
    known = body.username in settings.passwords
    stored = settings.passwords[body.username] if known else DUMMY_HASH
    if not (verify_password(body.password, stored) and known):
        throttle.failed(body.username)
        outcome = "locked_out" if throttle.locked(body.username) else "wrong_credentials"
        audit.note(request, login={"account": body.username, "outcome": outcome})
        raise HTTPException(401, "帳號或密碼錯誤")
    throttle.succeeded(body.username)
    audit.note(request, login={"account": body.username, "outcome": "ok"})
    user = settings.users[body.username]
    token = issue_token(user, settings.jwt_secret, int(time.time()), SESSION_SECONDS)
    response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, path="/", secure=settings.cookie_secure,
                        httponly=True, samesite="strict")
    return {"name": user["name"]}


@router.post("/logout", status_code=204)
def logout(request: Request):
    """204 and the q2_session cookie cleared."""
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=request.app.state.settings.cookie_secure,
                           httponly=True, samesite="strict")
    return response
