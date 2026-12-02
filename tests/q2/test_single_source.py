"""H12/H13: each rule and each text shown to the user has one source on the server; the page asks for it."""
from pathlib import Path
from typing import get_args

from q2 import cards, domain, graph, store, submit
from q2.api import MAX_CHAT_BYTES
from q2.cards import scope_choices
from q2.domain import NOTHING_TO_CHANGE, STATUS_LABELS, Status
from q2.passwords import LoginThrottle
from q2.tools import IssueTools

INDEX_HTML = Path(__file__).resolve().parents[2] / "src" / "q2" / "static" / "index.html"
INTRO_TEXTS = ["從會議紀錄找到", "項待辦", "這個修改沒辦法處理", "請補齊後送出", "要把這張工單改成", "要修改這張工單",
               "請確認", "沒有你可以寫入的待辦", domain.NO_ITEMS]
OTHERS_ISSUE = {"issue_id": "ISSUE-4", "title": "搜尋結果排序改版", "assignee": "u1003", "reporter": "u1004",
                "status": "todo", "version": 1}
OWN_ISSUE = {"issue_id": "ISSUE-1", "title": "結帳頁 bug", "assignee": "u1001", "reporter": "u1004",
             "status": "todo", "version": 1}


class FixedScope:
    """A store whose in_scope returns `issues` for every caller, whoever the issues' assignee and reporter are."""

    def __init__(self, issues):
        self.issues = issues

    def in_scope(self, sub):
        return self.issues


def test_config_returns_the_server_constants_without_a_login(client, app):
    r = client.get("/config")

    assert r.status_code == 200
    assert r.json() == {"status_labels": STATUS_LABELS, "max_upload_bytes": MAX_CHAT_BYTES,
                        "lock_minutes": app.state.throttle.lock_seconds // 60}


def test_the_lock_message_names_the_throttles_own_minutes(client, app):
    app.state.throttle = LoginThrottle(max_failures=1, lock_seconds=120)
    client.post("/login", json={"username": "u1001", "password": "nope"})

    r = client.post("/login", json={"username": "u1001", "password": "pw-u1001"})

    assert (r.status_code, r.json()) == (429, {"detail": "嘗試次數過多，請 2 分鐘後再試"})
    assert client.get("/config").json()["lock_minutes"] == 2


def test_status_values_and_labels_have_one_source():
    assert get_args(Status) == tuple(STATUS_LABELS)
    assert cards.STATUS_LABELS is STATUS_LABELS
    assert graph.STATUS_LABELS is STATUS_LABELS
    assert not hasattr(store, "STATUSES")
    assert cards.STATUS_CHOICES == [{"value": s, "label": label} for s, label in STATUS_LABELS.items()]


def test_nothing_to_change_is_one_text_from_domain():
    assert NOTHING_TO_CHANGE == "沒有變更"
    assert graph.NOTHING_TO_CHANGE is NOTHING_TO_CHANGE
    assert not hasattr(submit, "NOTHING_CHANGED")
    assert domain.BLOCKED_KINDS["no_change"][0] is NOTHING_TO_CHANGE


def test_h22_the_reply_for_an_issue_not_found_opens_with_the_cards_label():
    """H22 (blind P12): typing about someone else's issue and seeing it on a card say the same thing."""
    assert domain.WHICH_ISSUE.startswith(domain.BLOCKED_KINDS["issue_not_found"][0])
    assert graph.WHICH_ISSUE is domain.WHICH_ISSUE


def test_scope_choices_are_whatever_store_in_scope_returned():
    assert scope_choices(FixedScope([OTHERS_ISSUE]).in_scope("u1001")) == [
        {"value": "ISSUE-4", "label": "搜尋結果排序改版"}]
    assert scope_choices([]) == []


def test_can_update_follows_store_in_scope():
    assert IssueTools(FixedScope([OTHERS_ISSUE]), "u1001").can_update(OTHERS_ISSUE) is True
    assert IssueTools(FixedScope([]), "u1001").can_update(OWN_ISSUE) is False


def test_page_holds_no_copy_of_server_numbers_labels_or_card_intros():
    page = INDEX_HTML.read_text(encoding="utf-8")

    assert str(MAX_CHAT_BYTES) not in page
    assert "分鐘後再試" not in page
    assert "const STATUS" not in page
    assert [s for s in STATUS_LABELS if f"{s}:" in page] == []
    assert "封存" not in page
    assert [text for text in INTRO_TEXTS if text in page] == []
    assert "function intro" not in page
    assert "botMsg(card.message)" in page
    assert "config.status_labels[i.status]" in page
    assert "f.size > config.max_upload_bytes" in page
