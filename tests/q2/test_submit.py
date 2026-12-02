import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import ValidationError

from q2.domain import CardItem, Fields, Proposal, ProposedItem, SubmitResult, SubmittedItem, Submission
from q2.graph import TaskManager
from q2.store import IssueStore
from q2.submit import apply_submission
from q2.tools import IssueTools

from q2_paths import SEED, meeting

THREAD = "thread-1"
OUT_OF_SCOPE = "這張工單不在你的範圍"


class CrashAfterFirstCreate:
    """Store whose second create dies, standing in for the service going down midway through a submit."""

    def __init__(self, inner):
        self.inner = inner
        self.creates = 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def create(self, *args):
        if self.creates == 1:
            raise RuntimeError("service went down")
        self.creates += 1
        return self.inner.create(*args)


class DownOnCreate:
    """Store that dies on every create, standing in for the service going down after a card's updates were written."""

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def create(self, *args):
        raise RuntimeError("service went down")


class SlowCreate:
    """Store whose creates take a while, so two submits of one card overlap."""

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def create(self, *args):
        time.sleep(0.1)
        return self.inner.create(*args)


class LockedOnCreate:
    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def create(self, *args):
        raise sqlite3.OperationalError("database is locked")


@pytest.fixture
def store(tmp_path):
    return IssueStore.from_fixture(tmp_path / "issues.db", SEED / "issues.json")


@pytest.fixture
def tools(store):
    return IssueTools(store, "u1001")


@pytest.fixture
def tm(tmp_path, model, users, store):
    conn = sqlite3.connect(tmp_path / "checkpoints.db", check_same_thread=False)
    return TaskManager(model, store, users, SqliteSaver(conn))


def update_item(index, issue_id, title, assignee, status):
    before = Fields(title=title, assignee=assignee, status="todo")
    return CardItem(index=index, action="update", issue_id=issue_id, version=1, before=before,
                    fields=Fields(title=title, assignee=assignee, status=status), source="s")


def create_item(index, title, assignee):
    return CardItem(index=index, action="create", issue_id=None, version=None, before=None,
                    fields=Fields(title=title, assignee=assignee, status="todo"), source="s")


def card(*items):
    return Proposal(kind="meeting", items=list(items), blocked=[])


def m1_card():
    return card(
        update_item(0, "ISSUE-1", "結帳頁 bug：優惠券折抵後金額錯誤", "u1001", "done"),
        update_item(1, "ISSUE-2", "購物車頁載入過慢", "u1001", "in_progress"),
        create_item(2, "結帳頁加上發票載具欄位", "u1002"),
        create_item(3, "訂單匯出 CSV", "u1001"),
    )


def creates_card():
    return card(create_item(0, "結帳頁加上發票載具欄位", "u1002"), create_item(1, "訂單匯出 CSV", "u1001"))


def send_all(proposal, changes=None):
    """The card as the browser would send it back; `changes` maps an index to the fields the user edited."""
    edits = changes or {}
    lines = []
    for item in proposal.items:
        line = {"index": item.index, "enabled": True, "issue_id": item.issue_id, **item.fields.model_dump()}
        line.update(edits.get(item.index, {}))
        lines.append(SubmittedItem(**line))
    return Submission(items=lines)


def by_index(result):
    return {r.index: r for r in result.results}


def titles(store):
    return [i["title"] for i in store.all()]


def test_only_enabled_lines_written_with_submitted_values(store, tools, users):
    proposal = m1_card()
    submission = send_all(proposal, {2: {"enabled": False}, 3: {"title": "訂單匯出 Excel"}})
    result = apply_submission(proposal, submission, tools, users, THREAD)

    assert result.status == "submitted"
    got = by_index(result)
    assert [got[i].outcome for i in range(4)] == ["written", "written", "disabled", "written"]
    assert len(store.all()) == 13
    assert "結帳頁加上發票載具欄位" not in titles(store)
    new = store.get(got[3].issue_id)
    assert new["title"] == "訂單匯出 Excel"
    assert got[3].fields == Fields(title="訂單匯出 Excel", assignee="u1001", status="todo")
    assert store.get("ISSUE-1")["status"] == "done"
    assert store.get("ISSUE-2")["status"] == "in_progress"


