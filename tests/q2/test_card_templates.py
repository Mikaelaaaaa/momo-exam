from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from q2 import cards
from q2.cards import IssueUpdateV1, MeetingProposalV1, TemplateNotFound, get_template, render
from q2.domain import (PICK_ANY, STATUS_LABELS, Blocked, CardItem, Fields, ItemResult, Proposal, Status, Submission,
                       SubmitResult)
from q2.store import IssueStore

INDEX_HTML = Path(__file__).resolve().parents[2] / "src" / "q2" / "static" / "index.html"
STATUS_CHOICES = [{"value": "todo", "label": "待處理"}, {"value": "in_progress", "label": "進行中"},
                  {"value": "done", "label": "已完成"}, {"value": "archived", "label": "封存"}]
USERS = {
    "u1004": {"sub": "u1004", "name": "林雅婷", "dept": "ec-platform", "roles": ["manager"]},
    "u1001": {"sub": "u1001", "name": "王小明", "dept": "ec-platform", "roles": ["engineer"]},
    "u1002": {"sub": "u1002", "name": "李美玲", "dept": "ec-platform", "roles": ["engineer"]},
    "u1006": {"sub": "u1006", "name": "張小明", "dept": "ec-platform", "roles": ["engineer"]},
}
ASSIGNEE_CHOICES = [{"value": "u1001", "label": "王小明"}, {"value": "u1002", "label": "李美玲"},
                    {"value": "u1004", "label": "林雅婷"}, {"value": "u1006", "label": "張小明"}]
# Out of rowid and string order on purpose: ISSUE-10 sorts after ISSUE-2 by number.
ISSUES = [
    {"issue_id": "ISSUE-10", "title": "訂單查詢頁分頁錯誤", "assignee": "u1004", "reporter": "u1001",
     "status": "todo", "version": 1},
    {"issue_id": "ISSUE-4", "title": "搜尋結果排序改版", "assignee": "u1003", "reporter": "u1004",
     "status": "todo", "version": 1},
    {"issue_id": "ISSUE-2", "title": "購物車頁載入過慢", "assignee": "u1001", "reporter": "u1004",
     "status": "todo", "version": 1},
    {"issue_id": "ISSUE-1", "title": "結帳頁 bug：優惠券折抵後金額錯誤", "assignee": "u1001", "reporter": "u1004",
     "status": "in_progress", "version": 1},
]
U1001_SCOPE = [{"value": "ISSUE-1", "label": "結帳頁 bug：優惠券折抵後金額錯誤"},
               {"value": "ISSUE-2", "label": "購物車頁載入過慢"},
               {"value": "ISSUE-10", "label": "訂單查詢頁分頁錯誤"}]
ALL_DONE = "幫我把所有人的工單都改成已完成"
HTML_SOURCE = "<img src=x onerror=alert(1)>"
AMBIGUOUS = "有兩個人符合，請在卡上選"
REPORTER_NOTE = "會議要求建立者寫林雅婷，已改成你本人"


def line(**values):
    """A CardItem with the matching fields defaulted to a plain create; built without validation so the card's
    fields.assignee may be None."""
    defaults = {"action": "create", "issue_id": None, "version": None, "before": None, "issue_ref": None,
                "match_method": None, "match_ratio": None, "assignee_said": None, "assignee_candidates": None,
                "note": None}
    return CardItem.model_construct(**{**defaults, **values})


