import copy
import json
import time
from types import SimpleNamespace

import jwt
from openai.types.chat import ChatCompletionMessage, ChatCompletionMessageToolCall

SECRET = "test-secret-0123456789abcdef0123456789"


def make_token(sub="C001", secret=SECRET, aud="order-agent", exp_offset=300, drop=()):
    claims = {"sub": sub, "aud": aud, "exp": int(time.time()) + exp_offset,
              "dept": "customer", "roles": ["customer"]}
    for key in drop:
        del claims[key]
    return jwt.encode(claims, secret, algorithm="HS256")


def tool_call(name, arguments, call_id="call_1"):
    return ChatCompletionMessage(
        role="assistant", content=None,
        tool_calls=[ChatCompletionMessageToolCall(
            id=call_id, type="function",
            function={"name": name, "arguments": json.dumps(arguments)})])


def text(content):
    return ChatCompletionMessage(role="assistant", content=content)


class FakeCompletions:
    def __init__(self, replies, repeat_last):
        self.replies = list(replies)
        self.repeat_last = repeat_last
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if self.repeat_last and len(self.replies) == 1:
            message = self.replies[0]
        else:
            message = self.replies.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class FakeClient:
    """Returns scripted assistant messages in order and records every request."""

    def __init__(self, *replies, repeat_last=False):
        self.chat = SimpleNamespace(completions=FakeCompletions(replies, repeat_last))

    @property
    def calls(self):
        return self.chat.completions.calls

    def tool_messages(self):
        last = self.calls[-1]["messages"]
        return [m["content"] for m in last if m["role"] == "tool"]