def test_update_remapped_to_issue_in_scope_writes_it_at_its_current_version(store, tools, users):
    store.update("ISSUE-10", {"status": "in_progress"}, 1, "someone-else")
    card_issue = store.get("ISSUE-2")
    proposal = card(update_item(0, "ISSUE-2", "購物車頁載入過慢", "u1001", "done"))

    remap = {"issue_id": "ISSUE-10", "title": "訂單查詢頁分頁錯誤", "assignee": "u1004"}
    result = apply_submission(proposal, send_all(proposal, {0: remap}), tools, users, THREAD)

    line = by_index(result)[0]
    assert line.outcome == "written"
    assert line.issue_id == "ISSUE-10"
    assert line.fields == Fields(title="訂單查詢頁分頁錯誤", assignee="u1004", status="done")
    written = store.get("ISSUE-10")
    assert (written["status"], written["version"]) == ("done", 3)
    assert store.get("ISSUE-2") == card_issue


@pytest.mark.parametrize(("issue_id", "reason"), [("ISSUE-6", "沒有修改權限"), ("ISSUE-99", "在你的工單裡找不到")])
def test_update_remapped_outside_scope_or_unknown_is_blocked(store, tools, users, issue_id, reason):
    proposal = card(update_item(0, "ISSUE-2", "購物車頁載入過慢", "u1001", "done"))
    before = store.all()
    result = apply_submission(proposal, send_all(proposal, {0: {"issue_id": issue_id}}), tools, users, THREAD)

    line = by_index(result)[0]
    assert (line.outcome, line.reason) == ("blocked", reason)
    assert store.all() == before


def test_create_line_sent_with_an_issue_id_is_blocked(store, tools, users):
    proposal = creates_card()
    result = apply_submission(proposal, send_all(proposal, {0: {"issue_id": "ISSUE-2"}}), tools, users, THREAD)

    got = by_index(result)
    assert got[0].outcome == "blocked"
    assert got[0].reason == "工單編號與卡片不符"
    assert store.get("ISSUE-2")["version"] == 1
    assert "結帳頁加上發票載具欄位" not in titles(store)


def remapped_card():
    return card(update_item(0, "ISSUE-2", "購物車頁載入過慢", "u1001", "done"),
                create_item(1, "結帳頁加上發票載具欄位", "u1002"), create_item(2, "訂單匯出 CSV", "u1001"))


def test_retry_with_same_remap_after_crash_replays_the_remapped_write(store, users):
    proposal = remapped_card()
    remap = send_all(proposal, {0: {"issue_id": "ISSUE-10"}})
    with pytest.raises(RuntimeError):
        apply_submission(proposal, remap, IssueTools(CrashAfterFirstCreate(store), "u1001"), users, THREAD)
    assert store.get("ISSUE-10")["version"] == 2

    result = apply_submission(proposal, remap, IssueTools(store, "u1001"), users, THREAD)

    got = by_index(result)
    assert [got[i].outcome for i in range(3)] == ["written"] * 3
    assert got[0].issue_id == "ISSUE-10"
    assert store.get("ISSUE-10")["version"] == 2
    assert store.get("ISSUE-2")["version"] == 1
    assert len(store.all()) == 14


def test_retry_with_other_remap_after_crash_writes_nothing(store, users):
    proposal = remapped_card()
    with pytest.raises(RuntimeError):
        apply_submission(proposal, send_all(proposal, {0: {"issue_id": "ISSUE-10"}}),
                         IssueTools(CrashAfterFirstCreate(store), "u1001"), users, THREAD)
    before = store.all()

    result = apply_submission(proposal, send_all(proposal, {0: {"issue_id": "ISSUE-3"}}),
                              IssueTools(store, "u1001"), users, THREAD)

    assert [(r.outcome, r.reason) for r in result.results] == [("blocked", "這張卡已在送出中或已送出")] * 3
    assert store.all() == before


@pytest.mark.parametrize("item", [
    create_item(0, "結帳頁加上發票載具欄位", "u1002"),
    update_item(0, "ISSUE-2", "購物車頁載入過慢", "u1001", "done"),
], ids=["create", "update"])
def test_empty_assignee_is_blocked_asking_to_choose(store, tools, users, item):
    proposal = card(item)
    before = store.all()
    result = apply_submission(proposal, send_all(proposal, {0: {"assignee": ""}}), tools, users, THREAD)

    line = by_index(result)[0]
    assert line.outcome == "blocked"
    assert line.reason == "請選負責人"
    assert store.all() == before


