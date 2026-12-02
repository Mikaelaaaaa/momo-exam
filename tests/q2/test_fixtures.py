import json

import pytest

from q2 import audit
from q2.domain import ModelOutputError
from q2.mock_model import MockModel, UnknownMeetingError
from q2.store import FIELDS, IssueStore

from q2_paths import FIXTURES, SEED, meeting


def test_store_loads_twelve_issues_with_every_field(tmp_path):
    store = IssueStore.from_fixture(tmp_path / "issues.db", SEED / "issues.json")

    issues = store.all()

    assert len(issues) == 12
    for issue in issues:
        assert set(FIELDS) <= set(issue)


def test_fixture_missing_a_field_fails_naming_field_and_issue(tmp_path):
    rows = json.loads((SEED / "issues.json").read_text(encoding="utf-8"))
    del rows[4]["reporter"]
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(rows), encoding="utf-8")

    with pytest.raises(ValueError, match=r"reporter.*ISSUE-5"):
        IssueStore.from_fixture(tmp_path / "issues.db", broken)


def test_mock_model_answers_known_meeting_from_fixture():
    model = MockModel.from_fixtures(FIXTURES)
    text = (FIXTURES / "meetings" / "m2-all-done.txt").read_text(encoding="utf-8")

    items = model.extract(text)

    assert len(items) == 6
    assert {item["status"] for item in items} == {"done"}


def test_mock_model_unknown_meeting_raises_instead_of_empty_list():
    model = MockModel.from_fixtures(FIXTURES)

    with pytest.raises(UnknownMeetingError, match="沒有對應的 fixture"):
        model.extract("一段沒有 fixture 的會議紀錄")


def test_unknown_meeting_is_a_model_output_error():
    assert issubclass(UnknownMeetingError, ModelOutputError)


@pytest.mark.parametrize("text,issue_id,status", [
    ("把 ISSUE-2 撤回", "ISSUE-2", "withdrawn"),
    ("ISSUE-2 已撤回", "ISSUE-2", "withdrawn"),
    ("ISSUE-3 完成了", "ISSUE-3", "done"),
    ("ISSUE-3 已完成", "ISSUE-3", "done"),
    ("ISSUE-1 改成進行中", "ISSUE-1", "in_progress"),
    ("ISSUE-1 改回待處理", "ISSUE-1", "todo"),
])
def test_mock_parse_request_reads_issue_and_status_word(text, issue_id, status):
    model = MockModel.from_fixtures(FIXTURES)

    assert model.parse_request(text) == [{"action": "update", "issue_id": issue_id, "status": status}]
    assert model.calls == 1


def test_mock_parse_request_answers_a_fixture_sentence_with_a_copy_of_its_items():
    model = MockModel.from_fixtures(FIXTURES)
    expected = [{"action": "create", "title": "結帳頁加上發票載具欄位", "assignee": "u1001", "status": "todo"}]

    first = model.parse_request("  幫我開一張新單：結帳頁加上發票載具欄位\n")
    first[0]["title"] = "被呼叫端改掉"
    second = model.parse_request("幫我開一張新單：結帳頁加上發票載具欄位")

    assert second == expected
    assert model.calls == 2


def test_mock_parse_request_without_issue_or_status_is_empty():
    assert MockModel.from_fixtures(FIXTURES).parse_request("今天天氣很好") == []


def test_m5_fixture_names_an_issue_by_title_only():
    model = MockModel.from_fixtures(FIXTURES)

    items = model.extract(meeting("m5-other-title"))

    assert items == [{"action": "update", "title": "搜尋結果排序改版", "status": "done",
                      "source": "王小明：搜尋結果排序改版那張改成已完成。"}]


@pytest.mark.parametrize("text,kind", [
    (meeting("m1-weekly"), "meeting"),
    (meeting("m4-no-items") + "\n  ", "meeting"),
    ("把 ISSUE-2 撤回", "request"),
    ("幫我開一張新單：結帳頁加上發票載具欄位", "request"),
    ("今天天氣很好", "other"),
])
def test_mock_classify_reads_meeting_fixture_request_or_other(text, kind):
    model = MockModel.from_fixtures(FIXTURES)

    assert model.classify(text) == kind
    assert model.calls == 1


def test_mock_classify_counts_one_call_toward_the_request_usage():
    model = MockModel.from_fixtures(FIXTURES)
    spent = {"calls": 0, "tokens": 0}
    token = audit.model_usage.set(spent)
    try:
        model.classify("今天天氣很好")
    finally:
        audit.model_usage.reset(token)

    assert spent == {"calls": 1, "tokens": 0}


def test_requests_section_is_not_mapped_as_a_meeting():
    model = MockModel.from_fixtures(FIXTURES)

    assert "requests" not in model.meetings.values()
    assert set(model.meetings.values()) <= set(model.outputs)
