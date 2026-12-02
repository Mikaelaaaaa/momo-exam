"""HTTP API of the meeting agent. Every route but /config, /healthz, /readyz and the web router needs `Authorization: Bearer <JWT>`
or the q2_session cookie set by /login; an invalid token is 401 before the model is called. A cookie-authenticated
request other than GET, HEAD and OPTIONS needs an Origin matching Host, else 403. A thread_id that does not exist or
belongs to someone else is 404."""
import hashlib
import logging
import os
import sqlite3
import sys
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

import openai
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel, ValidationError

from q2 import audit, web
from q2.auth import SESSION_COOKIE, AuthError, same_origin, verify_token
from q2.cards import render
from q2.domain import STATUS_LABELS, ModelOutputError, Proposal, Submission, load_users
from q2.gateway_model import GatewayModel
from q2.graph import TaskManager
from q2.mock_model import MockModel
from q2.passwords import LoginThrottle, load_passwords
from q2.store import IssueStore
from q2.tools import IssueTools

SEED = Path(__file__).resolve().parent / "seed"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
MAX_CHAT_CHARS = 20000
MAX_CHAT_BYTES = 256 * 1024

# shortcut: one lock per (sub, content sha256) kept for the process lifetime, fine for a single pod's paste volume;
# evict released locks if pastes ever number in the millions.
paste_locks = {}
paste_locks_guard = threading.Lock()


@dataclass
class Settings:
    jwt_secret: str
    gateway_key: str
    data_dir: Path
    passwords: dict
    cookie_secure: bool
    model: object
    users: dict


class TextBody(BaseModel):
    text: str


class ChatFile(BaseModel):
    name: str
    content: str


class ChatBody(BaseModel):
    text: str
    file: ChatFile | None


class CardIndex:
    """thread_id to (sub, kind, content sha256), in the checkpoint database. Owner checks, P7's list and paste dedup."""

    def __init__(self, conn):
        self.conn = conn
        # Request threads share this connection, so each statement here is serialized. It must not be SqliteSaver's
        # connection: the saver's commits would interleave with these statements under a different lock.
        self.lock = threading.Lock()
        with self.lock, self.conn:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS card_index (thread_id TEXT PRIMARY KEY, sub TEXT NOT NULL,"
                " kind TEXT NOT NULL, content_hash TEXT NOT NULL)")

    def ping(self):
        with self.lock:
            self.conn.execute("SELECT 1").fetchone()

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
    app.state.index = CardIndex(sqlite3.connect(settings.data_dir / "checkpoints.db", check_same_thread=False))
    app.state.tm = TaskManager(settings.model, store, settings.users, SqliteSaver(conn))
    app.state.throttle = LoginThrottle()
    app.include_router(router)
    app.include_router(web.router)
    audit.install(app)
    return app


def model_temperature():
    """MODEL_TEMPERATURE as a float; unset is 0 (the same sentence read the same way every time). A value that is not
    a number raises naming it."""
    value = os.environ.get("MODEL_TEMPERATURE", "0")
    try:
        return float(value)
    except ValueError as e:
        raise ValueError(f"MODEL_TEMPERATURE must be a number, got {value!r}") from e


def app_from_env():
    """For `uvicorn --factory q2.api:app_from_env`. Reads JWT_SECRET, GATEWAY_API_KEY, GATEWAY_BASE_URL, MODEL_NAME,
    MODEL_TEMPERATURE (model_temperature, default 0), DATA_DIR, PASSWORDS_FILE (default: the seed passwords.json), COOKIE_SECURE ("0" turns the cookie's Secure flag
    off; anything else or unset keeps it on) and MODEL ("gateway", or "mock" with MOCK_FIXTURES pointing at the
    fixtures). Audit lines go to stderr unless the q2.audit logger already has a handler."""
    kind = os.environ["MODEL"]
    users = load_users(SEED / "users.json")
    if kind == "mock":
        model = MockModel.from_fixtures(Path(os.environ["MOCK_FIXTURES"]))
    elif kind == "gateway":
        client = openai.OpenAI(base_url=os.environ["GATEWAY_BASE_URL"], api_key=os.environ["GATEWAY_API_KEY"],
                               timeout=30, max_retries=2)
        model = GatewayModel(client, os.environ["MODEL_NAME"], users, temperature=model_temperature())
    else:
        raise ValueError(f"MODEL must be 'gateway' or 'mock', got {kind!r}")
    settings = Settings(jwt_secret=os.environ["JWT_SECRET"], gateway_key=os.environ["GATEWAY_API_KEY"],
                        data_dir=Path(os.environ["DATA_DIR"]),
                        passwords=load_passwords(Path(os.environ.get("PASSWORDS_FILE", SEED / "passwords.json"))),
                        cookie_secure=os.environ.get("COOKIE_SECURE") != "0", model=model, users=users)
    if not audit.logger.handlers:
        audit.logger.addHandler(logging.StreamHandler(sys.stderr))
        audit.logger.setLevel(logging.INFO)
    return create_app(settings)


