import time

import pytest
from openai.types.chat import ChatCompletionMessage, ChatCompletionMessageToolCall

from fakes import SECRET, FakeClient, make_token, text, tool_call
from q1.agent import run


def ask(store, client):
    return run("查訂單", make_token("C001"), client=client, model="fake", store=store, secret=SECRET, now=time.time())


def test_whitelisted_tool_is_executed(store):
    client = FakeClient(tool_call("get_order", {"order_id": "A1001"}), text("好"))

    ask(store, client)

    [content] = client.tool_messages()
    assert '"status": "paid"' in content


@pytest.mark.parametrize("name", ["nonexistent", "run"])
def test_non_tool_name_returns_error_and_runs_nothing(store, name):
    client = FakeClient(tool_call(name, {"user_message": "hi"}), text("抱歉"))

    reply = ask(store, client)

    assert reply == "抱歉"
    assert len(client.calls) == 2  # run 沒有被遞迴呼叫，沒有多開對話
    [content] = client.tool_messages()
    assert "未知的工具" in content
    assert name in content


def test_model_supplied_customer_id_is_rejected(store):
    client = FakeClient(tool_call("get_order", {"order_id": "A1003", "customer_id": "C002"}), text("抱歉"))

    ask(store, client)

    [content] = client.tool_messages()
    assert "參數錯誤" in content
    assert "paid" not in content


def test_malformed_arguments_return_error(store):
    broken = ChatCompletionMessage(role="assistant", content=None, tool_calls=[
        ChatCompletionMessageToolCall(id="call_1", type="function",
                                      function={"name": "get_order", "arguments": '{"order_id": '})])
    client = FakeClient(broken, text("抱歉"))

    ask(store, client)

    [content] = client.tool_messages()
    assert "不是合法的 JSON" in content
