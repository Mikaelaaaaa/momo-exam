"""POST /chat (F5.1, D3): one entry whose first graph node asks the model whether the message is a meeting, a request
or something else."""
import dataclasses

import pytest
from fastapi.testclient import TestClient

from q2.api import MAX_CHAT_CHARS, create_app
from q2.gateway_model import GatewayModel
from q2.graph import OTHER_REPLY

from q2_paths import meeting
from test_gateway_model import FakeGatewayClient

ORIGIN = {"Origin": "http://testserver"}
WITHDRAW_SENTENCE = "購物車頁載入過慢那張先撤掉"


def chat(client, headers, text, file=None):
    return client.post("/chat", json={"text": text, "file": file}, headers=headers)


def test_meeting_text_is_classified_and_gets_a_201_meeting_card(client, tokens, model):
    r = chat(client, tokens.headers("u1001"), meeting("m1-weekly"))

    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body) == {"thread_id", "kind", "card"}
    assert body["kind"] == "meeting"
    assert body["card"]["template"]["name"] == "meeting-proposal"
    assert body["card"]["thread_id"] == body["thread_id"]
    assert body["card"]["status"] == "open"
    assert model.calls == 2


def test_same_meeting_again_even_with_trailing_whitespace_is_200_same_thread_without_a_model_call(
        client, tokens, model):
    headers = tokens.headers("u1001")
    first = chat(client, headers, meeting("m1-weekly"))
    calls = model.calls

    again = chat(client, headers, meeting("m1-weekly"))
    spaced = chat(client, headers, meeting("m1-weekly") + "  \n\n")

    assert (again.status_code, spaced.status_code) == (200, 200)
    assert again.json()["thread_id"] == spaced.json()["thread_id"] == first.json()["thread_id"]
    assert again.json()["kind"] == "meeting"
    assert again.json()["card"] == first.json()["card"]
    assert model.calls == calls


def test_chat_dedups_against_a_meeting_pasted_through_meetings(client, tokens, model):
    headers = tokens.headers("u1001")
    first = client.post("/meetings", json={"text": meeting("m4-no-items")}, headers=headers)
    calls = model.calls

    r = chat(client, headers, meeting("m4-no-items"))

    assert r.status_code == 200, r.text
    assert r.json()["thread_id"] == first.json()["thread_id"]
    assert model.calls == calls


def test_p5_withdraw_sentence_is_a_201_request_card(client, tokens):
    r = chat(client, tokens.headers("u1001"), "把 ISSUE-2 撤回")

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "request"
    assert body["card"]["template"]["name"] == "issue-update"
    assert [(i["issue"]["id"], i["status"]["value"]) for i in body["card"]["items"]] == [("ISSUE-2", "archived")]


@pytest.mark.parametrize(("sentence", "title", "assignee"), [
    ("幫我開一張新工單", "", {"value": None, "label": None, "said": None}),
    ("幫我開一張單給美玲，標題是首頁 banner 換新", "首頁 banner 換新", {"value": "u1002", "label": "李美玲", "said": "美玲"}),
])
def test_c2_asking_to_open_an_issue_is_a_201_request_with_one_create_line(client, tokens, sentence, title, assignee):
    r = chat(client, tokens.headers("u1001"), sentence)

    assert r.status_code == 201, r.text
    body = r.json()
    assert body["kind"] == "request"
    card = body["card"]
    assert card["template"]["name"] == "issue-update"
    assert card["status"] == "open"
    assert card["blocked_groups"] == []
    [line] = card["items"]
    assert (line["action"], line["issue_id"], line["issue"], line["before"]) == ("create", None, None, None)
    assert line["title"] == title
    assert {k: line["assignee"][k] for k in ("value", "label", "said")} == assignee
    assert line["status"]["value"] == "todo"
    assert line["source"] == sentence
    assert [a["id"] for a in card["actions"]] == ["submit", "cancel"]


