import dataclasses
import json
import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import jwt
import openai
import pytest
from fastapi.testclient import TestClient

from q2 import audit
from q2.api import MAX_CHAT_CHARS, app_from_env, create_app
from q2.audit import LOGGER_NAME
from q2.domain import ModelOutputError
from q2.gateway_model import GatewayModel
from q2.mock_model import MockModel

from q2_paths import FIXTURES, meeting


class BrokenModel:
    """Answers every call with output the graph cannot use."""

    alias = "broken"

    def __init__(self):
        self.calls = 0
        self.tokens = 0

    def extract(self, text, issues):
        self.calls += 1
        raise ModelOutputError("no items list")

    def parse_request(self, text, issues):
        self.calls += 1
        raise ModelOutputError("no items list")


class RaisingGatewayClient:
    """OpenAI-compatible client double whose every completion call raises the given error."""

    def __init__(self, error):
        self.error = error
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        raise self.error


GATEWAY_REQUEST = httpx.Request("POST", "http://gateway.test/v1/chat/completions")


class SlowModel(MockModel):
    """MockModel whose extract takes long enough for two requests to overlap inside it."""

    def extract(self, text, issues):
        time.sleep(0.2)
        return super().extract(text, issues)


def paste(client, tokens, sub, name):
    return client.post("/meetings", json={"text": meeting(name)}, headers=tokens.headers(sub))


def paste_after(barrier, client, tokens, sub, name):
    barrier.wait()
    return paste(client, tokens, sub, name)


@pytest.fixture
def broken_client(settings):
    with TestClient(create_app(dataclasses.replace(settings, model=BrokenModel()))) as c:
        yield c


@pytest.fixture
def slow_app(settings):
    return create_app(dataclasses.replace(settings, model=SlowModel.from_fixtures(FIXTURES)))


@pytest.mark.parametrize("path,text", [("/meetings", "任何會議紀錄"), ("/requests", "把 ISSUE-2 撤回")])
def test_unusable_model_output_is_502_and_opens_no_card(broken_client, tokens, path, text):
    r = broken_client.post(path, json={"text": text}, headers=tokens.headers("u1001"))

    assert r.status_code == 502
    assert r.json() == {"detail": "模型輸出無法使用：ModelOutputError"}
    assert broken_client.get("/cards", headers=tokens.headers("u1001")).json() == []


@pytest.mark.parametrize("error", [
    openai.APIError("gateway broke", GATEWAY_REQUEST, body=None),
    openai.APITimeoutError(request=GATEWAY_REQUEST),
    openai.APIConnectionError(request=GATEWAY_REQUEST),
    openai.APIStatusError("gateway 503", response=httpx.Response(503, request=GATEWAY_REQUEST), body=None),
])
@pytest.mark.parametrize("path,text", [("/meetings", "任何會議紀錄"), ("/requests", "把 ISSUE-2 撤回")])
def test_gateway_error_is_502_noted_in_audit_and_opens_no_card(settings, tokens, caplog, error, path, text):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    model = GatewayModel(RaisingGatewayClient(error), "gpt-test", settings.users)
    with TestClient(create_app(dataclasses.replace(settings, model=model))) as c:
        r = c.post(path, json={"text": text}, headers=tokens.headers("u1001"))
        cards = c.get("/cards", headers=tokens.headers("u1001")).json()

    [entry] = [e for e in (json.loads(rec.getMessage()) for rec in caplog.records if rec.name == LOGGER_NAME)
               if e["path"] == path]
    assert r.status_code == 502
    assert r.json() == {"detail": f"模型服務無法使用：{type(error).__name__}"}
    assert entry["status"] == 502
    assert entry["error_type"] == type(error).__name__
    assert cards == []


def test_meeting_without_mock_fixture_is_502_naming_the_error(client, tokens):
    r = client.post("/meetings", json={"text": "一段沒有 fixture 的會議紀錄"}, headers=tokens.headers("u1001"))

    assert r.status_code == 502
    assert r.json() == {"detail": "模型輸出無法使用：UnknownMeetingError"}
    assert client.get("/cards", headers=tokens.headers("u1001")).json() == []


def request_after(barrier, client, tokens, sub, text):
    barrier.wait()
    return client.post("/requests", json={"text": text}, headers=tokens.headers(sub))


