"""The static front end (P1 to P7) and the development-only login. Handlers read request.app.state.settings."""
from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter()


class LoginBody(BaseModel):
    sub: str


@router.get("/")
def index():
    """Serve src/q2/static/index.html, which renders card text with textContent only."""
    raise NotImplementedError


@router.post("/dev/login")
def dev_login(body: LoginBody, request: Request):
    """404 unless settings.dev_login; otherwise {"token": issue_token(user)} for a known sub."""
    raise NotImplementedError
