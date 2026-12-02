"""Server-side mapping of what a meeting said to the roster and the issue store: names to subs, wording to issues."""
import difflib
import re
from operator import itemgetter
from typing import NamedTuple

MATCH_THRESHOLD = 0.8
FIRST_PERSON = ("我", "自己", "我來", "我負責", "我接手")
# 「幫我」 asks someone else to act for the speaker, so it never makes the speaker the one doing it.
FOR_ME = "幫我"
NAME_SEPARATORS = re.compile(r"[跟和與及、,，]")


class Match(NamedTuple):
    issue: dict
    method: str  # "picked", "id", "contains" or "similar"
    ratio: float | None  # None for "picked": the model chose the issue from the caller's list, nothing was scored


def resolve_person(said, users):
    """Subs, sorted, whose full name or given name (the name without its first character, the family name) equals
    `said` after strip(). `users` maps sub to {name, ...}."""
    said = said.strip()
    return sorted(sub for sub, user in users.items() if said in (user["name"], user["name"][1:]))


def is_first_person(said):
    """True when `said`, stripped, is one of FIRST_PERSON."""
    return said.strip() in FIRST_PERSON


def says_first_person(words):
    """True when `words` contains a FIRST_PERSON word outside 「幫我」."""
    rest = words.replace(FOR_ME, "")
    return any(word in rest for word in FIRST_PERSON)


def said_names(said):
    """The names in an assignee `said` for several people (「美玲跟大文」), split on NAME_SEPARATORS and stripped,
    blanks dropped; one name gives a one-element list."""
    return [name.strip() for name in NAME_SEPARATORS.split(said) if name.strip()]


def said_subs(said, me, users):
    """The sorted subs an assignee `said` names: each of said_names is a FIRST_PERSON word, which is `me`, or a name
    for resolve_person. [] when any name matches no one (or there is none). None when a name is first person and
    `me` is None, since who that is is unknown."""
    names = said_names(said)
    if me is None and any(is_first_person(name) for name in names):
        return None
    matches = [[me] if is_first_person(name) else resolve_person(name, users) for name in names]
    if not matches or [] in matches:
        return []
    return sorted({sub for subs in matches for sub in subs})


def compact(text):
    return "".join(text.split())


def match_issue(ref, issues, scope_ids):
    """The issue `ref` refers to, or None.

    1. `ref` (stripped) equals an issue_id: method "id", ratio 1.0.
    2. Otherwise, with whitespace removed from both, `ref` contains a title or a title contains `ref`: method
       "contains", the containing issue with the highest difflib ratio.
    3. Otherwise the issue with the highest difflib ratio over all issues, if it reaches MATCH_THRESHOLD: "similar".
    Ratios are difflib.SequenceMatcher ratios of the whitespace-free strings; on a tie the issue in `scope_ids`
    wins. A blank `ref` refers to nothing."""
    for issue in issues:
        if issue["issue_id"] == ref.strip():
            return Match(issue, "id", 1.0)
    key = compact(ref)
    if not key:
        return None
    scored = []
    for issue in issues:
        title = compact(issue["title"])
        scored.append((difflib.SequenceMatcher(None, key, title).ratio(), issue["issue_id"] in scope_ids,
                       key in title or title in key, issue))
    containing = [s for s in scored if s[2]]
    if containing:
        ratio, _, _, issue = max(containing, key=itemgetter(0, 1))
        return Match(issue, "contains", ratio)
    ratio, _, _, issue = max(scored, key=itemgetter(0, 1), default=(0.0, False, False, None))
    return Match(issue, "similar", ratio) if ratio >= MATCH_THRESHOLD else None
