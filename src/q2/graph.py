import re
import threading
from collections import Counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from q2.cards import STATUS_LABELS
from q2.domain import (ALL_ISSUES, MINE_HEADER, NO_ISSUES, NO_ISSUES_TO_CHANGE, NO_ITEMS, NO_MATCH, OTHER_REPLY,
                       OUT_OF_SCOPE, REPORTER_NOTE, UNKNOWN_PERSON, WHICH_ISSUE, Blocked, CardItem, Fields, Proposal,
                       ProposedItem, Submission, SubmitResult)
from q2.resolve import Match, is_first_person, match_issue, resolve_person, said_names, said_subs, says_first_person
from q2.store import digest
from q2.submit import CLAIMED, all_blocked, apply_submission
from q2.tools import IssueTools

NOTHING_TO_CHANGE = "沒有要改的欄位"
IN_SUBMISSION = "已在送出中"
ISSUE_ID = re.compile(r"ISSUE-\d+")

# shortcut: one in-process lock per thread_id kept for the process lifetime, fine for a single pod; with several pods
# only the store's claim keeps a second submit from writing, so move this to a store-side lock then.
resume_locks = {}
resume_locks_guard = threading.Lock()


def resume_lock(thread_id):
    with resume_locks_guard:
        return resume_locks.setdefault(thread_id, threading.Lock())


def schema_blocked(item, detail, code):
    # The model names no issue, so none is shown; a wrong-typed source is shown as empty; the reason names the field.
    source = item.get("source", "")
    return Blocked(issue_id=None, source=source if isinstance(source, str) else "",
                   reason=f"不合 schema：{detail}", code=code).model_dump()


def blocked_line(issue_id, item, reason, code):
    return Blocked(issue_id=issue_id, source=item["source"], reason=reason, code=code).model_dump()


def error_detail(error):
    # Field path and message only: the input the model wrote may be a meeting sentence, and reasons reach the audit log.
    return "；".join(f"{'.'.join(map(str, e['loc']))} {e['msg']}" for e in error.errors())


def error_code(error):
    """missing_fields when every problem is a field the model left out, invalid_value when any value is wrong."""
    return "missing_fields" if all(e["type"] == "missing" for e in error.errors()) else "invalid_value"


def spoken_words(source):
    """The sentence without its 「名字：」 speaker prefix (full-width colon), or the whole line when it has none."""
    _, mark, words = source.partition("：")
    return words if mark else source


def which_issue(issues):
    """WHICH_ISSUE then one 「issue_id title」 line per issue in the order given, or NO_ISSUES_TO_CHANGE for none."""
    if not issues:
        return NO_ISSUES_TO_CHANGE
    return "\n".join([WHICH_ISSUE, *(f"{i['issue_id']} {i['title']}" for i in issues)])


def mine_reply(issues):
    """MINE_HEADER then one 「issue_id title（status label）」 line per issue in the order given, or NO_ISSUES."""
    if not issues:
        return NO_ISSUES
    return "\n".join([MINE_HEADER, *(f"{i['issue_id']} {i['title']}（{STATUS_LABELS[i['status']]}）" for i in issues)])


def speaker_is_caller(source, sub, users):
    """True when the line has no 「名字：」 prefix (full-width colon), or its name resolves to the caller alone."""
    name, mark, _ = source.partition("：")
    return not mark or resolve_person(name, users) == [sub]


def said_by_caller(source, text, sub, users):
    """speaker_is_caller judged on every line of `text` that holds the source's spoken words (list marker and
    indent stripped), so a source the model copied without its 「名字：」 prefix, or a pasted line sent as a chat
    request, is still someone else's when its line says so. A source found on no line (the model reworded it) is
    judged by itself."""
    words = spoken_words(source).strip()
    lines = [line.strip().lstrip("-*•").strip() for line in text.splitlines() if words and words in line]
    return all(speaker_is_caller(line, sub, users) for line in lines or [source])


