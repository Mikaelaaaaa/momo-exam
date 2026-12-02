import time

import pytest

from fakes import SECRET, FakeClient, make_token, text, tool_call
from q1.agent import MAX_TURNS, LoopLimitError, run


def ask(store, client):
    return run("查訂單", make_token("C001"), client=client, model="fake", store=store,
               secret=SECRET, now=time.time())


def test_assistant_tool_call_message_precedes_tool_result(store):
    client = FakeClient(tool_call("get_order", {"order_id": "A1001"}), text("A1001 已付款"))

    reply = ask(store, client)

    assert reply == "A1001 已付款"
    second = client.calls[1]["messages"]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "tool"]
    assert second[2]["tool_calls"][0]["id"] == second[3]["tool_call_id"]


def test_loop_stops_after_max_turns(store):
    client = FakeClient(tool_call("get_order", {"order_id": "A1001"}), repeat_last=True)

    with pytest.raises(LoopLimitError):
        ask(store, client)

    assert MAX_TURNS == 5
    assert len(client.calls) == MAX_TURNS
