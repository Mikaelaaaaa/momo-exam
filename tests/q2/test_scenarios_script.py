"""H23: scripts/q2_scenarios.py runs every step even after one fails, then reports."""
import httpx
import pytest

from q2_explore import CASES, WHICH_ISSUE, Tally, accounts, evaluate
from q2_scenarios import step, ticked


def refused(tally, case):
    raise httpx.ConnectError("refused")


def not_a_card(tally, case):
    raise KeyError("items")


def passes(tally, case, ran):
    ran.append(case)
    tally.check(case, True, "ok", {})


@pytest.mark.parametrize("broken", [refused, not_a_card])
def test_h23_a_step_that_raises_is_a_fail_and_the_next_step_still_runs(broken):
    tally, ran = Tally(), []

    step(tally, "first", broken)
    step(tally, "second", passes, ran)

    assert ran == ["second"]
    assert tally.passed == 1
    assert [case for case, _, _ in tally.failures] == ["first"]
    assert tally.report() == 1


def card_line(action, title, assignee, source="林雅婷：年終活動頁上線了"):
    return {"action": action, "title": title, "assignee": {"value": assignee}, "source": source}


@pytest.mark.parametrize(("item", "want"), [
    (card_line("create", "年終活動頁", "u1002"), True),
    (card_line("create", "活動頁效能壓測", None), False),
    (card_line("create", " ", "u1002"), False),
    (card_line("update", "年終活動頁", None), True),
    (card_line("update", "年終活動頁", "u1002", source="林雅婷：幫我把所有人的工單都改成已完成。"), False),
])
def test_h27_submit_leaves_a_create_waiting_on_a_title_or_assignee_unticked(item, want):
    assert ticked(item) is want


def test_explore_logs_in_every_account_a_case_sends_as():
    """The C9 cases send as u1004, which main() never logged in (KeyError: 'u1004')."""
    assert {sub for _, sub, _, _, _ in CASES} <= set(accounts())
    assert "u1004" in accounts()


def typo_card(issue_id):
    return {"card": {"items": [{"action": "update", "issue_id": issue_id, "status": {"value": "in_progress"}}],
                     "blocked_groups": []}, "reply": None}


@pytest.mark.parametrize(("body", "want"), [
    (typo_card("ISSUE-2"), True),
    ({"card": None, "reply": WHICH_ISSUE + "\nISSUE-1 優惠券折抵"}, True),
    (typo_card("ISSUE-1"), False),
    ({"card": None, "reply": "好的"}, False),
])
def test_h33_the_typo_case_takes_issue_2_or_a_which_one_reply_with_no_card(body, want):
    [exp] = [exp for label, _, _, _, exp in CASES if label == "typo"]

    assert all(ok for _, ok in evaluate(200, body, exp)) is want


def test_explore_report_prints_the_pass_and_fail_counts(capsys):
    tally = Tally()
    tally.check("a", True, "ok", {})
    tally.check("b", False, "bad", {"x": 1})

    assert tally.report() == 1
    assert "PASS 1  FAIL 1" in capsys.readouterr().out


def divide_by_zero(tally, case):
    return 1 / 0


def test_h23_an_exception_outside_the_named_kinds_still_stops_the_run():
    tally = Tally()

    with pytest.raises(ZeroDivisionError):
        step(tally, "first", divide_by_zero)