def expand_all_issues(items, scope, not_callers):
    """`items` with each expanding sentence standing for every issue in `scope` (the caller's, in store order). A
    sentence expands when it has an all_issues item that sets a status and its source is not in `not_callers`. Where
    its first item was, it gets one update per scope issue not already at that status: the update the model listed
    for that issue in that sentence, or else one naming the issue by id with only that status, its issue_ref being
    the sentence's spoken words. The model's own updates of scope issues in that sentence are not kept elsewhere."""
    targets = {i["source"]: i["status"] for i in items
               if i["all_issues"] and i["status"] is not None and i["source"] not in not_callers}
    scope_ids = {i["issue_id"] for i in scope}
    listed = {(i["source"], i["issue_id"]): i for i in items
              if i["source"] in targets and not i["all_issues"] and i["issue_id"] in scope_ids}
    out, placed = [], set()
    for item in items:
        source = item["source"]
        if source in targets and source not in placed:
            placed.add(source)
            for issue in scope:
                if issue["status"] == targets[source]:
                    continue
                key = (source, issue["issue_id"])
                out.append(listed[key] if key in listed else ProposedItem(
                    action="update", issue_id=issue["issue_id"], issue_ref=spoken_words(source),
                    status=targets[source], source=source).model_dump())
        if (source, item["issue_id"]) not in listed:
            out.append(item)
    return out


def first_person_sub(source, kind, sub, users):
    """Who 「我」 in the line is: the caller `sub` in a request; in a meeting the one person the 「名字：」 prefix
    resolves to, or None when the line has no prefix or it resolves to no one or to several people."""
    if kind == "request":
        return sub
    name, mark, _ = source.partition("：")
    speakers = resolve_person(name, users) if mark else []
    return speakers[0] if len(speakers) == 1 else None


def said_in_sentence(said, words, me, users):
    """Whether an update's said assignee comes from its own sentence `words`: every name of it is written there (a
    first-person one counts when says_first_person), or it names `me` while the sentence speaks in the first person
    (「王小明：訂單查詢分頁那張我接手」 said as 王小明)."""
    first = says_first_person(words)
    if first and me is not None and resolve_person(said, users) == [me]:
        return True
    return all(first if is_first_person(name) else name in words for name in said_names(said))


