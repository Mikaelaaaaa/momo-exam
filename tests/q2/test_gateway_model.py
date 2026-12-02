import json
from types import SimpleNamespace

import pytest

from q2 import audit
from q2.domain import ModelOutputError, ProposedItem
from q2.gateway_model import GatewayModel

ITEMS = [
    {"action": "update", "issue_id": "ISSUE-2", "status": "in_progress", "source": "購物車頁開始修"},
    {"action": "create", "title": "訂單匯出 CSV", "assignee": "u1002", "status": "todo", "source": "請 u1002 做匯出"},
]


class FakeGatewayClient:
    """OpenAI-compatible client double: returns one scripted content string per call and records each request."""

    def __init__(self, *contents, total_tokens=100):
        self.contents = list(contents)
        self.total_tokens = total_tokens
        self.requests = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.requests.append(kwargs)
        message = SimpleNamespace(content=self.contents.pop(0))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)],
                               usage=SimpleNamespace(total_tokens=self.total_tokens))


def test_extract_returns_items_and_counts_usage():
    client = FakeGatewayClient(json.dumps({"items": ITEMS}), total_tokens=321)
    model = GatewayModel(client, "gpt-test")

    assert model.extract("週會紀錄") == ITEMS
    assert model.calls == 1
    assert model.tokens == 321
    request = client.requests[0]
    assert request["model"] == "gpt-test"
    assert request["response_format"] == {"type": "json_object"}
    assert request["messages"][-1] == {"role": "user", "content": "週會紀錄"}


def test_extract_adds_its_call_and_tokens_to_the_current_request_usage():
    model = GatewayModel(FakeGatewayClient(json.dumps({"items": ITEMS}), total_tokens=321), "gpt-test")
    spent = {"calls": 0, "tokens": 0}
    token = audit.model_usage.set(spent)
    try:
        model.extract("週會紀錄")
    finally:
        audit.model_usage.reset(token)

    assert spent == {"calls": 1, "tokens": 321}


def test_parse_request_returns_items_and_accumulates():
    client = FakeGatewayClient(json.dumps({"items": ITEMS}), json.dumps({"items": ITEMS[:1]}), total_tokens=50)
    model = GatewayModel(client, "gpt-test")

    model.extract("週會紀錄")
    assert model.parse_request("把 ISSUE-2 改成進行中") == ITEMS[:1]
    assert model.calls == 2
    assert model.tokens == 100


def test_prompt_names_every_item_field_but_not_reporter():
    client = FakeGatewayClient(json.dumps({"items": []}), json.dumps({"items": []}))
    model = GatewayModel(client, "gpt-test")

    model.extract("紀錄")
    model.parse_request("要求")
    for request in client.requests:
        system = request["messages"][0]
        assert system["role"] == "system"
        for field in ProposedItem.model_fields:
            assert field in system["content"]
        assert "reporter" not in system["content"]
        assert "items" in system["content"]


def test_empty_items_list_is_returned_as_is():
    model = GatewayModel(FakeGatewayClient(json.dumps({"items": []})), "gpt-test")

    assert model.extract("沒有待辦的紀錄") == []


def test_invalid_json_raises_naming_the_alias():
    client = FakeGatewayClient("not json {")
    model = GatewayModel(client, "gpt-test")

    with pytest.raises(ModelOutputError, match="gpt-test"):
        model.extract("紀錄")
    assert model.calls == 1


@pytest.mark.parametrize("content", [json.dumps([ITEMS[0]]), json.dumps({"todo": ITEMS}), json.dumps({"items": "x"})])
def test_json_without_an_items_list_raises_naming_the_alias(content):
    model = GatewayModel(FakeGatewayClient(content), "gpt-test")

    with pytest.raises(ModelOutputError, match="gpt-test"):
        model.parse_request("要求")
