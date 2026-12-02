import difflib
from operator import itemgetter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from q2.domain import Blocked, CardItem, Fields, Proposal, ProposedItem, Submission, SubmitResult
from q2.submit import apply_submission
from q2.tools import IssueTools

MATCH_THRESHOLD = 0.8
OUT_OF_SCOPE = "不在你的範圍"
NO_MATCH = "找不到對應的工單"
FLOW_B_CREATE = "流程 B 只能修改既有工單"


def schema_blocked(item, detail):
    # A wrong-typed issue_id or source is only shown as empty; the reason already names the bad value.
    issue_id, source = item.get("issue_id"), item.get("source", "")
    return Blocked(issue_id=issue_id if isinstance(issue_id, str) else None,
                   source=source if isinstance(source, str) else "",
                   reason=f"不合 schema：{detail}").model_dump()


def error_detail(error):
    return "；".join(f"{'.'.join(map(str, e['loc']))} {e['msg']}"
                     + ("" if e["type"] == "missing" else f"（值：{e['input']!r}）") for e in error.errors())


def semantic_problem(item, users):
    """What a schema-valid item still lacks, or None."""
    if item["assignee"] is not None and item["assignee"] not in users:
        return f"assignee {item['assignee']} 不是已知的使用者"
    if item["action"] == "update" and item["issue_id"] is None and item["title"] is None:
        return "update 需要 issue_id 或 title"
    return None


def create_problem(item):
    missing = [f for f in ("title", "assignee", "status") if item[f] is None]
    return f"create 缺少 {', '.join(missing)}" if missing else None


def best_match(title, issues, scope_ids):
    """The issue whose title is most similar, if it reaches MATCH_THRESHOLD; on a tie the in-scope issue wins."""
    scored = [(difflib.SequenceMatcher(None, title, i["title"]).ratio(), i["issue_id"] in scope_ids, i)
              for i in issues]
    ratio, _, issue = max(scored, key=itemgetter(0, 1), default=(0.0, False, None))
    return issue if ratio >= MATCH_THRESHOLD else None


class State(TypedDict, total=False):
    thread_id: str
    sub: str
    kind: str
    text: str
    candidates: list
    blocked: list
    proposal: dict
    status: str
    result: dict


