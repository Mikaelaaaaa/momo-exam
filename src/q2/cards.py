"""Versioned card templates. The model only supplies domain data; the card's structure comes from here.

Every string from the meeting notes (source, title, reason) is a plain JSON string; the page sets it with textContent."""
from typing import get_args

from q2.domain import (AMBIGUOUS_ASSIGNEE, BLOCKED_KINDS, SEVERAL_ASSIGNEES, Proposal, Status, Submission,
                       SubmitResult)
from q2.resolve import said_names

STATUS_LABELS = {"todo": "待處理", "in_progress": "進行中", "done": "已完成", "archived": "封存"}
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


def issue_number(issue):
    return int(issue["issue_id"].split("-")[1])


def scope_choices(sub, issues):
    """The caller's issues (assignee or reporter) as select options, sorted by issue number."""
    mine = sorted((i for i in issues if sub in (i["assignee"], i["reporter"])), key=issue_number)
    return [{"value": i["issue_id"], "label": i["title"]} for i in mine]


def issue_of(item, issue_id, issues):
    """The update's issue: its current title, how the meeting's wording matched it, and the ratio to two decimals.
    None for a create."""
    if item.action != "update":
        return None
    titles = {i["issue_id"]: i["title"] for i in issues}
    if issue_id not in titles:
        raise ValueError(f"issue {issue_id!r} on card line {item.index} is not in the issue store")
    ratio = None if item.match_ratio is None else round(item.match_ratio, 2)
    return {"id": issue_id, "title": titles[issue_id], "ref": item.issue_ref, "method": item.match_method,
            "ratio": ratio}


def assignee_hint(said):
    """SEVERAL_ASSIGNEES when `said` names several people (兩位 for two, 「N 位」 otherwise), AMBIGUOUS_ASSIGNEE when
    it is one name matching several people."""
    count = len(said_names(said))
    if count < 2:
        return AMBIGUOUS_ASSIGNEE
    return SEVERAL_ASSIGNEES.format(count="兩位" if count == 2 else f" {count} 位")


def editable_assignee(item, people, users):
    """Several roster matches leave value and label empty and offer only the candidates, with assignee_hint. A
    create whose text named no assignee leaves them empty and offers the whole roster."""
    if item.fields.assignee is not None:
        return {**assignee_of(item.fields.assignee, users), "choices": people, "said": item.assignee_said,
                "candidates": None, "hint": None}
    if item.action == "create" and item.assignee_said is None:
        return {"value": None, "label": None, "choices": people, "said": None, "candidates": None, "hint": None}
    if not item.assignee_candidates:
        raise ValueError(f"card line {item.index} has no assignee and no assignee candidates")
    candidates = [assignee_of(sub, users) for sub in item.assignee_candidates]
    return {"value": None, "label": None, "choices": candidates, "said": item.assignee_said,
            "candidates": candidates, "hint": assignee_hint(item.assignee_said)}


def shown_assignee(sub, users):
    """A finished line's assignee; an ambiguous line that was never written has none."""
    if sub is None:
        return {"value": None, "label": None}
    return assignee_of(sub, users)


def blocked_groups(blocked):
    """One {code, label, source_tag, sources} per code that occurs, in BLOCKED_KINDS order, sources in card order.
    Only the fixed label and tag of the code are shown, never the Blocked reason."""
    groups = []
    for code, (label, source_tag) in BLOCKED_KINDS.items():
        sources = [b.source for b in blocked if b.code == code]
        if sources:
            groups.append({"code": code, "label": label, "source_tag": source_tag, "sources": sources})
    return groups


def summary_of(proposal, result):
    """One sentence for a finished card; not written counts the card's blocked list plus every line whose outcome
    is not written."""
    if result.status == "cancelled":
        return "已取消，沒有寫入任何東西。"
    written = sum(r.outcome == "written" for r in result.results)
    unwritten = len(proposal.blocked) + len(result.results) - written
    if unwritten:
        return f"已寫入 {written} 筆，{unwritten} 筆沒有寫入。"
    return f"已寫入 {written} 筆。"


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
            "blocked_groups": blocked_groups(proposal.blocked),
            "actions": actions,
            "summary": summary,
        }

    def to_card(self, thread_id, proposal, sub, users, issues):
        """Editable card: one entry per CardItem (editable title, assignee, status limited to the four Status values,
        an enabled toggle, the source sentence as plain text, the reporter note, the field still to pick or None), the
        blocked groups, and two actions:
        submit, cancel. Assignee choices are the whole roster sorted by sub; an update's issue choices are the
        caller's (`sub`) issues."""
        people = [assignee_of(s, users) for s in sorted(users)]
        choices = scope_choices(sub, issues)
        items = []
        for i in proposal.items:
            issue = issue_of(i, i.issue_id, issues)
            items.append({
                "index": i.index,
                "action": i.action,
                "issue_id": i.issue_id,
                "issue": None if issue is None else {**issue, "choices": choices},
                "before": before_of(i.before, users),
                "title": i.fields.title,
                "assignee": editable_assignee(i, people, users),
                "status": {**status_of(i.fields.status), "choices": STATUS_CHOICES},
                "enabled": True,
                "source": i.source,
                "note": i.note,
                "pick": i.pick,
            })
        return self._card(thread_id, proposal, "open", ACTIONS, items, None)

    def to_readonly(self, thread_id, proposal, result, users, issues):
        """The same card with no actions and no choices, showing each line's outcome and a one-sentence summary;
        result.status "cancelled" shows 已取消. The issue shown is the one the result wrote."""
        outcomes = {r.index: r for r in result.results}
        items = []
        for i in proposal.items:
            r = outcomes.get(i.index)
            shown = r.fields if r and r.fields else i.fields
            issue_id = r.issue_id if r else i.issue_id
            items.append({
                "index": i.index,
                "action": i.action,
                "issue_id": issue_id,
                "issue": issue_of(i, issue_id, issues),
                "before": before_of(i.before, users),
                "title": shown.title,
                "assignee": shown_assignee(shown.assignee, users),
                "status": status_of(shown.status),
                "source": i.source,
                "note": i.note,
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


def render(thread_id, card_state, users, issues):
    """card_state is TaskManager.card(), users the roster (sub to {name, ...}), issues store.all():
    meeting-proposal v1 for kind "meeting", issue-update v1 for "request"; to_card for card_state["sub"] while
    status is "open", to_readonly afterwards."""
    kind = card_state["kind"]
    if kind not in KIND_TEMPLATES:
        raise ValueError(f"no card template for kind {kind!r}")
    template = get_template(*KIND_TEMPLATES[kind])
    proposal = Proposal.model_validate(card_state["proposal"])
    if card_state["status"] == "open":
        return template.to_card(thread_id, proposal, card_state["sub"], users, issues)
    return template.to_readonly(thread_id, proposal, SubmitResult.model_validate(card_state["result"]), users,
                                issues)
