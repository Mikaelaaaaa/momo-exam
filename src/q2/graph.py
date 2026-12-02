import re
import threading
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from q2 import audit
from q2.domain import (ALREADY_HANDLED, MINE_HEADER, NO_ISSUES, NO_ISSUES_TO_CHANGE, NO_ITEMS, NO_MATCH,
                       NOTHING_TO_CHANGE, OTHER_REPLY, OUT_OF_SCOPE, REPORTER_NOTE, STATUS_LABELS, UNKNOWN_PERSON,
                       WHICH_ISSUE, Blocked, CardItem, Fields, IssueChoice, Proposal, ProposedItem, Submission, SubmitResult)
from q2.resolve import (Match, Several, compact, match_issue, people_named_in, resolve_person, said_people,
                        said_subs)
from q2.store import digest
from q2.submit import CLAIMED, all_blocked, apply_submission
from q2.tools import IssueTools

IN_SUBMISSION = "已在送出中"
ISSUE_ID = re.compile(r"ISSUE-\d+")
# A name of non-digit, non-space characters before a full- or half-width colon; the digit rule keeps 「10:30」 a time.
SPEAKER = re.compile(r"([^\s\d：:]+(?: [A-Za-z]+)*)\s*[：:]\s*")
QUOTED = re.compile(r"「([^」]*)」")
NOT_WORD = re.compile(r"[\W_]+")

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


def speaker_line(source):
    """(speaker, words) for a line starting 「名字：」 or 「名字:」, or (None, source) when it names no speaker."""
    found = SPEAKER.match(source)
    return (found.group(1), source[found.end():]) if found else (None, source)


def spoken_words(source):
    """The sentence without its speaker prefix (speaker_line), or the whole line when it has none."""
    return speaker_line(source)[1]


def spoken_title(title, source, users):
    """The title a create may have: only words its own sentence (spoken_words) says, never one the model made up.
    A sentence quoting 「…」 names the title: the quote equal to `title` after removing whitespace, else the only
    quote, else "" when it quotes several. Without a quote, `title` when its sentence contains it (whitespace
    removed). When the line's speaker is someone on the roster (`users`), the title must also be more than the whole
    sentence, punctuation aside: 「林雅婷：活動頁效能壓測改給志豪做。」 copied whole is a reassignment the model read
    as a create, so "". A line without a roster speaker (「幫我開一張新單：結帳頁加上發票載具欄位」, a meeting line that
    is only a to-do) may be the title alone. "" leaves the title for the user to fill on the card; None stays None."""
    speaker, words = speaker_line(source)
    quoted = [q.strip() for q in QUOTED.findall(words) if q.strip()]
    if quoted:
        same = [q for q in quoted if title is not None and compact(q) == compact(title)]
        if same:
            return same[0]
        return quoted[0] if len(quoted) == 1 else ""
    if title is None:
        return None
    said = compact(title)
    if not said or said not in compact(words):
        return ""
    whole = NOT_WORD.sub("", title) == NOT_WORD.sub("", words)
    return "" if whole and speaker is not None and resolve_person(speaker, users) else title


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
    """True when the line names no speaker (speaker_line), or its speaker resolves to the caller alone; a name not
    on the roster is someone else."""
    name, _ = speaker_line(source)
    return name is None or resolve_person(name, users) == [sub]


def said_by_caller(source, text, sub, users):
    """speaker_is_caller judged on every line of `text` that holds the source's spoken words (list marker and
    indent stripped), so a source the model copied without its 「名字：」 prefix, or a pasted line sent as a chat
    request, is still someone else's when its line says so. A source of several lines is judged line by line, and a
    line of it found nowhere in `text` (the model reworded it) is judged by itself."""
    judged = []
    for sentence in source.splitlines():
        sentence = sentence.strip().lstrip("-*•").strip()
        words = spoken_words(sentence).strip()
        lines = [line.strip().lstrip("-*•").strip() for line in text.splitlines() if words and words in line]
        judged += lines or [sentence]
    return all(speaker_is_caller(line, sub, users) for line in judged)


