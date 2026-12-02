import json

import pytest

from q2.mock_model import MockModel, UnknownMeetingError
from q2.store import FIELDS, IssueStore

from q2_paths import FIXTURES, SEED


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
