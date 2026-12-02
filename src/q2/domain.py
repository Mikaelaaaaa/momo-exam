"""Shared data types. The model's output, the card the user sees, what the user sends back and what was written."""
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict

Status = Literal["todo", "in_progress", "done", "withdrawn"]
Action = Literal["create", "update"]


class ModelOutputError(Exception):
    """The model answered with something no item can be read from: not JSON, no items list, or no mock fixture."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposedItem(Strict):
    """One item as the model extracted it. Any extra key, such as `reporter`, fails validation."""

    action: Action
    issue_id: str | None = None
    title: str | None = None
    assignee: str | None = None
    status: Status | None = None
    source: str


class Fields(Strict):
    title: str
    assignee: str
    status: Status


class CardItem(Strict):
    """One confirmable line on the card. `before` and `version` are set for an update, None for a create."""

    index: int
    action: Action
    issue_id: str | None
    version: int | None
    before: Fields | None
    fields: Fields
    source: str


class Blocked(Strict):
    issue_id: str | None
    source: str
    reason: str


class Proposal(Strict):
    kind: Literal["meeting", "request"]
    items: list[CardItem]
    blocked: list[Blocked]


class SubmittedItem(Strict):
    """What the browser sends back for one line. Untrusted: every field is checked again before writing."""

    index: int
    enabled: bool
    issue_id: str | None
    title: str
    assignee: str
    status: str


class Submission(Strict):
    items: list[SubmittedItem]


class ItemResult(Strict):
    index: int
    issue_id: str | None
    outcome: Literal["written", "disabled", "blocked", "failed"]
    reason: str | None
    fields: Fields | None
    error_type: str | None


class SubmitResult(Strict):
    status: Literal["submitted", "cancelled"]
    results: list[ItemResult]


def load_users(path):
    """sub to user record ({sub, name, dept, roles})."""
    return {u["sub"]: u for u in json.loads(path.read_text(encoding="utf-8"))}