def expand_all_issues(items, scope, not_callers):
    """`items` with each expanding sentence standing for every issue in `scope` (the caller's, in store order). A
    sentence expands when it has an all_issues item that sets a status and its source is not in `not_callers`. Where
    its first item was, it gets one update per scope issue neither archived nor already at that status: the update the model listed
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
                if issue["status"] in (targets[source], "archived"):
                    continue
                key = (source, issue["issue_id"])
                out.append(listed[key] if key in listed else ProposedItem(
                    action="update", issue_id=issue["issue_id"], issue_ref=spoken_words(source),
                    status=targets[source], source=source).model_dump())
        if (source, item["issue_id"]) not in listed:
            out.append(item)
    return out


def first_person_sub(source, kind, sub, users):
    """Who the speaker of the line is: the caller `sub` in a request; in a meeting the one person its speaker
    (speaker_line) resolves to, or None when the line names no speaker or it resolves to no one or to several."""
    if kind == "request":
        return sub
    name, _ = speaker_line(source)
    speakers = [] if name is None else resolve_person(name, users)
    return speakers[0] if len(speakers) == 1 else None


def said_in_sentence(said, words, me, users):
    """Whether an update's said assignee comes from its own sentence `words`: every name of it (said_people) is
    written there or is the speaker `me` of an item flagged assignee_is_speaker (「王小明：訂單查詢分頁那張我接手」
    said as 王小明). `me` is None for an unflagged item."""
    return all(name in words or (me is not None and resolve_person(name, users) == [me])
               for name in said_people(said, users))


def speaker_said(said, subs, me, users):
    """assignee_said of an item whose speaker `me` takes the work, `subs` being every assignee: `said` when it names
    only the speaker, else the speaker's roster name before what was said, so the card counts every assignee."""
    if said is None:
        return users[me]["name"]
    if subs == [me]:
        return said
    return f"{users[me]['name']}、{said}"


def one_reference_to_pick(candidates, scope, covering):
    """`candidates` with the updates of one sentence (not one in `covering`, the all_issues sentences) whose issue_ref
    is the same after removing whitespace, but whose issues differ, merged into one update for the user to pick (H23):
    the model naming an issue per match of 「結帳頁那張」 is one reference, not one sentence changing several issues.
    Only a reference match_issue finds in scope is one issue's name; one that names no title (「所有」「全部」) is the
    model listing the issues of a plural, and its updates stay one per issue.
    One update the model picked an issue for is also merged when match_issue finds its reference in several titles
    (H34): the model guessing one of three 結帳頁 issues is not the user choosing it.
    The merged line is the first of them with no issue, match_method "contains" and issue_candidates the issues they
    named plus the ones match_issue finds for that reference, in scope order."""
    groups = {}
    for c in candidates:
        if c["action"] == "update" and c["issue_id"] is not None and c["issue_ref"] and c["source"] not in covering:
            groups.setdefault((c["source"], compact(c["issue_ref"])), []).append(c)
    shared = {}
    for key, group in groups.items():
        found = match_issue(group[0]["issue_ref"], scope)
        if isinstance(found, Several) or (found is not None and len({c["issue_id"] for c in group}) > 1):
            shared[key] = group
    out, placed = [], set()
    for c in candidates:
        key = (c["source"], compact(c["issue_ref"] or ""))
        if key not in shared or not any(c is member for member in shared[key]):
            out.append(c)
        elif key not in placed:
            placed.add(key)
            out.append(several_of(shared[key], scope))
    return out


def several_of(group, scope):
    found = match_issue(group[0]["issue_ref"], scope)
    matched = found.issues if isinstance(found, Several) else [found.issue] if isinstance(found, Match) else []
    named = {c["issue_id"] for c in group} | {i["issue_id"] for i in matched}
    return {**group[0], "issue_id": None, "match_method": "contains", "match_ratio": None,
            "issue_candidates": [i["issue_id"] for i in scope if i["issue_id"] in named]}


