import sqlite3

from pydantic import TypeAdapter, ValidationError

from q2.domain import (BLOCKED_KINDS, NOTHING_TO_CHANGE, STATUS_LABELS, TITLE_MAX, Fields, ItemResult, SubmitResult,
                       Title)
from q2.store import AlreadyClaimed, IssueNotFound, ReplayConflict, VersionConflict, digest
from q2.tools import PermissionDenied

TITLE = TypeAdapter(Title)
NOT_FOUND = BLOCKED_KINDS["issue_not_found"][0]
NO_PERMISSION = BLOCKED_KINDS["no_permission"][0]
CLAIMED = "這張卡已在送出中或已送出"
PICK_ISSUE = "請選對應工單"
NOT_A_CANDIDATE = "對應工單不在這一筆的候選裡"


def all_blocked(lines, reason):
    """SubmitResult "submitted" with each (index, issue_id) of `lines` blocked for `reason`. Writes nothing."""
    return SubmitResult(status="submitted", results=[
        _result(index, issue_id, "blocked", reason=reason) for index, issue_id in lines])


def apply_submission(proposal, submission, tools, users, thread_id):
    """Recheck every submitted line and write the enabled ones that pass. Returns a SubmitResult with status "submitted".

    `proposal` is the stored Proposal, `submission` the untrusted Submission. A line whose index is not on the card,
    a create line sent with an issue_id, a line whose title fails domain.Title (blank after strip, or longer than
    TITLE_MAX), whose status is invalid, whose assignee is empty (請選負責人) or not a known user, whose issue no
    longer exists (在你的工單裡找不到), or whose issue the caller may no longer update (沒有修改權限) is "blocked" with
    a reason. A title is written stripped. An update line may name another issue than the card's,
    one the user picked on the card: it is written at that issue's current version, the card's own issue at the
    card's version. A line with issue_candidates must name one of them: none is "blocked" 請選對應工單, another
    issue 對應工單不在這一筆的候選裡, both reported with no issue_id; the picked one is written at its current version.
    An update of the card's own issue, or of a picked candidate, sent with exactly its before values is "blocked"
    with reason 沒有變更 and not written. A version change is "blocked" with reason 工單已被修改. A store error is
    "failed" with error_type. Each write uses the idempotency key f"{thread_id}:{index}", so a retry after a crash
    does not write a line twice; a key already used for different content is "blocked" with reason 已用不同內容寫入.
    The written values are exactly the submitted ones, and a written line reports the fields of the stored row.
    Never calls the model.

    The submission first claims thread_id in the store. When the thread was already claimed by a submission with
    different content, every submitted line is "blocked" with reason 這張卡已在送出中或已送出 and nothing is written;
    the same content claims again, so a retry after a crash finishes through the idempotency keys.

    A card line the submission leaves out is reported "disabled" and not written: there are no submitted values for
    it, and writing the card's own values would write something the user never sent.
    """
    try:
        tools.store.claim(thread_id, digest(submission.model_dump(mode="json")))
    except AlreadyClaimed:
        return all_blocked([(line.index, line.issue_id) for line in submission.items], CLAIMED)
    card = {item.index: item for item in proposal.items}
    seen = set()
    results = []
    for line in submission.items:
        item = card.get(line.index)
        if item is None:
            results.append(_result(line.index, line.issue_id, "blocked", reason="不屬於這張卡"))
        elif line.index in seen:
            results.append(_result(line.index, item.issue_id, "blocked", reason="同一筆送了兩次"))
        else:
            seen.add(line.index)
            results.append(_apply_line(item, line, tools, users, f"{thread_id}:{line.index}"))
    for index, item in card.items():
        if index not in seen:
            results.append(_result(index, item.issue_id, "disabled", reason="沒有送出這一筆"))
    return SubmitResult(status="submitted", results=results)


def _apply_line(item, line, tools, users, idem_key):
    if not line.enabled:
        return _result(item.index, item.issue_id, "disabled")
    if item.action == "create" and line.issue_id is not None:
        return _result(item.index, item.issue_id, "blocked", reason="工單編號與卡片不符")
    picks = None if item.issue_candidates is None else {c.issue_id: c for c in item.issue_candidates}
    if picks is not None and not line.issue_id:
        return _result(item.index, None, "blocked", reason=PICK_ISSUE)
    if picks is not None and line.issue_id not in picks:
        return _result(item.index, None, "blocked", reason=NOT_A_CANDIDATE)
    issue_id = line.issue_id
    try:
        title = TITLE.validate_python(line.title)
    except ValidationError:
        if not line.title.strip():
            return _result(item.index, issue_id, "blocked", reason="title 不可空白")
        return _result(item.index, issue_id, "blocked", reason=f"title 超過 {TITLE_MAX} 字：{len(line.title.strip())}")
    if line.status not in STATUS_LABELS:
        return _result(item.index, issue_id, "blocked", reason=f"status 不是可選的狀態：{line.status}")
    if line.assignee == "":
        return _result(item.index, issue_id, "blocked", reason="請選負責人")
    if line.assignee not in users:
        return _result(item.index, issue_id, "blocked", reason=f"assignee 不是已知的使用者：{line.assignee}")
    fields = Fields(title=title, assignee=line.assignee, status=line.status)
    if item.action == "update" and issue_id == item.issue_id and fields == item.before:
        return _result(item.index, issue_id, "blocked", reason=NOTHING_TO_CHANGE)
    if picks is not None and fields == picks[issue_id].before:
        return _result(item.index, issue_id, "blocked", reason=NOTHING_TO_CHANGE)
    try:
        if item.action == "create":
            written = tools.create_issue(fields.model_dump(), idem_key)
        elif issue_id == item.issue_id:
            written = tools.update_issue(issue_id, fields.model_dump(), item.version, idem_key)
        else:
            written = tools.update_current_issue(issue_id, fields.model_dump(), idem_key)
    except IssueNotFound:
        return _result(item.index, issue_id, "blocked", reason=NOT_FOUND)
    except PermissionDenied:
        return _result(item.index, issue_id, "blocked", reason=NO_PERMISSION)
    except VersionConflict:
        return _result(item.index, issue_id, "blocked", reason="工單已被修改")
    except ReplayConflict:
        return _result(item.index, issue_id, "blocked", reason="已用不同內容寫入")
    except sqlite3.Error as e:
        return _result(item.index, issue_id, "failed", reason="寫入失敗", error_type=type(e).__name__)
    stored = Fields(title=written["title"], assignee=written["assignee"], status=written["status"])
    return _result(item.index, written["issue_id"], "written", fields=stored)


def _result(index, issue_id, outcome, reason=None, fields=None, error_type=None):
    return ItemResult(index=index, issue_id=issue_id, outcome=outcome, reason=reason, fields=fields,
                      error_type=error_type)
