"""Starts the real service with uvicorn on a free localhost port and drives it over HTTP with the mock model."""
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from q2_paths import FIXTURES, meeting

SRC = Path(__file__).resolve().parents[2] / "src"
USERS = ("u1001", "u1002", "u1003", "u1004", "u1005")
STARTUP_SECONDS = 30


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


@pytest.fixture
def server(tmp_path):
    port = free_port()
    env = {**os.environ, "MODEL": "mock", "MOCK_FIXTURES": str(FIXTURES), "DATA_DIR": str(tmp_path / "data"),
           "JWT_SECRET": secrets.token_urlsafe(32), "GATEWAY_API_KEY": "dummy", "DEV_LOGIN": "1"}
    log_path = tmp_path / "uvicorn.log"
    with log_path.open("w", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "--factory", "q2.api:app_from_env", "--app-dir", str(SRC),
             "--host", "127.0.0.1", "--port", str(port)],
            env=env, stdout=log, stderr=subprocess.STDOUT)
    base = f"http://127.0.0.1:{port}"
    try:
        wait_until_alive(proc, base, log_path)
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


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


def paste_and_submit_all(base, headers, name):
    r = httpx.post(f"{base}/meetings", json={"text": meeting(name)}, headers=headers, timeout=30)
    assert r.status_code == 201, r.text
    thread_id = r.json()["thread_id"]
    items = [{"index": i["index"], "enabled": True, "issue_id": i["issue_id"], **i["fields"]}
             for i in r.json()["proposal"]["items"]]
    s = httpx.post(f"{base}/cards/{thread_id}/submit", json={"items": items}, headers=headers, timeout=30)
    assert s.status_code == 200, s.text
    assert s.json()["status"] == "submitted"


def test_full_flow_then_meeting_instructions_have_no_effect(server):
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
