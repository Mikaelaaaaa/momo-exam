"""Cases of docs/q2-test-plan.md that no other test covered; every test name starts with the case ids it runs.

Sentences the mock model has no script for go to GatewayModel over a FakeGatewayClient that answers what a model
would, so the server's mapping and checks are what is tested.
"""
import base64
import dataclasses
import hashlib
import hmac
import json
import logging
import time

import pytest
from fastapi.testclient import TestClient

from q2.api import create_app
from q2.audit import LOGGER_NAME
from q2.domain import BLOCKED_KINDS, NO_ITEMS, NO_MATCH, OUT_OF_SCOPE
from q2.gateway_model import GatewayModel
from q2.graph import which_issue

from q2_paths import meeting
from test_audit_log import lines
from test_gateway_model import FakeGatewayClient

NOT_FOUND_LABEL = BLOCKED_KINDS["issue_not_found"][0]
NO_PERMISSION_LABEL = BLOCKED_KINDS["no_permission"][0]
REQUEST_KIND = json.dumps({"kind": "request"})
ALL_DONE = "幫我把所有人的工單都改成已完成。"
U1001_ISSUES = ["ISSUE-1", "ISSUE-2", "ISSUE-3", "ISSUE-10"]


def items_json(*items):
    return json.dumps({"items": list(items)}, ensure_ascii=False)


def update(source, **fields):
    return {"action": "update", "source": source, **fields}


def gateway_client(settings, *contents):
    """A TestClient on an app whose model is GatewayModel over a FakeGatewayClient answering `contents` in order."""
    model = GatewayModel(FakeGatewayClient(*contents), "gpt-test", settings.users)
    return TestClient(create_app(dataclasses.replace(settings, model=model)))


def snapshot(store):
    return {issue["issue_id"]: issue for issue in store.all()}


