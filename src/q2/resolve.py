"""Server-side mapping of what a meeting said to the roster and the issue store: names to subs, wording to issues."""
import difflib
import re
from operator import itemgetter
from typing import NamedTuple

MATCH_THRESHOLD = 0.8
NAME_SEPARATORS = re.compile(r"[跟和與及、,，]")
THAT_ONE = re.compile(r"[那這]一?[張個]$")


class Match(NamedTuple):
    issue: dict
    method: str  # "picked", "id", "contains" or "similar"
    ratio: float | None  # None for "picked": the model chose the issue from the caller's list, nothing was scored


class Several(NamedTuple):
    """A reference contained in several titles, none equal to it: the user picks one of `issues`."""
    issues: list


def resolve_person(said, users):
    """Subs, sorted, whose full name or one of whose aliases equals `said` after strip(). `users` maps sub to
    {name, aliases, ...}."""
    said = said.strip()
    return sorted(sub for sub, user in users.items() if said == user["name"] or said in user["aliases"])


def said_names(said):
    """The names in an assignee `said` for several people (「美玲跟大文」), split on NAME_SEPARATORS and stripped,
    blanks dropped; one name gives a one-element list."""
    return [name.strip() for name in NAME_SEPARATORS.split(said) if name.strip()]


def said_people(said, users):
    """The names an assignee `said` stands for: `said` itself, stripped, when it is someone's name or alias on the
    roster (林和平 holds the separator 和), else said_names(said)."""
    return [said.strip()] if resolve_person(said, users) else said_names(said)


def said_subs(said, users):
    """The sorted subs of every name in said_people, each by resolve_person. [] when any name matches no one (or
    there is none)."""
    matches = [resolve_person(name, users) for name in said_people(said, users)]
    if not matches or [] in matches:
        return []
    return sorted({sub for subs in matches for sub in subs})


def people_named_in(text, users):
    """{sub: the longest of that user's name and aliases appearing in `text`} for every user on the roster `users`
    whose name or an alias appears in it; {} when none does. An alias two people share names both."""
    named = {}
    for sub, user in users.items():
        found = [said for said in [user["name"], *user["aliases"]] if said in text]
        if found:
            named[sub] = max(found, key=len)
    return named


def compact(text):
    return "".join(text.split())


def match_issue(ref, issues):
    """The issue among `issues` (the caller's, so no one else's issue is ever found) `ref` refers to, a Several, or
    None.

    1. `ref` (stripped) equals an issue_id: method "id", ratio 1.0.
    2. Otherwise, with whitespace and a trailing 那張／這張／那個／這個／那一張 (THAT_ONE, pointing words that are in no
       title) removed from `ref` and whitespace from the titles, `ref` contains a title or a title contains `ref`: method
       "contains", when exactly one title equals `ref` that issue, else when exactly one issue contains it that
       one, else Several of every containing issue in the order of `issues`.
    3. Otherwise the issue with the highest difflib ratio, if it reaches MATCH_THRESHOLD: "similar".
    Ratios are difflib.SequenceMatcher ratios of the whitespace-free strings; on a tie the first issue in `issues`
    wins. A blank `ref` refers to nothing."""
    for issue in issues:
        if issue["issue_id"] == ref.strip():
            return Match(issue, "id", 1.0)
    key = THAT_ONE.sub("", compact(ref))
    if not key:
        return None
    scored = []
    for issue in issues:
        title = compact(issue["title"])
        scored.append((difflib.SequenceMatcher(None, key, title).ratio(), key in title or title in key, issue))
    containing = [s for s in scored if s[1]]
    exact = [s for s in containing if compact(s[2]["title"]) == key]
    if len(exact) == 1:
        return Match(exact[0][2], "contains", exact[0][0])
    if len(containing) == 1:
        return Match(containing[0][2], "contains", containing[0][0])
    if containing:
        return Several([s[2] for s in containing])
    ratio, _, issue = max(scored, key=itemgetter(0), default=(0.0, False, None))
    return Match(issue, "similar", ratio) if ratio >= MATCH_THRESHOLD else None
