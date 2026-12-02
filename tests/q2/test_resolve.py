import difflib
import json

import pytest

from q2.domain import load_users
from q2.resolve import (MATCH_THRESHOLD, THAT_ONE, Several, match_issue, people_named_in, resolve_person, said_names,
                        said_people, said_subs)

from q2_paths import SEED

ISSUES = json.loads((SEED / "issues.json").read_text(encoding="utf-8"))
U1001_ISSUES = [i for i in ISSUES if "u1001" in (i["assignee"], i["reporter"])]


@pytest.fixture
def users():
    return load_users(SEED / "users.json")


def roster_with(tmp_path, *extra):
    roster = json.loads((SEED / "users.json").read_text(encoding="utf-8"))
    roster.extend(extra)
    path = tmp_path / "users.json"
    path.write_text(json.dumps(roster, ensure_ascii=False), encoding="utf-8")
    return load_users(path)


@pytest.fixture
def two_xiaoming(tmp_path):
    return roster_with(tmp_path, {"sub": "u1006", "name": "張小明", "aliases": ["小明"], "dept": "ec-platform",
                                  "roles": ["engineer"]})


@pytest.fixture
def unusual_names(tmp_path):
    return roster_with(
        tmp_path,
        {"sub": "u1007", "name": "歐陽娜娜", "aliases": ["娜娜"], "dept": "ec-platform", "roles": ["engineer"]},
        {"sub": "u1008", "name": "林和平", "aliases": ["和平"], "dept": "ec-platform", "roles": ["engineer"]})


@pytest.mark.parametrize(("said", "subs"), [
    ("王小明", ["u1001"]),
    ("美玲", ["u1002"]),
    (" 陳大文 ", ["u1003"]),
    ("阿美", []),
    ("王", []),
])
def test_resolve_person_by_full_name_or_alias(users, said, subs):
    assert resolve_person(said, users) == subs


def test_seed_roster_gives_every_user_their_given_name_as_an_alias(users):
    assert {sub: u["aliases"] for sub, u in users.items()} == {
        "u1001": ["小明"], "u1002": ["美玲"], "u1003": ["大文"], "u1004": ["雅婷"], "u1005": ["志豪"]}


def test_resolve_person_matches_only_the_aliases_listed_not_the_name_minus_its_first_character(unusual_names):
    assert resolve_person("娜娜", unusual_names) == ["u1007"]
    assert resolve_person("歐陽娜娜", unusual_names) == ["u1007"]
    assert resolve_person("陽娜娜", unusual_names) == []


def test_resolve_person_ambiguous_alias_returns_every_sub_sorted(two_xiaoming):
    assert resolve_person("小明", two_xiaoming) == ["u1001", "u1006"]
    assert resolve_person("張小明", two_xiaoming) == ["u1006"]


@pytest.mark.parametrize(("said", "names"), [
    ("林和平", ["林和平"]),
    (" 和平 ", ["和平"]),
    ("美玲和大文", ["美玲", "大文"]),
    ("阿凱和阿美", ["阿凱", "阿美"]),
])
def test_said_people_takes_a_whole_roster_name_before_splitting_on_separators(unusual_names, said, names):
    assert said_people(said, unusual_names) == names


@pytest.mark.parametrize(("said", "subs"), [
    ("林和平", ["u1008"]),
    ("和平", ["u1008"]),
    ("娜娜與美玲", ["u1002", "u1007"]),
    ("美玲和阿凱", []),
])
def test_said_subs_keeps_a_name_with_a_separator_in_it_as_one_person(unusual_names, said, subs):
    assert said_subs(said, unusual_names) == subs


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


@pytest.mark.parametrize(("text", "named"), [
    ("開一張「會員中心改版」給小明", {"u1001": "小明"}),
    ("開一張「會員中心改版」給王小明", {"u1001": "王小明"}),
    ("開一張「會員中心改版」給美玲跟大文", {"u1002": "美玲", "u1003": "大文"}),
    ("開一張「會員中心改版」", {}),
    ("開一張「會員中心改版」給阿凱", {}),
])
def test_h32_people_named_in_finds_each_roster_name_or_alias_in_the_text(users, text, named):
    assert people_named_in(text, users) == named


def test_h32_an_alias_two_people_share_names_both(two_xiaoming):
    assert people_named_in("開一張「會員中心改版」給小明", two_xiaoming) == {"u1001": "小明", "u1006": "小明"}


def test_match_issue_by_id():
    match = match_issue("ISSUE-2", ISSUES)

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
    expected = difflib.SequenceMatcher(None, THAT_ONE.sub("", "".join(ref.split())),
                                       "".join(issue["title"].split())).ratio()

    match = match_issue(ref, ISSUES)

    assert (match.issue["issue_id"], match.method) == (issue_id, "contains")
    assert match.ratio == expected


@pytest.mark.parametrize("ref", ["結帳頁那張", "結帳頁這張", "結帳頁那個", "結帳頁 那一張 "])
def test_h23_a_trailing_that_one_is_not_part_of_the_reference(ref):
    """「結帳頁那張」 refers to the 結帳頁 issues; 那張 is not in any title, so it must not stop the containment match."""
    issues = [{"issue_id": "ISSUE-1", "title": "結帳頁 bug"}, {"issue_id": "ISSUE-13", "title": "結帳頁 UI 改版"},
              {"issue_id": "ISSUE-2", "title": "購物車頁載入過慢"}]

    assert match_issue(ref, issues) == Several(issues[:2])


def test_match_issue_by_similarity_at_threshold():
    ratio = difflib.SequenceMatcher(None, "購物車載入很慢", "購物車頁載入過慢").ratio()
    assert ratio >= MATCH_THRESHOLD

    match = match_issue("購物車載入很慢", ISSUES)

    assert (match.issue["issue_id"], match.method, match.ratio) == ("ISSUE-2", "similar", ratio)


@pytest.mark.parametrize("ref", ["購物車頁面讀取很慢", "完全無關的事情", "ISSUE-99", "", "  "])
def test_match_issue_below_threshold_is_none(ref):
    assert match_issue(ref, ISSUES) is None


@pytest.mark.parametrize("ref", ["ISSUE-6", "退款 API 逾時", "會員等級頁"])
def test_h4_match_issue_never_finds_an_issue_outside_the_issues_it_is_given(ref):
    """The caller's issues are all it searches, so someone else's issue is not found rather than found and refused."""
    assert match_issue(ref, U1001_ISSUES) is None


def test_match_issue_similar_tie_takes_the_first_in_store_order():
    issues = [{"issue_id": "ISSUE-1", "title": "購物車頁載入過慢"}, {"issue_id": "ISSUE-2", "title": "購物車頁載入過慢"}]

    match = match_issue("購物車載入很慢", issues)

    assert (match.issue["issue_id"], match.method) == ("ISSUE-1", "similar")


def test_match_issue_two_same_titles_containing_the_ref_are_several():
    issues = [{"issue_id": "ISSUE-1", "title": "首頁改版"}, {"issue_id": "ISSUE-2", "title": "首頁改版"}]

    assert match_issue("首頁改版了", issues) == Several(issues)


def test_match_issue_several_containing_titles_take_the_highest_ratio():
    issues = [{"issue_id": "ISSUE-1", "title": "首頁改版第一階段的所有細節"},
              {"issue_id": "ISSUE-2", "title": "首頁改版"},
              {"issue_id": "ISSUE-3", "title": "首頁改版二"}]

    match = match_issue("首頁改版二", issues)

    assert (match.issue["issue_id"], match.method, match.ratio) == ("ISSUE-3", "contains", 1.0)
