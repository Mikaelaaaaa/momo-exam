import copy
import json
import re

REQUEST_PATTERN = re.compile(r"(ISSUE-\d+).*?(已完成|已撤回|進行中|待處理)")
STATUS_WORDS = {"已完成": "done", "已撤回": "withdrawn", "進行中": "in_progress", "待處理": "todo"}


class UnknownMeetingError(Exception):
    pass


class MockModel:
    """Stands in for the Gateway model. Answers each meeting with its fixture output and makes no network call."""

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

    def extract(self, text):
        self.calls += 1
        name = self.meetings.get(text.strip())
        if name is None:
            raise UnknownMeetingError(f"這段會議紀錄沒有對應的 fixture（前 20 字：{text.strip()[:20]}）")
        return copy.deepcopy(self.outputs[name]["items"])

    def parse_request(self, text):
        self.calls += 1
        match = REQUEST_PATTERN.search(text)
        if match is None:
            return []
        return [{"action": "update", "issue_id": match.group(1), "status": STATUS_WORDS[match.group(2)]}]