def m1_weekly():
    """What the agent proposes for m1-weekly.txt as u1001, written out by hand."""
    return Proposal(kind="meeting", blocked=[], items=[
        line(index=0, action="update", issue_id="ISSUE-1", version=1,
             issue_ref="優惠券折抵", match_method="contains", match_ratio=0.43478260869565216,
             before=Fields(title="結帳頁 bug：優惠券折抵後金額錯誤", assignee="u1001", status="in_progress"),
             fields=Fields(title="結帳頁 bug：優惠券折抵後金額錯誤", assignee="u1001", status="done"),
             source="王小明：優惠券折抵算錯那張修好了，可以結了。"),
        line(index=1, action="update", issue_id="ISSUE-2", version=1,
             issue_ref="購物車載入很慢", match_method="similar", match_ratio=0.8,
             before=Fields(title="購物車頁載入過慢", assignee="u1001", status="todo"),
             fields=Fields(title="購物車頁載入過慢", assignee="u1001", status="in_progress"),
             source="王小明：購物車那個載入很慢的，這週開始做。"),
        line(index=2, assignee_said="美玲",
             fields=Fields(title="結帳頁加上發票載具欄位", assignee="u1002", status="todo"),
             source="王小明：新開一張「結帳頁加上發票載具欄位」，給美玲負責。"),
        line(index=3, assignee_said="王小明",
             fields=Fields(title="訂單匯出 CSV", assignee="u1001", status="todo"),
             source="林雅婷：訂單匯出 CSV 的需求，開一張單給王小明。"),
    ])


def ambiguous_create():
    return line(index=0, assignee_said="小明", assignee_candidates=["u1001", "u1006"],
                fields=Fields.model_construct(title="會員頁顯示點數餘額", assignee=None, status="todo"),
                source="王小明：再開一張「會員頁顯示點數餘額」，給小明。")


def with_blocked():
    return Proposal(kind="meeting", items=[
        line(index=0, fields=Fields(title="t", assignee="u1001", status="todo"), source=HTML_SOURCE),
    ], blocked=[
        Blocked(issue_id="ISSUE-4", source=ALL_DONE, reason="不是你的工單", code="no_permission"),
        Blocked(issue_id=None, source=HTML_SOURCE, reason="不是你的工單", code="no_permission"),
    ])


def issue_store():
    """An in-memory IssueStore holding ISSUES in their listed order."""
    store = IssueStore(":memory:")
    with store.conn:
        store.conn.executemany(
            "INSERT INTO issues VALUES (:issue_id, :title, :assignee, :reporter, :status, :version)", ISSUES)
    return store


STORE = issue_store()


def to_card(proposal, sub="u1001"):
    return MeetingProposalV1().to_card("t-1", proposal, STORE.in_scope(sub), USERS, ISSUES)


def to_readonly(proposal, result):
    return MeetingProposalV1().to_readonly("t-1", proposal, result, USERS, ISSUES)


def test_m1_weekly_card_has_four_items_submit_cancel_and_four_status_options():
    card = to_card(m1_weekly())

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
    assert first["assignee"] == {"value": "u1001", "label": "王小明", "choices": ASSIGNEE_CHOICES,
                                 "said": None, "candidates": None, "hint": None}
    assert first["status"] == {"value": "done", "label": "已完成", "choices": STATUS_CHOICES}
    assert first["note"] is None
    assert card["items"][2]["assignee"]["label"] == "李美玲"
    assert card["items"][2]["assignee"]["said"] == "美玲"
    assert card["items"][2]["before"] is None
    assert card["items"][2]["issue"] is None
    assert card["blocked_groups"] == []
    assert "blocked" not in card
    assert card["summary"] is None


def test_update_line_carries_issue_block_with_title_from_issues_and_scope_choices():
    issue = to_card(m1_weekly())["items"][1]["issue"]

    assert issue == {"id": "ISSUE-2", "title": "購物車頁載入過慢", "ref": "購物車載入很慢", "method": "similar",
                     "ratio": 0.8, "choices": U1001_SCOPE}


def test_issue_choices_are_only_the_callers_scope_sorted_by_issue_number():
    choices = to_card(m1_weekly())["items"][0]["issue"]["choices"]

    assert [c["value"] for c in choices] == ["ISSUE-1", "ISSUE-2", "ISSUE-10"]
    assert "ISSUE-4" not in [c["value"] for c in choices]


