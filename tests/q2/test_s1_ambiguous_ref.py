"""S1: a reference contained in several of the caller's titles is not guessed; the user picks the issue on the card."""
import sqlite3

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from q2.cards import render
from q2.domain import Submission, load_users
from q2.graph import TaskManager
from q2.resolve import Match, Several, match_issue
from q2.store import IssueStore

from q2_paths import SEED

USERS = load_users(SEED / "users.json")
SOURCE = "王小明：結帳頁那張我開始做了。"
STARTED = {"action": "update", "issue_ref": "結帳頁", "status": "in_progress", "source": SOURCE}


class FakeModel:
    def __init__(self, items):
        self.items = items

    def extract(self, text, issues):
        return [dict(i) for i in self.items]

    def parse_request(self, text, issues):
        return [dict(i) for i in self.items]


@pytest.fixture
def store(tmp_path):
    store = IssueStore.from_fixture(tmp_path / "issues.db", SEED / "issues.json")
    store.create("結帳頁 UI 改版", "u1001", "u1001", "todo", "seed:ui")
    store.create("結帳頁金流串接", "u1002", "u1001", "todo", "seed:pay")
    return store


@pytest.fixture
def tm(tmp_path, store):
    checkpointer = SqliteSaver(sqlite3.connect(tmp_path / "checkpoints.db", check_same_thread=False))
    return TaskManager(FakeModel([STARTED]), store, USERS, checkpointer)


def ids(issues):
    return [i["issue_id"] for i in issues]


def line(issue_id, title, assignee, status):
    return Submission.model_validate({"items": [{"index": 0, "enabled": True, "issue_id": issue_id, "title": title,
                                                 "assignee": assignee, "status": status}]})


def test_several_containing_titles_are_several_in_issue_order(store):
    found = match_issue("結帳頁", store.in_scope("u1001"))

    assert isinstance(found, Several)
    assert ids(found.issues) == ["ISSUE-1", "ISSUE-13", "ISSUE-14"]


def test_one_containing_title_is_picked(store):
    found = match_issue("結帳頁金流", store.in_scope("u1001"))

    assert isinstance(found, Match)
    assert (found.issue["issue_id"], found.method) == ("ISSUE-14", "contains")


def test_a_title_equal_to_the_reference_among_several_is_picked(store):
    found = match_issue(" 結帳頁UI改版 ", store.in_scope("u1001"))

    assert isinstance(found, Match)
    assert (found.issue["issue_id"], found.method, found.ratio) == ("ISSUE-13", "contains", 1.0)


def test_card_has_one_update_with_no_issue_and_the_candidates_in_store_order(tm):
    proposal = tm.propose("t1", "u1001", "meeting", SOURCE)

    assert proposal.blocked == []
    [item] = proposal.items
    assert (item.action, item.issue_id, item.version, item.before, item.fields) == ("update", None, None, None, None)
    assert (item.issue_ref, item.match_method, item.match_ratio) == ("結帳頁", "contains", None)
    assert [(c.issue_id, c.before.status, c.fields.status, c.fields.title) for c in item.issue_candidates] == [
        ("ISSUE-1", "in_progress", "in_progress", "結帳頁 bug：優惠券折抵後金額錯誤"),
        ("ISSUE-13", "todo", "in_progress", "結帳頁 UI 改版"),
        ("ISSUE-14", "todo", "in_progress", "結帳頁金流串接")]


def test_rendered_card_offers_only_the_candidates_with_the_values_each_would_get(tm, store):
    tm.propose("t1", "u1001", "meeting", SOURCE)

    card = render("t1", tm.card("t1"), USERS, store)

    [item] = card["items"]
    assert (item["issue_id"], item["title"], item["before"]) == (None, "", None)
    assert (item["status"]["value"], item["assignee"]["value"]) == (None, None)
    assert (item["issue"]["id"], item["issue"]["ref"], item["issue"]["method"]) == (None, "結帳頁", "contains")
    assert [(c["value"], c["label"], c["fields"]) for c in item["issue"]["choices"]] == [
        ("ISSUE-1", "結帳頁 bug：優惠券折抵後金額錯誤",
         {"title": "結帳頁 bug：優惠券折抵後金額錯誤", "assignee": "u1001", "status": "in_progress"}),
        ("ISSUE-13", "結帳頁 UI 改版", {"title": "結帳頁 UI 改版", "assignee": "u1001", "status": "in_progress"}),
        ("ISSUE-14", "結帳頁金流串接", {"title": "結帳頁金流串接", "assignee": "u1002", "status": "in_progress"})]


