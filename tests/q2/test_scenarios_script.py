"""H23: scripts/q2_scenarios.py runs every step even after one fails, then reports."""
import httpx
import pytest

from q2_explore import Tally
from q2_scenarios import step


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


def test_h23_an_exception_outside_the_named_kinds_still_stops_the_run():
    tally = Tally()

    with pytest.raises(ZeroDivisionError):
        step(tally, "first", lambda t, c: 1 / 0)