def ambiguous_create(index, title):
    """A create whose assignee 小明 matched two people: the card leaves the assignee empty for the user to choose."""
    return CardItem(index=index, action="create", issue_id=None, version=None, before=None,
                    fields=Fields(title=title, assignee=None, status="todo"), source="s",
                    issue_ref=None, match_method=None, match_ratio=None, assignee_said="小明",
                    assignee_candidates=["u1001", "u1006"], note=None)


def test_ambiguous_assignee_written_with_the_chosen_candidate(store, tools, users):
    proposal = card(ambiguous_create(0, "結帳頁加上發票載具欄位"))
    result = apply_submission(proposal, send_all(proposal, {0: {"assignee": "u1001"}}), tools, users, THREAD)

    line = by_index(result)[0]
    assert line.outcome == "written"
    assert store.get(line.issue_id)["assignee"] == "u1001"
    assert line.fields == Fields(title="結帳頁加上發票載具欄位", assignee="u1001", status="todo")


def test_line_not_on_card_is_blocked(store, tools, users):
    proposal = creates_card()
    extra = SubmittedItem(index=9, enabled=True, issue_id="ISSUE-6", title="x", assignee="u1001", status="done")
    result = apply_submission(proposal, Submission(items=[*send_all(proposal).items, extra]), tools, users, THREAD)

    line = by_index(result)[9]
    assert line.outcome == "blocked"
    assert line.reason == "不屬於這張卡"
    assert len(store.all()) == 14


def test_same_index_sent_twice_is_blocked(store, tools, users):
    proposal = creates_card()
    first = send_all(proposal).items[0]
    again = first.model_copy(update={"title": "另一個標題"})
    result = apply_submission(proposal, Submission(items=[first, again]), tools, users, THREAD)

    assert [r.outcome for r in result.results if r.index == 0] == ["written", "blocked"]
    assert "另一個標題" not in titles(store)


@pytest.mark.parametrize("field, value", [("status", "closed"), ("assignee", "u9999")])
def test_invalid_field_is_blocked_naming_field_and_value(store, tools, users, field, value):
    proposal = creates_card()
    result = apply_submission(proposal, send_all(proposal, {0: {field: value}}), tools, users, THREAD)

    line = by_index(result)[0]
    assert line.outcome == "blocked"
    assert field in line.reason
    assert value in line.reason
    assert len(store.all()) == 13


@pytest.mark.parametrize("title, reason", [
    ("", "title 不可空白"),
    ("   ", "title 不可空白"),
    ("長" * 201, "title 超過 200 字：201"),
])
def test_bad_title_is_blocked_and_other_line_still_written(store, tools, users, title, reason):
    proposal = creates_card()
    result = apply_submission(proposal, send_all(proposal, {0: {"title": title}}), tools, users, THREAD)

    got = by_index(result)
    assert got[0].outcome == "blocked"
    assert got[0].reason == reason
    assert got[1].outcome == "written"
    assert len(store.all()) == 13
    assert title not in titles(store)
    assert "訂單匯出 CSV" in titles(store)


@pytest.mark.parametrize("title, written", [("長" * 200, "長" * 200), ("  " + "長" * 200 + " ", "長" * 200)])
def test_h11_title_of_200_chars_after_strip_is_written_stripped(store, tools, users, title, written):
    proposal = creates_card()
    result = apply_submission(proposal, send_all(proposal, {0: {"title": title}}), tools, users, THREAD)

    line = by_index(result)[0]
    assert line.outcome == "written"
    assert store.get(line.issue_id)["title"] == written
    assert line.fields.title == written


@pytest.mark.parametrize("title, ok", [("x", True), (" 新單 ", True), ("", False), ("  ", False),
                                       ("長" * 200, True), ("長" * 201, False)])
