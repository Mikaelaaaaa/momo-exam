"""HTTP API of the meeting agent. Every route but /healthz, /readyz and the web router needs `Authorization: Bearer <JWT>`;
an invalid token is 401 before the model is called. A thread_id that does not exist or belongs to someone else is 404."""
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel

from q2 import audit, web
from q2.cards import render
from q2.domain import Submission
from q2.graph import TaskManager
from q2.store import IssueStore

SEED = Path(__file__).resolve().parent / "seed"


@dataclass
class Settings:
    jwt_secret: str
    gateway_key: str
    data_dir: Path
    dev_login: bool
    model: object
    users: dict


class TextBody(BaseModel):
    text: str


class CardIndex:
    """thread_id to (sub, kind, content sha256), in the checkpoint database. Owner checks, P7's list and paste dedup."""

    def __init__(self, conn):
        raise NotImplementedError

    def find(self, sub, content_hash):
        """thread_id of this user's earlier card for the same pasted content, or None."""
        raise NotImplementedError

    def add(self, thread_id, sub, kind, content_hash):
        raise NotImplementedError

    def owner(self, thread_id):
        """sub that owns the thread, or None when it does not exist."""
        raise NotImplementedError

    def mine(self, sub):
        """[{thread_id, kind}] of this user's cards, newest first."""
        raise NotImplementedError


def create_app(settings):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = IssueStore.from_fixture(settings.data_dir / "issues.db", SEED / "issues.json")
    conn = sqlite3.connect(settings.data_dir / "checkpoints.db", check_same_thread=False)
    app = FastAPI(title="meeting-agent")
    app.state.settings = settings
    app.state.store = store
    app.state.model = settings.model
    app.state.conn = conn
    app.state.index = CardIndex(conn)
    app.state.tm = TaskManager(settings.model, store, settings.users, SqliteSaver(conn))
    app.include_router(router)
    app.include_router(web.router)
    audit.install(app)
    return app


def app_from_env():
    """For `uvicorn --factory q2.api:app_from_env`. Reads JWT_SECRET, GATEWAY_API_KEY, GATEWAY_BASE_URL, MODEL_NAME,
    DATA_DIR, DEV_LOGIN ("1" enables it) and MODEL ("gateway", or "mock" with MOCK_FIXTURES pointing at the fixtures)."""
    raise NotImplementedError


def current_claims(request: Request):
    """Verify the bearer token against settings.jwt_secret; HTTPException 401 when missing or invalid.
    Notes claims for the audit line."""
    raise NotImplementedError


router = APIRouter()


@router.post("/meetings")
def post_meeting(body: TextBody, request: Request):
    """Flow A. 201 {thread_id, proposal} for new content; 200 with the earlier thread_id and no model call when the
    same user pasted the same content (sha256 of the text) before."""
    raise NotImplementedError


@router.post("/requests")
def post_request(body: TextBody, request: Request):
    """Flow B. 200 {thread_id, proposal}."""
    raise NotImplementedError


@router.get("/cards")
def list_cards(request: Request):
    """P7: [{thread_id, kind, status}] of the caller's cards."""
    raise NotImplementedError


@router.get("/cards/{thread_id}")
def get_card(thread_id: str, request: Request):
    """{thread_id, kind, status, proposal, result}."""
    raise NotImplementedError


@router.get("/cards/{thread_id}/card")
def get_card_view(thread_id: str, request: Request):
    """The rendered card for the front end: cards.render(thread_id, TaskManager.card(thread_id))."""
    raise NotImplementedError


@router.post("/cards/{thread_id}/submit")
def submit_card(thread_id: str, body: Submission, request: Request):
    """SubmitResult. A second submit returns the first result."""
    raise NotImplementedError


@router.post("/cards/{thread_id}/cancel")
def cancel_card(thread_id: str, request: Request):
    """SubmitResult with status "cancelled"."""
    raise NotImplementedError


@router.get("/issues/mine")
def my_issues(request: Request, q: str = ""):
    """P6: IssueTools.search_my_issues(q)."""
    raise NotImplementedError


@router.get("/healthz")
def healthz():
    """200 while the process is alive. Checks nothing else."""
    raise NotImplementedError


@router.get("/readyz")
def readyz(request: Request):
    """200 when both the issue store and the checkpoint database answer; 503 on sqlite3.Error."""
    raise NotImplementedError