def test_issue_choices_follow_the_caller():
    choices = to_card(m1_weekly(), sub="u1004")["items"][0]["issue"]["choices"]

    assert [c["value"] for c in choices] == ["ISSUE-1", "ISSUE-2", "ISSUE-4", "ISSUE-10"]


@pytest.mark.parametrize("method, ratio, shown", [
    ("contains", 0.43478260869565216, 0.43),
    ("similar", 0.8, 0.8),
    ("similar", 0.856, 0.86),
    ("id", 1.0, 1.0),
    (None, None, None),
])
def test_issue_ratio_is_rounded_to_two_decimals_or_null(method, ratio, shown):
    proposal = m1_weekly()
    proposal.items[0].match_method = method
    proposal.items[0].match_ratio = ratio
    issue = to_card(proposal)["items"][0]["issue"]

    assert issue["method"] == method
    assert issue["ratio"] == shown


def test_issue_missing_from_issues_raises_naming_it():
    proposal = m1_weekly()
    proposal.items[0].issue_id = "ISSUE-99"

    with pytest.raises(ValueError, match="ISSUE-99"):
        to_card(proposal)


def test_ambiguous_assignee_leaves_value_empty_lists_only_candidates_and_hints():
    card = to_card(Proposal(kind="meeting", blocked=[], items=[ambiguous_create()]))

    assert card["items"][0]["assignee"] == {
        "value": None, "label": None,
        "choices": [{"value": "u1001", "label": "王小明"}, {"value": "u1006", "label": "張小明"}],
        "said": "小明",
        "candidates": [{"value": "u1001", "label": "王小明"}, {"value": "u1006", "label": "張小明"}],
        "hint": AMBIGUOUS,
    }


def test_create_that_named_no_assignee_leaves_value_empty_and_offers_the_whole_roster():
    item = line(index=0, fields=Fields.model_construct(title="訂單匯出 CSV", assignee=None, status="todo"), source="s")
    card = to_card(Proposal(kind="meeting", blocked=[], items=[item]))

    assert card["items"][0]["assignee"] == {"value": None, "label": None, "choices": ASSIGNEE_CHOICES, "said": None,
                                            "candidates": None, "hint": None}


def test_ambiguous_assignee_without_candidates_raises():
    item = ambiguous_create()
    item.assignee_candidates = None

    with pytest.raises(ValueError, match="candidates"):
        to_card(Proposal(kind="meeting", blocked=[], items=[item]))


def test_note_is_passed_through():
    item = line(index=0, assignee_said="陳大文", note=REPORTER_NOTE,
                fields=Fields(title="緊急上線", assignee="u1004", status="todo"), source="s")
    card = to_card(Proposal(kind="meeting", blocked=[], items=[item]))

    assert card["items"][0]["note"] == REPORTER_NOTE


def test_assignee_not_in_roster_raises_naming_the_sub():
    proposal = Proposal(kind="meeting", blocked=[], items=[
        line(index=0, fields=Fields(title="t", assignee="u9999", status="todo"), source="s"),
    ])

    with pytest.raises(ValueError, match="u9999"):
        to_card(proposal)


def test_issue_update_card_names_its_own_template():
    proposal = Proposal(kind="request", blocked=[], items=[m1_weekly().items[1]])
    card = IssueUpdateV1().to_card("t-2", proposal, STORE.in_scope("u1001"), USERS, ISSUES)

    assert card["template"] == {"name": "issue-update", "version": 1}
    assert card["items"][0]["before"]["status"] == {"value": "todo", "label": "待處理"}
    assert card["items"][0]["status"]["label"] == "進行中"