def current_claims(request: Request):
    """Verify the bearer token, or without one the q2_session cookie, against settings.jwt_secret; HTTPException 401
    when both are missing or the token is invalid. A cookie on a method other than GET, HEAD and OPTIONS also needs
    an Origin whose host equals Host, else 403. Notes claims for the audit line, or on a 401 auth_rejected: "missing"
    or the AuthError kind."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        if SESSION_COOKIE not in request.cookies:
            audit.note(request, auth_rejected="missing")
            raise HTTPException(401, "missing bearer token or session cookie")
        token = request.cookies[SESSION_COOKIE]
        if request.method not in SAFE_METHODS and not same_origin(request.headers.get("origin"),
                                                                  request.headers.get("host")):
            raise HTTPException(403, "來源不符")
    try:
        claims = verify_token(token, request.app.state.settings.jwt_secret)
    except AuthError as e:
        audit.note(request, auth_rejected=e.kind)
        raise HTTPException(401, "invalid token") from e
    audit.note(request, claims=claims)
    return claims


def owned_card(request, thread_id, claims):
    """TaskManager.card of a thread the caller owns. 404 with one body whether the thread is missing, foreign, or
    answered with a reply (kind "mine" or "other", or a request that matched no issue), which has no card."""
    if request.app.state.index.owner(thread_id) != claims["sub"]:
        raise HTTPException(404, "card not found")
    audit.note(request, thread_id=thread_id)
    card = request.app.state.tm.card(thread_id)
    if card["reply"] is not None:
        raise HTTPException(404, "card not found")
    return card


def within_limit(chars):
    """413 naming MAX_CHAT_CHARS when the user sent more characters than that, before any model call."""
    if chars > MAX_CHAT_CHARS:
        raise HTTPException(413, f"內容超過上限 {MAX_CHAT_CHARS} 字（收到 {chars} 字）")


def too_many_bytes():
    return HTTPException(413, f"上傳內容超過上限 {MAX_CHAT_BYTES // 1024} KB（{MAX_CHAT_BYTES} 位元組）")


async def chat_body(request: Request):
    """The /chat body as ChatBody, read here rather than by FastAPI so its size is checked first: 413 naming
    MAX_CHAT_BYTES when Content-Length declares more, before a byte is read, or when a body without Content-Length
    (chunked) streams past it; 400 when Content-Length is not a number. 422 in FastAPI's shape when the bytes are not a valid ChatBody."""
    declared = request.headers.get("content-length")
    if declared is not None and not declared.isdigit():
        raise HTTPException(400, f"Content-Length 不是數字：{declared}")
    if declared is not None and int(declared) > MAX_CHAT_BYTES:
        raise too_many_bytes()
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_CHAT_BYTES:
            raise too_many_bytes()
        chunks.append(chunk)
    received = b"".join(chunks)
    try:
        return ChatBody.model_validate_json(received)
    except ValidationError as e:
        # Without "input": a non-UTF-8 body would be echoed as bytes the JSON encoder cannot decode, a 500.
        raise RequestValidationError([{"type": err["type"], "loc": ("body", *err["loc"]), "msg": err["msg"]}
                                      for err in e.errors()], body=received) from e


router = APIRouter()


def paste_lock(sub, content_hash):
    """The lock that serializes one user's pastes of the same content, so a concurrent repeat finds the first card."""
    with paste_locks_guard:
        return paste_locks.setdefault((sub, content_hash), threading.Lock())


