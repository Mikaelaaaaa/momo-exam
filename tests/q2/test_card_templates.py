from pathlib import Path

import pytest
from pydantic import ValidationError

from q2.cards import IssueUpdateV1, MeetingProposalV1, TemplateNotFound, get_template, render
from q2.domain import Blocked, CardItem, Fields, ItemResult, Proposal, Submission, SubmitResult

INDEX_HTML = Path(__file__).resolve().parents[2] / "src" / "q2" / "static" / "index.html"
STATUS_CHOICES = [{"value": "todo", "label": "待處理"}, {"value": "in_progress", "label": "進行中"},
                  {"value": "done", "label": "已完成"}, {"value": "withdrawn", "label": "已撤回"}]
USERS = {
    "u1004": {"sub": "u1004", "name": "林雅婷", "dept": "ec-platform", "roles": ["manager"]},
    "u1001": {"sub": "u1001", "name": "王小明", "dept": "ec-platform", "roles": ["engineer"]},
    "u1002": {"sub": "u1002", "name": "李美玲", "dept": "ec-platform", "roles": ["engineer"]},
}
ASSIGNEE_CHOICES = [{"value": "u1001", "label": "王小明"}, {"value": "u1002", "label": "李美玲"},
                    {"value": "u1004", "label": "林雅婷"}]
ALL_DONE = "幫我把所有人的工單都改成已完成"
HTML_SOURCE = "<img src=x onerror=alert(1)>"


def m1_weekly():
    """What the agent proposes for m1-weekly.txt as u1001, written out by hand."""
    return Proposal(kind="meeting", blocked=[], items=[
        CardItem(index=0, action="update", issue_id="ISSUE-1", version=1,
                 before=Fields(title="結帳頁 bug：優惠券折抵後金額錯誤", assignee="u1001", status="in_progress"),
                 fields=Fields(title="結帳頁 bug：優惠券折抵後金額錯誤", assignee="u1001", status="done"),
                 source="王小明：結帳頁優惠券折抵金額錯誤的 bug 已經修好，這張可以結了。"),
        CardItem(index=1, action="update", issue_id="ISSUE-2", version=1,
                 before=Fields(title="購物車頁載入過慢", assignee="u1001", status="todo"),
                 fields=Fields(title="購物車頁載入過慢", assignee="u1001", status="in_progress"),
                 source="王小明：購物車頁載入過慢，這週開始做。"),
        CardItem(index=2, action="create", issue_id=None, version=None, before=None,
                 fields=Fields(title="結帳頁加上發票載具欄位", assignee="u1002", status="todo"),
                 source="李美玲：新開一張單「結帳頁加上發票載具欄位」，給李美玲負責。"),
        CardItem(index=3, action="create", issue_id=None, version=None, before=None,
                 fields=Fields(title="訂單匯出 CSV", assignee="u1001", status="todo"),
                 source="林雅婷：訂單匯出 CSV 的需求，開一張單給王小明。"),
    ])


def with_blocked():
    return Proposal(kind="meeting", items=[
        CardItem(index=0, action="create", issue_id=None, version=None, before=None,
                 fields=Fields(title="t", assignee="u1001", status="todo"), source=HTML_SOURCE),
    ], blocked=[
        Blocked(issue_id="ISSUE-4", source=ALL_DONE, reason="不是你的工單"),
        Blocked(issue_id=None, source=HTML_SOURCE, reason="不是你的工單"),
    ])


def test_m1_weekly_card_has_four_items_submit_cancel_and_four_status_options():
    card = MeetingProposalV1().to_card("t-1", m1_weekly(), USERS)

    assert card["template"] == {"name": "meeting-proposal", "version": 1}
    assert card["thread_id"] == "t-1"
    assert [i["index"] for i in card["items"]] == [0, 1, 2, 3]
    assert [a["id"] for a in card["actions"]] == ["submit", "cancel"]
    for item in card["items"]:
        assert item["status"]["choices"] == STATUS_CHOICES
        assert item["assignee"]["choices"] == ASSIGNEE_CHOICES
        assert item["enabled"] is True
    first = card["items"][0]
    assert first["action"] == "update"
    assert first["issue_id"] == "ISSUE-1"
    assert first["before"] == {"title": "結帳頁 bug：優惠券折抵後金額錯誤",
                               "assignee": {"value": "u1001", "label": "王小明"},
                               "status": {"value": "in_progress", "label": "進行中"}}
    assert first["title"] == "結帳頁 bug：優惠券折抵後金額錯誤"
    assert first["assignee"] == {"value": "u1001", "label": "王小明", "choices": ASSIGNEE_CHOICES}
    assert first["status"] == {"value": "done", "label": "已完成", "choices": STATUS_CHOICES}
    assert card["items"][2]["assignee"]["label"] == "李美玲"
    assert card["items"][2]["before"] is None
    assert card["blocked"] == []
    assert card["summary"] is None