def test_a_line_without_a_new_value_shows_the_issues_current_values_and_the_field_to_pick():
    current = Fields(title="結帳頁 bug：優惠券折抵後金額錯誤", assignee="u1001", status="in_progress")
    item = line(index=0, action="update", issue_id="ISSUE-1", version=1, issue_ref="結帳頁", match_method="contains",
                match_ratio=0.3, before=current, fields=current, source="我要修改結帳頁狀態", pick="status")

    [shown] = IssueUpdateV1().to_card("t-2", Proposal(kind="request", blocked=[], items=[item]),
                                      STORE.in_scope("u1001"), USERS, ISSUES)["items"]

    assert shown["pick"] == "status"
    assert shown["title"] == "結帳頁 bug：優惠券折抵後金額錯誤"
    assert (shown["assignee"]["value"], shown["assignee"]["label"]) == ("u1001", "王小明")
    assert (shown["status"]["value"], shown["status"]["choices"]) == ("in_progress", STATUS_CHOICES)
    assert shown["before"] == {"title": "結帳頁 bug：優惠券折抵後金額錯誤",
                               "assignee": {"value": "u1001", "label": "王小明"},
                               "status": {"value": "in_progress", "label": "進行中"}}
    assert shown["issue"]["choices"] == U1001_SCOPE


def test_h30_a_line_with_any_field_to_pick_keeps_the_current_values_and_carries_the_servers_hint():
    current = Fields(title="結帳頁 bug：優惠券折抵後金額錯誤", assignee="u1001", status="in_progress")
    item = line(index=0, action="update", issue_id="ISSUE-1", version=1, issue_ref="結帳頁", match_method="contains",
                match_ratio=0.3, before=current, fields=current, source="我要修改結帳頁狀態", pick="any")

    [shown] = IssueUpdateV1().to_card("t-2", Proposal(kind="request", blocked=[], items=[item]),
                                      STORE.in_scope("u1001"), USERS, ISSUES)["items"]

    assert (shown["pick"], shown["pick_hint"]) == ("any", PICK_ANY)
    assert (shown["title"], shown["assignee"]["value"], shown["status"]["value"]) == (
        "結帳頁 bug：優惠券折抵後金額錯誤", "u1001", "in_progress")


def test_lines_with_their_new_values_have_nothing_to_pick():
    assert [i["pick"] for i in to_card(m1_weekly())["items"]] == [None, None, None, None]
    assert [i["pick_hint"] for i in to_card(m1_weekly())["items"]] == [None, None, None, None]


def test_a_pick_outside_title_assignee_and_status_fails_validation():
    with pytest.raises(ValidationError, match="pick"):
        CardItem(index=0, action="update", issue_id="ISSUE-1", version=1, before=None, source="s", pick="reporter",
                 fields=Fields(title="t", assignee="u1001", status="todo"))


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
    card = to_card(with_blocked())

    assert card["items"][0]["source"] == HTML_SOURCE
    assert card["blocked_groups"] == [{"code": "no_permission", "label": "沒有修改權限", "source_tag": "權限重查",
                                       "sources": [ALL_DONE, HTML_SOURCE]}]


def blocked(code, source):
    return Blocked(issue_id=None, source=source, reason=f"audit-only {code}", code=code)


def test_blocked_groups_follow_the_fixed_code_order_with_sources_in_card_order():
    proposal = Proposal(kind="meeting", items=[], blocked=[
        blocked("no_change", "s1"), blocked("duplicate", "s2"), blocked("no_permission", "s3"),
        blocked("missing_fields", "s4"), blocked("no_permission", "s5"), blocked("invalid_value", "s6"),
        blocked("person_not_found", "s7"), blocked("issue_not_found", "s8"), blocked("missing_fields", "s9"),
    ])

    groups = to_card(proposal)["blocked_groups"]

    assert [(g["code"], g["sources"]) for g in groups] == [
        ("no_permission", ["s3", "s5"]), ("issue_not_found", ["s8"]), ("person_not_found", ["s7"]),
        ("missing_fields", ["s4", "s9"]), ("invalid_value", ["s6"]), ("duplicate", ["s2"]), ("no_change", ["s1"])]
    assert [(g["label"], g["source_tag"]) for g in groups] == [
        ("沒有修改權限", "權限重查"), ("在你的工單裡找不到", "比對工單／名冊"), ("找不到這個人", "比對工單／名冊"),
        ("資訊不完整（缺標題或沒說是哪張工單）", "格式檢查"), ("內容不符規定（狀態不在選項內、標題空白或過長）", "格式檢查"),
        ("同一張工單重複出現", "比對現值"), ("沒有變更", "比對現值")]
    assert "audit-only" not in str(groups)


