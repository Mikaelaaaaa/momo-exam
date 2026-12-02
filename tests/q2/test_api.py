import jwt
import pytest

from q2.api import app_from_env
from q2.mock_model import MockModel

from q2_paths import FIXTURES, meeting


def paste(client, tokens, sub, name):
    return client.post("/meetings", json={"text": meeting(name)}, headers=tokens.headers(sub))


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


def test_same_text_from_another_user_opens_a_new_card(client, tokens):
    first = paste(client, tokens, "u1001", "m1-weekly")
    other = paste(client, tokens, "u1002", "m1-weekly")
    assert other.status_code == 201
    assert other.json()["thread_id"] != first.json()["thread_id"]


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


def test_cancel_own_card(client, app, tokens):
    thread_id = paste(client, tokens, "u1001", "m1-weekly").json()["thread_id"]
    before = app.state.store.all()

    r = client.post(f"/cards/{thread_id}/cancel", headers=tokens.headers("u1001"))

    assert r.status_code == 200
    assert r.json() == {"status": "cancelled", "results": []}
    assert app.state.store.all() == before


def test_my_issues_only_lists_the_callers_issues(client, tokens):
    r = client.get("/issues/mine", headers=tokens.headers("u1001"))
    assert r.status_code == 200
    assert {i["issue_id"] for i in r.json()} == {"ISSUE-1", "ISSUE-2", "ISSUE-3", "ISSUE-10"}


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
])
def test_every_card_route_needs_a_token(client, method, path):
    assert getattr(client, method)(path).status_code == 401


ENV = {"JWT_SECRET": "s" * 32, "GATEWAY_API_KEY": "dummy", "MODEL": "mock", "MOCK_FIXTURES": str(FIXTURES)}


def test_app_from_env_builds_a_mock_app(monkeypatch, tmp_path):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("DEV_LOGIN", raising=False)

    app = app_from_env()

    assert isinstance(app.state.model, MockModel)
    assert app.state.settings.dev_login is False
    assert "u1001" in app.state.settings.users


@pytest.mark.parametrize("missing", ["JWT_SECRET", "GATEWAY_API_KEY", "DATA_DIR", "MODEL", "MOCK_FIXTURES"])
def test_app_from_env_names_a_missing_variable(monkeypatch, tmp_path, missing):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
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
