"""POST /login, POST /logout, GET /me and cookie authentication with its Origin check (D16)."""
import dataclasses

import pytest
from fastapi.testclient import TestClient

from q2.api import create_app
from q2.auth import verify_token

ORIGIN = {"Origin": "http://testserver"}
WRONG = {"detail": "帳號或密碼錯誤"}
LOCKED = {"detail": "嘗試次數過多，請 5 分鐘後再試"}
MISMATCH = {"detail": "來源不符"}


def login(client, username, password):
    return client.post("/login", json={"username": username, "password": password})


def cookie_attributes(response):
    """Lower-cased attributes of the q2_session Set-Cookie header, value dropped."""
    [header] = [h for h in response.headers.get_list("set-cookie") if h.startswith("q2_session=")]
    return {part.strip().lower() for part in header.split(";")[1:]}


def test_login_sets_an_httponly_strict_session_cookie_holding_the_jwt(client, jwt_secret):
    response = login(client, "u1001", "pw-u1001")

    assert response.status_code == 200
    assert response.json() == {"name": "王小明"}
    assert verify_token(client.cookies["q2_session"], jwt_secret)["sub"] == "u1001"
    attributes = cookie_attributes(response)
    assert {"httponly", "samesite=strict", "path=/", "max-age=3600"} <= attributes
    assert "secure" not in attributes


def test_login_cookie_is_secure_when_cookie_secure(settings):
    with TestClient(create_app(dataclasses.replace(settings, cookie_secure=True))) as client:
        response = login(client, "u1001", "pw-u1001")

    assert response.status_code == 200
    assert "secure" in cookie_attributes(response)


def test_wrong_password_and_unknown_user_get_the_identical_401(client):
    wrong = login(client, "u1001", "pw-u1002")
    unknown = login(client, "u9999", "pw-u1001")

    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json() == WRONG
    assert "q2_session" not in client.cookies


def test_five_failures_lock_the_account_even_for_the_right_password(client):
    failures = [login(client, "u1001", "nope").status_code for _ in range(5)]

    locked = login(client, "u1001", "pw-u1001")

    assert failures == [401] * 5
    assert locked.status_code == 429
    assert locked.json() == LOCKED
    assert login(client, "u1001", "pw-u1001").status_code == 429
    assert "q2_session" not in client.cookies


def test_five_failures_lock_an_unknown_username_too(client):
    for _ in range(5):
        login(client, "u9999", "nope")

    assert login(client, "u9999", "nope").status_code == 429


def test_a_success_resets_the_failure_count(client):
    for _ in range(4):
        login(client, "u1001", "nope")
    assert login(client, "u1001", "pw-u1001").status_code == 200

    failures = [login(client, "u1001", "nope").status_code for _ in range(4)]

    assert failures == [401] * 4
    assert login(client, "u1001", "pw-u1001").status_code == 200


def test_login_with_a_mismatched_origin_is_403(client):
    response = client.post("/login", json={"username": "u1001", "password": "pw-u1001"},
                           headers={"Origin": "http://evil.example"})

    assert response.status_code == 403
    assert response.json() == MISMATCH
    assert "q2_session" not in client.cookies


def test_login_with_a_matching_origin_is_200(client):
    response = client.post("/login", json={"username": "u1001", "password": "pw-u1001"}, headers=ORIGIN)

    assert response.status_code == 200


def test_logout_clears_the_cookie(client):
    login(client, "u1001", "pw-u1001")

    response = client.post("/logout", headers=ORIGIN)

    assert response.status_code == 204
    assert "max-age=0" in cookie_attributes(response)
    assert "q2_session" not in client.cookies
    assert client.get("/me").status_code == 401


def test_cookie_authenticates_a_get(client):
    login(client, "u1001", "pw-u1001")

    me = client.get("/me")
    issues = client.get("/issues/mine")

    assert me.status_code == 200
    assert me.json() == {"name": "王小明"}
    assert {i["issue_id"] for i in issues.json()} == {"ISSUE-1", "ISSUE-2", "ISSUE-3", "ISSUE-10"}


def test_me_with_a_bearer_token(client, tokens):
    assert client.get("/me", headers=tokens.headers("u1002")).json() == {"name": "李美玲"}


def test_me_without_credentials_is_401(client):
    assert client.get("/me").status_code == 401


def test_invalid_session_cookie_is_401(client):
    client.cookies.set("q2_session", "not-a-jwt")

    assert client.get("/me").status_code == 401


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://evil.example"}, {"Origin": "null"}],
                         ids=["no-origin", "other-origin", "null-origin"])
def test_cookie_post_without_a_matching_origin_is_403_without_model_call(client, model, headers):
    login(client, "u1001", "pw-u1001")

    response = client.post("/requests", json={"text": "ISSUE-2 已撤回"}, headers=headers)

    assert response.status_code == 403
    assert response.json() == MISMATCH
    assert model.calls == 0


def test_cookie_post_with_a_matching_origin_is_served(client):
    login(client, "u1001", "pw-u1001")

    response = client.post("/requests", json={"text": "ISSUE-2 已撤回"}, headers=ORIGIN)

    assert response.status_code == 200
    assert response.json()["proposal"]["kind"] == "request"


def test_bearer_post_needs_no_origin(client, tokens):
    response = client.post("/requests", json={"text": "ISSUE-2 已撤回"}, headers=tokens.headers("u1001"))

    assert response.status_code == 200


def test_bearer_wins_over_the_cookie(client, tokens):
    login(client, "u1001", "pw-u1001")

    assert client.get("/me", headers=tokens.headers("u1002")).json() == {"name": "李美玲"}
