"""H25: a create's title is words its own sentence says; a title the model made up is left for the user to fill."""
import sqlite3

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver

from q2.domain import load_users
from q2.graph import TaskManager, spoken_title
from q2.store import IssueStore

from q2_paths import SEED

USERS = load_users(SEED / "users.json")
ASKED = "幫我開一張「會員中心改版」給小明"


class FakeModel:
    def __init__(self, items):
        self.items = items

    def extract(self, text, issues):
        return [dict(i) for i in self.items]

    def parse_request(self, text, issues):
        return [dict(i) for i in self.items]


def propose(tmp_path, kind, text, items):
    store = IssueStore.from_fixture(tmp_path / "issues.db", SEED / "issues.json")
    checkpointer = SqliteSaver(sqlite3.connect(tmp_path / "checkpoints.db", check_same_thread=False))
    return TaskManager(FakeModel(items), store, USERS, checkpointer).propose("t1", "u1004", kind, text)


@pytest.mark.parametrize(("title", "source", "want"), [
    ("會員中心改版開發票機", ASKED, "會員中心改版"),
    ("會員中心改版", ASKED, "會員中心改版"),
    (None, ASKED, "會員中心改版"),
    ("首頁banner換檔", "幫我開一張「 首頁 banner 換檔 」", "首頁 banner 換檔"),
    ("B 頁", "林雅婷：開「A 頁」跟「B 頁」兩張", "B 頁"),
    ("C 頁", "林雅婷：開「A 頁」跟「B 頁」兩張", ""),
    ("訂單匯出 CSV", "林雅婷：要做訂單匯出CSV，給志豪", "訂單匯出 CSV"),
    ("訂單匯出功能開發", "林雅婷：要做訂單匯出 CSV，給志豪", ""),
    ("", "林雅婷：要做訂單匯出 CSV", ""),
    (None, "林雅婷：要做訂單匯出 CSV", None),
])
def test_h25_spoken_title_takes_only_words_the_sentence_says(title, source, want):
    assert spoken_title(title, source) == want


def test_h25_the_title_is_judged_on_the_sentence_without_its_speaker():
    assert spoken_title("林雅婷", "林雅婷：要做訂單匯出 CSV") == ""


def test_h25_a_made_up_title_with_a_quote_in_the_sentence_becomes_the_quote(tmp_path):
    proposal = propose(tmp_path, "request", ASKED, [{"action": "create", "title": "會員中心改版開發票機",
                                                     "assignee": "小明"}])

    [item] = proposal.items
    assert (item.action, item.fields.title, item.fields.assignee) == ("create", "會員中心改版", "u1001")


@pytest.mark.parametrize("kind", ["request", "meeting"])
def test_h25_a_made_up_title_without_a_quote_is_left_empty_for_the_user(tmp_path, kind):
    text = "林雅婷：要做訂單匯出 CSV，給志豪"
    proposal = propose(tmp_path, kind, text, [{"action": "create", "title": "訂單匯出功能開發", "assignee": "志豪",
                                              "source": text}])

    assert proposal.blocked == []
    [item] = proposal.items
    assert (item.action, item.issue_id, item.fields.title, item.fields.assignee) == ("create", None, "", "u1005")
