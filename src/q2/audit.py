import hashlib
import json
import logging
import time
import uuid
from contextvars import ContextVar

LOGGER_NAME = "q2.audit"
FIELD_NAMES = ("title", "assignee", "status")

logger = logging.getLogger(LOGGER_NAME)
model_usage = ContextVar("q2_model_usage")


def note(request, **fields):
    """Attach facts to the current request for its audit line. Handlers note these keys:
    claims (verified JWT claims dict), thread_id, meeting_text (the pasted text; the log keeps only its sha256 and
    length), proposal (Proposal), submission (Submission), result (SubmitResult), error_type (class name of the
    model output error behind a 502), kind (what /chat classified the message as) and has_file (whether /chat got a
    file; its name and content are never noted)."""
    request.scope.setdefault("audit", {}).update(fields)


def install(app):
    """Add a middleware that writes exactly one JSON line per request to the LOGGER_NAME logger at INFO.

    The line holds request_id, sub, dept, roles, method, path, thread_id, status code, duration_ms, model alias,
    model calls and tokens spent in this request, meeting sha256 and length, and per item the proposed values,
    the user's edits, disabled lines, blocked issue_ids with reasons, written issue_ids and failures with error_type.
    It never holds the JWT, the Gateway key, the meeting text or a source sentence.
    """
    app.middleware("http")(audit_middleware)


def add_model_usage(calls, tokens):
    """Count model calls and tokens toward the audit line of the request being served."""
    spent = model_usage.get(None)
    # A model called outside an HTTP request (unit tests, scripts) has no audit line to count toward.
    if spent is None:
        return
    spent["calls"] += calls
    spent["tokens"] += tokens


async def audit_middleware(request, call_next):
    model = request.app.state.model
    # The dict is mutated rather than the variable re-set, because the handler runs in a copied context (a separate
    # task, then a threadpool thread) and only a shared object carries its counts back here.
    spent = {"calls": 0, "tokens": 0}
    token = model_usage.set(spent)
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
    finally:
        model_usage.reset(token)
        entry = {
            "request_id": uuid.uuid4().hex,
            "method": request.method,
            "path": request.url.path,
            "status": status,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "model_alias": model.alias,
            "model_calls": spent["calls"],
            "model_tokens": spent["tokens"],
        }
        entry.update(describe(request.scope.get("audit", {})))
        logger.info(json.dumps(entry, ensure_ascii=False))
    return response


def describe(noted):
    """The loggable part of what the handlers noted. Source sentences and the meeting text never leave here."""
    entry = {"sub": None, "dept": None, "roles": None, "thread_id": noted.get("thread_id")}
    if "claims" in noted:
        claims = noted["claims"]
        entry.update(sub=claims["sub"], dept=claims["dept"], roles=claims["roles"])
    if "meeting_text" in noted:
        text = noted["meeting_text"]
        entry["meeting_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        entry["meeting_chars"] = len(text)
    for key in ("error_type", "kind", "has_file"):
        if key in noted:
            entry[key] = noted[key]
    proposal = noted.get("proposal")
    if proposal is not None:
        entry["proposed"] = [{"index": item.index, "action": item.action, "issue_id": item.issue_id,
                              "fields": item.fields.model_dump()} for item in proposal.items]
        entry["blocked"] = [{"issue_id": b.issue_id, "reason": b.reason} for b in proposal.blocked]
    submission = noted.get("submission")
    if submission is not None:
        entry["disabled"] = [item.index for item in submission.items if not item.enabled]
        if proposal is not None:
            entry["edited"] = edits(proposal, submission)
    result = noted.get("result")
    if result is not None:
        entry["result_status"] = result.status
        entry["written"] = [r.issue_id for r in result.results if r.outcome == "written"]
        entry["failed"] = [{"issue_id": r.issue_id, "error_type": r.error_type}
                           for r in result.results if r.outcome == "failed"]
        entry["result_blocked"] = [{"issue_id": r.issue_id, "reason": r.reason}
                                   for r in result.results if r.outcome == "blocked"]
    return entry


def edits(proposal, submission):
    """Enabled lines whose submitted fields differ from what the card proposed. A line with an index the card never
    had is left to the submit check, which blocks it."""
    proposed = {item.index: item for item in proposal.items}
    changed = []
    for line in submission.items:
        item = proposed.get(line.index)
        if not line.enabled or item is None:
            continue
        before = item.fields.model_dump()
        after = {name: getattr(line, name) for name in FIELD_NAMES}
        if before != after:
            changed.append({"index": line.index, "issue_id": item.issue_id, "proposed": before, "submitted": after})
    return changed
