import difflib
import threading
from operator import itemgetter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from q2.domain import Blocked, CardItem, Fields, Proposal, ProposedItem, Submission, SubmitResult
from q2.store import digest
from q2.submit import CLAIMED, all_blocked, apply_submission
from q2.tools import IssueTools

MATCH_THRESHOLD = 0.8
OUT_OF_SCOPE = "不在你的範圍"
NO_MATCH = "找不到對應的工單"
FLOW_B_CREATE = "流程 B 只能修改既有工單"
NOTHING_TO_CHANGE = "沒有要改的欄位"
IN_SUBMISSION = "已在送出中"
OTHER_REPLY = "我只處理會議紀錄或單張工單的修改。請貼上會議紀錄，或說明要改哪一張工單。"

# shortcut: one in-process lock per thread_id kept for the process lifetime, fine for a single pod; with several pods
# only the store's claim keeps a second submit from writing, so move this to a store-side lock then.
resume_locks = {}
resume_locks_guard = threading.Lock()


def resume_lock(thread_id):
    with resume_locks_guard:
        return resume_locks.setdefault(thread_id, threading.Lock())


def schema_blocked(item, detail):
    # A wrong-typed issue_id or source is only shown as empty; the reason names the field.
    issue_id, source = item.get("issue_id"), item.get("source", "")
    return Blocked(issue_id=issue_id if isinstance(issue_id, str) else None,
                   source=source if isinstance(source, str) else "",
                   reason=f"不合 schema：{detail}").model_dump()


def error_detail(error):
    # Field path and message only: the input the model wrote may be a meeting sentence, and reasons reach the audit log.
    return "；".join(f"{'.'.join(map(str, e['loc']))} {e['msg']}" for e in error.errors())


def semantic_problem(item, users):
    """What a schema-valid item still lacks, or None."""
    if item["assignee"] is not None and item["assignee"] not in users:
        return "assignee 不是已知的使用者"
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
    reply: str


class TaskManager:
    """The task_manager graph. A thread started without a kind (chat) first asks the model to classify the text:
    "meeting" and "request" continue to parse, "other" ends at answer with OTHER_REPLY and no proposal.
    kind "meeting" (flow A) runs parse, match, check; kind "request" (flow B) skips match.
    The graph stops at confirm until the user submits or cancels, so nothing is written before that."""

    def __init__(self, model, store, users, checkpointer):
        self.model = model
        self.store = store
        self.users = users
        builder = StateGraph(State)
        builder.add_node("classify", self.classify)
        builder.add_node("answer", self.answer)
        builder.add_node("parse", self.parse)
        builder.add_node("match", self.match)
        builder.add_node("check", self.check)
        builder.add_node("confirm", self.confirm)
        builder.add_conditional_edges(START, self.at_start, ["classify", "parse"])
        builder.add_conditional_edges("classify", self.after_classify, ["parse", "answer"])
        builder.add_edge("answer", END)
        builder.add_conditional_edges("parse", self.after_parse, ["match", "check"])
        builder.add_edge("match", "check")
        builder.add_edge("check", "confirm")
        builder.add_edge("confirm", END)
        self.graph = builder.compile(checkpointer=checkpointer)

    def at_start(self, state):
        return "parse" if "kind" in state else "classify"

    def classify(self, state):
        return {"kind": self.model.classify(state["text"])}

    def after_classify(self, state):
        return "answer" if state["kind"] == "other" else "parse"

    def answer(self, state):
        return {"status": "answered", "reply": OTHER_REPLY}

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
                                       reason=f"不合 schema：item 不是物件（{type(raw).__name__}）").model_dump())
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
        reason 不在你的範圍 and the source sentence; an update with no field to change is blocked 沒有要改的欄位, and a
        later update of an issue already on the card is blocked 與第 N 筆是同一張工單 (N the earlier line's index). The
        rest become CardItems numbered from 0, an update's fields being the issue's current values overlaid with the
        proposed ones. Returns {"proposal": dict, "status": "open"}."""
        scope = {i["issue_id"]: i for i in self.store.in_scope(state["sub"])}
        items, blocked = [], list(state["blocked"])
        on_card = {}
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
            if not proposed:
                blocked.append(Blocked(issue_id=item["issue_id"], source=item["source"],
                                       reason=NOTHING_TO_CHANGE).model_dump())
                continue
            if item["issue_id"] in on_card:
                # Both lines would carry the same version, so the second write could only fail as 工單已被修改.
                blocked.append(Blocked(issue_id=item["issue_id"], source=item["source"],
                                       reason=f"與第 {on_card[item['issue_id']]} 筆是同一張工單").model_dump())
                continue
            on_card[item["issue_id"]] = len(items)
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

    def chat(self, thread_id, sub, text):
        """Run the graph from classify; returns the kind the model chose. card(thread_id) has the outcome."""
        out = self.graph.invoke({"thread_id": thread_id, "sub": sub, "text": text},
                                {"configurable": {"thread_id": thread_id}})
        return out["kind"]

    def card(self, thread_id):
        """{sub, kind, text, status, proposal, result, reply} of the thread, or None when it does not exist.
        reply is set only for kind "other", whose proposal and result stay None."""
        values = self.graph.get_state({"configurable": {"thread_id": thread_id}}).values
        if not values:
            return None
        return {k: values.get(k) for k in ("sub", "kind", "text", "status", "proposal", "result", "reply")}

    def submit(self, thread_id, submission):
        return self.resume(thread_id, {"action": "submit", "submission": submission.model_dump()})

    def cancel(self, thread_id):
        return self.resume(thread_id, {"action": "cancel"})

    def resume(self, thread_id, decision):
        """A card already submitted or cancelled returns its first result unchanged. Resumes of one thread_id run one
        at a time, so a concurrent repeat returns the first result too.

        A card still open but already claimed in the store died midway through a submit. Re-running confirm would
        replay that first submission (interrupt() returns the first resume value), so nothing reaches the graph unless
        it is that same submission: a cancel writes nothing and returns status "submitted" with every card line
        blocked 已在送出中; a submit with other content writes nothing and has every line blocked 這張卡已在送出中或已送出.
        Only the same submission resumes, and it finishes through the idempotency keys."""
        config = {"configurable": {"thread_id": thread_id}}
        with resume_lock(thread_id):
            values = self.graph.get_state(config).values
            if values["status"] != "open":
                return SubmitResult.model_validate(values["result"])
            claimed = self.store.claimed_digest(thread_id)
            if claimed is not None and decision["action"] == "cancel":
                return all_blocked([(i["index"], i["issue_id"]) for i in values["proposal"]["items"]], IN_SUBMISSION)
            # Same dict apply_submission digests: a Submission's fields are all JSON types, so model_dump() equals
            # model_dump(mode="json").
            if claimed is not None and digest(decision["submission"]) != claimed:
                return all_blocked([(i["index"], i["issue_id"]) for i in decision["submission"]["items"]], CLAIMED)
            out = self.graph.invoke(Command(resume=decision), config)
        return SubmitResult.model_validate(out["result"])