def test_many_concurrent_requests_all_succeed(client, tokens):
    subs = ["u1001", "u1002", "u1003", "u1004", "u1005"]
    barrier = threading.Barrier(16)
    codes = []
    # Several bursts, because one burst of interleaved sqlite statements does not always collide.
    with ThreadPoolExecutor(16) as pool:
        for _ in range(5):
            futures = [pool.submit(request_after, barrier, client, tokens, subs[n % 5], f"ISSUE-{n + 1} 已完成")
                       for n in range(16)]
            codes += [f.result().status_code for f in futures]

    assert codes == [200] * 80
    assert sum(len(client.get("/cards", headers=tokens.headers(s)).json()) for s in subs) == 80


def test_concurrent_identical_pastes_open_one_card_with_one_model_call(slow_app, tokens):
    barrier = threading.Barrier(2)
    with TestClient(slow_app) as c, ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(paste_after, barrier, c, tokens, "u1001", "m1-weekly") for _ in range(2)]
        responses = [f.result() for f in futures]
        cards = c.get("/cards", headers=tokens.headers("u1001")).json()

    assert sorted(r.status_code for r in responses) == [200, 201]
    assert responses[0].json()["thread_id"] == responses[1].json()["thread_id"]
    assert len(cards) == 1
    assert slow_app.state.model.calls == 1


def submit_all(client, tokens, sub, thread_id, proposal):
    items = [{"index": i["index"], "enabled": True, "issue_id": i["issue_id"], **i["fields"]}
             for i in proposal["items"]]
    return client.post(f"/cards/{thread_id}/submit", json={"items": items}, headers=tokens.headers(sub))


def test_first_paste_is_201_and_repeat_is_200_with_same_thread_and_no_model_call(client, tokens, model):
    first = paste(client, tokens, "u1001", "m1-weekly")
    assert first.status_code == 201
    calls = model.calls

    again = paste(client, tokens, "u1001", "m1-weekly")

    assert again.status_code == 200
    assert again.json()["thread_id"] == first.json()["thread_id"]
    assert again.json()["proposal"] == first.json()["proposal"]
    assert model.calls == calls


@pytest.mark.parametrize("variant", [
    lambda t: t + "\n",
    lambda t: t.replace("\n", "\r\n"),
    lambda t: t.replace("\n", "  \n"),
    lambda t: "\n " + t.rstrip("\n") + "\t",
    lambda t: t.replace("\n", "\n\n"),
    lambda t: "\n\n" + t.replace("\n", "\n \t\n") + "\n\n\n",
], ids=["trailing-newline", "crlf", "trailing-spaces", "surrounding-whitespace", "h20-blank-line-after-each",
        "h20-whitespace-only-lines-and-outer-newlines"])
def test_repaste_differing_only_in_whitespace_is_200_with_same_thread_and_no_model_call(client, tokens, model,
                                                                                        variant):
    text = meeting("m1-weekly")
    first = paste(client, tokens, "u1001", "m1-weekly")
    assert first.status_code == 201
    calls = model.calls

    again = client.post("/meetings", json={"text": variant(text)}, headers=tokens.headers("u1001"))

    assert again.status_code == 200
    assert again.json()["thread_id"] == first.json()["thread_id"]
    assert model.calls == calls


def test_same_text_from_another_user_opens_a_new_card(client, tokens):
    first = paste(client, tokens, "u1001", "m1-weekly")
    other = paste(client, tokens, "u1002", "m1-weekly")
    assert other.status_code == 201
    assert other.json()["thread_id"] != first.json()["thread_id"]


@pytest.mark.parametrize("path", ["/meetings", "/requests"])
def test_text_over_the_chat_limit_is_413_naming_the_limit_without_a_model_call(client, tokens, model, path):
    r = client.post(path, json={"text": "字" * (MAX_CHAT_CHARS + 1)}, headers=tokens.headers("u1001"))

    assert r.status_code == 413, r.text
    assert str(MAX_CHAT_CHARS) in r.json()["detail"]
    assert model.calls == 0
    assert client.get("/cards", headers=tokens.headers("u1001")).json() == []


def test_request_flow_returns_200(client, tokens):
    r = client.post("/requests", json={"text": "ISSUE-2 已撤回"}, headers=tokens.headers("u1001"))
    assert r.status_code == 200
    assert r.json()["proposal"]["kind"] == "request"