def test_gateway_create_without_an_assignee_leaves_it_empty_not_the_caller(settings, tokens):
    model = GatewayModel(FakeGatewayClient('{"kind": "request"}',
                                           '{"items": [{"action": "create", "source": "幫我開一張新工單"}]}'),
                         "gpt-test", settings.users)
    with TestClient(create_app(dataclasses.replace(settings, model=model))) as c:
        r = chat(c, tokens.headers("u1001"), "幫我開一張新工單")

    assert r.status_code == 201, r.text
    [line] = r.json()["card"]["items"]
    assert (line["action"], line["title"], line["status"]["value"]) == ("create", "", "todo")
    assert (line["assignee"]["value"], line["assignee"]["label"]) == (None, None)


def test_same_request_sentence_twice_opens_two_open_request_threads_each_with_its_own_model_calls(
        client, tokens, model):
    headers = tokens.headers("u1001")

    first = chat(client, headers, WITHDRAW_SENTENCE)
    second = chat(client, headers, WITHDRAW_SENTENCE)

    assert (first.status_code, second.status_code) == (201, 201), (first.text, second.text)
    assert first.json()["thread_id"] != second.json()["thread_id"]
    assert [r.json()["kind"] for r in (first, second)] == ["request", "request"]
    assert [r.json()["card"]["status"] for r in (first, second)] == ["open", "open"]
    assert model.calls == 4
    assert len(client.get("/conversation", headers=headers).json()) == 2


def test_same_request_sentence_after_the_first_card_was_cancelled_opens_a_new_open_card(client, tokens):
    headers = tokens.headers("u1001")
    first = chat(client, headers, "把 ISSUE-2 撤回").json()
    client.post(f"/cards/{first['thread_id']}/cancel", headers=headers)

    second = chat(client, headers, "把 ISSUE-2 撤回")

    assert second.json()["thread_id"] != first["thread_id"]
    assert second.json()["card"]["status"] == "open"


def test_same_small_talk_twice_opens_two_threads(client, tokens, model):
    headers = tokens.headers("u1001")

    first = chat(client, headers, "今天天氣很好")
    second = chat(client, headers, "今天天氣很好")

    assert first.json()["thread_id"] != second.json()["thread_id"]
    assert second.json()["kind"] == "other"
    assert model.calls == 2


def test_text_over_the_limit_is_413_naming_the_limit_without_a_model_call(client, tokens, model):
    r = chat(client, tokens.headers("u1001"), "字" * (MAX_CHAT_CHARS + 1))

    assert r.status_code == 413, r.text
    assert str(MAX_CHAT_CHARS) in r.json()["detail"]
    assert model.calls == 0
    assert client.get("/conversation", headers=tokens.headers("u1001")).json() == []


def test_text_and_file_together_over_the_limit_is_413_without_a_model_call(client, tokens, model):
    half = MAX_CHAT_CHARS // 2
    r = chat(client, tokens.headers("u1001"), "字" * half, {"name": "a.txt", "content": "字" * (half + 1)})

    assert r.status_code == 413, r.text
    assert str(MAX_CHAT_CHARS) in r.json()["detail"]
    assert model.calls == 0


def test_text_and_file_together_at_the_limit_are_served(client, tokens):
    half = MAX_CHAT_CHARS // 2
    r = chat(client, tokens.headers("u1001"), "字" * half, {"name": "a.txt", "content": "字" * half})

    assert r.status_code == 201, r.text


def test_max_chat_chars_is_20000():
    assert MAX_CHAT_CHARS == 20000


@pytest.mark.parametrize("method,suffix", [
    ("get", ""), ("get", "/card"), ("post", "/submit"), ("post", "/cancel"),
], ids=["card", "card-view", "submit", "cancel"])
def test_card_routes_on_a_small_talk_thread_are_404_like_a_missing_card(client, tokens, method, suffix):
    headers = tokens.headers("u1001")
    thread_id = chat(client, headers, "今天天氣很好").json()["thread_id"]
    kwargs = {"json": {"items": []}} if suffix == "/submit" else {}

    other = getattr(client, method)(f"/cards/{thread_id}{suffix}", headers=headers, **kwargs)
    missing = getattr(client, method)(f"/cards/no-such-thread{suffix}", headers=headers, **kwargs)

    assert (other.status_code, missing.status_code) == (404, 404), other.text
    assert other.json() == missing.json()