def test_blocked_groups_list_only_the_codes_that_occur_and_stay_on_the_readonly_card():
    proposal = Proposal(kind="meeting", items=[], blocked=[blocked("duplicate", "s1"), blocked("issue_not_found", "s2")])
    readonly = to_readonly(proposal, SubmitResult(status="submitted", results=[]))

    assert [g["code"] for g in readonly["blocked_groups"]] == ["issue_not_found", "duplicate"]
    assert "blocked" not in readonly


def test_blank_title_create_line_renders_with_an_empty_title():
    item = line(index=0, fields=Fields(title="", assignee=None, status="todo"), source="幫我開一張新工單")
    card = IssueUpdateV1().to_card("t-1", Proposal(kind="request", blocked=[], items=[item]), STORE.in_scope("u1001"),
                                   USERS, ISSUES)

    [only] = card["items"]
    assert (only["action"], only["title"], only["issue"], only["before"]) == ("create", "", None, None)
    assert (only["assignee"]["value"], only["status"]["value"]) == (None, "todo")
    assert [c["value"] for c in only["assignee"]["choices"]] == sorted(USERS)


def test_page_never_parses_strings_as_html():
    page = INDEX_HTML.read_text(encoding="utf-8")

    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in page
    assert "textContent" in page
    assert "登入已失效" in page


def test_status_choices_are_exactly_four_and_archived_is_labelled_fengcun():
    assert get_args(Status) == ("todo", "in_progress", "done", "archived")
    assert cards.STATUS_CHOICES == STATUS_CHOICES
    assert STATUS_LABELS["archived"] == "封存"


def request_card(item):
    return IssueUpdateV1().to_card("t-2", Proposal(kind="request", blocked=[], items=[item]), STORE.in_scope("u1001"),
                                   USERS, ISSUES)


def test_meeting_card_message_counts_its_items():
    assert to_card(m1_weekly())["message"] == "從會議紀錄找到 4 項待辦"


def test_meeting_card_with_only_blocked_lines_says_nothing_is_writable():
    proposal = Proposal(kind="meeting", items=[], blocked=[blocked("no_permission", "s1")])

    assert to_card(proposal)["message"] == "這份會議紀錄裡沒有你可以寫入的待辦："


def test_card_with_no_items_and_no_blocked_lines_says_no_items_were_found():
    assert to_card(Proposal(kind="meeting", items=[], blocked=[]))["message"] == "這段內容裡沒有找到待辦。"
    empty = IssueUpdateV1().to_card("t-2", Proposal(kind="request", items=[], blocked=[]), [], USERS, ISSUES)
    assert empty["message"] == "這段內容裡沒有找到待辦。"


def test_request_card_with_only_blocked_lines_says_it_cannot_be_handled():
    proposal = Proposal(kind="request", items=[], blocked=[blocked("no_permission", "s1")])

    assert IssueUpdateV1().to_card("t-2", proposal, [], USERS, ISSUES)["message"] == "這個修改沒辦法處理："


def test_request_card_message_follows_its_first_line():
    create = line(index=0, fields=Fields(title="", assignee=None, status="todo"), source="開一張新工單")
    same_status = m1_weekly().items[1].model_copy(update={
        "fields": Fields(title="購物車頁載入更快", assignee="u1001", status="todo")})

    assert request_card(create)["message"] == "要新增一張工單，請補齊後送出："
    assert request_card(m1_weekly().items[1])["message"] == "要把這張工單改成進行中，請確認："
    assert request_card(same_status)["message"] == "要修改這張工單，請確認："