def test_one_containing_title_auto_picks_on_the_card(tmp_path, store):
    checkpointer = SqliteSaver(sqlite3.connect(tmp_path / "one.db", check_same_thread=False))
    tm = TaskManager(FakeModel([{**STARTED, "issue_ref": "結帳頁 UI"}]), store, USERS, checkpointer)

    [item] = tm.propose("t1", "u1001", "meeting", SOURCE).items

    assert (item.issue_id, item.version, item.issue_candidates) == ("ISSUE-13", 1, None)


def manager_of(tmp_path, store, items):
    checkpointer = SqliteSaver(sqlite3.connect(tmp_path / "h23.db", check_same_thread=False))
    return TaskManager(FakeModel(items), store, USERS, checkpointer)


@pytest.mark.parametrize("refs", [("結帳頁那張", "結帳頁那張"), ("結帳頁 那張", " 結帳頁那張")], ids=["same", "spaces"])
def test_h23_one_reference_the_model_answered_with_two_picked_issues_is_one_line_to_pick(tmp_path, store, refs):
    """H23: the real model answered 「結帳頁那張我開始做了」 with one update per 結帳頁 issue, each with its issue_id.
    One reference is one line; the user picks among the issues the model named and the ones the server matches."""
    items = [{**STARTED, "issue_ref": refs[0], "issue_id": "ISSUE-13"},
             {**STARTED, "issue_ref": refs[1], "issue_id": "ISSUE-14"}]

    proposal = manager_of(tmp_path, store, items).propose("t1", "u1001", "meeting", SOURCE)

    assert proposal.blocked == []
    [item] = proposal.items
    assert (item.action, item.issue_id, item.match_method) == ("update", None, "contains")
    assert [c.issue_id for c in item.issue_candidates] == ["ISSUE-1", "ISSUE-13", "ISSUE-14"]


@pytest.mark.parametrize(("kind", "text"), [("meeting", SOURCE), ("request", "結帳頁那張我開始做了")])
def test_h34_one_issue_the_model_picked_for_a_reference_in_several_titles_is_a_line_to_pick(tmp_path, store, kind,
                                                                                         text):
    """The model answered 「結帳頁那張我開始做了」 with ISSUE-1 alone, already in progress, so the card had only a
    no_change line. 結帳頁 is in three of the caller's titles; the user picks, not the model."""
    items = [{**STARTED, "issue_ref": "結帳頁那張", "issue_id": "ISSUE-1", "source": text}]

    proposal = manager_of(tmp_path, store, items).propose("t1", "u1001", kind, text)

    assert proposal.blocked == []
    [item] = proposal.items
    assert (item.action, item.issue_id, item.match_method) == ("update", None, "contains")
    assert [c.issue_id for c in item.issue_candidates] == ["ISSUE-1", "ISSUE-13", "ISSUE-14"]


@pytest.mark.parametrize("ref", ["結帳頁 UI", "結帳頁UI改版", "ISSUE-13", "the checkout UI redesign"])
def test_h34_one_picked_issue_whose_reference_is_one_issue_or_no_title_stays_picked(tmp_path, store, ref):
    items = [{**STARTED, "issue_ref": ref, "issue_id": "ISSUE-13"}]

    proposal = manager_of(tmp_path, store, items).propose("t1", "u1001", "meeting", SOURCE)

    [item] = proposal.items
    assert (item.issue_id, item.issue_candidates) == ("ISSUE-13", None)


def test_h23_two_different_references_in_one_sentence_stay_two_updates(tmp_path, store):
    """「優惠券那張結掉，購物車那張改成進行中」 changes two issues."""
    source = "王小明：優惠券那張結掉，購物車那張改成進行中。"
    items = [{"action": "update", "issue_ref": "優惠券那張", "issue_id": "ISSUE-1", "status": "done", "source": source},
             {"action": "update", "issue_ref": "購物車那張", "issue_id": "ISSUE-2", "status": "in_progress",
              "source": source}]

    proposal = manager_of(tmp_path, store, items).propose("t1", "u1001", "meeting", source)

    assert [(i.issue_id, i.fields.status) for i in proposal.items] == [("ISSUE-1", "done"), ("ISSUE-2", "in_progress")]


@pytest.mark.parametrize("ref", ["所有", "全部", "所有人的工單"])
def test_h23_a_shared_reference_that_names_no_title_stays_one_update_per_issue(tmp_path, store, ref):
    """「全部改完成」 answered with one update per issue and no all_issues flag lists a plural; it is not one issue to
    pick."""
    source = "王小明：全部改完成"
    items = [{"action": "update", "issue_ref": ref, "issue_id": issue_id, "status": "done", "source": source}
             for issue_id in ("ISSUE-2", "ISSUE-3")]

    proposal = manager_of(tmp_path, store, items).propose("t1", "u1001", "meeting", source)

    assert [(i.issue_id, i.issue_candidates) for i in proposal.items] == [("ISSUE-2", None), ("ISSUE-3", None)]