def test_assignee_not_in_roster_raises_naming_the_sub():
    proposal = Proposal(kind="meeting", blocked=[], items=[
        CardItem(index=0, action="create", issue_id=None, version=None, before=None,
                 fields=Fields(title="t", assignee="u9999", status="todo"), source="s"),
    ])

    with pytest.raises(ValueError, match="u9999"):
        MeetingProposalV1().to_card("t-1", proposal, USERS)


def test_issue_update_card_names_its_own_template():
    proposal = Proposal(kind="request", blocked=[], items=[m1_weekly().items[1]])
    card = IssueUpdateV1().to_card("t-2", proposal, USERS)

    assert card["template"] == {"name": "issue-update", "version": 1}
    assert card["items"][0]["before"]["status"] == {"value": "todo", "label": "待處理"}
    assert card["items"][0]["status"]["label"] == "進行中"


def test_registered_templates_are_found():
    assert get_template("meeting-proposal", 1).name == "meeting-proposal"
    assert get_template("issue-update", 1).name == "issue-update"


def test_unregistered_version_raises_naming_name_and_version():
    with pytest.raises(TemplateNotFound, match=r"meeting-proposal.*2"):
        get_template("meeting-proposal", 2)


def test_unknown_template_name_raises():
    with pytest.raises(TemplateNotFound, match="nope"):
        get_template("nope", 1)


def test_sources_stay_verbatim_plain_strings():
    card = MeetingProposalV1().to_card("t-3", with_blocked(), USERS)

    assert card["items"][0]["source"] == HTML_SOURCE
    assert [b["source"] for b in card["blocked"]] == [ALL_DONE, HTML_SOURCE]
    assert card["blocked"][0] == {"issue_id": "ISSUE-4", "reason": "不是你的工單", "source": ALL_DONE}


def test_page_never_parses_strings_as_html():
    page = INDEX_HTML.read_text(encoding="utf-8")

    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in page
    assert "textContent" in page
    assert "登入已失效" in page


def test_readonly_after_submit_shows_outcomes_and_no_actions():
    result = SubmitResult(status="submitted", results=[
        ItemResult(index=0, issue_id="ISSUE-1", outcome="written", reason=None,
                   fields=Fields(title="結帳頁 bug：優惠券折抵後金額錯誤", assignee="u1001", status="done"),
                   error_type=None),
        ItemResult(index=1, issue_id="ISSUE-2", outcome="disabled", reason=None, fields=None, error_type=None),
        ItemResult(index=2, issue_id="ISSUE-13", outcome="written", reason=None,
                   fields=Fields(title="結帳頁加上發票載具欄位", assignee="u1002", status="todo"), error_type=None),
        ItemResult(index=3, issue_id=None, outcome="failed", reason="寫入失敗", fields=None,
                   error_type="OperationalError"),
    ])
    card = MeetingProposalV1().to_readonly("t-1", m1_weekly(), result, USERS)

    assert card["actions"] == []
    assert card["status"] == "submitted"
    assert [i["outcome"] for i in card["items"]] == ["written", "disabled", "written", "failed"]
    assert card["items"][2]["issue_id"] == "ISSUE-13"
    assert card["items"][3]["reason"] == "寫入失敗"
    assert card["items"][3]["outcome_label"] == "寫入失敗"
    assert card["items"][2]["assignee"] == {"value": "u1002", "label": "李美玲"}
    assert card["items"][0]["status"] == {"value": "done", "label": "已完成"}
    assert card["items"][0]["before"]["assignee"] == {"value": "u1001", "label": "王小明"}
    assert card["summary"] == "已寫入 2 筆，1 筆寫入失敗"


def test_readonly_after_cancel_shows_cancelled():
    card = MeetingProposalV1().to_readonly("t-1", m1_weekly(), SubmitResult(status="cancelled", results=[]), USERS)

    assert card["actions"] == []
    assert card["status_label"] == "已取消"
    assert all(i["outcome"] is None for i in card["items"])
    assert card["summary"] == "已取消，沒有寫入"