def test_h11_the_model_and_the_submission_share_one_title_rule(title, ok):
    """ProposedItem (what the model returns) and submit both check a title with domain.Title."""
    item = {"action": "create", "title": title, "source": "s"}
    if ok:
        assert ProposedItem.model_validate(item).title == title.strip()
    else:
        with pytest.raises(ValidationError, match="title"):
            ProposedItem.model_validate(item)


@pytest.mark.parametrize(("issue_id", "reason"), [("ISSUE-6", "沒有修改權限"), ("ISSUE-99", "在你的工單裡找不到")])
def test_h14_update_outside_scope_at_write_time_says_whether_it_is_missing_or_not_yours(
        store, tools, users, issue_id, reason):
    proposal = card(update_item(0, issue_id, "金流退款 API 逾時", "u1005", "done"))
    before = store.all()
    result = apply_submission(proposal, send_all(proposal), tools, users, THREAD)

    line = by_index(result)[0]
    assert (line.outcome, line.reason) == ("blocked", reason)
    assert store.all() == before


def test_card_line_missing_from_submission_is_not_written(store, tools, users):
    proposal = creates_card()
    result = apply_submission(proposal, Submission(items=send_all(proposal).items[:1]), tools, users, THREAD)

    got = by_index(result)
    assert got[0].outcome == "written"
    assert got[1].outcome == "disabled"
    assert "訂單匯出 CSV" not in titles(store)


def test_untouched_issue_written_and_version_bumped(store, tools, users):
    proposal = card(update_item(0, "ISSUE-2", "購物車頁載入過慢", "u1001", "in_progress"))
    result = apply_submission(proposal, send_all(proposal), tools, users, THREAD)

    assert by_index(result)[0].outcome == "written"
    assert store.get("ISSUE-2")["version"] == 2
    assert store.get("ISSUE-2")["status"] == "in_progress"


def test_update_submitted_with_its_before_values_writes_nothing_and_the_rest_is_written(store, tools, users):
    current = Fields(title="購物車頁載入過慢", assignee="u1001", status="todo")
    unchanged = CardItem(index=0, action="update", issue_id="ISSUE-2", version=1, before=current, fields=current,
                         source="我要修改購物車頁狀態", pick="status")
    proposal = Proposal(kind="request", items=[unchanged, create_item(1, "訂單匯出 CSV", "u1001")], blocked=[])

    result = apply_submission(proposal, send_all(proposal), tools, users, THREAD)

    got = by_index(result)
    assert (got[0].outcome, got[0].issue_id, got[0].reason, got[0].fields) == (
        "blocked", "ISSUE-2", "沒有變更", None)
    assert got[1].outcome == "written"
    assert store.get("ISSUE-2")["version"] == 1


def test_issue_changed_after_card_is_not_written(store, tools, users):
    proposal = card(update_item(0, "ISSUE-2", "購物車頁載入過慢", "u1001", "in_progress"))
    store.update("ISSUE-2", {"status": "done"}, 1, "someone-else")
    result = apply_submission(proposal, send_all(proposal), tools, users, THREAD)

    line = by_index(result)[0]
    assert line.outcome == "blocked"
    assert line.reason == "工單已被修改"
    assert store.get("ISSUE-2")["status"] == "done"
    assert store.get("ISSUE-2")["version"] == 2


def test_same_thread_twice_creates_once(store, tools, users):
    proposal = creates_card()
    first = apply_submission(proposal, send_all(proposal), tools, users, THREAD)
    second = apply_submission(proposal, send_all(proposal), tools, users, THREAD)

    assert len(store.all()) == 14
    assert second == first


def test_retry_after_crash_midway_does_not_duplicate(store, users):
    proposal = creates_card()
    with pytest.raises(RuntimeError):
        apply_submission(proposal, send_all(proposal), IssueTools(CrashAfterFirstCreate(store), "u1001"),
                         users, THREAD)
    assert len(store.all()) == 13

    result = apply_submission(proposal, send_all(proposal), IssueTools(store, "u1001"), users, THREAD)

    assert [r.outcome for r in result.results] == ["written", "written"]
    assert len(store.all()) == 14
    assert titles(store).count("結帳頁加上發票載具欄位") == 1
    assert titles(store).count("訂單匯出 CSV") == 1


def stored_fields(store, issue_id):
    row = store.get(issue_id)
    return Fields(title=row["title"], assignee=row["assignee"], status=row["status"])