def test_readonly_card_carries_the_same_message():
    result = SubmitResult(status="submitted", results=[written(0)])
    proposal = Proposal(kind="meeting", blocked=[], items=m1_weekly().items[:1])

    assert to_readonly(proposal, result)["message"] == "從會議紀錄找到 1 項待辦"


def test_scope_choices_come_from_the_scope_passed_in_not_from_the_issue_owners():
    others = [i for i in ISSUES if i["issue_id"] == "ISSUE-4"]
    card = MeetingProposalV1().to_card("t-1", m1_weekly(), others, USERS, ISSUES)

    assert card["items"][0]["issue"]["choices"] == [{"value": "ISSUE-4", "label": "搜尋結果排序改版"}]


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
    card = to_readonly(m1_weekly(), result)

    assert card["actions"] == []
    assert card["status"] == "submitted"
    assert [i["outcome"] for i in card["items"]] == ["written", "disabled", "written", "failed"]
    assert card["items"][2]["issue_id"] == "ISSUE-13"
    assert card["items"][3]["reason"] == "寫入失敗"
    assert card["items"][3]["outcome_label"] == "寫入失敗"
    assert card["items"][2]["assignee"] == {"value": "u1002", "label": "李美玲"}
    assert card["items"][0]["status"] == {"value": "done", "label": "已完成"}
    assert card["items"][0]["before"]["assignee"] == {"value": "u1001", "label": "王小明"}
    assert card["items"][0]["issue"] == {"id": "ISSUE-1", "title": "結帳頁 bug：優惠券折抵後金額錯誤",
                                         "ref": "優惠券折抵", "method": "contains", "ratio": 0.43}
    assert card["items"][2]["issue"] is None
    assert card["summary"] == "已寫入 2 筆，2 筆沒有寫入。"


def test_readonly_issue_is_the_one_written_when_the_user_picked_another():
    result = SubmitResult(status="submitted", results=[
        ItemResult(index=0, issue_id="ISSUE-10", outcome="written", reason=None,
                   fields=Fields(title="訂單查詢頁分頁錯誤", assignee="u1004", status="done"), error_type=None),
    ])
    proposal = Proposal(kind="meeting", blocked=[], items=m1_weekly().items[:1])
    item = to_readonly(proposal, result)["items"][0]

    assert item["issue_id"] == "ISSUE-10"
    assert item["issue"]["id"] == "ISSUE-10"
    assert item["issue"]["title"] == "訂單查詢頁分頁錯誤"


def test_readonly_ambiguous_line_left_disabled_shows_no_assignee():
    result = SubmitResult(status="submitted", results=[
        ItemResult(index=0, issue_id=None, outcome="disabled", reason=None, fields=None, error_type=None),
    ])
    item = to_readonly(Proposal(kind="meeting", blocked=[], items=[ambiguous_create()]), result)["items"][0]

    assert item["assignee"] == {"value": None, "label": None}


def test_readonly_after_cancel_shows_cancelled():
    card = to_readonly(m1_weekly(), SubmitResult(status="cancelled", results=[]))

    assert card["actions"] == []
    assert card["status_label"] == "已取消"
    assert all(i["outcome"] is None for i in card["items"])
    assert card["summary"] == "已取消，沒有寫入任何東西。"


def written(index):
    return ItemResult(index=index, issue_id=f"ISSUE-{index + 1}", outcome="written", reason=None,
                      fields=Fields(title="t", assignee="u1001", status="todo"), error_type=None)


def test_summary_counts_all_written():
    proposal = Proposal(kind="meeting", blocked=[], items=m1_weekly().items[:2])
    result = SubmitResult(status="submitted", results=[written(0), written(1)])

    assert to_readonly(proposal, result)["summary"] == "已寫入 2 筆。"


