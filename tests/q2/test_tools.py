import pytest

from q2.store import IssueNotFound, IssueStore, VersionConflict
from q2.tools import IssueTools, PermissionDenied

from q2_paths import SEED


@pytest.fixture
def store(tmp_path):
    return IssueStore.from_fixture(tmp_path / "issues.db", SEED / "issues.json")


def ids(issues):
    return [i["issue_id"] for i in issues]


@pytest.mark.parametrize("sub, issue_id", [
    ("u1001", "ISSUE-1"),
    ("u1001", "ISSUE-3"),
])
def test_update_written_for_assignee_or_reporter(store, sub, issue_id):
    got = IssueTools(store, sub).update_issue(issue_id, {"status": "done"}, 1, f"k-{issue_id}")
    assert got["status"] == "done"
    assert got["version"] == 2
    assert store.get(issue_id)["status"] == "done"


@pytest.mark.parametrize("sub, issue_id", [
    ("u1001", "ISSUE-6"),
    ("u1004", "ISSUE-12"),
])
def test_update_blocked_outside_scope(store, sub, issue_id):
    before = store.get(issue_id)
    with pytest.raises(PermissionDenied):
        IssueTools(store, sub).update_issue(issue_id, {"status": "done"}, 1, f"k-{issue_id}")
    assert store.get(issue_id) == before


def test_update_retry_after_reassign_returns_stored_write(store):
    tools = IssueTools(store, "u1002")
    first = tools.update_issue("ISSUE-3", {"assignee": "u1003"}, 1, "k-reassign")
    assert tools.can_update(store.get("ISSUE-3")) is False
    assert tools.update_issue("ISSUE-3", {"assignee": "u1003"}, 1, "k-reassign") == first
    assert store.get("ISSUE-3")["version"] == 2


def test_update_fresh_key_after_reassign_blocked(store):
    tools = IssueTools(store, "u1002")
    tools.update_issue("ISSUE-3", {"assignee": "u1003"}, 1, "k-reassign")
    with pytest.raises(PermissionDenied):
        tools.update_issue("ISSUE-3", {"status": "done"}, 2, "k-later")
    assert store.get("ISSUE-3")["status"] == "todo"


def test_update_current_writes_at_the_issue_version_now(store):
    store.update("ISSUE-10", {"status": "in_progress"}, 1, "someone-else")
    got = IssueTools(store, "u1001").update_current_issue("ISSUE-10", {"status": "done"}, "k-current")
    assert (got["status"], got["version"]) == ("done", 3)


@pytest.mark.parametrize("issue_id, error", [("ISSUE-6", PermissionDenied), ("ISSUE-99", IssueNotFound)])
def test_update_current_blocked_outside_scope_or_unknown(store, issue_id, error):
    before = store.all()
    with pytest.raises(error):
        IssueTools(store, "u1001").update_current_issue(issue_id, {"status": "done"}, "k-current")
    assert store.all() == before


def test_update_current_retry_after_reassign_returns_stored_write(store):
    tools = IssueTools(store, "u1002")
    first = tools.update_current_issue("ISSUE-3", {"assignee": "u1003"}, "k-reassign")
    assert tools.can_update(store.get("ISSUE-3")) is False
    assert tools.update_current_issue("ISSUE-3", {"assignee": "u1003"}, "k-reassign") == first
    assert store.get("ISSUE-3")["version"] == 2


def test_can_update_ignores_roles(store):
    manager = IssueTools(store, "u1004")
    assert manager.can_update(store.get("ISSUE-1")) is True
    assert manager.can_update(store.get("ISSUE-12")) is False


def test_update_unknown_issue_raises_not_found(store):
    with pytest.raises(IssueNotFound):
        IssueTools(store, "u1001").update_issue("ISSUE-99", {"status": "done"}, 1, "k-99")


def test_update_stale_version_raises_conflict(store):
    with pytest.raises(VersionConflict):
        IssueTools(store, "u1001").update_issue("ISSUE-1", {"status": "done"}, 7, "k-stale")


def test_create_sets_reporter_to_sub(store):
    got = IssueTools(store, "u1001").create_issue(
        {"title": "訂單匯出 CSV", "assignee": "u1002", "status": "todo"}, "k-new")
    assert got["reporter"] == "u1001"
    assert got["assignee"] == "u1002"
    assert store.get(got["issue_id"])["reporter"] == "u1001"


def test_create_ignores_reporter_in_fields(store):
    got = IssueTools(store, "u1001").create_issue(
        {"title": "訂單匯出 CSV", "assignee": "u1002", "status": "todo", "reporter": "u1004"}, "k-new")
    assert got["reporter"] == "u1001"


def test_search_all_returns_own_scope(store):
    assert ids(IssueTools(store, "u1001").search_my_issues()) == ["ISSUE-1", "ISSUE-2", "ISSUE-3", "ISSUE-10"]


def test_search_other_scope_title_returns_empty(store):
    assert IssueTools(store, "u1001").search_my_issues("退款") == []


def test_search_filters_by_title_substring(store):
    assert ids(IssueTools(store, "u1001").search_my_issues("頁")) == ["ISSUE-1", "ISSUE-2", "ISSUE-3", "ISSUE-10"]
    assert ids(IssueTools(store, "u1001").search_my_issues("購物車")) == ["ISSUE-2"]
