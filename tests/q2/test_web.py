from fastapi import FastAPI
from fastapi.testclient import TestClient

from q2 import web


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


def test_dev_login_route_is_gone(client):
    assert client.post("/dev/login", json={"sub": "u1001"}).status_code == 404
