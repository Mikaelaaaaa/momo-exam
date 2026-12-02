import json
import re

import jwt

from q1.store import CancelError

AUDIENCE = "order-agent"
CANCEL_TTL_SECONDS = 600
MAX_TURNS = 5
ORDER_ID = re.compile(r"[A-Z][0-9]{4}")
SYSTEM_PROMPT = "你是訂單助理，幫客人查詢與取消他自己的訂單。"

TOOLS = [
    {"type": "function", "function": {
        "name": "get_order",
        "description": "查詢這位客人自己的一筆訂單。",
        "parameters": {"type": "object",
                       "properties": {"order_id": {"type": "string"}},
                       "required": ["order_id"],
                       "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "cancel_order",
        "description": "客人明確要求取消時才用。只會建立待確認的取消並回傳確認碼，"
                       "訂單不會馬上取消；請把確認碼交給客人，由客人自己確認。客人只是詢問能不能取消時不要用。",
        "parameters": {"type": "object",
                       "properties": {"order_id": {"type": "string"}},
                       "required": ["order_id"],
                       "additionalProperties": False}}},
]


class AuthError(Exception):
    pass


class LoopLimitError(Exception):
    pass


class ToolError(Exception):
    """A mistake in the model's tool call. The message goes back to the model, not to the caller."""


def verify_token(token, secret):
    try:
        return jwt.decode(token, secret, algorithms=["HS256"], audience=AUDIENCE,
                          options={"require": ["exp", "aud", "sub"]})
    except jwt.InvalidTokenError as e:
        raise AuthError(f"invalid JWT: {e}") from e


def check_order_id(order_id):
    if not isinstance(order_id, str) or not ORDER_ID.fullmatch(order_id):
        raise ToolError(f"訂單編號格式錯誤：{order_id!r}，應為一個大寫字母加 4 位數字")


def ttl_minutes(seconds):
    if seconds <= 0 or seconds % 60:
        raise ValueError(f"CANCEL_TTL_SECONDS must be a positive multiple of 60, got {seconds!r}")
    return seconds // 60


class ToolBox:
    """Tools the model may call. The customer comes from the verified JWT, never from tool arguments."""

    def __init__(self, store, customer_id, now):
        self.store = store
        self.customer_id = customer_id
        self.now = now

    def get_order(self, order_id):
        check_order_id(order_id)
        order = self.store.get_order(self.customer_id, order_id)
        if order is None:
            return {"error": f"找不到訂單 {order_id}"}
        return order

    def cancel_order(self, order_id):
        check_order_id(order_id)
        minutes = ttl_minutes(CANCEL_TTL_SECONDS)
        try:
            code = self.store.create_pending_cancel(
                self.customer_id, order_id, self.now + CANCEL_TTL_SECONDS)
        except CancelError as e:
            raise ToolError(str(e)) from e
        return {"confirm_code": code,
                "message": f"已建立取消申請，訂單 {order_id} 尚未取消。請客人在 {minutes} 分鐘內用確認碼確認。"}


# The whitelist: tool name to the argument names its schema allows. Only these names reach ToolBox.
TOOL_PARAMS = {t["function"]["name"]: set(t["function"]["parameters"]["properties"]) for t in TOOLS}


def call_tool(toolbox, name, arguments):
    try:
        result = execute_tool(toolbox, name, arguments)
    except ToolError as e:
        result = {"error": str(e)}
    return json.dumps(result, ensure_ascii=False)


def execute_tool(toolbox, name, arguments):
    if name not in TOOL_PARAMS:
        raise ToolError(f"未知的工具：{name!r}")
    try:
        args = json.loads(arguments)
    except json.JSONDecodeError as e:
        raise ToolError(f"arguments 不是合法的 JSON：{arguments!r}") from e
    if not isinstance(args, dict) or set(args) != TOOL_PARAMS[name]:
        raise ToolError(f"參數錯誤：{name} 只接受 {sorted(TOOL_PARAMS[name])}，收到 {args!r}")
    return getattr(toolbox, name)(**args)


def run(user_message, token, *, client, model, store, secret, now):
    claims = verify_token(token, secret)
    toolbox = ToolBox(store, claims["sub"], now)
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_message}]
    for _ in range(MAX_TURNS):
        resp = client.chat.completions.create(model=model, messages=messages, tools=TOOLS)
        msg = resp.choices[0].message
        if not msg.tool_calls:
            return msg.content
        messages.append(msg.model_dump(exclude_none=True))
        for call in msg.tool_calls:
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": call_tool(toolbox, call.function.name, call.function.arguments)})
    raise LoopLimitError(f"tool loop exceeded MAX_TURNS={MAX_TURNS}")


def confirm_cancel(token, code, *, store, secret, now):
    """The customer's own confirmation. Not a tool: the model can never reach this function."""
    claims = verify_token(token, secret)
    return store.confirm_cancel(claims["sub"], code, now)
