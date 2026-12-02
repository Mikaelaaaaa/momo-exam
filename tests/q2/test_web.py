import dataclasses

from fastapi import FastAPI
from fastapi.testclient import TestClient

from q2 import web
from q2.api import create_app
from q2.auth import verify_token


def web_only(settings):
    """The web router alone, so its contract is tested without the rest of the API."""
    app = FastAPI()
    app.state.settings = settings
    app.include_router(web.router)
    return TestClient(app)


def test_index_serves_the_static_page(settings):
    response = web_only(settings).get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "<script>" in response.text


def test_dev_login_is_404_when_disabled(settings):
    response = web_only(settings).post("/dev/login", json={"sub": "u1001"})

    assert response.status_code == 404


def test_dev_login_unknown_sub_is_404(settings):
    client = web_only(dataclasses.replace(settings, dev_login=True))

    assert client.post("/dev/login", json={"sub": "u9999"}).status_code == 404


def test_dev_login_issues_a_token_for_the_user(settings, jwt_secret):
    client = web_only(dataclasses.replace(settings, dev_login=True))

    response = client.post("/dev/login", json={"sub": "u1001"})

    assert response.status_code == 200
    assert verify_token(response.json()["token"], jwt_secret)["sub"] == "u1001"


def test_dev_login_token_calls_the_api(settings):
    with TestClient(create_app(dataclasses.replace(settings, dev_login=True))) as client:
        token = client.post("/dev/login", json={"sub": "u1001"}).json()["token"]
        response = client.get("/issues/mine", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200


def test_dev_login_is_404_in_the_full_app_when_disabled(settings):
    with TestClient(create_app(settings)) as client:
        assert client.post("/dev/login", json={"sub": "u1001"}).status_code == 404
