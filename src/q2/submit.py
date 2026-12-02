import sqlite3

from q2.domain import OUT_OF_SCOPE, Fields, ItemResult, SubmitResult
from q2.store import STATUSES, AlreadyClaimed, IssueNotFound, ReplayConflict, VersionConflict, digest
from q2.tools import PermissionDenied

TITLE_MAX = 200
CLAIMED = "這張卡已在送出中或已送出"
NOTHING_CHANGED = "沒有要修改的內容"


def all_blocked(lines, reason):
    """SubmitResult "submitted" with each (index, issue_id) of `lines` blocked for `reason`. Writes nothing."""
    return SubmitResult(status="submitted", results=[
        _result(index, issue_id, "blocked", reason=reason) for index, issue_id in lines])


def apply_submission(proposal, submission, tools, users, thread_id):
    """Recheck every submitted line and write the enabled ones that pass. Returns a SubmitResult with status "submitted".

    `proposal` is the stored Proposal, `submission` the untrusted Submission. A line whose index is not on the card,
    a create line sent with an issue_id, a line whose title is blank after strip() or longer than TITLE_MAX, whose
    status is invalid, whose assignee is empty (請選負責人) or not a known user, or whose issue the caller may not
    update (這張工單不在你的範圍) is "blocked" with a reason. An update line may name another issue than the card's,
    one the user picked on the card: it is written at that issue's current version, the card's own issue at the
    card's version. An update of the card's own issue sent with exactly its before values is "blocked" with reason
    沒有要修改的內容 and not written. A version change is "blocked" with reason 工單已被修改. A store error is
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
    issue_id = line.issue_id
    if not line.title.strip():
        return _result(item.index, issue_id, "blocked", reason="title 不可空白")
    if len(line.title) > TITLE_MAX:
        return _result(item.index, issue_id, "blocked", reason=f"title 超過 {TITLE_MAX} 字：{len(line.title)}")
    if line.status not in STATUSES:
        return _result(item.index, issue_id, "blocked", reason=f"status 不是可選的狀態：{line.status}")
    if line.assignee == "":
        return _result(item.index, issue_id, "blocked", reason="請選負責人")
    if line.assignee not in users:
        return _result(item.index, issue_id, "blocked", reason=f"assignee 不是已知的使用者：{line.assignee}")
    fields = Fields(title=line.title, assignee=line.assignee, status=line.status)
    if item.action == "update" and issue_id == item.issue_id and fields == item.before:
        return _result(item.index, issue_id, "blocked", reason=NOTHING_CHANGED)
    try:
        if item.action == "create":
            written = tools.create_issue(fields.model_dump(), idem_key)
        elif issue_id == item.issue_id:
            written = tools.update_issue(issue_id, fields.model_dump(), item.version, idem_key)
        else:
            written = tools.update_current_issue(issue_id, fields.model_dump(), idem_key)
    except (PermissionDenied, IssueNotFound):
        return _result(item.index, issue_id, "blocked", reason=OUT_OF_SCOPE)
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