def test_identical_retry_after_crash_reports_the_stored_rows(store, users):
    proposal = creates_card()
    with pytest.raises(RuntimeError):
        apply_submission(proposal, send_all(proposal), IssueTools(CrashAfterFirstCreate(store), "u1001"),
                         users, THREAD)

    result = apply_submission(proposal, send_all(proposal), IssueTools(store, "u1001"), users, THREAD)

    for line in result.results:
        assert line.outcome == "written"
        assert line.fields == stored_fields(store, line.issue_id)


def test_retry_after_crash_with_edited_title_writes_nothing_new(store, users):
    proposal = creates_card()
    with pytest.raises(RuntimeError):
        apply_submission(proposal, send_all(proposal), IssueTools(CrashAfterFirstCreate(store), "u1001"),
                         users, THREAD)
    before = store.all()

    edited = send_all(proposal, {0: {"title": "結帳頁加上手機條碼欄位"}})
    result = apply_submission(proposal, edited, IssueTools(store, "u1001"), users, THREAD)

    assert [r.outcome for r in result.results] == ["blocked", "blocked"]
    assert all(r.reason == "這張卡已在送出中或已送出" for r in result.results)
    assert store.all() == before


def test_key_already_written_with_other_content_is_blocked(store, tools, users):
    tools.create_issue({"title": "結帳頁加上發票載具欄位", "assignee": "u1002", "status": "todo"}, f"{THREAD}:0")
    before = titles(store)
    proposal = creates_card()

    result = apply_submission(proposal, send_all(proposal, {0: {"title": "結帳頁加上手機條碼欄位"}}),
                              tools, users, THREAD)

    got = by_index(result)
    assert got[0].outcome == "blocked"
    assert got[0].reason == "已用不同內容寫入"
    assert got[1].outcome == "written"
    assert "結帳頁加上手機條碼欄位" not in titles(store)
    assert titles(store) == [*before, "訂單匯出 CSV"]


def test_same_thread_twice_with_updates_writes_once(store, tools, users):
    proposal = m1_card()
    first = apply_submission(proposal, send_all(proposal), tools, users, THREAD)
    second = apply_submission(proposal, send_all(proposal), tools, users, THREAD)

    assert second == first
    assert store.get("ISSUE-2")["version"] == 2
    assert store.get("ISSUE-1")["version"] == 2


def slow_manager(tmp_path, model, users, store):
    conn = sqlite3.connect(tmp_path / "slow-checkpoints.db", check_same_thread=False)
    return TaskManager(model, SlowCreate(store), users, SqliteSaver(conn))


def submit_after(barrier, tm, submission):
    barrier.wait()
    return tm.submit(THREAD, submission)


def cancel_after(delay, tm):
    time.sleep(delay)
    return tm.cancel(THREAD)


def test_concurrent_submits_of_one_card_write_one_set(tmp_path, model, users, store):
    tm = slow_manager(tmp_path, model, users, store)
    proposal = tm.propose(THREAD, "u1001", "meeting", meeting("m1-weekly"))
    edited = send_all(proposal, {2: {"title": "結帳頁加上手機條碼欄位"}})
    barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = [pool.submit(submit_after, barrier, tm, s) for s in (send_all(proposal), edited)]
        results = [run.result() for run in runs]

    assert results[0] == results[1]
    assert results[0] == SubmitResult.model_validate(tm.card(THREAD)["result"])
    assert [r.outcome for r in results[0].results] == ["written"] * 5
    assert len(store.all()) == 13