def paste_hash(text):
    """sha256 of the paste with line endings as \\n, each line's trailing whitespace, blank and whitespace-only lines
    and the outer whitespace removed, so a repaste that differs only in whitespace or blank lines finds the first
    card."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept = (line.rstrip() for line in lines if line.strip())
    return hashlib.sha256("\n".join(kept).strip().encode("utf-8")).hexdigest()


def propose_or_502(request, step, *args):
    """step(*args), a TaskManager method that calls the model (propose or chat), with a model answer nothing can be
    read from, or a failed gateway call (error status, timeout, connection), turned into 502 and noted for the audit."""
    try:
        return step(*args)
    except ModelOutputError as e:
        audit.note(request, error_type=type(e).__name__)
        raise HTTPException(502, f"模型輸出無法使用：{type(e).__name__}") from e
    except openai.APIError as e:
        audit.note(request, error_type=type(e).__name__)
        raise HTTPException(502, f"模型服務無法使用：{type(e).__name__}") from e


@router.post("/meetings")
def post_meeting(body: TextBody, request: Request, claims: dict = Depends(current_claims)):
    """Flow A. 201 {thread_id, proposal} for new content; 200 with the earlier thread_id and no model call when the
    same user pasted the same content (paste_hash) before, also while the first paste is still running.
    413 over MAX_CHAT_CHARS; 502 with no card when the model output is unusable or the gateway call fails."""
    within_limit(len(body.text))
    audit.note(request, meeting_text=body.text)
    content_hash = paste_hash(body.text)
    index, tm = request.app.state.index, request.app.state.tm
    with paste_lock(claims["sub"], content_hash):
        thread_id = index.find(claims["sub"], content_hash)
        if thread_id is not None:
            proposal = Proposal.model_validate(tm.card(thread_id)["proposal"])
            code = 200
        else:
            thread_id = str(uuid.uuid4())
            proposal = propose_or_502(request, tm.propose, thread_id, claims["sub"], "meeting", body.text)
            index.add(thread_id, claims["sub"], "meeting", content_hash)
            code = 201
    audit.note(request, thread_id=thread_id, proposal=proposal, deduped=code == 200)
    return JSONResponse({"thread_id": thread_id, "proposal": proposal.model_dump()}, status_code=code)


@router.post("/requests")
def post_request(body: TextBody, request: Request, claims: dict = Depends(current_claims)):
    """Flow B. 200 {thread_id, proposal}; 413 over MAX_CHAT_CHARS; 502 with no card when the model output is
    unusable."""
    within_limit(len(body.text))
    thread_id = str(uuid.uuid4())
    proposal = propose_or_502(request, request.app.state.tm.propose, thread_id, claims["sub"], "request", body.text)
    request.app.state.index.add(thread_id, claims["sub"], "request",
                                hashlib.sha256(body.text.encode("utf-8")).hexdigest())
    audit.note(request, thread_id=thread_id, proposal=proposal)
    return {"thread_id": thread_id, "proposal": proposal.model_dump()}


def chat_text(body):
    """What /chat classifies: the file's content, preceded by the typed text and a blank line when that is not
    empty. 422 for a file not named .txt or .md, or when nothing is left to send."""
    if body.file is None:
        text = body.text
    else:
        suffix = Path(body.file.name).suffix.lower()
        if suffix not in (".txt", ".md"):
            raise HTTPException(422, f"只收 .txt 或 .md 檔案，收到的副檔名是 {suffix or '（沒有副檔名）'}")
        text = f"{body.text.strip()}\n\n{body.file.content}" if body.text.strip() else body.file.content
    if not text.strip():
        raise HTTPException(422, "沒有要送出的內容")
    return text


@router.post("/chat")
def post_chat(request: Request, claims: dict = Depends(current_claims), body: ChatBody = Depends(chat_body)):
    """One entry for everything the user sends. A message with a file is a meeting (the server knows it was
    uploaded); only typed text goes to the graph's first node, which classifies it as meeting, request, mine or other. 201 whenever a new thread was made; 200 with the earlier thread and no model call when the
    same user sent the same meeting (paste_hash) before. meeting and request: {thread_id, kind, card}. mine (the
    caller's issues, read from the store with no further model call), other, and a
    request that matched none of the caller's issues: {thread_id, kind, reply, card: null}. Only meetings are
    deduplicated: a request or other message sent
    again gets a new thread. 413 when the body exceeds MAX_CHAT_BYTES (chat_body) or text and file content together
    exceed MAX_CHAT_CHARS. 502 with no thread when the model output is unusable."""
    audit.note(request, has_file=body.file is not None)
    within_limit(len(body.text) + (0 if body.file is None else len(body.file.content)))
    text = chat_text(body)
    audit.note(request, meeting_text=text)
    content_hash = paste_hash(text)
    index, tm = request.app.state.index, request.app.state.tm
    with paste_lock(claims["sub"], content_hash):
        # find matches meeting threads only, so a request or other message always reaches the model again.
        thread_id = index.find(claims["sub"], content_hash)
        if thread_id is not None:
            code = 200
        else:
            thread_id = str(uuid.uuid4())
            if body.file is None:
                kind = propose_or_502(request, tm.chat, thread_id, claims["sub"], text)
            else:
                kind = "meeting"
                propose_or_502(request, tm.propose, thread_id, claims["sub"], kind, text)
            index.add(thread_id, claims["sub"], kind, content_hash)
            code = 201
    card = tm.card(thread_id)
    audit.note(request, thread_id=thread_id, kind=card["kind"], deduped=code == 200)
    if card["proposal"] is not None:
        audit.note(request, proposal=Proposal.model_validate(card["proposal"]))
    if card["reply"] is not None:
        return JSONResponse({"thread_id": thread_id, "kind": card["kind"], "reply": card["reply"], "card": None},
                            status_code=code)
    return JSONResponse({"thread_id": thread_id, "kind": card["kind"],
                         "card": render(thread_id, card, request.app.state.settings.users,
                                        request.app.state.store)}, status_code=code)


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
    """The rendered card for the front end: cards.render(thread_id, TaskManager.card(thread_id), users, store)."""
    return render(thread_id, owned_card(request, thread_id, claims), request.app.state.settings.users,
                  request.app.state.store)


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


@router.get("/me")
def me(request: Request, claims: dict = Depends(current_claims)):
    """{"name"} of the caller."""
    return {"name": request.app.state.settings.users[claims["sub"]]["name"]}


@router.get("/conversation")
def conversation(request: Request, claims: dict = Depends(current_claims)):
    """The caller's threads, oldest first: [{thread_id, kind, text, reply, card}], text being what the user sent, reply
    the answer to a thread that ended without a card (else null) and card cards.render of the thread's current state
    (null when there is a reply)."""
    tm, users, store = request.app.state.tm, request.app.state.settings.users, request.app.state.store
    entries = []
    for c in reversed(request.app.state.index.mine(claims["sub"])):
        card = tm.card(c["thread_id"])
        rendered = None if card["reply"] is not None else render(c["thread_id"], card, users, store)
        entries.append({**c, "text": card["text"], "reply": card["reply"], "card": rendered})
    return entries


@router.get("/issues/mine")
def my_issues(request: Request, q: str = "", claims: dict = Depends(current_claims)):
    """P6: IssueTools.search_my_issues(q), each issue with assignee_name and reporter_name from the roster. A sub
    missing from the roster raises KeyError."""
    users = request.app.state.settings.users
    return [{**i, "assignee_name": users[i["assignee"]]["name"], "reporter_name": users[i["reporter"]]["name"]}
            for i in IssueTools(request.app.state.store, claims["sub"]).search_my_issues(q)]


@router.get("/config")
def config(request: Request):
    """The numbers and labels the page shows, from their server source; no login needed, since none of them is
    about a user."""
    return {"status_labels": STATUS_LABELS, "max_upload_bytes": MAX_CHAT_BYTES,
            "lock_minutes": web.lock_minutes(request.app.state.throttle)}


@router.get("/healthz")
def healthz():
    """200 while the process is alive. Checks nothing else."""
    return {"status": "ok"}


@router.get("/readyz")
def readyz(request: Request):
    """200 when the issue store and both checkpoint database connections answer; 503 on sqlite3.Error."""
    try:
        request.app.state.store.ping()
        request.app.state.conn.execute("SELECT 1").fetchone()
        request.app.state.index.ping()
    except sqlite3.Error as e:
        return JSONResponse({"status": "unavailable", "error_type": type(e).__name__}, status_code=503)
    return {"status": "ok"}