def resolve_item(item, kind, sub, issues, scope_ids, users):
    """Map one ProposedItem dict to the issue store and the roster. Returns ("blocked", Blocked dict) or
    ("candidate", item dict with issue_id, issue_ref, match_method, match_ratio, assignee (a sub, or None when the
    user picks on the card), assignee_said, assignee_candidates and note).

    In order: all_issues is blocked ALL_ISSUES. An issue_id the model picked from the caller's list is used when it
    is in scope (method "picked", and the item is an update of it), and blocked OUT_OF_SCOPE naming no issue when it
    is not. A flow B create without a picked issue is the user asking to open one (D3): it is never matched to an
    existing issue, and a missing title is left "" for the card. Otherwise the issue is looked up with match_issue
    over every issue, by issue_ref, or in flow A by title when there is no issue_ref (an update's title then doubles
    as its new title, a create's title per D4 turns it into an update). A found issue outside the
    caller's scope is blocked OUT_OF_SCOPE naming no issue unless the caller typed its id; an update with nothing
    found is blocked NO_MATCH, or OUT_OF_SCOPE with the id when the reference is an issue id, so a nonexistent id
    reads the same as someone else's. A flow A create without a title is blocked as schema; a create without a
    status is todo, and a create without an assignee goes on the card with none, for the user to pick. An update
    keeps a said assignee only per said_in_sentence and a title only when its sentence has it. The said assignee
    maps to subs by said_subs, a first-person word being first_person_sub (the caller `sub` in a request, the line's
    speaker in a meeting): any name matching no one is blocked UNKNOWN_PERSON; several people (one ambiguous name,
    or several names) go on the card as candidates; a first-person word whose speaker is unknown leaves the
    assignee unsaid. The reporter named for a create becomes a note; the caller is always the reporter, and an
    update cannot change its reporter."""
    if item["all_issues"]:
        return "blocked", blocked_line(None, item, ALL_ISSUES, "no_permission")
    picked = item["issue_id"]
    if picked is not None and picked not in scope_ids:
        return "blocked", blocked_line(None, item, OUT_OF_SCOPE, "no_permission")
    asked_to_open = item["action"] == "create" and kind == "request" and picked is None
    if asked_to_open and item["title"] is None:
        item = {**item, "title": ""}
    ref = item["issue_ref"] if item["action"] == "update" or picked is not None else None
    if picked is not None:
        found = Match(next(i for i in issues if i["issue_id"] == picked), "picked", None)
    else:
        if ref is None and kind == "meeting":
            ref = item["title"]
        found = None if ref is None else match_issue(ref, issues, scope_ids)
    if item["action"] == "update" and found is None:
        if ref is None:
            needed = "issue_ref 或 title" if kind == "meeting" else "issue_ref"
            return "blocked", schema_blocked(item, f"update 需要 {needed}", "missing_fields")
        if ISSUE_ID.fullmatch(ref.strip()):
            return "blocked", blocked_line(ref.strip(), item, OUT_OF_SCOPE, "no_permission")
        return "blocked", blocked_line(None, item, NO_MATCH, "issue_not_found")
    if found is not None and found.issue["issue_id"] not in scope_ids:
        return "blocked", blocked_line(ref.strip() if found.method == "id" else None, item, OUT_OF_SCOPE,
                                       "no_permission")
    me = first_person_sub(item["source"], kind, sub, users)
    if found is not None:
        # The model may fill an update's assignee or title from elsewhere in the text (a whole meeting reassigned to
        # whoever spoke next), so an update keeps only what its own sentence says.
        words = spoken_words(item["source"])
        if item["assignee"] is not None and not said_in_sentence(item["assignee"], words, me, users):
            item = {**item, "assignee": None}
        if item["title"] is not None and item["title"] not in words:
            item = {**item, "title": None}
    if found is None and item["title"] is None:
        return "blocked", schema_blocked(item, "create 缺少 title", "missing_fields")
    if found is None and item["status"] is None:
        item = {**item, "status": "todo"}
    issue_id = None if found is None else found.issue["issue_id"]
    subs = None if item["assignee"] is None else said_subs(item["assignee"], me, users)
    if subs is None:
        item = {**item, "assignee": None}
    if subs == []:
        return "blocked", blocked_line(issue_id, item, UNKNOWN_PERSON, "person_not_found")
    assignee = subs[0] if subs is not None and len(subs) == 1 else None
    note = None
    if found is None and item["reporter"] is not None:
        note = REPORTER_NOTE.format(reporter=item["reporter"])
    return "candidate", {
        **item,
        "action": "create" if found is None else "update",
        "issue_id": issue_id,
        "issue_ref": None if found is None else ref,
        "match_method": None if found is None else found.method,
        "match_ratio": None if found is None else found.ratio,
        "assignee": assignee,
        "assignee_said": item["assignee"],
        "assignee_candidates": subs if subs is not None and len(subs) > 1 else None,
        "note": note,
    }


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
    "meeting" and "request" continue to parse; "mine" and "other" end at answer with a reply and no proposal.
    kind "meeting" (flow A) and kind "request" (flow B) both run parse, match, check; a request that matched no issue
    ends at check with a reply listing the caller's issues.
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
        builder.add_edge("parse", "match")
        builder.add_edge("match", "check")
        builder.add_conditional_edges("check", self.after_check, ["confirm", END])
        builder.add_edge("confirm", END)
        self.graph = builder.compile(checkpointer=checkpointer)

    def at_start(self, state):
        return "parse" if "kind" in state else "classify"

    def classify(self, state):
        return {"kind": self.model.classify(state["text"])}

    def after_classify(self, state):
        return "answer" if state["kind"] in ("mine", "other") else "parse"

    def answer(self, state):
        """mine: the caller's in-scope issues read from the store (mine_reply); other: OTHER_REPLY. No model call."""
        if state["kind"] == "mine":
            return {"status": "answered", "reply": mine_reply(self.store.in_scope(state["sub"]))}
        return {"status": "answered", "reply": OTHER_REPLY}

    def parse(self, state):
        """Call the model once (extract for "meeting", parse_request for "request") with the caller's own issues as
        [{issue_id, title}], so it can name the one meant; no other issue's title reaches the model. Validate each
        item as a ProposedItem. Returns {"candidates": [valid item dicts], "blocked": [Blocked dicts, reason starts
        不合 schema]}."""
        mine = [{"issue_id": i["issue_id"], "title": i["title"]} for i in self.store.in_scope(state["sub"])]
        if state["kind"] == "meeting":
            raw_items = self.model.extract(state["text"], mine)
        else:
            raw_items = self.model.parse_request(state["text"], mine)
        candidates, blocked = [], []
        for raw in raw_items:
            if not isinstance(raw, dict):
                source = "" if state["kind"] == "meeting" else state["text"]
                blocked.append(Blocked(issue_id=None, source=source,
                                       reason=f"不合 schema：item 不是物件（{type(raw).__name__}）",
                                       code="invalid_value").model_dump())
                continue
            if state["kind"] == "request":
                # A request is one sentence from the user, so that sentence is the source of what was parsed from it.
                raw = {**raw, "source": state["text"]}
            try:
                candidates.append(ProposedItem.model_validate(raw).model_dump())
            except ValidationError as e:
                blocked.append(schema_blocked(raw, error_detail(e), error_code(e)))
        return {"candidates": candidates, "blocked": blocked}

    def match(self, state):
        """resolve_item for every candidate against all issues, the caller's scope and the roster.
        A sentence with an all_issues item that someone other than the caller said (said_by_caller, in a meeting or
        a pasted line sent as a request) keeps none of its picked-issue items: its all_issues line is the one
        no_permission line for it (D11). Any other all_issues sentence is expanded by the server over the caller's issues
        (expand_all_issues), so it does not depend on the model listing them. A covering sentence (one with an
        all_issues item or several updates) means "every issue not otherwise named", so its update of an issue another
        sentence also names is dropped, not shown as a duplicate.
        Returns {"candidates": [resolved item dicts], "blocked": [...]}."""
        scope = self.store.in_scope(state["sub"])
        scope_ids = {i["issue_id"] for i in scope}
        issues = self.store.all()
        candidates, blocked = [], list(state["blocked"])
        not_callers = {i["source"] for i in state["candidates"]
                       if i["all_issues"] and not said_by_caller(i["source"], state["text"], state["sub"], self.users)}
        items = expand_all_issues(state["candidates"], scope, not_callers)
        for item in items:
            if item["source"] in not_callers and not item["all_issues"] and item["issue_id"] is not None:
                continue
            outcome, value = resolve_item(item, state["kind"], state["sub"], issues, scope_ids, self.users)
            (candidates if outcome == "candidate" else blocked).append(value)
        updates = Counter(i["source"] for i in items if i["action"] == "update")
        covering = {i["source"] for i in items if i["all_issues"]}
        covering |= {source for source, count in updates.items() if count > 1}
        named = {c["issue_id"] for c in candidates if c["source"] not in covering and c["issue_id"] is not None}
        candidates = [c for c in candidates if c["source"] not in covering or c["issue_id"] not in named]
        return {"candidates": candidates, "blocked": blocked}

    def check(self, state):
        """Build the Proposal from the resolved candidates. An update whose issue left the caller's scope since match
        is blocked OUT_OF_SCOPE. A request update whose every new value equals the issue's current one is blocked
        沒有要改的欄位 (no_change), and so is a meeting update with no new value; a request update with no new value
        goes on the card with the current values and `pick` set to the field the model said was mentioned, for the
        user to choose. A later update of an issue already on the card is blocked 與第 N 筆是同一張工單 (N the earlier
        line's index). The rest become CardItems numbered from 0, an update's fields being the issue's current values
        overlaid with the proposed ones; an assignee name matching several people overlays None.
        Returns {"proposal": dict, "status": "open"}, except when no line reaches the card: a request with nothing
        blocked or only issue_not_found lines, and a meeting with nothing blocked, end the thread without a card as
        {"proposal", "status": "answered", "reply"}, the reply being which_issue(the caller's issues) for a request and
        NO_ITEMS for a meeting."""
        scope = {i["issue_id"]: i for i in self.store.in_scope(state["sub"])}
        items, blocked = [], list(state["blocked"])
        on_card = {}
        for item in state["candidates"]:
            mapping = {f: item[f] for f in ("issue_ref", "match_method", "match_ratio", "assignee_said",
                                            "assignee_candidates", "note")}
            if item["action"] == "create":
                items.append(CardItem(index=len(items), action="create", issue_id=None, version=None, before=None,
                                      fields=Fields(title=item["title"], assignee=item["assignee"],
                                                        status=item["status"]),
                                      source=item["source"], **mapping))
                continue
            current = scope.get(item["issue_id"])
            if current is None:
                blocked.append(blocked_line(None, item, OUT_OF_SCOPE, "no_permission"))
                continue
            before = {f: current[f] for f in ("title", "assignee", "status")}
            proposed = {f: item[f] for f in ("title", "status") if item[f] is not None}
            if item["assignee_said"] is not None:
                proposed["assignee"] = item["assignee"]
            to_pick = not proposed and state["kind"] == "request"
            # A meeting line equal to the current values stays: a create whose title matches an issue (D4) becomes
            # such an update, and the user decides on the card.
            same = state["kind"] == "request" and all(before[f] == value for f, value in proposed.items())
            if (not proposed and not to_pick) or (proposed and same):
                blocked.append(blocked_line(item["issue_id"], item, NOTHING_TO_CHANGE, "no_change"))
                continue
            if item["issue_id"] in on_card:
                # Both lines would carry the same version, so the second write could only fail as 工單已被修改.
                blocked.append(blocked_line(item["issue_id"], item,
                                            f"與第 {on_card[item['issue_id']]} 筆是同一張工單", "duplicate"))
                continue
            on_card[item["issue_id"]] = len(items)
            items.append(CardItem(index=len(items), action="update", issue_id=item["issue_id"],
                                  version=current["version"], before=Fields(**before),
                                  fields=Fields(**{**before, **proposed}), source=item["source"],
                                  pick=item["field"] if to_pick else None, **mapping))
        proposal = Proposal(kind=state["kind"], items=items, blocked=[Blocked(**b) for b in blocked])
        if items:
            return {"proposal": proposal.model_dump(), "status": "open"}
        if state["kind"] == "request" and all(b["code"] == "issue_not_found" for b in blocked):
            return {"proposal": proposal.model_dump(), "status": "answered", "reply": which_issue(list(scope.values()))}
        if state["kind"] == "meeting" and not blocked:
            return {"proposal": proposal.model_dump(), "status": "answered", "reply": NO_ITEMS}
        return {"proposal": proposal.model_dump(), "status": "open"}

    def after_check(self, state):
        return END if state["status"] == "answered" else "confirm"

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
        reply is set only on a thread that ended without a card (status "answered"): kind "mine" or "other", whose proposal and
        result stay None, and a request that matched no issue, whose proposal keeps the blocked lines for the audit."""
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
