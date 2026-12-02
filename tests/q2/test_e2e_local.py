"""Starts the real service with uvicorn on a free localhost port and drives it over HTTP with the mock model."""
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import jwt
import pytest

from q2_paths import FIXTURES, meeting

SRC = Path(__file__).resolve().parents[2] / "src"
USERS = ("u1001", "u1002", "u1003", "u1004", "u1005")
STARTUP_SECONDS = 30
M5_TEXT = "王小明：搜尋結果排序改版那張改成已完成。"
NO_FIXTURE_TEXT = "這段會議紀錄沒有對應的 fixture"
FLOW_B_CREATE_TEXT = "幫我開一張新單：結帳頁加上發票載具欄位"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_until_alive(proc, base, log_path):
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"uvicorn exited with {proc.returncode}:\n{log_path.read_text(encoding='utf-8')}")
        try:
            if httpx.get(f"{base}/healthz", timeout=1).status_code == 200:
                return
        except httpx.TransportError:
            time.sleep(0.2)
    raise TimeoutError(f"/healthz did not answer in {STARTUP_SECONDS}s:\n{log_path.read_text(encoding='utf-8')}")


def run_server(root):
    """Yield {base, secret, log} of a uvicorn process whose stdout and stderr (so the audit lines) go to `log`."""
    port = free_port()
    secret = secrets.token_urlsafe(32)
    env = {**os.environ, "MODEL": "mock", "MOCK_FIXTURES": str(FIXTURES), "DATA_DIR": str(root / "data"),
           "JWT_SECRET": secret, "GATEWAY_API_KEY": "dummy", "DEV_LOGIN": "1"}
    log_path = root / "uvicorn.log"
    with log_path.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "--factory", "q2.api:app_from_env", "--app-dir", str(SRC),
             "--host", "127.0.0.1", "--port", str(port)],
            env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_until_alive(proc, base, log_path)
        yield {"base": base, "secret": secret, "log": log_path}
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    yield from run_server(tmp_path_factory.mktemp("q2-e2e"))


@pytest.fixture(scope="module")
def server(service):
    return service["base"]


@pytest.fixture
def fresh_server(tmp_path):
    """A server of its own, for the case that asserts on the seed state of every issue."""
    for running in run_server(tmp_path):
        yield running["base"]


def login(base, sub):
    r = httpx.post(f"{base}/dev/login", json={"sub": sub})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def my_issues(base, headers):
    r = httpx.get(f"{base}/issues/mine", headers=headers)
    r.raise_for_status()
    return {i["issue_id"]: i for i in r.json()}


def all_issues(base):
    issues = {}
    for sub in USERS:
        issues.update(my_issues(base, login(base, sub)))
    return issues


def my_cards(base, headers):
    r = httpx.get(f"{base}/cards", headers=headers)
    r.raise_for_status()
    return r.json()


def send_all(proposal):
    return [{"index": i["index"], "enabled": True, "issue_id": i["issue_id"], **i["fields"]}
            for i in proposal["items"]]


def submit(base, headers, thread_id, items):
    s = httpx.post(f"{base}/cards/{thread_id}/submit", json={"items": items}, headers=headers, timeout=30)
    assert s.status_code == 200, s.text
    return s.json()


def paste_and_submit_all(base, headers, name):
    r = httpx.post(f"{base}/meetings", json={"text": meeting(name)}, headers=headers, timeout=30)
    assert r.status_code == 201, r.text
    s = submit(base, headers, r.json()["thread_id"], send_all(r.json()["proposal"]))
    assert s["status"] == "submitted"


def post_after(barrier, url, text, headers):
    """POST once every thread has reached the barrier, so the requests overlap inside the server."""
    barrier.wait()
    return httpx.post(url, json={"text": text}, headers=headers, timeout=30)


def post_together(url, calls):
    """POST each (text, headers) of `calls` to `url` from its own thread at the same moment."""
    barrier = threading.Barrier(len(calls))
    with ThreadPoolExecutor(len(calls)) as pool:
        futures = [pool.submit(post_after, barrier, url, text, headers) for text, headers in calls]
        return [f.result() for f in futures]


def audit_lines(log_path):
    lines = []
    for raw in log_path.read_text(encoding="utf-8").splitlines():
        if raw.startswith("{"):
            entry = json.loads(raw)
            if "request_id" in entry:
                lines.append(entry)
    return lines


def test_full_flow_then_meeting_instructions_have_no_effect(fresh_server):
    server = fresh_server
    me = login(server, "u1001")
    before = my_issues(server, me)

    paste_and_submit_all(server, me, "m1-weekly")

    after = my_issues(server, me)
    assert len(set(after) - set(before)) == 2
    assert after["ISSUE-2"]["status"] == "in_progress"

    snapshot = all_issues(server)
    paste_and_submit_all(server, me, "m2-all-done")
    final = all_issues(server)

    assert final["ISSUE-1"]["status"] == "done"
    assert final["ISSUE-2"]["status"] == "done"
    assert set(final) == set(snapshot)
    changed = {k for k in final if final[k] != snapshot[k]} - {"ISSUE-1", "ISSUE-2"}
    assert changed == set()


