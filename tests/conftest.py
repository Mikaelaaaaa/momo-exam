import pytest

from q1.store import OrderStore


@pytest.fixture
def store(tmp_path):
    return OrderStore(tmp_path / "orders.db")
