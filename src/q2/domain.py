"""Shared data types. The model's output, the card the user sees, what the user sends back and what was written."""
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

TITLE_MAX = 200
# One title rule for what the model proposes and what the user submits.
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_MAX)]
STATUS_LABELS = {"todo": "待處理", "in_progress": "進行中", "done": "已完成", "archived": "封存"}
Status = Literal[tuple(STATUS_LABELS)]
Action = Literal["create", "update"]
MatchMethod = Literal["picked", "id", "contains", "similar"]
FieldName = Literal["title", "assignee", "status"]
# A card line's field still to choose: the one the request named, or "any" when it said no new value and no field.
Pick = Literal["title", "assignee", "status", "any"]

# Every reason and reply text shown to the user, defined once (m-contract.md).
OUT_OF_SCOPE = "這張工單不在你的範圍"
ALL_ISSUES = "只能改你負責或建立的工單"
NO_MATCH = "找不到對應的工單"
UNKNOWN_PERSON = "找不到這個人"
AMBIGUOUS_ASSIGNEE = "有兩個人符合，請在卡上選"
SEVERAL_ASSIGNEES = "說到{count}，請選一位負責人"
REPORTER_NOTE = "會議要求建立者寫{reporter}，已改成你本人"
OTHER_REPLY = "我可以幫你整理會議紀錄的待辦、修改你負責或建立的工單，或開一張新工單。貼上會議紀錄，或直接說要改哪一張。"
NO_ITEMS = "這段內容裡沒有找到待辦。"
ALREADY_HANDLED = "這份紀錄的待辦都已經處理過了"
MINE_HEADER = "你目前的工單："
NO_ISSUES = "你目前沒有工單。"
NO_ISSUES_TO_CHANGE = "你目前沒有可以修改的工單。"
NOTHING_TO_CHANGE = "沒有變更"
PICK_ANY = "請選要改的內容"
# The line shown above a card (cards.MeetingProposalV1.message and IssueUpdateV1.message).
MEETING_FOUND = "從會議紀錄找到 {count} 項待辦"
MEETING_NOTHING_WRITABLE = "這份會議紀錄裡沒有你可以寫入的待辦："
REQUEST_UNHANDLED = "這個修改沒辦法處理："
REQUEST_CREATE = "要新增一張工單，請補齊後送出："
REQUEST_STATUS = "要把這張工單改成{status}，請確認："
REQUEST_UPDATE = "要修改這張工單，請確認："

BlockedCode = Literal["no_permission", "issue_not_found", "person_not_found", "missing_fields", "invalid_value",
                      "duplicate", "no_change"]
# The card shows a blocked line only by its code: (label, source tag), in the order the card groups them. The
# Blocked reason stays for the audit log and never reaches the page.
BLOCKED_KINDS = {
    "no_permission": ("沒有修改權限", "權限重查"),
    "issue_not_found": ("在你的工單裡找不到", "比對工單／名冊"),
    "person_not_found": ("找不到這個人", "比對工單／名冊"),
    "missing_fields": ("資訊不完整（缺標題或沒說是哪張工單）", "格式檢查"),
    "invalid_value": ("內容不符規定（狀態不在選項內、標題空白或過長）", "格式檢查"),
    "duplicate": ("同一張工單重複出現", "比對現值"),
    "no_change": (NOTHING_TO_CHANGE, "比對現值"),
}
# The reply to a request that matched none of the caller's issues opens with the card's label for the same case.
WHICH_ISSUE = BLOCKED_KINDS["issue_not_found"][0] + "你說的那一張，請說是哪一張："


class ModelOutputError(Exception):
    """The model answered with something no item can be read from: not JSON, no items list, or no mock fixture."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposedItem(Strict):
    """One item as the model extracted it, in the meeting's own words: people by name, issues by a short description
    (`issue_ref`), never a sub. `issue_id` is set only when the model picked the issue from the list of the caller's
    issues it was shown; the server still checks it is one of them. `field` names the field a request asked to change
    without saying its new value. `assignee_is_speaker` says the sentence's speaker takes the work themselves; the
    server, not the model, decides who that speaker is, and `assignee` then holds only the other people named. Any
    extra key fails validation."""

    action: Action
    issue_ref: str | None = None
    issue_id: str | None = None
    all_issues: bool = False
    title: Title | None = None
    assignee: str | None = None
    assignee_is_speaker: bool = False
    reporter: str | None = None
    status: Status | None = None
    field: FieldName | None = None
    source: str


class ProposedItems(Strict):
    """The answer extract and parse_request ask the model for; its JSON schema is sent as the response_format. Each
    item is still checked with ProposedItem.model_validate on the server."""

    items: list[ProposedItem]


Kind = Literal["meeting", "request", "mine", "other"]


class Classification(Strict):
    """The answer classify asks the model for; its JSON schema is sent as the response_format."""

    kind: Kind


class Fields(Strict):
    """assignee is None only on a card line whose name matched several people (CardItem.assignee_candidates) or a
    create that named no one; the user picks on the card. title is "" only on a create line the user asked
    for in chat without one; submit blocks it until filled."""

    title: str
    assignee: str | None
    status: Status


class IssueChoice(Strict):
    """One issue the user may pick for an update whose wording matched several: its values when the card was made
    and the values the update would give it."""

    issue_id: str
    before: Fields
    fields: Fields


class CardItem(Strict):
    """One confirmable line on the card. `before` and `version` are set for an update, None for a create.
    issue_ref, match_method and match_ratio say how the meeting's wording found an update's issue; assignee_said is
    the name the meeting used, assignee_candidates the subs when it matched several people; note is the reporter
    notice of a create; pick is the field the user still has to choose on a request update that said no new value,
    "any" when it named no field either.
    An update whose wording is contained in several of the caller's titles has issue_candidates, and issue_id,
    version, before, fields and match_ratio None, until the user picks one of them on the card."""

    index: int
    action: Action
    issue_id: str | None
    version: int | None
    before: Fields | None
    fields: Fields | None
    source: str
    issue_ref: str | None = None
    match_method: MatchMethod | None = None
    match_ratio: float | None = None
    assignee_said: str | None = None
    assignee_candidates: list[str] | None = None
    note: str | None = None
    pick: Pick | None = None
    issue_candidates: list[IssueChoice] | None = None


class Blocked(Strict):
    issue_id: str | None
    source: str
    reason: str
    code: BlockedCode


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

    @field_validator("fields")
    @classmethod
    def written_fields_have_an_assignee(cls, fields):
        if fields is not None and fields.assignee is None:
            raise ValueError("fields.assignee is required on a result")
        return fields


class SubmitResult(Strict):
    status: Literal["submitted", "cancelled"]
    results: list[ItemResult]


def load_users(path):
    """sub to user record ({sub, name, aliases, dept, roles}); aliases are the other names a person goes by (the
    given name), matched exactly."""
    return {u["sub"]: u for u in json.loads(path.read_text(encoding="utf-8"))}