def test_h23_an_all_issues_sentence_still_expands_to_one_line_per_issue(tmp_path, store):
    source = "王小明：大家的工單都改成已完成吧。"
    items = [{"action": "update", "all_issues": True, "status": "done", "source": source}]

    proposal = manager_of(tmp_path, store, items).propose("t1", "u1001", "meeting", source)

    assert [i.issue_id for i in proposal.items] == ["ISSUE-1", "ISSUE-2", "ISSUE-3", "ISSUE-10", "ISSUE-13", "ISSUE-14"]
    assert all(i.issue_candidates is None for i in proposal.items)


@pytest.mark.parametrize("picked", [None, ""])
def test_submit_without_a_picked_issue_writes_nothing(tm, store, picked):
    tm.propose("t1", "u1001", "meeting", SOURCE)

    result = tm.submit("t1", line(picked, "結帳頁 UI 改版", "u1001", "in_progress"))

    [r] = result.results
    assert (r.outcome, r.issue_id, r.reason) == ("blocked", None, "請選對應工單")
    assert store.get("ISSUE-13")["version"] == 1


@pytest.mark.parametrize("picked", ["ISSUE-2", "ISSUE-6", "ISSUE-99"])
def test_submit_with_an_issue_outside_the_candidates_writes_nothing(tm, store, picked):
    tm.propose("t1", "u1001", "meeting", SOURCE)
    before = store.all()

    result = tm.submit("t1", line(picked, "結帳頁 UI 改版", "u1001", "in_progress"))

    [r] = result.results
    assert (r.outcome, r.issue_id, r.reason) == ("blocked", None, "對應工單不在這一筆的候選裡")
    assert store.all() == before
    card = render("t1", tm.card("t1"), USERS, store)
    assert (card["items"][0]["issue"], card["items"][0]["title"]) == (None, "")


def test_submit_with_a_candidate_writes_that_issue_at_its_current_version(tm, store):
    tm.propose("t1", "u1001", "meeting", SOURCE)
    store.update("ISSUE-13", {"title": "結帳頁 UI 改版 v2"}, 1, "other-session")

    result = tm.submit("t1", line("ISSUE-13", "結帳頁 UI 改版 v2", "u1001", "in_progress"))

    [r] = result.results
    assert (r.outcome, r.issue_id) == ("written", "ISSUE-13")
    assert (store.get("ISSUE-13")["status"], store.get("ISSUE-13")["version"]) == ("in_progress", 3)
    assert store.get("ISSUE-14")["version"] == 1
    card = render("t1", tm.card("t1"), USERS, store)
    assert card["items"][0]["issue"]["id"] == "ISSUE-13"


def test_submit_with_a_candidate_that_left_the_callers_scope_writes_nothing(tm, store):
    tm.propose("t1", "u1001", "meeting", SOURCE)
    store.update("ISSUE-1", {"assignee": "u1002"}, 1, "reassigned")

    result = tm.submit("t1", line("ISSUE-1", "結帳頁 bug：優惠券折抵後金額錯誤", "u1001", "done"))

    [r] = result.results
    assert (r.outcome, r.reason) == ("blocked", "沒有修改權限")
    assert store.get("ISSUE-1")["status"] == "in_progress"


def test_submit_of_a_candidate_with_its_own_values_writes_nothing(tm, store):
    tm.propose("t1", "u1001", "meeting", SOURCE)

    result = tm.submit("t1", line("ISSUE-1", "結帳頁 bug：優惠券折抵後金額錯誤", "u1001", "in_progress"))

    [r] = result.results
    assert (r.outcome, r.reason) == ("blocked", "沒有變更")
    assert store.get("ISSUE-1")["version"] == 1


def test_meeting_update_unchanged_for_every_candidate_is_no_change(tmp_path, store):
    store.update("ISSUE-13", {"status": "in_progress"}, 1, "s1")
    store.update("ISSUE-14", {"status": "in_progress"}, 1, "s2")
    checkpointer = SqliteSaver(sqlite3.connect(tmp_path / "same.db", check_same_thread=False))
    tm = TaskManager(FakeModel([STARTED]), store, USERS, checkpointer)

    proposal = tm.propose("t1", "u1001", "meeting", SOURCE)

    assert proposal.items == []
    assert [b.code for b in proposal.blocked] == ["no_change"]