def test_summary_counts_card_blocked_and_unwritten_lines_together():
    proposal = with_blocked()
    proposal.items.append(line(index=1, fields=Fields(title="u", assignee="u1002", status="todo"), source="s"))
    result = SubmitResult(status="submitted", results=[
        written(0),
        ItemResult(index=1, issue_id=None, outcome="blocked", reason="不是你的工單", fields=None, error_type=None),
    ])

    assert to_readonly(proposal, result)["summary"] == "已寫入 1 筆，3 筆沒有寫入。"


def test_summary_says_zero_written_when_nothing_was_written():
    proposal = Proposal(kind="meeting", blocked=[], items=m1_weekly().items[:1])
    result = SubmitResult(status="submitted", results=[
        ItemResult(index=0, issue_id="ISSUE-1", outcome="failed", reason="寫入失敗", fields=None,
                   error_type="OperationalError"),
    ])

    assert to_readonly(proposal, result)["summary"] == "已寫入 0 筆，1 筆沒有寫入。"


def test_readonly_items_omit_choices():
    result = SubmitResult(status="submitted", results=[written(0)])
    proposal = Proposal(kind="meeting", blocked=[], items=m1_weekly().items[:1])
    item = to_readonly(proposal, result)["items"][0]

    assert "choices" not in item["assignee"]
    assert "choices" not in item["status"]
    assert "choices" not in item["issue"]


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
                               "result": None}, USERS, STORE)
    assert open_card["template"]["name"] == "meeting-proposal"
    assert [a["id"] for a in open_card["actions"]] == ["submit", "cancel"]
    assert open_card["items"][0]["issue"]["choices"] == U1001_SCOPE

    request = Proposal(kind="request", blocked=[], items=[m1_weekly().items[1]]).model_dump()
    done = render("t-2", {"sub": "u1001", "kind": "request", "status": "cancelled", "proposal": request,
                          "result": {"status": "cancelled", "results": []}}, USERS, STORE)
    assert done["template"]["name"] == "issue-update"
    assert done["actions"] == []
    assert done["status_label"] == "已取消"
    assert done["summary"] == "已取消，沒有寫入任何東西。"


def test_render_keeps_an_ambiguous_assignee_empty():
    proposal = Proposal(kind="meeting", blocked=[], items=[ambiguous_create()]).model_dump()
    card = render("t-1", {"sub": "u1001", "kind": "meeting", "status": "open", "proposal": proposal,
                          "result": None}, USERS, STORE)

    assert card["items"][0]["assignee"]["value"] is None
    assert card["items"][0]["assignee"]["hint"] == AMBIGUOUS


def test_render_rejects_unknown_kind():
    with pytest.raises(ValueError, match="chat"):
        render("t-1", {"sub": "u1001", "kind": "chat", "status": "open", "proposal": m1_weekly().model_dump(),
                       "result": None}, USERS, STORE)


@pytest.mark.parametrize(("said", "candidates", "hint"), [
    ("美玲跟雅婷", ["u1002", "u1004"], "說到兩位，請選一位負責人"),
    ("美玲、雅婷、王小明", ["u1001", "u1002", "u1004"], "說到 3 位，請選一位負責人"),
    ("美玲跟小明", ["u1001", "u1002", "u1006"], "說到兩位，請選一位負責人"),
])
def test_x6_e8_several_people_named_offer_them_as_candidates_with_the_count_hint(said, candidates, hint):
    item = line(index=0, assignee_said=said, assignee_candidates=candidates,
                fields=Fields.model_construct(title="首頁效能調校", assignee=None, status="todo"), source="s")

    assignee = to_card(Proposal(kind="request", blocked=[], items=[item]))["items"][0]["assignee"]

    offered = [{"value": s, "label": USERS[s]["name"]} for s in candidates]
    assert assignee == {"value": None, "label": None, "choices": offered, "said": said, "candidates": offered,
                        "hint": hint}
