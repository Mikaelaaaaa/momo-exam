import hashlib
import json
import logging
import time
import uuid

LOGGER_NAME = "q2.audit"
FIELD_NAMES = ("title", "assignee", "status")

logger = logging.getLogger(LOGGER_NAME)


def note(request, **fields):
    """Attach facts to the current request for its audit line. Handlers note these keys:
    claims (verified JWT claims dict), thread_id, meeting_text (the pasted text; the log keeps only its sha256 and
    length), proposal (Proposal), submission (Submission), result (SubmitResult)."""
    request.scope.setdefault("audit", {}).update(fields)


def install(app):
    """Add a middleware that writes exactly one JSON line per request to the LOGGER_NAME logger at INFO.

    The line holds request_id, sub, dept, roles, method, path, thread_id, status code, duration_ms, model alias,
    model calls and tokens spent in this request, meeting sha256 and length, and per item the proposed values,
    the user's edits, disabled lines, blocked issue_ids with reasons, written issue_ids and failures with error_type.
    It never holds the JWT, the Gateway key, the meeting text or a source sentence.
    """
    app.middleware("http")(audit_middleware)


async def audit_middleware(request, call_next):
    model = request.app.state.model
    # shortcut: process-wide model counters, exact only while requests do not overlap; count per request when the
    # model is called concurrently.
    calls_before, tokens_before = model.calls, model.tokens
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
    finally:
        entry = {
            "request_id": uuid.uuid4().hex,
            "method": request.method,
            "path": request.url.path,
            "status": status,
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            "model_alias": model.alias,
            "model_calls": model.calls - calls_before,
            "model_tokens": model.tokens - tokens_before,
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
