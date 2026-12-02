"""Versioned card templates. The model only supplies domain data; the card's structure comes from here.

Every string from the meeting notes (source, title, reason) is a plain JSON string; the page sets it with textContent."""
from typing import get_args

from q2.domain import Proposal, Status, Submission, SubmitResult

STATUS_CHOICES = list(get_args(Status))
CARD_STATUS_LABELS = {"open": "待確認", "submitted": "已送出", "cancelled": "已取消"}
OUTCOME_LABELS = {"written": "已寫入", "disabled": "已停用", "blocked": "已擋下", "failed": "寫入失敗"}
ACTIONS = [{"id": "submit", "label": "送出"}, {"id": "cancel", "label": "取消"}]
KIND_TEMPLATES = {"meeting": ("meeting-proposal", 1), "request": ("issue-update", 1)}


class TemplateNotFound(Exception):
    pass


class MeetingProposalV1:
    name = "meeting-proposal"
    version = 1

    def _card(self, thread_id, proposal, status, actions, items):
        return {
            "template": {"name": self.name, "version": self.version},
            "thread_id": thread_id,
            "status": status,
            "status_label": CARD_STATUS_LABELS[status],
            "items": items,
            "blocked": [{"issue_id": b.issue_id, "reason": b.reason, "source": b.source} for b in proposal.blocked],
            "actions": actions,
        }

    def to_card(self, thread_id, proposal):
        """Editable card: one entry per CardItem (editable title, assignee, status limited to the four Status values,
        an enabled toggle, the source sentence as plain text), the blocked list, and two actions: submit, cancel."""
        items = [{
            "index": i.index,
            "action": i.action,
            "issue_id": i.issue_id,
            "before": i.before.model_dump() if i.before else None,
            "title": i.fields.title,
            "assignee": i.fields.assignee,
            "status": {"value": i.fields.status, "choices": STATUS_CHOICES},
            "enabled": True,
            "source": i.source,
        } for i in proposal.items]
        return self._card(thread_id, proposal, "open", ACTIONS, items)

    def to_readonly(self, thread_id, proposal, result):
        """The same card with no actions, showing each line's outcome; result.status "cancelled" shows 已取消."""
        outcomes = {r.index: r for r in result.results}
        items = []
        for i in proposal.items:
            r = outcomes.get(i.index)
            shown = r.fields if r and r.fields else i.fields
            items.append({
                "index": i.index,
                "action": i.action,
                "issue_id": r.issue_id if r else i.issue_id,
                "before": i.before.model_dump() if i.before else None,
                "title": shown.title,
                "assignee": shown.assignee,
                "status": {"value": shown.status, "choices": STATUS_CHOICES},
                "source": i.source,
                "outcome": r.outcome if r else None,
                "outcome_label": OUTCOME_LABELS[r.outcome] if r else None,
                "reason": r.reason if r else None,
            })
        return self._card(thread_id, proposal, result.status, [], items)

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


def render(thread_id, card_state):
    """card_state is TaskManager.card(): meeting-proposal v1 for kind "meeting", issue-update v1 for "request";
    to_card while status is "open", to_readonly afterwards."""
    kind = card_state["kind"]
    if kind not in KIND_TEMPLATES:
        raise ValueError(f"no card template for kind {kind!r}")
    template = get_template(*KIND_TEMPLATES[kind])
    proposal = Proposal.model_validate(card_state["proposal"])
    if card_state["status"] == "open":
        return template.to_card(thread_id, proposal)
    return template.to_readonly(thread_id, proposal, SubmitResult.model_validate(card_state["result"]))
