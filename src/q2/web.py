"""The static front end (P1 to P7) and the development-only login. Handlers read request.app.state.settings."""
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from q2.auth import issue_token

INDEX_HTML = Path(__file__).resolve().parent / "static" / "index.html"

router = APIRouter()


class LoginBody(BaseModel):
    sub: str


@router.get("/")
def index():
    """Serve src/q2/static/index.html, which renders card text with textContent only."""
    return FileResponse(INDEX_HTML, media_type="text/html")


@router.post("/dev/login")
def dev_login(body: LoginBody, request: Request):
    """404 unless settings.dev_login; otherwise {"token": issue_token(user)} for a known sub."""
    settings = request.app.state.settings
    if not settings.dev_login or body.sub not in settings.users:
        raise HTTPException(status_code=404)
    return {"token": issue_token(settings.users[body.sub], settings.jwt_secret, int(time.time()))}