def test_own_card_is_readable(client, tokens):
    thread_id = paste(client, tokens, "u1001", "m1-weekly").json()["thread_id"]

    r = client.get(f"/cards/{thread_id}", headers=tokens.headers("u1001"))

    assert r.status_code == 200
    assert r.json()["thread_id"] == thread_id
    assert r.json()["status"] == "open"
    assert r.json()["kind"] == "meeting"


def test_own_cards_are_listed(client, tokens):
    thread_id = paste(client, tokens, "u1001", "m1-weekly").json()["thread_id"]
    mine = client.get("/cards", headers=tokens.headers("u1001")).json()
    theirs = client.get("/cards", headers=tokens.headers("u1002")).json()
    assert mine == [{"thread_id": thread_id, "kind": "meeting", "status": "open"}]
    assert theirs == []


def test_someone_elses_card_is_404_and_nothing_is_written(client, app, tokens):
    proposal = paste(client, tokens, "u1001", "m1-weekly").json()
    thread_id = proposal["thread_id"]
    before = app.state.store.all()

    read = client.get(f"/cards/{thread_id}", headers=tokens.headers("u1002"))
    submit = submit_all(client, tokens, "u1002", thread_id, proposal["proposal"])
    cancel = client.post(f"/cards/{thread_id}/cancel", headers=tokens.headers("u1002"))

    assert (read.status_code, submit.status_code, cancel.status_code) == (404, 404, 404)
    assert app.state.store.all() == before
    assert client.get(f"/cards/{thread_id}", headers=tokens.headers("u1001")).json()["status"] == "open"


def test_unknown_thread_is_404_with_the_same_body_as_someone_elses(client, tokens):
    thread_id = paste(client, tokens, "u1001", "m1-weekly").json()["thread_id"]

    unknown = client.get("/cards/no-such-thread", headers=tokens.headers("u1002"))
    foreign = client.get(f"/cards/{thread_id}", headers=tokens.headers("u1002"))

    assert unknown.status_code == foreign.status_code == 404
    assert unknown.json() == foreign.json()


def test_submit_own_card_writes_and_a_second_submit_returns_the_first_result(client, app, tokens):
    proposal = paste(client, tokens, "u1001", "m1-weekly").json()
    thread_id = proposal["thread_id"]

    first = submit_all(client, tokens, "u1001", thread_id, proposal["proposal"])
    count = len(app.state.store.all())
    second = submit_all(client, tokens, "u1001", thread_id, proposal["proposal"])

    assert first.status_code == 200
    assert first.json()["status"] == "submitted"
    assert second.json() == first.json()
    assert len(app.state.store.all()) == count
    assert app.state.store.get("ISSUE-2")["status"] == "in_progress"


def test_submit_with_a_null_assignee_on_an_enabled_create_line_is_422_and_writes_nothing(client, app, tokens):
    pasted = paste(client, tokens, "u1001", "m8-no-status").json()
    thread_id = pasted["thread_id"]
    before = app.state.store.all()
    [line] = [{"index": i["index"], "enabled": True, "issue_id": None, **i["fields"]}
              for i in pasted["proposal"]["items"]]

    r = client.post(f"/cards/{thread_id}/submit", json={"items": [{**line, "assignee": None}]},
                    headers=tokens.headers("u1001"))

    assert r.status_code == 422, r.text
    assert app.state.store.all() == before
    assert client.get(f"/cards/{thread_id}", headers=tokens.headers("u1001")).json()["status"] == "open"


def test_cancel_own_card(client, app, tokens):
    thread_id = paste(client, tokens, "u1001", "m1-weekly").json()["thread_id"]
    before = app.state.store.all()

    r = client.post(f"/cards/{thread_id}/cancel", headers=tokens.headers("u1001"))

    assert r.status_code == 200
    assert r.json() == {"status": "cancelled", "results": []}
    assert app.state.store.all() == before


def test_conversation_lists_only_the_callers_threads_oldest_first_with_text_and_rendered_card(client, tokens):
    request_text = "ISSUE-2 已撤回"
    first = paste(client, tokens, "u1001", "m1-weekly").json()["thread_id"]
    theirs = client.post("/requests", json={"text": request_text}, headers=tokens.headers("u1002")).json()["thread_id"]
    second = client.post("/requests", json={"text": request_text}, headers=tokens.headers("u1001")).json()["thread_id"]

    mine = client.get("/conversation", headers=tokens.headers("u1001"))
    other = client.get("/conversation", headers=tokens.headers("u1002")).json()

    assert mine.status_code == 200
    assert [(m["thread_id"], m["kind"], m["text"]) for m in mine.json()] == [
        (first, "meeting", meeting("m1-weekly")), (second, "request", request_text)]
    for m in mine.json():
        assert m["card"] == client.get(f"/cards/{m['thread_id']}/card", headers=tokens.headers("u1001")).json()
    assert [m["thread_id"] for m in other] == [theirs]


