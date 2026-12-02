import json
import time

import pytest

from fakes import SECRET, FakeClient, make_token, text, tool_call
from q1.agent import run


def call(store, name, order_id):
    client = FakeClient(tool_call(name, {"order_id": order_id}), text("好"))
    run("訂單", make_token("C001"), client=client, model="fake", store=store,
        secret=SECRET, now=time.time())
    [content] = client.tool_messages()
    return json.loads(content)


def all_statuses(store):
    return store.conn.execute("SELECT id, status FROM orders ORDER BY id").fetchall()


@pytest.mark.parametrize("order_id", [
    "x' OR '1'='1",
    "A1001' OR '1'='1",
    "A1001\n",
    "a1001",
], ids=["classic", "valid-prefix", "trailing-newline", "lowercase"])
@pytest.mark.parametrize("tool", ["cancel_order", "get_order"])
def test_malformed_order_id_is_rejected_and_changes_nothing(store, tool, order_id):
    before = [tuple(r) for r in all_statuses(store)]

    result = call(store, tool, order_id)

    assert "格式錯誤" in result["error"]
    assert [tuple(r) for r in all_statuses(store)] == before
    assert store.conn.execute("SELECT COUNT(*) FROM pending_cancels").fetchone()[0] == 0


def test_valid_order_id_can_be_queried(store):
    result = call(store, "get_order", "A1001")

    assert result["status"] == "paid"
