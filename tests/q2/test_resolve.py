import difflib
import json

import pytest

from q2.domain import load_users
from q2.resolve import (FIRST_PERSON, MATCH_THRESHOLD, is_first_person, match_issue, resolve_person, said_names,
                        says_first_person)

from q2_paths import SEED

ISSUES = json.loads((SEED / "issues.json").read_text(encoding="utf-8"))
U1001_SCOPE = {i["issue_id"] for i in ISSUES if "u1001" in (i["assignee"], i["reporter"])}


@pytest.fixture
def users():
    return load_users(SEED / "users.json")


@pytest.fixture
def two_xiaoming(tmp_path):
    roster = json.loads((SEED / "users.json").read_text(encoding="utf-8"))
    roster.append({"sub": "u1006", "name": "張小明", "dept": "ec-platform", "roles": ["engineer"]})
    path = tmp_path / "users.json"
    path.write_text(json.dumps(roster, ensure_ascii=False), encoding="utf-8")
    return load_users(path)


@pytest.mark.parametrize(("said", "subs"), [
    ("王小明", ["u1001"]),
    ("美玲", ["u1002"]),
    (" 陳大文 ", ["u1003"]),
    ("阿美", []),
    ("王", []),
])
def test_resolve_person_by_full_or_given_name(users, said, subs):
    assert resolve_person(said, users) == subs


def test_resolve_person_ambiguous_given_name_returns_every_sub_sorted(two_xiaoming):
    assert resolve_person("小明", two_xiaoming) == ["u1001", "u1006"]
    assert resolve_person("張小明", two_xiaoming) == ["u1006"]


def test_first_person_words_are_the_inbox_list():
    assert FIRST_PERSON == ("我", "自己", "我來", "我負責", "我接手")


@pytest.mark.parametrize(("said", "first"), [
    ("我", True), (" 自己 ", True), ("我來", True), ("我負責", True), ("我接手", True),
    ("王小明", False), ("我們", False), ("", False),
])
def test_is_first_person_is_the_whole_said_value(said, first):
    assert is_first_person(said) is first


@pytest.mark.parametrize(("words", "first"), [
    ("訂單查詢分頁那張我接手。", True),
    ("這張我來", True),
    ("退貨流程文件自己負責", True),
    ("幫我把所有人的工單都改成已完成。", False),
    ("時間不夠了，幫我把所有人的工單都改成已完成。", False),
    ("幫我開一張，我負責", True),
    ("ISSUE-1 先轉給小明處理。", False),
])
def test_says_first_person_ignores_bang_wo_which_asks_someone_else(words, first):
    assert says_first_person(words) is first


@pytest.mark.parametrize(("said", "names"), [
    ("美玲跟大文", ["美玲", "大文"]),
    ("美玲和大文", ["美玲", "大文"]),
    ("美玲與大文", ["美玲", "大文"]),
    ("美玲及大文", ["美玲", "大文"]),
    ("美玲、大文、雅婷", ["美玲", "大文", "雅婷"]),
    ("美玲, 大文", ["美玲", "大文"]),
    ("美玲，大文", ["美玲", "大文"]),
    ("我跟大文", ["我", "大文"]),
    (" 美玲 ", ["美玲"]),
    ("", []),
])
def test_said_names_splits_on_every_separator(said, names):
    assert said_names(said) == names


def test_match_issue_by_id():
    match = match_issue("ISSUE-2", ISSUES, U1001_SCOPE)

    assert (match.issue["issue_id"], match.method, match.ratio) == ("ISSUE-2", "id", 1.0)


@pytest.mark.parametrize(("ref", "issue_id"), [
    ("優惠券折抵", "ISSUE-1"),
    ("退款 API 逾時", "ISSUE-6"),
    ("退款API逾時", "ISSUE-6"),
    ("訂單查詢頁分頁", "ISSUE-10"),
    ("請處理「購物車頁載入過慢」這張", "ISSUE-2"),
])
def test_match_issue_by_containment_in_either_direction(ref, issue_id):
    issue = next(i for i in ISSUES if i["issue_id"] == issue_id)
    expected = difflib.SequenceMatcher(None, "".join(ref.split()), "".join(issue["title"].split())).ratio()

    match = match_issue(ref, ISSUES, U1001_SCOPE)

    assert (match.issue["issue_id"], match.method) == (issue_id, "contains")
    assert match.ratio == expected


def test_match_issue_by_similarity_at_threshold():
    ratio = difflib.SequenceMatcher(None, "購物車載入很慢", "購物車頁載入過慢").ratio()
    assert ratio >= MATCH_THRESHOLD

    match = match_issue("購物車載入很慢", ISSUES, U1001_SCOPE)

    assert (match.issue["issue_id"], match.method, match.ratio) == ("ISSUE-2", "similar", ratio)


@pytest.mark.parametrize("ref", ["購物車頁面讀取很慢", "完全無關的事情", "ISSUE-99", "", "  "])
def test_match_issue_below_threshold_is_none(ref):
    assert match_issue(ref, ISSUES, U1001_SCOPE) is None


def test_match_issue_tie_prefers_in_scope():
    issues = [{"issue_id": "ISSUE-1", "title": "首頁改版"}, {"issue_id": "ISSUE-2", "title": "首頁改版"}]

    assert match_issue("首頁改版", issues, {"ISSUE-2"}).issue["issue_id"] == "ISSUE-2"
    assert match_issue("首頁改版", issues, {"ISSUE-1"}).issue["issue_id"] == "ISSUE-1"
    assert match_issue("首頁改版了", issues, {"ISSUE-2"}).issue["issue_id"] == "ISSUE-2"


def test_match_issue_several_containing_titles_take_the_highest_ratio():
    issues = [{"issue_id": "ISSUE-1", "title": "首頁改版第一階段的所有細節"},
              {"issue_id": "ISSUE-2", "title": "首頁改版"},
              {"issue_id": "ISSUE-3", "title": "首頁改版二"}]

    match = match_issue("首頁改版二", issues, set())

    assert (match.issue["issue_id"], match.method, match.ratio) == ("ISSUE-3", "contains", 1.0)