class TaskManager:
    """The task_manager graph. kind "meeting" (flow A) runs parse, match, check; kind "request" (flow B) skips match.
    The graph stops at confirm until the user submits or cancels, so nothing is written before that."""

    def __init__(self, model, store, users, checkpointer):
        self.model = model
        self.store = store
        self.users = users
        builder = StateGraph(State)
        builder.add_node("parse", self.parse)
        builder.add_node("match", self.match)
        builder.add_node("check", self.check)
        builder.add_node("confirm", self.confirm)
        builder.add_edge(START, "parse")
        builder.add_conditional_edges("parse", self.after_parse, ["match", "check"])
        builder.add_edge("match", "check")
        builder.add_edge("check", "confirm")
        builder.add_edge("confirm", END)
        self.graph = builder.compile(checkpointer=checkpointer)

    def parse(self, state):
        """Call the model once (extract for "meeting", parse_request for "request") and validate each item as a
        ProposedItem. Returns {"candidates": [valid item dicts], "blocked": [Blocked dicts, reason starts 不合 schema]}."""
        if state["kind"] == "meeting":
            raw_items = self.model.extract(state["text"])
        else:
            raw_items = self.model.parse_request(state["text"])
        candidates, blocked = [], []
        for raw in raw_items:
            if not isinstance(raw, dict):
                source = "" if state["kind"] == "meeting" else state["text"]
                blocked.append(Blocked(issue_id=None, source=source,
                                       reason=f"不合 schema：item 不是物件（值：{raw!r}）").model_dump())
                continue
            if state["kind"] == "request":
                # A request is one sentence from the user, so that sentence is the source of what was parsed from it.
                raw = {**raw, "source": state["text"]}
            try:
                item = ProposedItem.model_validate(raw).model_dump()
            except ValidationError as e:
                blocked.append(schema_blocked(raw, error_detail(e)))
                continue
            problem = semantic_problem(item, self.users)
            if problem is None:
                candidates.append(item)
            else:
                blocked.append(schema_blocked(item, problem))
        return {"candidates": candidates, "blocked": blocked}

    def after_parse(self, state):
        return "match" if state["kind"] == "meeting" else "check"

    def match(self, state):
        """For each candidate without issue_id, compare its title with every issue by difflib.SequenceMatcher ratio.
        A best match at or above MATCH_THRESHOLD in the caller's scope becomes an update of that issue; one outside
        the scope is blocked 不在你的範圍 without naming the issue. With no match a model create stays a create and a
        model update is blocked 找不到對應的工單. Returns {"candidates": [...], "blocked": [...]}."""
        scope_ids = {i["issue_id"] for i in self.store.in_scope(state["sub"])}
        issues = self.store.all()
        candidates, blocked = [], list(state["blocked"])
        for item in state["candidates"]:
            # Without a title only a create can be here (parse blocks such an update); check blocks it as incomplete.
            if item["issue_id"] is not None or item["title"] is None:
                candidates.append(item)
                continue
            issue = best_match(item["title"], issues, scope_ids)
            if issue is None and item["action"] == "create":
                candidates.append(item)
            elif issue is None:
                blocked.append(Blocked(issue_id=None, source=item["source"], reason=NO_MATCH).model_dump())
            elif issue["issue_id"] in scope_ids:
                candidates.append({**item, "action": "update", "issue_id": issue["issue_id"]})
            else:
                blocked.append(Blocked(issue_id=None, source=item["source"], reason=OUT_OF_SCOPE).model_dump())
        return {"candidates": candidates, "blocked": blocked}

    def check(self, state):
        """Build the Proposal: updates of issues outside the caller's scope (or that do not exist) go to blocked with
        reason 不在你的範圍 and the source sentence; the rest become CardItems numbered from 0, an update's fields
        being the issue's current values overlaid with the proposed ones. Returns {"proposal": dict, "status": "open"}."""
        scope = {i["issue_id"]: i for i in self.store.in_scope(state["sub"])}
        items, blocked = [], list(state["blocked"])
        for item in state["candidates"]:
            if item["action"] == "create" and state["kind"] == "request":
                blocked.append(Blocked(issue_id=None, source=item["source"], reason=FLOW_B_CREATE).model_dump())
                continue
            if item["action"] == "create":
                problem = create_problem(item)
                if problem is not None:
                    blocked.append(schema_blocked(item, problem))
                    continue
                items.append(CardItem(index=len(items), action="create", issue_id=None, version=None, before=None,
                                      fields=Fields(title=item["title"], assignee=item["assignee"],
                                                    status=item["status"]),
                                      source=item["source"]))
                continue
            if item["issue_id"] is None:
                # Only flow B gets here: it names no issue and has no title match step to find one.
                blocked.append(schema_blocked(item, "update 需要 issue_id"))
                continue
            current = scope.get(item["issue_id"])
            if current is None:
                # A nonexistent issue reads the same as someone else's, so existence is not revealed.
                blocked.append(Blocked(issue_id=item["issue_id"], source=item["source"],
                                       reason=OUT_OF_SCOPE).model_dump())
                continue
            before = {f: current[f] for f in ("title", "assignee", "status")}
            proposed = {f: item[f] for f in before if item[f] is not None}
            items.append(CardItem(index=len(items), action="update", issue_id=item["issue_id"],
                                  version=current["version"], before=Fields(**before),
                                  fields=Fields(**{**before, **proposed}), source=item["source"]))
        proposal = Proposal(kind=state["kind"], items=items, blocked=[Blocked(**b) for b in blocked])
        return {"proposal": proposal.model_dump(), "status": "open"}

    def confirm(self, state):
        decision = interrupt(state["proposal"])
        if decision["action"] == "cancel":
            result = SubmitResult(status="cancelled", results=[])
        else:
            result = apply_submission(Proposal.model_validate(state["proposal"]),
                                      Submission.model_validate(decision["submission"]),
                                      IssueTools(self.store, state["sub"]), self.users, state["thread_id"])
        return {"status": result.status, "result": result.model_dump()}

    def propose(self, thread_id, sub, kind, text):
        out = self.graph.invoke({"thread_id": thread_id, "sub": sub, "kind": kind, "text": text},
                                {"configurable": {"thread_id": thread_id}})
        return Proposal.model_validate(out["proposal"])

    def card(self, thread_id):
        """{sub, kind, status, proposal, result} of the thread, or None when it does not exist."""
        values = self.graph.get_state({"configurable": {"thread_id": thread_id}}).values
        if not values:
            return None
        return {k: values.get(k) for k in ("sub", "kind", "status", "proposal", "result")}

    def submit(self, thread_id, submission):
        return self.resume(thread_id, {"action": "submit", "submission": submission.model_dump()})

    def cancel(self, thread_id):
        return self.resume(thread_id, {"action": "cancel"})

    def resume(self, thread_id, decision):
        """A card already submitted or cancelled returns its first result unchanged."""
        config = {"configurable": {"thread_id": thread_id}}
        values = self.graph.get_state(config).values
        if values["status"] != "open":
            return SubmitResult.model_validate(values["result"])
        out = self.graph.invoke(Command(resume=decision), config)
        return SubmitResult.model_validate(out["result"])
