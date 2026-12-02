"""POST /chat (F5.1, D3): one entry whose first graph node asks the model whether the message is a meeting, a request
or something else."""
import dataclasses

from fastapi.testclient import TestClient

from q2.api import create_app
from q2.gateway_model import GatewayModel
from q2.graph import OTHER_REPLY

from q2_paths import meeting
from test_gateway_model import FakeGatewayClient

ORIGIN = {"Origin": "http://testserver"}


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


def test_p5_withdraw_sentence_is_a_request_card(client, tokens):
    r = chat(client, tokens.headers("u1001"), "把 ISSUE-2 撤回")

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "request"
    assert body["card"]["template"]["name"] == "issue-update"
    assert [(i["issue_id"], i["status"]["value"]) for i in body["card"]["items"]] == [("ISSUE-2", "withdrawn")]


def test_small_talk_gets_the_fixed_reply_and_no_card_and_is_listed_in_the_conversation(client, tokens, model):
    headers = tokens.headers("u1001")

    r = chat(client, headers, "今天天氣很好")

    assert r.status_code == 200, r.text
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

    assert r.status_code == 200, r.text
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

    assert r.status_code == 200, r.text
    assert r.json()["kind"] == "other"


def test_meetings_and_requests_still_skip_classify(client, tokens, model):
    headers = tokens.headers("u1001")

    client.post("/meetings", json={"text": meeting("m1-weekly")}, headers=headers)
    client.post("/requests", json={"text": "把 ISSUE-2 撤回"}, headers=headers)

    assert model.calls == 2
