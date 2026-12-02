"""HTTP API of the meeting agent. Every route but /healthz, /readyz and the web router needs `Authorization: Bearer <JWT>`;
an invalid token is 401 before the model is called. A thread_id that does not exist or belongs to someone else is 404."""
import hashlib
import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

import openai
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel

from q2 import audit, web
from q2.auth import AuthError, verify_token
from q2.cards import render
from q2.domain import Proposal, Submission, load_users
from q2.gateway_model import GatewayModel
from q2.graph import TaskManager
from q2.mock_model import MockModel
from q2.store import IssueStore
from q2.tools import IssueTools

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
        self.conn = conn
        # The connection is shared with SqliteSaver across request threads, so each statement here is serialized.
        self.lock = threading.Lock()
        with self.lock, self.conn:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS card_index (thread_id TEXT PRIMARY KEY, sub TEXT NOT NULL,"
                " kind TEXT NOT NULL, content_hash TEXT NOT NULL)")

    def find(self, sub, content_hash):
        """thread_id of this user's earlier card for the same pasted content, or None."""
        with self.lock:
            row = self.conn.execute(
                "SELECT thread_id FROM card_index WHERE sub = ? AND kind = 'meeting' AND content_hash = ?"
                " ORDER BY rowid LIMIT 1", (sub, content_hash)).fetchone()
        return None if row is None else row[0]

    def add(self, thread_id, sub, kind, content_hash):
        with self.lock, self.conn:
            self.conn.execute("INSERT INTO card_index VALUES (?, ?, ?, ?)", (thread_id, sub, kind, content_hash))

    def owner(self, thread_id):
        """sub that owns the thread, or None when it does not exist."""
        with self.lock:
            row = self.conn.execute("SELECT sub FROM card_index WHERE thread_id = ?", (thread_id,)).fetchone()
        return None if row is None else row[0]

    def mine(self, sub):
        """[{thread_id, kind}] of this user's cards, newest first."""
        with self.lock:
            rows = self.conn.execute(
                "SELECT thread_id, kind FROM card_index WHERE sub = ? ORDER BY rowid DESC", (sub,)).fetchall()
        return [{"thread_id": t, "kind": k} for t, k in rows]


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
    kind = os.environ["MODEL"]
    if kind == "mock":
        model = MockModel.from_fixtures(Path(os.environ["MOCK_FIXTURES"]))
    elif kind == "gateway":
        client = openai.OpenAI(base_url=os.environ["GATEWAY_BASE_URL"], api_key=os.environ["GATEWAY_API_KEY"])
        model = GatewayModel(client, os.environ["MODEL_NAME"])
    else:
        raise ValueError(f"MODEL must be 'gateway' or 'mock', got {kind!r}")
    settings = Settings(jwt_secret=os.environ["JWT_SECRET"], gateway_key=os.environ["GATEWAY_API_KEY"],
                        data_dir=Path(os.environ["DATA_DIR"]), dev_login=os.environ.get("DEV_LOGIN") == "1",
                        model=model, users=load_users(SEED / "users.json"))
    return create_app(settings)


