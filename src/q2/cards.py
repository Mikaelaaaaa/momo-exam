"""Versioned card templates. The model only supplies domain data; the card's structure comes from here.

Every string from the meeting notes (source, title, reason) is a plain JSON string; the page sets it with textContent."""
from collections import Counter
from typing import get_args

from q2.domain import Proposal, Status, Submission, SubmitResult

STATUS_LABELS = {"todo": "待處理", "in_progress": "進行中", "done": "已完成", "withdrawn": "已撤回"}
STATUS_CHOICES = [{"value": s, "label": STATUS_LABELS[s]} for s in get_args(Status)]
CARD_STATUS_LABELS = {"open": "待確認", "submitted": "已送出", "cancelled": "已取消"}
OUTCOME_LABELS = {"written": "已寫入", "disabled": "已停用", "blocked": "已擋下", "failed": "寫入失敗"}
ACTIONS = [{"id": "submit", "label": "送出"}, {"id": "cancel", "label": "取消"}]
KIND_TEMPLATES = {"meeting": ("meeting-proposal", 1), "request": ("issue-update", 1)}


class TemplateNotFound(Exception):
    pass


def assignee_of(sub, users):
    """{"value": sub, "label": name}; a sub missing from the roster raises rather than showing the bare sub."""
    if sub not in users:
        raise ValueError(f"assignee {sub!r} is not in the user roster")
    return {"value": sub, "label": users[sub]["name"]}


def status_of(value):
    return {"value": value, "label": STATUS_LABELS[value]}


def before_of(before, users):
    if before is None:
        return None
    return {"title": before.title, "assignee": assignee_of(before.assignee, users), "status": status_of(before.status)}


def summary_of(proposal, result):
    """One sentence for a finished card; blocked counts the card's blocked list plus lines whose outcome is blocked."""
    if result.status == "cancelled":
        return "已取消，沒有寫入"
    counts = Counter(r.outcome for r in result.results)
    parts = [f"已寫入 {counts['written']} 筆"]
    blocked = len(proposal.blocked) + counts["blocked"]
    if blocked:
        parts.append(f"{blocked} 筆被擋下")
    if counts["failed"]:
        parts.append(f"{counts['failed']} 筆寫入失敗")
    return "，".join(parts)


class MeetingProposalV1:
    name = "meeting-proposal"
    version = 1

    def _card(self, thread_id, proposal, status, actions, items, summary):
        return {
            "template": {"name": self.name, "version": self.version},
            "thread_id": thread_id,
            "status": status,
            "status_label": CARD_STATUS_LABELS[status],
            "items": items,
            "blocked": [{"issue_id": b.issue_id, "reason": b.reason, "source": b.source} for b in proposal.blocked],
            "actions": actions,
            "summary": summary,
        }

    def to_card(self, thread_id, proposal, users):
        """Editable card: one entry per CardItem (editable title, assignee, status limited to the four Status values,
        an enabled toggle, the source sentence as plain text), the blocked list, and two actions: submit, cancel.
        Assignee choices are the whole roster sorted by sub."""
        people = [assignee_of(sub, users) for sub in sorted(users)]
        items = [{
            "index": i.index,
            "action": i.action,
            "issue_id": i.issue_id,
            "before": before_of(i.before, users),
            "title": i.fields.title,
            "assignee": {**assignee_of(i.fields.assignee, users), "choices": people},
            "status": {**status_of(i.fields.status), "choices": STATUS_CHOICES},
            "enabled": True,
            "source": i.source,
        } for i in proposal.items]
        return self._card(thread_id, proposal, "open", ACTIONS, items, None)

    def to_readonly(self, thread_id, proposal, result, users):
        """The same card with no actions and no choices, showing each line's outcome and a one-sentence summary;
        result.status "cancelled" shows 已取消."""
        outcomes = {r.index: r for r in result.results}
        items = []
        for i in proposal.items:
            r = outcomes.get(i.index)
            shown = r.fields if r and r.fields else i.fields
            items.append({
                "index": i.index,
                "action": i.action,
                "issue_id": r.issue_id if r else i.issue_id,
                "before": before_of(i.before, users),
                "title": shown.title,
                "assignee": assignee_of(shown.assignee, users),
                "status": status_of(shown.status),
                "source": i.source,
                "outcome": r.outcome if r else None,
                "outcome_label": OUTCOME_LABELS[r.outcome] if r else None,
                "reason": r.reason if r else None,
            })
        return self._card(thread_id, proposal, result.status, [], items, summary_of(proposal, result))

    def process_action(self, payload):
        """Turn the browser's action payload into ("submit", Submission) or ("cancel", None); reject anything else."""
        if "action" not in payload:
            raise ValueError(f"card action payload has no 'action' key: keys {sorted(payload)}")
        action = payload["action"]
        if action == "submit":
            return "submit", Submission.model_validate({"items": payload["items"]})
        if action == "cancel":
            return "cancel", None
        raise ValueError(f"unknown card action: {action!r}")


class IssueUpdateV1(MeetingProposalV1):
    """Flow B: one issue, showing its values before and after."""

    name = "issue-update"
    version = 1


TEMPLATES = {(t.name, t.version): t for t in (MeetingProposalV1(), IssueUpdateV1())}


def get_template(name, version):
    """Raise TemplateNotFound naming both name and version; never fall back to another version."""
    if (name, version) not in TEMPLATES:
        raise TemplateNotFound(f"card template {name!r} version {version} is not registered")
    return TEMPLATES[(name, version)]


def render(thread_id, card_state, users):
    """card_state is TaskManager.card(), users the roster (sub to {name, ...}): meeting-proposal v1 for kind
    "meeting", issue-update v1 for "request"; to_card while status is "open", to_readonly afterwards."""
    kind = card_state["kind"]
    if kind not in KIND_TEMPLATES:
        raise ValueError(f"no card template for kind {kind!r}")
    template = get_template(*KIND_TEMPLATES[kind])
    proposal = Proposal.model_validate(card_state["proposal"])
    if card_state["status"] == "open":
        return template.to_card(thread_id, proposal, users)
    return template.to_readonly(thread_id, proposal, SubmitResult.model_validate(card_state["result"]), users)