def test_cancel_during_a_submit_agrees_with_the_card(tmp_path, model, users, store):
    tm = slow_manager(tmp_path, model, users, store)
    proposal = tm.propose(THREAD, "u1001", "meeting", meeting("m1-weekly"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        submitted = pool.submit(tm.submit, THREAD, send_all(proposal))
        cancelled = pool.submit(cancel_after, 0.05, tm)
        results = [submitted.result(), cancelled.result()]

    assert results[1] == results[0]
    assert results[0].status == tm.card(THREAD)["status"] == "submitted"
    assert len(store.all()) == 13


def crashed_midway(tmp_path, model, users, store):
    """Propose m1-weekly and submit it through a store that dies on the create, after both updates were written.
    Returns the card and a TaskManager restarted on the same checkpoint connection."""
    conn = sqlite3.connect(tmp_path / "crash-checkpoints.db", check_same_thread=False)
    crashing = TaskManager(model, DownOnCreate(store), users, SqliteSaver(conn))
    proposal = crashing.propose(THREAD, "u1001", "meeting", meeting("m1-weekly"))
    with pytest.raises(RuntimeError):
        crashing.submit(THREAD, send_all(proposal))
    assert len(store.all()) == 12
    assert [store.get(i)["version"] for i in ("ISSUE-1", "ISSUE-2")] == [2, 2]
    return proposal, TaskManager(model, store, users, SqliteSaver(conn))


def test_cancel_after_crash_midway_writes_nothing(tmp_path, model, users, store):
    proposal, tm = crashed_midway(tmp_path, model, users, store)
    before = store.all()

    result = tm.cancel(THREAD)

    assert [(r.index, r.outcome, r.reason) for r in result.results] == [
        (item.index, "blocked", "已在送出中") for item in proposal.items]
    assert store.all() == before
    assert "結帳頁加上發票載具欄位" not in titles(store)


@pytest.mark.parametrize("change", [{"enabled": False}, {"title": "結帳頁加上手機條碼欄位"}])
def test_changed_resubmit_after_crash_midway_writes_nothing(tmp_path, model, users, store, change):
    proposal, tm = crashed_midway(tmp_path, model, users, store)
    before = store.all()

    result = tm.submit(THREAD, send_all(proposal, {2: change}))

    assert [(r.outcome, r.reason) for r in result.results] == [("blocked", "這張卡已在送出中或已送出")] * 5
    assert store.all() == before
    assert tm.card(THREAD)["status"] == "open"


def test_same_resubmit_after_crash_midway_finishes(tmp_path, model, users, store):
    proposal, tm = crashed_midway(tmp_path, model, users, store)
    tm.submit(THREAD, send_all(proposal, {2: {"enabled": False}}))

    result = tm.submit(THREAD, send_all(proposal))

    assert [r.outcome for r in result.results] == ["written"] * 5
    assert len(store.all()) == 13
    assert titles(store).count("結帳頁加上發票載具欄位") == 1
    assert [store.get(i)["version"] for i in ("ISSUE-1", "ISSUE-2")] == [2, 2]
    assert tm.card(THREAD)["status"] == "submitted"


def test_store_error_marks_line_failed_with_error_type(store, users):
    proposal = card(update_item(0, "ISSUE-2", "購物車頁載入過慢", "u1001", "in_progress"),
                    create_item(1, "訂單匯出 CSV", "u1001"))
    result = apply_submission(proposal, send_all(proposal), IssueTools(LockedOnCreate(store), "u1001"),
                              users, THREAD)

    got = by_index(result)
    assert result.status == "submitted"
    assert got[0].outcome == "written"
    assert got[1].outcome == "failed"
    assert got[1].error_type == "OperationalError"
    assert "訂單匯出 CSV" not in titles(store)


def test_cancel_writes_nothing_and_later_submit_returns_cancelled(tm, store):
    before = store.all()
    proposal = tm.propose("t-cancel", "u1001", "meeting", meeting("m1-weekly"))

    cancelled = tm.cancel("t-cancel")
    assert cancelled.status == "cancelled"
    assert tm.card("t-cancel")["status"] == "cancelled"

    again = tm.submit("t-cancel", send_all(proposal))
    assert again.status == "cancelled"
    assert again.results == []
    assert store.all() == before


@pytest.mark.parametrize("times", [2, 5])
def test_repeat_submits_return_first_result_and_never_call_model(tm, store, model, times):
    proposal = tm.propose(f"t-repeat-{times}", "u1001", "meeting", meeting("m1-weekly"))
    creates = sum(1 for item in proposal.items if item.action == "create")
    assert creates == 1
    calls = model.calls

    results = [tm.submit(f"t-repeat-{times}", send_all(proposal)) for _ in range(times)]

    assert len(store.all()) == 12 + creates
    assert all(r == results[0] for r in results)
    assert results[0].status == "submitted"
    assert model.calls == calls
