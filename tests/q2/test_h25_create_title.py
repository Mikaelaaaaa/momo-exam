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
    assert spoken_title(title, source, USERS) == want


@pytest.mark.parametrize("title", ["活動頁效能壓測改給志豪做", "活動頁效能壓測 改給志豪做。", "活動頁效能壓測，改給志豪做"])
def test_h27_a_title_that_is_the_whole_sentence_of_a_roster_speaker_is_not_a_title(title):
    """The model read 「活動頁效能壓測改給志豪做」 (an issue not in the caller's list) as a create titled the sentence."""
    assert spoken_title(title, "林雅婷：活動頁效能壓測改給志豪做。", USERS) == ""


@pytest.mark.parametrize(("title", "source"), [
    ("倒數計時", "李美玲：活動頁要加倒數計時，我自己開一張來做。"),
    ("結帳頁加上發票載具欄位", "幫我開一張新單：結帳頁加上發票載具欄位"),
    ("整理退貨流程", "整理退貨流程"),
])
def test_h27_a_title_that_is_part_of_the_sentence_or_follows_no_roster_speaker_is_kept(title, source):
    """「幫我開一張新單：」 is not a person, so what follows it may be the title alone; so may a to-do line."""
    assert spoken_title(title, source, USERS) == title


def test_h27_a_whole_sentence_title_in_a_meeting_leaves_an_empty_create_not_a_reassignment(tmp_path):
    text = "林雅婷：活動頁效能壓測改給志豪做。"
    proposal = propose(tmp_path, "meeting", text, [{"action": "create", "title": "活動頁效能壓測改給志豪做",
                                                   "source": text}])

    [item] = proposal.items
    assert (item.action, item.fields.title) == ("create", "")


@pytest.mark.parametrize("kind", ["request", "meeting"])
def test_h32_a_create_the_model_left_unassigned_takes_the_one_person_its_sentence_names(tmp_path, kind):
    """「開一張「會員中心改版」給小明」 came back twice in three runs with no assignee though 小明 is on the roster."""
    text = "林雅婷：開一張「會員中心改版」給小明"
    proposal = propose(tmp_path, kind, text, [{"action": "create", "title": "會員中心改版", "source": text}])

    [item] = proposal.items
    assert (item.fields.assignee, item.assignee_said) == ("u1001", "小明")
    assert proposal.blocked == []


@pytest.mark.parametrize("text", ["林雅婷：開一張「會員中心改版」給美玲跟大文", "林雅婷：開一張「會員中心改版」",
                                  "林雅婷：開一張「會員中心改版」給阿凱"])
def test_h32_a_create_naming_no_one_or_several_people_stays_unassigned(tmp_path, text):
    proposal = propose(tmp_path, "meeting", text, [{"action": "create", "title": "會員中心改版", "source": text}])

    [item] = proposal.items
    assert (item.fields.assignee, item.assignee_said, item.assignee_candidates) == (None, None, None)
    assert proposal.blocked == []


def test_h32_the_sentences_speaker_is_not_a_person_it_names(tmp_path):
    text = "王小明：開一張「會員中心改版」"
    proposal = propose(tmp_path, "meeting", text, [{"action": "create", "title": "會員中心改版", "source": text}])

    [item] = proposal.items
    assert item.fields.assignee is None


def test_h32_an_update_the_model_left_unassigned_keeps_its_assignee(tmp_path):
    text = "林雅婷：訂單查詢頁分頁那張小明說做完了"
    proposal = propose(tmp_path, "meeting", text, [{"action": "update", "issue_ref": "訂單查詢頁分頁", "status": "done",
                                                   "source": text}])

    [item] = proposal.items
    assert (item.issue_id, item.fields.assignee, item.fields.status) == ("ISSUE-10", "u1004", "done")


@pytest.mark.parametrize(("kind", "text", "speaker"), [
    ("request", "幫我開一張「竄改測試」，我自己負責", "u1004"),
    ("meeting", "王小明：開一張「竄改測試」，我自己負責", "u1001"),
    ("request", "幫我開一張「竄改測試」給小明看，我自己負責", "u1004"),
])
@pytest.mark.parametrize("said", [None, "我自己"])
def test_h35_a_create_flagged_as_the_speakers_is_the_speakers_whoever_else_the_sentence_names(tmp_path, kind, text,
                                                                                             speaker, said):
    item = {"action": "create", "title": "竄改測試", "assignee_is_speaker": True, "source": text}
    proposal = propose(tmp_path, kind, text, [item if said is None else {**item, "assignee": said}])

    assert proposal.blocked == []
    [line] = proposal.items
    assert (line.fields.assignee, line.assignee_candidates) == (speaker, None)


def test_h25_the_title_is_judged_on_the_sentence_without_its_speaker():
    assert spoken_title("林雅婷", "林雅婷：要做訂單匯出 CSV", USERS) == ""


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
