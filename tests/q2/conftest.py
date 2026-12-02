import secrets
import time

import pytest
from fastapi.testclient import TestClient

from q2.api import Settings, create_app
from q2.auth import issue_token
from q2.domain import load_users
from q2.mock_model import MockModel
from q2.passwords import hash_password

from q2_paths import FIXTURES, SEED

GATEWAY_KEY = "gw-test-key-must-never-be-logged"


class Tokens:
    def __init__(self, users, secret):
        self.users = users
        self.secret = secret

    def token(self, sub):
        return issue_token(self.users[sub], self.secret, int(time.time()))

    def headers(self, sub):
        return {"Authorization": f"Bearer {self.token(sub)}"}


@pytest.fixture
def users():
    return load_users(SEED / "users.json")


@pytest.fixture
def model():
    return MockModel.from_fixtures(FIXTURES)


@pytest.fixture
def jwt_secret():
    return secrets.token_urlsafe(32)


@pytest.fixture(scope="session")
def passwords():
    """sub to scrypt hash of f"pw-{sub}" for every seed user. Session-scoped because scrypt is slow on purpose."""
    return {sub: hash_password(f"pw-{sub}") for sub in load_users(SEED / "users.json")}


@pytest.fixture
def settings(tmp_path, model, users, jwt_secret, passwords):
    return Settings(jwt_secret=jwt_secret, gateway_key=GATEWAY_KEY, data_dir=tmp_path / "data",
                    passwords=passwords, cookie_secure=False, model=model, users=users)


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def tokens(users, jwt_secret):
    return Tokens(users, jwt_secret)