def test_conversation_card_turns_readonly_after_cancel(client, tokens):
    thread_id = paste(client, tokens, "u1001", "m1-weekly").json()["thread_id"]
    client.post(f"/cards/{thread_id}/cancel", headers=tokens.headers("u1001"))

    [entry] = client.get("/conversation", headers=tokens.headers("u1001")).json()

    assert entry["card"] == client.get(f"/cards/{thread_id}/card", headers=tokens.headers("u1001")).json()
    assert entry["card"]["status"] == "cancelled"


def test_conversation_is_empty_for_a_new_user(client, tokens):
    assert client.get("/conversation", headers=tokens.headers("u1005")).json() == []


def test_my_issues_only_lists_the_callers_issues(client, tokens):
    r = client.get("/issues/mine", headers=tokens.headers("u1001"))
    assert r.status_code == 200
    assert {i["issue_id"] for i in r.json()} == {"ISSUE-1", "ISSUE-2", "ISSUE-3", "ISSUE-10"}


def test_my_issues_carry_assignee_and_reporter_names_next_to_the_subs(client, users, tokens):
    r = client.get("/issues/mine", headers=tokens.headers("u1001"))

    assert r.status_code == 200
    for issue in r.json():
        assert {"issue_id", "title", "assignee", "reporter", "status", "version"} <= set(issue)
        assert issue["assignee_name"] == users[issue["assignee"]]["name"]
        assert issue["reporter_name"] == users[issue["reporter"]]["name"]
    [cart] = [i for i in r.json() if i["issue_id"] == "ISSUE-2"]
    assert (cart["assignee_name"], cart["reporter_name"]) == ("王小明", "王小明")


def test_my_issues_with_a_reporter_missing_from_the_roster_raises(client, app, tokens):
    app.state.store.create("名冊外的建立者", "u1001", "u9999", "todo", "idem-unknown-reporter")

    with pytest.raises(KeyError, match="u9999"):
        client.get("/issues/mine", headers=tokens.headers("u1001"))


def test_healthz_and_readyz_are_200(client):
    assert client.get("/healthz").status_code == 200
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").status_code == 200


def test_store_unreachable_keeps_healthz_200_and_makes_readyz_503(client, app):
    app.state.store.conn.close()
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 503


def test_checkpoint_db_unreachable_makes_readyz_503(client, app):
    app.state.conn.close()
    assert client.get("/readyz").status_code == 503


def test_card_index_connection_unreachable_makes_readyz_503(client, app):
    assert app.state.index.conn is not app.state.conn
    app.state.index.conn.close()
    assert client.get("/readyz").status_code == 503


@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer not-a-jwt"},
    {"Authorization": "Basic dTEwMDE6eA=="},
])
def test_missing_or_malformed_token_is_401_without_model_call(client, model, headers):
    r = client.post("/meetings", json={"text": meeting("m1-weekly")}, headers=headers)
    assert r.status_code == 401
    assert model.calls == 0