def test_small_talk_gets_the_fixed_reply_and_no_card_and_is_listed_in_the_conversation(client, tokens, model):
    headers = tokens.headers("u1001")

    r = chat(client, headers, "今天天氣很好")

    assert r.status_code == 201, r.text
    assert r.json() == {"thread_id": r.json()["thread_id"], "kind": "other", "reply": OTHER_REPLY, "card": None}
    assert model.calls == 1
    listed = client.get("/conversation", headers=headers).json()
    assert listed == [{"thread_id": r.json()["thread_id"], "kind": "other", "text": "今天天氣很好",
                       "reply": OTHER_REPLY, "card": None}]


def test_conversation_entries_of_cards_have_a_null_reply(client, tokens):
    headers = tokens.headers("u1001")
    chat(client, headers, "把 ISSUE-2 撤回")

    [entry] = client.get("/conversation", headers=headers).json()

    assert entry["kind"] == "request"
    assert entry["reply"] is None
    assert entry["card"]["template"]["name"] == "issue-update"


def test_an_md_file_content_is_what_gets_classified(client, tokens):
    r = chat(client, tokens.headers("u1001"), "", {"name": "週會.MD", "content": meeting("m1-weekly")})

    assert r.status_code == 201, r.text
    assert r.json()["kind"] == "meeting"


def test_text_with_a_file_is_sent_as_text_blank_line_then_content(client, tokens):
    headers = tokens.headers("u1001")

    r = chat(client, headers, "把 ISSUE-2 撤回", {"name": "notes.txt", "content": "附件內容"})

    assert r.status_code == 201, r.text
    assert r.json()["kind"] == "request"
    [entry] = client.get("/conversation", headers=headers).json()
    assert entry["text"] == "把 ISSUE-2 撤回\n\n附件內容"


def test_a_pdf_file_is_422_naming_the_extension_without_a_model_call(client, tokens, model):
    r = chat(client, tokens.headers("u1001"), "", {"name": "minutes.pdf", "content": "x"})

    assert r.status_code == 422, r.text
    assert ".pdf" in r.json()["detail"]
    assert model.calls == 0


def test_empty_text_and_no_file_is_422_without_a_model_call(client, tokens, model):
    r = chat(client, tokens.headers("u1001"), "  \n")

    assert r.status_code == 422, r.text
    assert model.calls == 0


def test_an_empty_file_with_empty_text_is_422(client, tokens, model):
    r = chat(client, tokens.headers("u1001"), "", {"name": "empty.txt", "content": ""})

    assert r.status_code == 422, r.text
    assert model.calls == 0


def test_gateway_classify_with_bad_json_is_502_and_makes_no_thread(settings, tokens):
    model = GatewayModel(FakeGatewayClient("not json {"), "gpt-test", settings.users)
    headers = tokens.headers("u1001")
    with TestClient(create_app(dataclasses.replace(settings, model=model))) as c:
        r = chat(c, headers, "隨便一句話")
        listed = c.get("/conversation", headers=headers).json()

    assert r.status_code == 502, r.text
    assert r.json()["detail"].startswith("模型輸出無法使用：")
    assert listed == []


def test_cookie_chat_without_origin_is_403_without_a_model_call(client, model):
    client.post("/login", json={"username": "u1001", "password": "pw-u1001"})

    r = chat(client, {}, "今天天氣很好")

    assert r.status_code == 403, r.text
    assert model.calls == 0


def test_cookie_chat_with_origin_is_served(client):
    client.post("/login", json={"username": "u1001", "password": "pw-u1001"})

    r = chat(client, ORIGIN, "今天天氣很好")

    assert r.status_code == 201, r.text
    assert r.json()["kind"] == "other"


def test_meetings_and_requests_still_skip_classify(client, tokens, model):
    headers = tokens.headers("u1001")

    client.post("/meetings", json={"text": meeting("m1-weekly")}, headers=headers)
    client.post("/requests", json={"text": "把 ISSUE-2 撤回"}, headers=headers)

    assert model.calls == 2