def resolve_item(item, kind, sub, scope, users):
    """Map one ProposedItem dict to the issue store and the roster. Returns ("blocked", Blocked dict) or
    ("candidate", item dict with issue_id, issue_ref, match_method, match_ratio, issue_candidates, assignee (a sub,
    or None when the user picks on the card), assignee_said, assignee_candidates and note).

    Only the caller's issues (`scope`) are ever searched, so every issue the server cannot find among them is
    blocked issue_not_found, and someone else's issue is never named (D11). In order: an
    issue_id the model picked is used when it is in scope (method "picked", and the item is an update of it), and
    blocked OUT_OF_SCOPE naming no issue when it is not. A flow B create without a picked issue is the user asking to
    open one (D3): it is never matched to an existing issue, and a missing title is left "" for the card. Otherwise
    the issue is looked up with match_issue over the scope, by issue_ref, or in flow A by title when there is no
    issue_ref (an update's title then doubles as its new title, a create's title per D4 turns it into an update).
    A reference match_issue finds in several titles (Several) gives an update issue_id None, match_method
    "contains" and issue_candidates the ids of those issues in scope order, for the user to pick on the card; a
    create stays a create.
    An update with nothing found is blocked NO_MATCH, or OUT_OF_SCOPE with the id when the reference is an issue
    id. A flow A create without a title is blocked as schema; a create without a
    status is todo, and a create without an assignee goes on the card with none, for the user to pick. An update
    keeps a said assignee only per said_in_sentence and a title only when its sentence has it. The said assignee
    maps to subs by said_subs: any name matching no one is blocked UNKNOWN_PERSON; several people (one ambiguous
    name, or several names) go on the card as candidates. An item flagged assignee_is_speaker adds its speaker,
    first_person_sub (the caller `sub` in a request, the line's speaker in a meeting), to those subs, with
    assignee_said per speaker_said, and its said names that match no one (我自己) are dropped rather than blocked;
    when that speaker is unknown the assignee is left unsaid. The reporter named
    for a create becomes a note; the caller is always the reporter, and an update cannot change its reporter."""
    picked = item["issue_id"]
    if picked is not None and picked not in {i["issue_id"] for i in scope}:
        return "blocked", blocked_line(None, item, OUT_OF_SCOPE, "issue_not_found")
    if item["action"] == "create" and picked is None:
        item = {**item, "title": spoken_title(item["title"], item["source"], users)}
    asked_to_open = item["action"] == "create" and kind == "request" and picked is None
    if asked_to_open and item["title"] is None:
        item = {**item, "title": ""}
    ref = item["issue_ref"] if item["action"] == "update" or picked is not None else None
    if picked is not None:
        found = Match(next(i for i in scope if i["issue_id"] == picked), "picked", None)
    else:
        if ref is None and kind == "meeting":
            ref = item["title"]
        found = None if ref is None else match_issue(ref, scope)
    if isinstance(found, Several) and item["action"] == "create":
        found = None
    if item["action"] == "update" and found is None:
        if ref is None:
            needed = "issue_ref 或 title" if kind == "meeting" else "issue_ref"
            return "blocked", schema_blocked(item, f"update 需要 {needed}", "missing_fields")
        if ISSUE_ID.fullmatch(ref.strip()):
            return "blocked", blocked_line(ref.strip(), item, OUT_OF_SCOPE, "issue_not_found")
        return "blocked", blocked_line(None, item, NO_MATCH, "issue_not_found")
    me = first_person_sub(item["source"], kind, sub, users) if item["assignee_is_speaker"] else None
    if item["assignee_is_speaker"] and me is None:
        item = {**item, "assignee": None}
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
    if found is None and item["assignee"] is None and me is None:
        # The model sometimes leaves 「開一張…給小明」 unassigned; one roster person in the sentence is who it is for.
        named = people_named_in(spoken_words(item["source"]), users)
        if len(named) == 1:
            item = {**item, "assignee": next(iter(named.values()))}
    several = isinstance(found, Several)
    issue_id = found.issue["issue_id"] if isinstance(found, Match) else None
    said = item["assignee"]
    if me is not None and said is not None:
        # The flag already says the speaker takes it, so words naming no one (我自己, 本人) are the speaker's own and
        # only roster names add people.
        names = said_people(said, users)
        known = [name for name in names if resolve_person(name, users)]
        if known != names:
            said = "、".join(known) or None
    subs = None if said is None else said_subs(said, users)
    if subs == []:
        return "blocked", blocked_line(issue_id, item, UNKNOWN_PERSON, "person_not_found")
    if me is not None:
        subs = sorted({me, *(subs or [])})
        said = speaker_said(said, subs, me, users)
    assignee = subs[0] if subs is not None and len(subs) == 1 else None
    note = None
    if found is None and item["reporter"] is not None:
        note = REPORTER_NOTE.format(reporter=item["reporter"])
    return "candidate", {
        **item,
        "action": "create" if found is None else "update",
        "issue_id": issue_id,
        "issue_ref": None if found is None else ref,
        "match_method": "contains" if several else None if found is None else found.method,
        "match_ratio": found.ratio if isinstance(found, Match) else None,
        "issue_candidates": [i["issue_id"] for i in found.issues] if several else None,
        "assignee": assignee,
        "assignee_said": said,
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
        """resolve_item for every candidate against the caller's scope and the roster.
        A sentence with an all_issues item that someone other than the caller said (said_by_caller, in a meeting or
        a pasted line sent as a request) keeps none of its picked-issue items. Any other all_issues sentence is
        expanded by the server over the caller's issues (expand_all_issues), so it does not depend on the model
        listing them. An all_issues item itself never reaches the card or a blocked line (D11). A sentence with an
        all_issues item means "every issue not otherwise named", so its update of an issue another sentence also
        names is dropped, not shown as a duplicate; how many updates the model returned for a sentence never matters.
        When there is an all_issues item, records all_issues {expanded, not_caller} for the audit line.
        Returns {"candidates": [resolved item dicts], "blocked": [...]}."""
        scope = self.store.in_scope(state["sub"])
        candidates, blocked = [], list(state["blocked"])
        sentences = {i["source"] for i in state["candidates"] if i["all_issues"]}
        not_callers = {s for s in sentences if not said_by_caller(s, state["text"], state["sub"], self.users)}
        items = expand_all_issues(state["candidates"], scope, not_callers)
        if sentences:
            expanded = [i for i in items if i["source"] in sentences - not_callers and not i["all_issues"]]
            audit.record(all_issues={"expanded": len(expanded), "not_caller": len(not_callers)})
        for item in items:
            if item["all_issues"] or (item["source"] in not_callers and item["issue_id"] is not None):
                continue
            outcome, value = resolve_item(item, state["kind"], state["sub"], scope, self.users)
            (candidates if outcome == "candidate" else blocked).append(value)
        covering = {i["source"] for i in items if i["all_issues"]}
        candidates = one_reference_to_pick(candidates, scope, covering)
        named ={c["issue_id"] for c in candidates if c["source"] not in covering and c["issue_id"] is not None}
        candidates = [c for c in candidates if c["source"] not in covering or c["issue_id"] not in named]
        return {"candidates": candidates, "blocked": blocked}

    def check(self, state):
        """Build the Proposal from the resolved candidates. An update whose issue left the caller's scope since match
        is blocked OUT_OF_SCOPE. An update whose every new value equals the issue's current one is blocked
        沒有變更 (no_change), and so is a meeting update with no new value; a request update with no new value
        goes on the card with the current values and `pick` set to the field the model said was mentioned, or "any"
        when it named none (having no new value is what the server goes by, not which words were said), for the user
        to choose. A later update of an issue already on the card is blocked 與第 N 筆是同一張工單 (N the earlier
        line's index). The rest become CardItems numbered from 0, an update's fields being the issue's current values
        overlaid with the proposed ones; an assignee name matching several people overlays None. An update with
        issue_candidates is one line with no issue, version, before or fields, and an IssueChoice per candidate still
        in scope (blocked OUT_OF_SCOPE when none is), blocked no_change only when it would change none of them; it
        is never a duplicate of another line.
        Returns {"proposal": dict, "status": "open"}, except when no line reaches the card: a request with nothing
        blocked or only issue_not_found lines, a meeting with nothing blocked, and a meeting whose every blocked line
        is no_change end the thread without a card as {"proposal", "status": "answered", "reply"}, the reply being
        which_issue(the caller's issues) for a request, NO_ITEMS and ALREADY_HANDLED for those meetings."""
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
            several = item["issue_candidates"]
            currents = [scope[i] for i in (several or [item["issue_id"]]) if i in scope]
            if not currents:
                blocked.append(blocked_line(None, item, OUT_OF_SCOPE, "issue_not_found"))
                continue
            befores = [{f: current[f] for f in ("title", "assignee", "status")} for current in currents]
            proposed = {f: item[f] for f in ("title", "status") if item[f] is not None}
            if item["assignee_said"] is not None:
                proposed["assignee"] = item["assignee"]
            to_pick = not proposed and state["kind"] == "request"
            pick = (item["field"] or "any") if to_pick else None
            same =all(before[f] == value for before in befores for f, value in proposed.items())
            if (not proposed and not to_pick) or (proposed and same):
                blocked.append(blocked_line(item["issue_id"], item, NOTHING_TO_CHANGE, "no_change"))
                continue
            if several is not None:
                choices = [IssueChoice(issue_id=current["issue_id"], before=Fields(**before),
                                       fields=Fields(**{**before, **proposed}))
                           for current, before in zip(currents, befores, strict=True)]
                items.append(CardItem(index=len(items), action="update", issue_id=None, version=None, before=None,
                                      fields=None, source=item["source"], pick=pick, issue_candidates=choices,
                                      **mapping))
                continue
            current, before = currents[0], befores[0]
            if item["issue_id"] in on_card:
                # Both lines would carry the same version, so the second write could only fail as 工單已被修改.
                blocked.append(blocked_line(item["issue_id"], item,
                                            f"與第 {on_card[item['issue_id']]} 筆是同一張工單", "duplicate"))
                continue
            on_card[item["issue_id"]] = len(items)
            items.append(CardItem(index=len(items), action="update", issue_id=item["issue_id"],
                                  version=current["version"], before=Fields(**before),
                                  fields=Fields(**{**before, **proposed}), source=item["source"],
                                  pick=pick, **mapping))
        proposal = Proposal(kind=state["kind"], items=items, blocked=[Blocked(**b) for b in blocked])
        if items:
            return {"proposal": proposal.model_dump(), "status": "open"}
        if state["kind"] == "request" and all(b["code"] == "issue_not_found" for b in blocked):
            return {"proposal": proposal.model_dump(), "status": "answered", "reply": which_issue(list(scope.values()))}
        if state["kind"] == "meeting" and not blocked:
            return {"proposal": proposal.model_dump(), "status": "answered", "reply": NO_ITEMS}
        if state["kind"] == "meeting" and all(b["code"] == "no_change" for b in blocked):
            return {"proposal": proposal.model_dump(), "status": "answered", "reply": ALREADY_HANDLED}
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
        Only the same submission resumes, and it finishes through the idempotency keys. Records replayed for the
        audit line: whether the first result was returned."""
        config = {"configurable": {"thread_id": thread_id}}
        with resume_lock(thread_id):
            values = self.graph.get_state(config).values
            audit.record(replayed=values["status"] != "open")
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
