LOGGER_NAME = "q2.audit"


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
