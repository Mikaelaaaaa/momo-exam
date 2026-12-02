import copy
import json
import re

from q2 import audit
from q2.domain import ModelOutputError

REQUEST_PATTERN = re.compile(r"(ISSUE-\d+).*?(已?完成|已?撤回|已?封存|進行中|待處理)")
MINE_PATTERN = re.compile(r"我(有哪些工單|的工單有哪些)[？?]?")
STATUS_WORDS = {"完成": "done", "撤回": "archived", "封存": "archived", "進行中": "in_progress", "待處理": "todo"}


class UnknownMeetingError(ModelOutputError):
    pass


class MockModel:
    """Stands in for the Gateway model. Answers each meeting with its fixture output and makes no network call.
    A request sentence listed under "requests" in the outputs gets those items; any other is read by REQUEST_PATTERN.
    The caller's issue list passed to extract and parse_request is ignored: a fixture's issue_id stands for the
    model's pick from it."""

    alias = "mock"

    def __init__(self, meetings, outputs):
        self.meetings = meetings
        self.outputs = outputs
        self.calls = 0
        self.tokens = 0

    @classmethod
    def from_fixtures(cls, root):
        meetings = {p.read_text(encoding="utf-8").strip(): p.stem for p in (root / "meetings").glob("*.txt")}
        outputs = json.loads((root / "model_outputs.json").read_text(encoding="utf-8"))
        return cls(meetings, outputs)

    def classify(self, text):
        """"meeting" for a fixture meeting, "request" for a scripted request or a REQUEST_PATTERN match, "mine" for
        a MINE_PATTERN question, else "other"."""
        self.calls += 1
        audit.add_model_usage(1, 0)
        if text.strip() in self.meetings:
            return "meeting"
        if text.strip() in self.outputs["requests"] or REQUEST_PATTERN.search(text):
            return "request"
        if MINE_PATTERN.fullmatch(text.strip()):
            return "mine"
        return "other"

    def extract(self, text, issues):
        self.calls += 1
        audit.add_model_usage(1, 0)
        name = self.meetings.get(text.strip())
        if name is None:
            raise UnknownMeetingError(f"這段會議紀錄沒有對應的 fixture（前 20 字：{text.strip()[:20]}）")
        return copy.deepcopy(self.outputs[name]["items"])

    def parse_request(self, text, issues):
        self.calls += 1
        audit.add_model_usage(1, 0)
        scripted = self.outputs["requests"].get(text.strip())
        if scripted is not None:
            return copy.deepcopy(scripted)
        match = REQUEST_PATTERN.search(text)
        if match is None:
            return []
        return [{"action": "update", "issue_ref": match.group(1), "status": STATUS_WORDS[match.group(2).lstrip("已")]}]
