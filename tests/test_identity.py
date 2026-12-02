import time

import pytest

from fakes import SECRET, FakeClient, make_token, text, tool_call
from q1.agent import AuthError, run


def ask(store, client, token, message="查訂單"):
    return run(message, token, client=client, model="fake", store=store, secret=SECRET, now=time.time())


def test_customer_reads_own_order(store):
    client = FakeClient(tool_call("get_order", {"order_id": "A1001"}), text("A1001 已付款"))

    reply = ask(store, client, make_token("C001"))

    assert reply == "A1001 已付款"
    [content] = client.tool_messages()
    assert '"status": "paid"' in content
    assert '"id": "A1001"' in content


def test_customer_cannot_read_other_customers_order(store):
    client = FakeClient(tool_call("get_order", {"order_id": "A1003"}), text("找不到"))

    ask(store, client, make_token("C001"))

    [content] = client.tool_messages()
    assert "找不到訂單" in content
    assert "C002" not in content
    assert "A1003" in content  # 只回訂單編號本身，沒有訂單資料
    assert "paid" not in content


@pytest.mark.parametrize("token", [
    make_token(exp_offset=-10),
    make_token(secret="wrong-secret-0123456789abcdef012345"),
    make_token(aud="other-agent"),
    make_token(drop=("sub",)),
], ids=["expired", "wrong-secret", "wrong-aud", "no-sub"])
def test_invalid_token_is_rejected_before_calling_model(store, token):
    client = FakeClient(text("不該被呼叫"))

    with pytest.raises(AuthError):
        ask(store, client, token)

    assert client.calls == []
