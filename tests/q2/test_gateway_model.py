import json
from types import SimpleNamespace

import pytest

from q2 import audit
from q2.domain import ModelOutputError, ProposedItem, load_users
from q2.gateway_model import GatewayModel

from q2_paths import SEED

USERS = load_users(SEED / "users.json")
ITEMS = [
    {"action": "update", "issue_id": "ISSUE-2", "status": "in_progress", "source": "購物車頁開始修"},
    {"action": "create", "title": "訂單匯出 CSV", "assignee": "u1002", "status": "todo", "source": "請 u1002 做匯出"},
]


class FakeGatewayClient:
    """OpenAI-compatible client double: returns one scripted content string per call and records each request.
    usage=None answers without a usage block, as the SDK allows."""

    def __init__(self, *contents, total_tokens=100, finish_reason="stop", usage=True):
        self.contents = list(contents)
        self.total_tokens = total_tokens
        self.finish_reason = finish_reason
        self.usage = usage
        self.requests = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.requests.append(kwargs)
        message = SimpleNamespace(content=self.contents.pop(0))
        usage = SimpleNamespace(total_tokens=self.total_tokens) if self.usage else None
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=self.finish_reason)],
                               usage=usage)


def test_extract_returns_items_and_counts_usage():
    client = FakeGatewayClient(json.dumps({"items": ITEMS}), total_tokens=321)
    model = GatewayModel(client, "gpt-test", USERS)

    assert model.extract("週會紀錄") == ITEMS
    assert model.calls == 1
    assert model.tokens == 321
    request = client.requests[0]
    assert request["model"] == "gpt-test"
    assert request["response_format"] == {"type": "json_object"}
    assert request["messages"][-1] == {"role": "user", "content": "週會紀錄"}


def test_extract_adds_its_call_and_tokens_to_the_current_request_usage():
    model = GatewayModel(FakeGatewayClient(json.dumps({"items": ITEMS}), total_tokens=321), "gpt-test", USERS)
    spent = {"calls": 0, "tokens": 0}
    token = audit.model_usage.set(spent)
    try:
        model.extract("週會紀錄")
    finally:
        audit.model_usage.reset(token)

    assert spent == {"calls": 1, "tokens": 321}


def test_parse_request_returns_items_and_accumulates():
    client = FakeGatewayClient(json.dumps({"items": ITEMS}), json.dumps({"items": ITEMS[:1]}), total_tokens=50)
    model = GatewayModel(client, "gpt-test", USERS)

    model.extract("週會紀錄")
    assert model.parse_request("把 ISSUE-2 改成進行中") == ITEMS[:1]
    assert model.calls == 2
    assert model.tokens == 100


def test_prompt_names_every_item_field_but_not_reporter():
    client = FakeGatewayClient(json.dumps({"items": []}), json.dumps({"items": []}))
    model = GatewayModel(client, "gpt-test", USERS)

    model.extract("紀錄")
    model.parse_request("要求")
    for request in client.requests:
        system = request["messages"][0]
        assert system["role"] == "system"
        for field in ProposedItem.model_fields:
            assert field in system["content"]
        assert "reporter" not in system["content"]
        assert "items" in system["content"]


def test_r3_1_prompt_lists_every_user_sub_and_name_and_asks_for_the_sub_as_assignee():
    client = FakeGatewayClient(json.dumps({"items": []}), json.dumps({"items": []}))
    model = GatewayModel(client, "gpt-test", USERS)

    model.extract("紀錄")
    model.parse_request("要求")
    for request in client.requests:
        system = request["messages"][0]["content"]
        for sub, user in USERS.items():
            assert sub in system
            assert user["name"] in system
        assert "assignee 只能填 sub" in system


def test_empty_items_list_is_returned_as_is():
    model = GatewayModel(FakeGatewayClient(json.dumps({"items": []})), "gpt-test", USERS)

    assert model.extract("沒有待辦的紀錄") == []


def test_invalid_json_raises_naming_the_alias():
    client = FakeGatewayClient("not json {")
    model = GatewayModel(client, "gpt-test", USERS)

    with pytest.raises(ModelOutputError, match="gpt-test"):
        model.extract("紀錄")
    assert model.calls == 1


@pytest.mark.parametrize("finish_reason", ["content_filter", "length"])
def test_missing_content_raises_naming_the_alias_and_finish_reason(finish_reason):
    model = GatewayModel(FakeGatewayClient(None, finish_reason=finish_reason), "gpt-test", USERS)

    with pytest.raises(ModelOutputError, match=f"gpt-test.*{finish_reason}"):
        model.extract("紀錄")
    assert model.calls == 1


def test_response_without_usage_counts_no_tokens():
    model = GatewayModel(FakeGatewayClient(json.dumps({"items": ITEMS}), usage=False), "gpt-test", USERS)

    assert model.extract("週會紀錄") == ITEMS
    assert (model.calls, model.tokens) == (1, 0)


@pytest.mark.parametrize("kind", ["meeting", "request", "other"])
def test_classify_returns_the_kind_and_counts_usage(kind):
    client = FakeGatewayClient(json.dumps({"kind": kind}), total_tokens=12)
    model = GatewayModel(client, "gpt-test", USERS)
    spent = {"calls": 0, "tokens": 0}
    token = audit.model_usage.set(spent)
    try:
        assert model.classify("一段訊息") == kind
    finally:
        audit.model_usage.reset(token)

    assert (model.calls, model.tokens) == (1, 12)
    assert spent == {"calls": 1, "tokens": 12}
    request = client.requests[0]
    assert request["response_format"] == {"type": "json_object"}
    assert request["messages"][-1] == {"role": "user", "content": "一段訊息"}
    system = request["messages"][0]["content"]
    for name in ("meeting", "request", "other", "kind"):
        assert name in system


@pytest.mark.parametrize("content", ["not json {", json.dumps({"kind": "chitchat"}), json.dumps({"type": "meeting"}),
                                     json.dumps(["meeting"])])
def test_classify_with_bad_json_or_an_unknown_kind_raises_naming_the_alias(content):
    model = GatewayModel(FakeGatewayClient(content), "gpt-test", USERS)

    with pytest.raises(ModelOutputError, match="gpt-test"):
        model.classify("一段訊息")
    assert model.calls == 1


@pytest.mark.parametrize("content", [json.dumps([ITEMS[0]]), json.dumps({"todo": ITEMS}), json.dumps({"items": "x"})])
def test_json_without_an_items_list_raises_naming_the_alias(content):
    model = GatewayModel(FakeGatewayClient(content), "gpt-test", USERS)

    with pytest.raises(ModelOutputError, match="gpt-test"):
        model.parse_request("要求")