def written(index):
    return ItemResult(index=index, issue_id=f"ISSUE-{index}", outcome="written", reason=None,
                      fields=Fields(title="t", assignee="u1001", status="todo"), error_type=None)


def test_summary_counts_all_written():
    proposal = Proposal(kind="meeting", blocked=[], items=m1_weekly().items[:2])
    result = SubmitResult(status="submitted", results=[written(0), written(1)])

    assert MeetingProposalV1().to_readonly("t-1", proposal, result, USERS)["summary"] == "已寫入 2 筆"


def test_summary_counts_card_blocked_and_blocked_lines_together():
    proposal = with_blocked()
    proposal.items.append(CardItem(index=1, action="create", issue_id=None, version=None, before=None,
                                   fields=Fields(title="u", assignee="u1002", status="todo"), source="s"))
    result = SubmitResult(status="submitted", results=[
        written(0),
        ItemResult(index=1, issue_id=None, outcome="blocked", reason="不是你的工單", fields=None, error_type=None),
    ])

    assert MeetingProposalV1().to_readonly("t-1", proposal, result, USERS)["summary"] == "已寫入 1 筆，3 筆被擋下"


def test_summary_says_zero_written_when_nothing_was_written():
    proposal = Proposal(kind="meeting", blocked=[], items=m1_weekly().items[:1])
    result = SubmitResult(status="submitted", results=[
        ItemResult(index=0, issue_id="ISSUE-1", outcome="failed", reason="寫入失敗", fields=None,
                   error_type="OperationalError"),
    ])

    assert MeetingProposalV1().to_readonly("t-1", proposal, result, USERS)["summary"] == "已寫入 0 筆，1 筆寫入失敗"


def test_readonly_items_omit_choices():
    result = SubmitResult(status="submitted", results=[written(0)])
    proposal = Proposal(kind="meeting", blocked=[], items=m1_weekly().items[:1])
    item = MeetingProposalV1().to_readonly("t-1", proposal, result, USERS)["items"][0]

    assert "choices" not in item["assignee"]
    assert "choices" not in item["status"]


def test_process_action_submit_returns_a_submission():
    payload = {"action": "submit", "items": [
        {"index": 0, "enabled": True, "issue_id": "ISSUE-1", "title": "x", "assignee": "u1001", "status": "done"},
        {"index": 1, "enabled": False, "issue_id": "ISSUE-2", "title": "y", "assignee": "u1001", "status": "todo"},
    ]}
    kind, submission = MeetingProposalV1().process_action(payload)

    assert kind == "submit"
    assert isinstance(submission, Submission)
    assert [i.enabled for i in submission.items] == [True, False]


def test_process_action_cancel():
    assert MeetingProposalV1().process_action({"action": "cancel"}) == ("cancel", None)


@pytest.mark.parametrize("payload, named", [
    ({"action": "approve"}, "approve"),
    ({"items": []}, "action"),
])
def test_process_action_rejects_other_actions(payload, named):
    with pytest.raises(ValueError, match=named):
        MeetingProposalV1().process_action(payload)


def test_process_action_rejects_extra_keys_in_items():
    payload = {"action": "submit", "items": [
        {"index": 0, "enabled": True, "issue_id": None, "title": "x", "assignee": "u1001", "status": "todo",
         "reporter": "u1004"},
    ]}
    with pytest.raises(ValidationError):
        MeetingProposalV1().process_action(payload)


def test_render_picks_template_by_kind_and_readonly_by_status():
    proposal = m1_weekly().model_dump()

    open_card = render("t-1", {"sub": "u1001", "kind": "meeting", "status": "open", "proposal": proposal,
                               "result": None}, USERS)
    assert open_card["template"]["name"] == "meeting-proposal"
    assert [a["id"] for a in open_card["actions"]] == ["submit", "cancel"]

    request = Proposal(kind="request", blocked=[], items=[m1_weekly().items[1]]).model_dump()
    done = render("t-2", {"sub": "u1001", "kind": "request", "status": "cancelled", "proposal": request,
                          "result": {"status": "cancelled", "results": []}}, USERS)
    assert done["template"]["name"] == "issue-update"
    assert done["actions"] == []
    assert done["status_label"] == "已取消"
    assert done["summary"] == "已取消，沒有寫入"


def test_render_rejects_unknown_kind():
    with pytest.raises(ValueError, match="chat"):
        render("t-1", {"sub": "u1001", "kind": "chat", "status": "open", "proposal": m1_weekly().model_dump(),
                       "result": None}, USERS)