def test_token_signed_with_another_secret_is_401_without_model_call(client, model):
    token = jwt.encode({"sub": "u1001", "aud": "meeting-agent", "exp": 4102444800}, "another-secret-of-32-bytes-len!!",
                       algorithm="HS256")
    r = client.post("/meetings", json={"text": meeting("m1-weekly")}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert model.calls == 0


@pytest.mark.parametrize("method,path", [
    ("get", "/cards"), ("get", "/cards/x"), ("post", "/cards/x/cancel"), ("get", "/issues/mine"),
    ("get", "/me"), ("get", "/conversation"),
])
def test_every_card_route_needs_a_token(client, method, path):
    assert getattr(client, method)(path).status_code == 401


ENV = {"JWT_SECRET": "s" * 32, "GATEWAY_API_KEY": "dummy", "MODEL": "mock", "MOCK_FIXTURES": str(FIXTURES)}


@pytest.fixture
def bare_audit_logger(monkeypatch):
    monkeypatch.setattr(audit.logger, "handlers", [])
    yield audit.logger
    audit.logger.setLevel(logging.NOTSET)


@pytest.fixture
def passwords_file(tmp_path, passwords):
    path = tmp_path / "passwords.json"
    path.write_text(json.dumps(passwords), encoding="utf-8")
    return path


def test_app_from_env_sends_audit_lines_to_stderr_once(monkeypatch, tmp_path, bare_audit_logger, passwords_file):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PASSWORDS_FILE", str(passwords_file))

    app_from_env()
    app_from_env()

    [handler] = bare_audit_logger.handlers
    assert isinstance(handler, logging.StreamHandler)
    assert handler.stream is sys.stderr
    assert bare_audit_logger.isEnabledFor(logging.INFO)


def test_app_from_env_builds_a_mock_app(monkeypatch, tmp_path, bare_audit_logger, passwords_file, passwords):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PASSWORDS_FILE", str(passwords_file))
    monkeypatch.delenv("COOKIE_SECURE", raising=False)

    app = app_from_env()

    assert isinstance(app.state.model, MockModel)
    assert app.state.settings.passwords == passwords
    assert app.state.settings.cookie_secure is True
    assert not hasattr(app.state.settings, "dev_login")
    assert "u1001" in app.state.settings.users


@pytest.mark.parametrize("value,secure", [("0", False), ("1", True), ("false", True), ("", True)])
def test_app_from_env_turns_secure_cookies_off_only_for_cookie_secure_0(monkeypatch, tmp_path, bare_audit_logger,
                                                                        passwords_file, value, secure):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PASSWORDS_FILE", str(passwords_file))
    monkeypatch.setenv("COOKIE_SECURE", value)

    assert app_from_env().state.settings.cookie_secure is secure


def test_app_from_env_gateway_client_times_out_after_30_seconds(monkeypatch, tmp_path, bare_audit_logger,
                                                                passwords_file):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PASSWORDS_FILE", str(passwords_file))
    monkeypatch.setenv("MODEL", "gateway")
    monkeypatch.setenv("GATEWAY_BASE_URL", "http://gateway.test/v1")
    monkeypatch.setenv("MODEL_NAME", "gpt-test")

    client = app_from_env().state.model.client

    assert (client.timeout, client.max_retries) == (30, 2)


@pytest.mark.parametrize(("value", "temperature"), [(None, 0.0), ("0", 0.0), ("0.2", 0.2)])
def test_h28_app_from_env_reads_model_temperature_defaulting_to_zero(monkeypatch, tmp_path, bare_audit_logger,
                                                                     passwords_file, value, temperature):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PASSWORDS_FILE", str(passwords_file))
    monkeypatch.setenv("MODEL", "gateway")
    monkeypatch.setenv("GATEWAY_BASE_URL", "http://gateway.test/v1")
    monkeypatch.setenv("MODEL_NAME", "gpt-test")
    if value is None:
        monkeypatch.delenv("MODEL_TEMPERATURE", raising=False)
    else:
        monkeypatch.setenv("MODEL_TEMPERATURE", value)

    assert app_from_env().state.model.temperature == temperature


def test_h28_app_from_env_names_a_model_temperature_that_is_not_a_number(monkeypatch, tmp_path, passwords_file):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PASSWORDS_FILE", str(passwords_file))
    monkeypatch.setenv("MODEL", "gateway")
    monkeypatch.setenv("GATEWAY_BASE_URL", "http://gateway.test/v1")
    monkeypatch.setenv("MODEL_NAME", "gpt-test")
    monkeypatch.setenv("MODEL_TEMPERATURE", "cold")

    with pytest.raises(ValueError, match="MODEL_TEMPERATURE.*'cold'"):
        app_from_env()


@pytest.mark.parametrize("missing",["JWT_SECRET", "GATEWAY_API_KEY", "DATA_DIR", "MODEL", "MOCK_FIXTURES"])
def test_app_from_env_names_a_missing_variable(monkeypatch, tmp_path, passwords_file, missing):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PASSWORDS_FILE", str(passwords_file))
    monkeypatch.delenv(missing)

    with pytest.raises(KeyError, match=missing):
        app_from_env()


def test_app_from_env_rejects_an_unknown_model(monkeypatch, tmp_path):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MODEL", "gpt")

    with pytest.raises(ValueError, match="gpt"):
        app_from_env()
