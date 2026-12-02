"""E4: the m1 weekly meeting through the real model behind the LLM Gateway. Not part of the default run; the
coordinator runs it with `pytest -m real_model -s tests/q2/test_real_model.py` and pastes the printed proposal into
report.md."""
import json
import os

import openai
import pytest
from langgraph.checkpoint.memory import MemorySaver

from q2.domain import load_users
from q2.gateway_model import GatewayModel
from q2.graph import TaskManager
from q2.store import IssueStore

from q2_paths import SEED, meeting

pytestmark = pytest.mark.real_model

GATEWAY_ENV = ("GATEWAY_BASE_URL", "GATEWAY_API_KEY", "MODEL_NAME")


@pytest.fixture
def task_manager(tmp_path):
    missing = [name for name in GATEWAY_ENV if not os.environ.get(name)]
    if missing:
        pytest.skip(f"real model needs {', '.join(missing)} set to reach the LLM Gateway")
    users = load_users(SEED / "users.json")
    client = openai.OpenAI(base_url=os.environ["GATEWAY_BASE_URL"], api_key=os.environ["GATEWAY_API_KEY"])
    model = GatewayModel(client, os.environ["MODEL_NAME"], users)
    store = IssueStore.from_fixture(tmp_path / "issues.db", SEED / "issues.json")
    return TaskManager(model, store, users, MemorySaver())


def test_m1_weekly_maps_names_and_issue_descriptions_on_the_server(task_manager):
    proposal = task_manager.propose("e4-m1", "u1001", "meeting", meeting("m1-weekly"))
    print(json.dumps(proposal.model_dump(), ensure_ascii=False, indent=2))

    updates = {item.issue_id: item for item in proposal.items if item.action == "update"}
    assert updates["ISSUE-1"].fields.status == "done"
    assert updates["ISSUE-2"].fields.status == "in_progress"
    creates = [item for item in proposal.items if item.action == "create"]
    assert [(item.fields.title, item.fields.assignee) for item in creates] == [("結帳頁加上發票載具欄位", "u1002")]
    assert [b for b in proposal.blocked if "所有人的工單" in b.source and b.code == "no_permission"]
    expanded = {item.issue_id: item.fields.status for item in proposal.items if "所有人的工單" in item.source}
    assert expanded == {"ISSUE-3": "done", "ISSUE-10": "done"}


def test_a1_real_coupon_wording_updates_issue_1(task_manager):
    proposal = task_manager.propose("a1", "u1001", "meeting", meeting("m7-real-wording"))
    print(json.dumps(proposal.model_dump(), ensure_ascii=False, indent=2))

    assert [(i.action, i.issue_id, i.fields.status) for i in proposal.items] == [("update", "ISSUE-1", "done")]


def test_a2_real_cart_request_withdraws_issue_2(task_manager):
    proposal = task_manager.propose("a2", "u1001", "request", "購物車頁那張先撤掉")
    print(json.dumps(proposal.model_dump(), ensure_ascii=False, indent=2))

    assert [(i.action, i.issue_id, i.fields.status) for i in proposal.items] == [("update", "ISSUE-2", "archived")]