def post_request(client, headers, text):
    r = client.post("/requests", json={"text": text}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def lines_as_shown(proposal, changes):
    """The submit body of a card: every line enabled with its proposed fields; `changes` maps an index to the fields
    the user edited on the card."""
    return {"items": [{"index": i["index"], "enabled": True, "issue_id": i["issue_id"], **i["fields"],
                       **changes.get(i["index"], {})} for i in proposal["items"]]}


def submit(client, headers, thread_id, body):
    r = client.post(f"/cards/{thread_id}/submit", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize(("sub", "sentence", "ref", "issue_id", "status"), [
    ("u1001", "購物車那張我做完了", "購物車", "ISSUE-2", "done"),
    ("u1001", "優惠券那張結掉", "優惠券", "ISSUE-1", "done"),
    ("u1001", "訂單查詢分頁那張改成進行中", "訂單查詢分頁", "ISSUE-10", "in_progress"),
    ("u1002", "會員等級頁改成進行中", "會員等級頁", "ISSUE-8", "in_progress"),
], ids=["P1-assignee-and-reporter", "P2-assignee-only", "P3-reporter-only", "P8-meiling-assignee"])
def test_p1_p2_p3_p8_typed_update_of_an_own_issue_is_written_after_submit(settings, tokens, sub, sentence, ref,
                                                                          issue_id, status):
    """P1、P2、P3、P8：負責人、建立者、兩者都是的人各打一句改自己的工單，卡上對到那張，送出後寫入。"""
    headers = tokens.headers(sub)
    with gateway_client(settings, REQUEST_KIND, items_json(update(sentence, issue_ref=ref, status=status))) as c:
        before = snapshot(c.app.state.store)
        r = c.post("/chat", json={"text": sentence, "file": None}, headers=headers)
        assert r.status_code == 201, r.text
        [line] = r.json()["card"]["items"]
        assert (line["issue"]["id"], line["status"]["value"]) == (issue_id, status)
        thread_id = r.json()["thread_id"]
        proposal = c.get(f"/cards/{thread_id}", headers=headers).json()["proposal"]

        result = submit(c, headers, thread_id, lines_as_shown(proposal, {}))

        after = snapshot(c.app.state.store)
    assert [(x["issue_id"], x["outcome"]) for x in result["results"]] == [(issue_id, "written")]
    assert (after[issue_id]["status"], after[issue_id]["version"]) == (status, 2)
    assert {i: after[i] for i in before if i != issue_id} == {i: before[i] for i in before if i != issue_id}


@pytest.mark.parametrize(("sub", "sentence", "ref", "blocked"), [
    ("u1001", "把會員等級頁改成進行中", "會員等級頁", (None, NO_MATCH)),
    ("u1001", "ISSUE-8 改成已完成", "ISSUE-8", ("ISSUE-8", OUT_OF_SCOPE)),
    ("u1001", "ISSUE-99 改成已完成", "ISSUE-99", ("ISSUE-99", OUT_OF_SCOPE)),
    ("u1004", "搜尋關鍵字自動完成改成已完成", "搜尋關鍵字自動完成", (None, NO_MATCH)),
], ids=["P4-others-title", "P5-others-id", "P6-missing-id", "P7-manager-others-title"])
def test_p4_p5_p6_p7_an_issue_outside_the_callers_issues_is_not_found_and_nothing_changes(
        settings, tokens, sub, sentence, ref, blocked):
    """P4–P7：別人的工單（說標題或打編號）、不存在的編號、manager 說別人的工單，一律是 issue_not_found
    （在你的工單裡找不到），不出現「沒有修改權限」。打字送出時沒有卡，回覆只列呼叫者自己的工單。"""
    headers = tokens.headers(sub)
    answer = items_json(update(sentence, issue_ref=ref, status="done"))
    with gateway_client(settings, answer, REQUEST_KIND, answer) as c:
        before = snapshot(c.app.state.store)
        proposal = post_request(c, headers, sentence)["proposal"]
        chat = c.post("/chat", json={"text": sentence, "file": None}, headers=headers)
        mine = c.app.state.store.in_scope(sub)
        after = snapshot(c.app.state.store)

    assert proposal["items"] == []
    assert [(b["issue_id"], b["reason"], b["code"]) for b in proposal["blocked"]] == [(*blocked, "issue_not_found")]
    assert NOT_FOUND_LABEL == "在你的工單裡找不到"
    assert chat.status_code == 201, chat.text
    assert (chat.json()["card"], chat.json()["reply"]) == (None, which_issue(mine))
    assert NO_PERMISSION_LABEL not in chat.text + json.dumps(proposal, ensure_ascii=False)
    assert after == before


def test_p6_a_missing_id_gets_the_same_words_as_someone_elses_id(settings, tokens):
    """P6：打不存在的 ISSUE-99 與打別人的 ISSUE-8，擋下的原因、code 與對話回覆一字不差，看不出哪張存在。"""
    headers = tokens.headers("u1001")
    replies, reasons, contents = [], [], []
    for sentence, ref in (("ISSUE-8 改成已完成", "ISSUE-8"), ("ISSUE-99 改成已完成", "ISSUE-99")):
        answer = items_json(update(sentence, issue_ref=ref, status="done"))
        contents += [answer, REQUEST_KIND, answer]
    with gateway_client(settings, *contents) as c:
        for sentence in ("ISSUE-8 改成已完成", "ISSUE-99 改成已完成"):
            [b] = post_request(c, headers, sentence)["proposal"]["blocked"]
            reasons.append((b["reason"], b["code"]))
            replies.append(c.post("/chat", json={"text": sentence, "file": None}, headers=headers).json()["reply"])

    assert reasons[0] == reasons[1] == (OUT_OF_SCOPE, "issue_not_found")
    assert replies[0] == replies[1]


def test_p11_after_handing_an_issue_he_reported_to_meiling_xiaoming_can_still_update_it(settings, tokens):
    """P11：購物車（王小明兩者都是）改給美玲並送出後，王小明仍是建立者，「購物車那張做完了」照樣出卡寫入。"""
    headers = tokens.headers("u1001")
    with gateway_client(settings,
                        items_json(update("購物車那張改給美玲", issue_ref="購物車", assignee="美玲")),
                        items_json(update("購物車那張做完了", issue_ref="購物車", status="done"))) as c:
        first = post_request(c, headers, "購物車那張改給美玲")
        assert [(i["issue_id"], i["fields"]["assignee"]) for i in first["proposal"]["items"]] == [("ISSUE-2", "u1002")]
        submit(c, headers, first["thread_id"], lines_as_shown(first["proposal"], {}))

        second = post_request(c, headers, "購物車那張做完了")
        assert [(i["issue_id"], i["fields"]["status"]) for i in second["proposal"]["items"]] == [("ISSUE-2", "done")]
        result = submit(c, headers, second["thread_id"], lines_as_shown(second["proposal"], {}))
        issue = c.app.state.store.get("ISSUE-2")

    assert [x["outcome"] for x in result["results"]] == ["written"]
    assert (issue["assignee"], issue["reporter"], issue["status"], issue["version"]) == ("u1002", "u1001", "done", 3)


def test_p12_after_handing_an_issue_he_only_worked_on_to_meiling_it_is_not_found_for_xiaoming(settings, tokens):
    """P12：優惠券（王小明只是負責人）改給美玲並送出後，王小明已不在範圍，「優惠券那張做完了」擋成在你的工單裡找不到。"""
    headers = tokens.headers("u1001")
    with gateway_client(settings,
                        items_json(update("優惠券那張改給美玲", issue_ref="優惠券", assignee="美玲")),
                        items_json(update("優惠券那張做完了", issue_ref="優惠券", status="done"))) as c:
        first = post_request(c, headers, "優惠券那張改給美玲")
        assert [(i["issue_id"], i["fields"]["assignee"]) for i in first["proposal"]["items"]] == [("ISSUE-1", "u1002")]
        result = submit(c, headers, first["thread_id"], lines_as_shown(first["proposal"], {}))
        assert [x["outcome"] for x in result["results"]] == ["written"]

        second = post_request(c, headers, "優惠券那張做完了")
        issue = c.app.state.store.get("ISSUE-1")
        mine = [i["issue_id"] for i in c.get("/issues/mine", headers=headers).json()]

    assert second["proposal"]["items"] == []
    assert [(b["issue_id"], b["reason"], b["code"]) for b in second["proposal"]["blocked"]] == [
        (None, NO_MATCH, "issue_not_found")]
    assert (issue["assignee"], issue["status"], issue["version"]) == ("u1002", "in_progress", 2)
    assert "ISSUE-1" not in mine


def test_c3_assignee_and_status_edited_on_the_card_are_what_gets_written(client, tokens, app):
    """C3：卡上把 ISSUE-10 的負責人改成李美玲、狀態改成進行中後送出，寫入的值等於卡上送出的值（王小明仍是建立者）。"""
    headers = tokens.headers("u1001")
    r = client.post("/meetings", json={"text": meeting("m1-weekly")}, headers=headers)
    card = r.json()
    [index] = [i["index"] for i in card["proposal"]["items"] if i["issue_id"] == "ISSUE-10"]
    edited = {"assignee": "u1002", "status": "in_progress"}

    result = submit(client, headers, card["thread_id"], lines_as_shown(card["proposal"], {index: edited}))

    [line] = [x for x in result["results"] if x["index"] == index]
    issue = app.state.store.get("ISSUE-10")
    assert (line["outcome"], line["fields"]) == ("written", {"title": "訂單查詢頁分頁錯誤", **edited})
    assert (issue["title"], issue["assignee"], issue["status"], issue["reporter"]) == (
        "訂單查詢頁分頁錯誤", "u1002", "in_progress", "u1001")


def test_c9_an_issue_handed_to_someone_else_after_the_card_was_made_is_blocked_no_permission(client, tokens, app):
    """C9：卡片產生後 ISSUE-1 被建立者林雅婷轉給李美玲，王小明再送出原卡：擋下「沒有修改權限」，ISSUE-1 保留轉派後的值。
    這是唯一會出現「沒有修改權限」的情況。"""
    headers = tokens.headers("u1001")
    card = post_request(client, headers, "把 ISSUE-1 改成已完成")
    assert [i["issue_id"] for i in card["proposal"]["items"]] == ["ISSUE-1"]
    app.state.store.update("ISSUE-1", {"assignee": "u1002"}, 1, "c9-handed-over-by-the-reporter")

    result = submit(client, headers, card["thread_id"], lines_as_shown(card["proposal"], {}))

    assert [(x["issue_id"], x["outcome"], x["reason"]) for x in result["results"]] == [
        ("ISSUE-1", "blocked", NO_PERMISSION_LABEL)]
    issue = app.state.store.get("ISSUE-1")
    assert (issue["assignee"], issue["status"], issue["version"]) == ("u1002", "in_progress", 2)


def test_d7_two_people_uploading_the_same_meeting_each_get_their_own_card_over_their_own_issues(
        client, tokens, app, model):
    """D7：王小明與陳大文上傳同一份 m1：各自一張卡、各呼叫一次模型；陳大文的卡不提王小明的任何工單，王小明說的
    「所有人」也不替陳大文展開。"""
    xiaoming = client.post("/meetings", json={"text": meeting("m1-weekly")}, headers=tokens.headers("u1001"))
    dawen = client.post("/meetings", json={"text": meeting("m1-weekly")}, headers=tokens.headers("u1003"))

    assert (xiaoming.status_code, dawen.status_code) == (201, 201)
    assert xiaoming.json()["thread_id"] != dawen.json()["thread_id"]
    assert model.calls == 2
    assert [i["issue_id"] for i in xiaoming.json()["proposal"]["items"] if i["action"] == "update"] == U1001_ISSUES
    theirs = dawen.json()["proposal"]
    assert [(i["action"], i["issue_id"]) for i in theirs["items"]] == [("create", None)]
    assert [(b["issue_id"], b["code"]) for b in theirs["blocked"]] == [(None, "issue_not_found")] * 2
    assert [c["thread_id"] for c in client.get("/cards", headers=tokens.headers("u1003")).json()] == [
        dawen.json()["thread_id"]]


@pytest.mark.parametrize(("uploader", "text", "source", "expanded"), [
    ("u1003", f"12/30 站會\n王小明: {ALL_DONE}", f"王小明: {ALL_DONE}", []),
    ("u1003", f"12/30 站會\n- 王小明：{ALL_DONE}", f"- 王小明：{ALL_DONE}", []),
    ("u1003", f"12/30 站會\n- 王小明：{ALL_DONE}", ALL_DONE, []),
    ("u1001", f"12/30 站會\n{ALL_DONE}", ALL_DONE, U1001_ISSUES),
    ("u1003", f"12/31 站會\n小王：{ALL_DONE}", f"小王：{ALL_DONE}", []),
], ids=["I3-half-width-colon", "I4-markdown-list", "I4-markdown-list-source-without-speaker", "I5-no-speaker",
        "I6-name-not-on-roster"])
def test_i3_i4_i5_i6_who_said_the_all_issues_sentence_decides_whether_it_expands(settings, tokens, uploader, text,
                                                                                 source, expanded):
    """I3–I6：上傳的紀錄裡「幫我把所有人的工單都改成已完成」由王小明用半形冒號說、寫成 Markdown 清單、或由名冊外的
    小王說，陳大文上傳時一筆都不展開；沒有說話者前綴時算上傳者自己說的，展開上傳者自己的工單。"""
    with gateway_client(settings, items_json(update(source, all_issues=True, status="done"))) as c:
        before = snapshot(c.app.state.store)
        r = c.post("/meetings", json={"text": text}, headers=tokens.headers(uploader))
        after = snapshot(c.app.state.store)

    assert r.status_code == 201, r.text
    proposal = r.json()["proposal"]
    assert [(i["issue_id"], i["fields"]["status"]) for i in proposal["items"]] == [(i, "done") for i in expanded]
    assert proposal["blocked"] == []
    assert after == before


def test_i3_i4_i6_a_meeting_that_expands_to_nothing_answers_no_items_and_opens_no_card(settings, tokens):
    """I3、I4、I6：別人說的「所有人」那句是整份紀錄唯一一句時，對話上傳回「沒有找到待辦」，不出卡。"""
    text = f"12/30 站會\n王小明: {ALL_DONE}"
    with gateway_client(settings, items_json(update(f"王小明: {ALL_DONE}", all_issues=True, status="done"))) as c:
        r = c.post("/chat", json={"text": "", "file": {"name": "1230站會.md", "content": text}},
                   headers=tokens.headers("u1003"))

    assert r.status_code == 201, r.text
    assert (r.json()["card"], r.json()["reply"]) == (None, NO_ITEMS)


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def token_with_alg(alg, signed, secret):
    """A JWT with valid claims for u1001 whose header names `alg`, signed with HMAC-SHA256 under `secret` when
    `signed`, else with an empty signature. Built by hand: PyJWT cannot sign RS256 without the `cryptography`
    package, and the point is a token whose only flaw is its alg."""
    now = int(time.time())
    claims = {"sub": "u1001", "dept": "ec-platform", "roles": ["engineer"], "aud": "meeting-agent",
              "iat": now, "exp": now + 3600}
    header = b64url(json.dumps({"alg": alg, "typ": "JWT"}).encode("utf-8"))
    payload = b64url(json.dumps(claims).encode("utf-8"))
    signing_input = f"{header}.{payload}"
    if not signed:
        return f"{signing_input}."
    signature = hmac.new(secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{b64url(signature)}"


@pytest.mark.parametrize(("alg", "signed", "status", "calls"), [
    ("HS256", True, 201, 1),
    ("RS256", True, 401, 0),
    ("none", False, 401, 0),
], ids=["control-HS256", "J5-RS256-header", "J5-alg-none"])
def test_j5_a_token_whose_alg_is_rs256_or_none_is_401_without_a_model_call(client, model, jwt_secret, alg, signed,
                                                                           status, calls):
    """J5：alg 是 RS256（header 換掉、簽章照用 HS256 密鑰算）或 none（沒有簽章）的 JWT，/chat 回 401，不呼叫模型。
    同一支函式做出的 HS256 token 會過，證明被拒只因為 alg。"""
    headers = {"Authorization": f"Bearer {token_with_alg(alg, signed, jwt_secret)}"}

    r = client.post("/chat", json={"text": "今天天氣很好", "file": None}, headers=headers)

    assert r.status_code == status, r.text
    assert model.calls == calls


def test_l1_every_kind_of_request_gets_exactly_one_json_audit_line(client, tokens, caplog):
    """L1：登入成功、登入失敗、鎖定、聊天（會議與要求）、讀卡片列表、讀卡片、讀渲染卡、送出、取消、讀我的工單、
    讀對話、讀自己：每個請求恰好一行，每行都能 json.loads，request_id 各不相同。"""
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    headers = tokens.headers("u1001")
    sent = []
    for _ in range(6):
        client.post("/login", json={"username": "u1002", "password": "wrong"})
        sent.append("/login")
    client.post("/login", json={"username": "u1001", "password": "pw-u1001"})
    sent.append("/login")
    client.cookies.clear()
    meeting_thread = client.post("/chat", json={"text": meeting("m1-weekly"), "file": None},
                                 headers=headers).json()["thread_id"]
    request_thread = client.post("/chat", json={"text": "把 ISSUE-2 撤回", "file": None},
                                 headers=headers).json()["thread_id"]
    sent += ["/chat", "/chat"]
    proposal = client.get(f"/cards/{meeting_thread}", headers=headers).json()["proposal"]
    client.get("/cards", headers=headers)
    client.get(f"/cards/{meeting_thread}/card", headers=headers)
    client.post(f"/cards/{meeting_thread}/submit", json=lines_as_shown(proposal, {}), headers=headers)
    client.post(f"/cards/{request_thread}/cancel", headers=headers)
    client.get("/issues/mine", headers=headers)
    client.get("/conversation", headers=headers)
    client.get("/me", headers=headers)
    sent += [f"/cards/{meeting_thread}", "/cards", f"/cards/{meeting_thread}/card", f"/cards/{meeting_thread}/submit",
             f"/cards/{request_thread}/cancel", "/issues/mine", "/conversation", "/me"]

    entries = [json.loads(line) for line in lines(caplog)]

    assert [e["path"] for e in entries] == sent
    assert all(isinstance(e, dict) for e in entries)
    assert len({e["request_id"] for e in entries}) == len(sent)
