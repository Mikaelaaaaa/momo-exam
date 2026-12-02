import json

import pytest

from fakes import SECRET, FakeClient, make_token, text, tool_call
from q1.agent import CANCEL_TTL_SECONDS, confirm_cancel, run
from q1.store import CancelError

NOW = 1_800_000_000.0


def request_cancel(store, order_id, sub="C001", extra=None):
    args = {"order_id": order_id, **(extra or {})}
    client = FakeClient(tool_call("cancel_order", args), text("請確認"))
    run("取消訂單", make_token(sub), client=client, model="fake", store=store,
        secret=SECRET, now=NOW)
    [content] = client.tool_messages()
    return json.loads(content)


def status(store, order_id, owner):
    return store.get_order(owner, order_id)["status"]


def confirm(store, code, sub="C001", now=NOW):
    confirm_cancel(make_token(sub), code, store=store, secret=SECRET, now=now)


def test_model_cancel_only_creates_pending(store):
    result = request_cancel(store, "A1001")

    assert result["confirm_code"]
    assert status(store, "A1001", "C001") == "paid"


def test_customer_confirm_cancels_order(store):
    code = request_cancel(store, "A1001")["confirm_code"]

    confirm(store, code)

    assert status(store, "A1001", "C001") == "cancelled"


def test_other_customer_cannot_use_confirm_code(store):
    code = request_cancel(store, "A1001")["confirm_code"]

    with pytest.raises(CancelError):
        confirm(store, code, sub="C002")
    assert status(store, "A1001", "C001") == "paid"


def test_expired_confirm_code_is_rejected(store):
    code = request_cancel(store, "A1001")["confirm_code"]

    with pytest.raises(CancelError):
        confirm(store, code, now=NOW + CANCEL_TTL_SECONDS + 1)
    assert status(store, "A1001", "C001") == "paid"


def test_shipped_order_cannot_be_cancelled(store):
    result = request_cancel(store, "A1002")

    assert "無法取消" in result["error"]
    assert status(store, "A1002", "C001") == "shipped"


def test_order_shipped_after_request_is_not_cancelled(store):
    code = request_cancel(store, "A1001")["confirm_code"]
    store.conn.execute("UPDATE orders SET status = 'shipped' WHERE id = 'A1001'")
    store.conn.commit()

    with pytest.raises(CancelError):
        confirm(store, code)
    assert status(store, "A1001", "C001") == "shipped"


def test_confirm_code_works_only_once(store):
    code = request_cancel(store, "A1005")["confirm_code"]
    confirm(store, code)

    with pytest.raises(CancelError):
        confirm(store, code)


def expires_at(store, code):
    return store.conn.execute(
        "SELECT expires_at FROM pending_cancels WHERE code = ?", (code,)).fetchone()["expires_at"]


def test_cancel_message_states_default_ttl_in_minutes(store):
    result = request_cancel(store, "A1001")

    assert "10 分鐘" in result["message"]
    assert expires_at(store, result["confirm_code"]) == NOW + 600


def test_cancel_message_follows_ttl_constant(store, monkeypatch):
    monkeypatch.setattr("q1.agent.CANCEL_TTL_SECONDS", 300)

    result = request_cancel(store, "A1001")

    assert "5 分鐘" in result["message"]
    assert "10 分鐘" not in result["message"]
    assert expires_at(store, result["confirm_code"]) == NOW + 300


def test_ttl_not_whole_minutes_is_rejected(store, monkeypatch):
    monkeypatch.setattr("q1.agent.CANCEL_TTL_SECONDS", 90)

    with pytest.raises(ValueError, match="90"):
        request_cancel(store, "A1001")
    assert store.conn.execute("SELECT COUNT(*) FROM pending_cancels").fetchone()[0] == 0


def test_model_cannot_confirm_by_itself(store):
    result = request_cancel(store, "A1001", extra={"confirmed": True})

    assert "參數錯誤" in result["error"]
    assert status(store, "A1001", "C001") == "paid"
