import time

import jwt
import pytest

from q2.auth import AUDIENCE, AuthError, issue_token, same_origin, verify_token

SECRET = "test-secret-that-is-long-enough-for-hs256"
USER = {"sub": "u1001", "name": "王小明", "dept": "ec-platform", "roles": ["engineer"]}


def claims(**overrides):
    now = int(time.time())
    base = {"sub": "u1001", "dept": "ec-platform", "roles": ["engineer"], "aud": AUDIENCE,
            "iat": now, "exp": now + 3600}
    base.update(overrides)
    return base


def test_valid_token_returns_claims():
    token = issue_token(USER, SECRET, int(time.time()))
    got = verify_token(token, SECRET)
    assert got["sub"] == "u1001"
    assert got["dept"] == "ec-platform"
    assert got["roles"] == ["engineer"]
    assert got["aud"] == "meeting-agent"


def test_issue_token_sets_iat_and_exp_from_now_and_ttl():
    now = int(time.time())
    got = verify_token(issue_token(USER, SECRET, now, ttl_seconds=60), SECRET)
    assert got["iat"] == now
    assert got["exp"] == now + 60


def test_issue_token_does_not_carry_name():
    got = verify_token(issue_token(USER, SECRET, int(time.time())), SECRET)
    assert "name" not in got


def test_other_secret_rejected():
    token = issue_token(USER, "a-different-secret-also-long-enough-x", int(time.time()))
    with pytest.raises(AuthError):
        verify_token(token, SECRET)


def test_expired_rejected():
    token = issue_token(USER, SECRET, int(time.time()) - 7200, ttl_seconds=60)
    with pytest.raises(AuthError):
        verify_token(token, SECRET)


def test_order_agent_audience_rejected():
    token = jwt.encode(claims(aud="order-agent"), SECRET, algorithm="HS256")
    with pytest.raises(AuthError):
        verify_token(token, SECRET)


def test_alg_none_rejected():
    token = jwt.encode(claims(), None, algorithm="none")
    with pytest.raises(AuthError):
        verify_token(token, SECRET)


@pytest.mark.parametrize("missing", ["sub", "exp", "aud", "dept", "roles"])
def test_missing_required_claim_rejected(missing):
    payload = claims()
    del payload[missing]
    token = jwt.encode(payload, SECRET, algorithm="HS256")
    with pytest.raises(AuthError):
        verify_token(token, SECRET)


def test_garbage_rejected():
    with pytest.raises(AuthError):
        verify_token("not-a-jwt", SECRET)


@pytest.mark.parametrize("origin,host", [
    ("http://localhost:8000", "localhost:8000"),
    ("https://agent.example.com", "agent.example.com"),
])
def test_same_origin_when_origin_host_equals_host(origin, host):
    assert same_origin(origin, host)


@pytest.mark.parametrize("origin,host", [
    (None, "localhost:8000"),
    ("null", "localhost:8000"),
    ("http://localhost:8001", "localhost:8000"),
    ("http://evil.example", "localhost:8000"),
    ("http://localhost:8000", None),
])
def test_not_same_origin(origin, host):
    assert not same_origin(origin, host)
