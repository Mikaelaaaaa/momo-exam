from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from q2.domain import Proposal, Submission, SubmitResult
from q2.submit import apply_submission
from q2.tools import IssueTools

MATCH_THRESHOLD = 0.8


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
        raise NotImplementedError

    def after_parse(self, state):
        return "match" if state["kind"] == "meeting" else "check"

    def match(self, state):
        """For each candidate without issue_id, compare its title with the caller's in-scope issues by
        difflib.SequenceMatcher ratio; at or above MATCH_THRESHOLD it becomes an update of that issue, otherwise a
        create. Returns {"candidates": [...]}."""
        raise NotImplementedError

    def check(self, state):
        """Build the Proposal: updates of issues outside the caller's scope (or that do not exist) go to blocked with
        reason 不在你的範圍 and the source sentence; the rest become CardItems numbered from 0, an update's fields
        being the issue's current values overlaid with the proposed ones. Returns {"proposal": dict, "status": "open"}."""
        raise NotImplementedError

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