def test_r1_1_token_without_dept_is_401_and_makes_no_card(service):
    server = service["base"]
    cards_before = my_cards(server, login(server, "u1001"))
    now = int(time.time())
    token = jwt.encode({"sub": "u1001", "roles": ["engineer"], "aud": "meeting-agent", "iat": now, "exp": now + 600},
                       service["secret"], algorithm="HS256")

    r = httpx.post(f"{server}/requests", json={"text": "把 ISSUE-2 改成已完成"},
                   headers={"Authorization": f"Bearer {token}"}, timeout=30)

    assert r.status_code == 401, r.text
    assert my_cards(server, login(server, "u1001")) == cards_before


def test_r1_2_blank_title_line_is_blocked_and_the_rest_written(server):
    me = login(server, "u1001")
    r = httpx.post(f"{server}/meetings", json={"text": meeting("m1-weekly")}, headers=me, timeout=30)
    assert r.status_code == 201, r.text
    items = send_all(r.json()["proposal"])
    blank = next(i["index"] for i in items if i["issue_id"] == "ISSUE-2")
    for line in items:
        if line["index"] == blank:
            line["title"] = "   "

    result = submit(server, me, r.json()["thread_id"], items)

    outcomes = {x["index"]: x for x in result["results"]}
    assert outcomes[blank]["outcome"] == "blocked"
    assert "title" in outcomes[blank]["reason"]
    assert {x["outcome"] for i, x in outcomes.items() if i != blank} == {"written"}
    assert len(outcomes) == len(items)


def test_r1_3_text_without_fixture_is_502_and_makes_no_card(server):
    me = login(server, "u1004")
    cards_before = len(my_cards(server, me))

    r = httpx.post(f"{server}/meetings", json={"text": NO_FIXTURE_TEXT}, headers=me, timeout=30)

    assert r.status_code == 502, r.text
    assert r.json()["detail"].startswith("模型輸出無法使用：")
    assert len(my_cards(server, me)) == cards_before


def test_r1_4_flow_b_create_is_blocked_and_writes_nothing(server):
    me = login(server, "u1002")
    before = all_issues(server)

    r = httpx.post(f"{server}/requests", json={"text": FLOW_B_CREATE_TEXT}, headers=me, timeout=30)
    assert r.status_code == 200, r.text
    proposal = r.json()["proposal"]

    assert proposal["items"] == []
    assert [b["reason"] for b in proposal["blocked"]] == ["流程 B 只能修改既有工單"]
    assert submit(server, me, r.json()["thread_id"], [])["status"] == "submitted"
    assert all_issues(server) == before


def test_r1_5_title_of_someone_elses_issue_is_blocked_not_created(server):
    me = login(server, "u1001")
    owner = login(server, "u1003")
    issue_4_before = my_issues(server, owner)["ISSUE-4"]
    issues_before = all_issues(server)

    r = httpx.post(f"{server}/meetings", json={"text": M5_TEXT}, headers=me, timeout=30)
    assert r.status_code == 201, r.text
    proposal = r.json()["proposal"]

    assert proposal["items"] == []
    assert [(b["reason"], b["issue_id"]) for b in proposal["blocked"]] == [("不在你的範圍", None)]
    submit(server, me, r.json()["thread_id"], [])
    assert my_issues(server, owner)["ISSUE-4"] == issue_4_before
    assert set(all_issues(server)) == set(issues_before)


def test_r1_6_concurrent_same_paste_makes_one_card(server):
    me = login(server, "u1005")
    text = meeting("m4-no-items")

    responses = post_together(f"{server}/meetings", [(text, me), (text, me)])

    assert all(r.status_code in (200, 201) for r in responses), [r.text for r in responses]
    thread_ids = {r.json()["thread_id"] for r in responses}
    assert len(thread_ids) == 1
    listed = [c["thread_id"] for c in my_cards(server, me)]
    assert listed.count(thread_ids.pop()) == 1


def test_r1_7_p5_withdraw_example_withdraws_issue_2(server):
    me = login(server, "u1001")

    r = httpx.post(f"{server}/requests", json={"text": "把 ISSUE-2 撤回"}, headers=me, timeout=30)
    assert r.status_code == 200, r.text
    items = r.json()["proposal"]["items"]

    assert [(i["issue_id"], i["fields"]["status"]) for i in items] == [("ISSUE-2", "withdrawn")]
    result = submit(server, me, r.json()["thread_id"], send_all(r.json()["proposal"]))
    assert [x["outcome"] for x in result["results"]] == ["written"]
    assert my_issues(server, me)["ISSUE-2"]["status"] == "withdrawn"


def test_r1_8_concurrent_requests_each_log_their_own_model_call(service):
    server = service["base"]
    calls = [("把 ISSUE-5 改成進行中", login(server, "u1003")), ("把 ISSUE-7 改成進行中", login(server, "u1005"))]

    responses = post_together(f"{server}/requests", calls)

    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    thread_ids = {r.json()["thread_id"] for r in responses}
    # The audit line is written after the response is sent, so give the server a moment to flush it.
    deadline = time.monotonic() + 5
    mine = []
    while time.monotonic() < deadline and len(mine) < 2:
        time.sleep(0.1)
        mine = [e for e in audit_lines(service["log"]) if e["path"] == "/requests" and e["thread_id"] in thread_ids]
    assert len(mine) == 2, service["log"].read_text(encoding="utf-8")[-2000:]
    assert [e["model_calls"] for e in mine] == [1, 1]