def current_claims(request: Request):
    """Verify the bearer token against settings.jwt_secret; HTTPException 401 when missing or invalid.
    Notes claims for the audit line."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "missing bearer token")
    try:
        claims = verify_token(token, request.app.state.settings.jwt_secret)
    except AuthError as e:
        raise HTTPException(401, "invalid token") from e
    audit.note(request, claims=claims)
    return claims


def owned_card(request, thread_id, claims):
    """TaskManager.card of a thread the caller owns. 404 with one body whether the thread is missing or foreign."""
    if request.app.state.index.owner(thread_id) != claims["sub"]:
        raise HTTPException(404, "card not found")
    audit.note(request, thread_id=thread_id)
    return request.app.state.tm.card(thread_id)


router = APIRouter()


@router.post("/meetings")
def post_meeting(body: TextBody, request: Request, claims: dict = Depends(current_claims)):
    """Flow A. 201 {thread_id, proposal} for new content; 200 with the earlier thread_id and no model call when the
    same user pasted the same content (sha256 of the text) before."""
    audit.note(request, meeting_text=body.text)
    content_hash = hashlib.sha256(body.text.encode("utf-8")).hexdigest()
    index, tm = request.app.state.index, request.app.state.tm
    thread_id = index.find(claims["sub"], content_hash)
    if thread_id is not None:
        proposal = Proposal.model_validate(tm.card(thread_id)["proposal"])
        code = 200
    else:
        thread_id = str(uuid.uuid4())
        proposal = tm.propose(thread_id, claims["sub"], "meeting", body.text)
        index.add(thread_id, claims["sub"], "meeting", content_hash)
        code = 201
    audit.note(request, thread_id=thread_id, proposal=proposal)
    return JSONResponse({"thread_id": thread_id, "proposal": proposal.model_dump()}, status_code=code)


@router.post("/requests")
def post_request(body: TextBody, request: Request, claims: dict = Depends(current_claims)):
    """Flow B. 200 {thread_id, proposal}."""
    thread_id = str(uuid.uuid4())
    proposal = request.app.state.tm.propose(thread_id, claims["sub"], "request", body.text)
    request.app.state.index.add(thread_id, claims["sub"], "request",
                                hashlib.sha256(body.text.encode("utf-8")).hexdigest())
    audit.note(request, thread_id=thread_id, proposal=proposal)
    return {"thread_id": thread_id, "proposal": proposal.model_dump()}


@router.get("/cards")
def list_cards(request: Request, claims: dict = Depends(current_claims)):
    """P7: [{thread_id, kind, status}] of the caller's cards."""
    tm = request.app.state.tm
    return [{**c, "status": tm.card(c["thread_id"])["status"]} for c in request.app.state.index.mine(claims["sub"])]


@router.get("/cards/{thread_id}")
def get_card(thread_id: str, request: Request, claims: dict = Depends(current_claims)):
    """{thread_id, kind, status, proposal, result}."""
    card = owned_card(request, thread_id, claims)
    audit.note(request, proposal=Proposal.model_validate(card["proposal"]))
    return {"thread_id": thread_id, "kind": card["kind"], "status": card["status"], "proposal": card["proposal"],
            "result": card["result"]}


@router.get("/cards/{thread_id}/card")
def get_card_view(thread_id: str, request: Request, claims: dict = Depends(current_claims)):
    """The rendered card for the front end: cards.render(thread_id, TaskManager.card(thread_id))."""
    return render(thread_id, owned_card(request, thread_id, claims))


@router.post("/cards/{thread_id}/submit")
def submit_card(thread_id: str, body: Submission, request: Request, claims: dict = Depends(current_claims)):
    """SubmitResult. A second submit returns the first result."""
    card = owned_card(request, thread_id, claims)
    result = request.app.state.tm.submit(thread_id, body)
    audit.note(request, proposal=Proposal.model_validate(card["proposal"]), submission=body, result=result)
    return result.model_dump()


@router.post("/cards/{thread_id}/cancel")
def cancel_card(thread_id: str, request: Request, claims: dict = Depends(current_claims)):
    """SubmitResult with status "cancelled"."""
    owned_card(request, thread_id, claims)
    result = request.app.state.tm.cancel(thread_id)
    audit.note(request, result=result)
    return result.model_dump()


@router.get("/issues/mine")
def my_issues(request: Request, q: str = "", claims: dict = Depends(current_claims)):
    """P6: IssueTools.search_my_issues(q)."""
    return IssueTools(request.app.state.store, claims["sub"]).search_my_issues(q)


@router.get("/healthz")
def healthz():
    """200 while the process is alive. Checks nothing else."""
    return {"status": "ok"}


@router.get("/readyz")
def readyz(request: Request):
    """200 when both the issue store and the checkpoint database answer; 503 on sqlite3.Error."""
    try:
        request.app.state.store.ping()
        request.app.state.conn.execute("SELECT 1").fetchone()
    except sqlite3.Error as e:
        return JSONResponse({"status": "unavailable", "error_type": type(e).__name__}, status_code=503)
    return {"status": "ok"}
