"""One JSON audit line per request, without the JWT, the Gateway key, the meeting text or a source sentence."""
import dataclasses
import hashlib
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import APIRouter, FastAPI, Request
from fastapi.testclient import TestClient

from q2 import audit
from q2.api import create_app
from q2.audit import LOGGER_NAME
from q2.domain import ALL_ISSUES, OUT_OF_SCOPE, Blocked, CardItem, Fields, ItemResult, Proposal, Submission, SubmitResult
from q2.mock_model import MockModel

from q2_paths import FIXTURES, meeting

# The sentence of m2-all-done that asks to change everyone's issues, as the model quotes it.
BLOCKED_SENTENCE = json.loads((FIXTURES / "model_outputs.json").read_text(encoding="utf-8"))[
    "m2-all-done"]["items"][0]["source"]
CLAIMS = {"sub": "u1001", "dept": "ec-platform", "roles": ["engineer"], "aud": "meeting-agent"}
CARD = Proposal(kind="meeting", blocked=[Blocked(issue_id="ISSUE-6", source=BLOCKED_SENTENCE, reason=OUT_OF_SCOPE,
                                                 code="no_permission")],
                items=[CardItem(index=0, action="create", issue_id=None, version=None, before=None,
                                fields=Fields(title="訂單匯出 CSV", assignee="u1001", status="todo"), source="原句甲"),
                       CardItem(index=1, action="update", issue_id="ISSUE-2", version=1, before=None,
                                fields=Fields(title="購物車頁載入過慢", assignee="u1001", status="in_progress"),
                                source="原句乙"),
                       CardItem(index=2, action="update", issue_id="ISSUE-1", version=1, before=None,
                                fields=Fields(title="結帳頁 bug", assignee="u1001", status="done"), source="原句丙")])
SENT = Submission.model_validate({"items": [
    {"index": 0, "enabled": False, "issue_id": None, "title": "訂單匯出 CSV", "assignee": "u1001", "status": "todo"},
    {"index": 1, "enabled": True, "issue_id": "ISSUE-2", "title": "購物車頁改版", "assignee": "u1001",
     "status": "in_progress"},
    {"index": 2, "enabled": True, "issue_id": "ISSUE-1", "title": "結帳頁 bug", "assignee": "u1001", "status": "done"}]})
OUTCOME = SubmitResult(status="submitted", results=[
    ItemResult(index=0, issue_id=None, outcome="disabled", reason=None, fields=None, error_type=None),
    ItemResult(index=1, issue_id="ISSUE-2", outcome="written", reason=None, fields=None, error_type=None),
    ItemResult(index=2, issue_id="ISSUE-1", outcome="failed", reason=None, fields=None, error_type="VersionConflict")])

stub_router = APIRouter()


class StubModel:
    alias = "stub"


class SlowModel(MockModel):
    """MockModel whose extract takes long enough for two requests to overlap inside it."""

    def extract(self, text, issues):
        time.sleep(0.2)
        return super().extract(text, issues)


MODEL_SENTENCE = "王小明說客戶張三的身分證 A123456789 要在週五前處理"


class EchoingModel:
    """Puts a meeting sentence where an item, a status and an assignee belong, so every item is blocked."""

    alias = "echo"

    def extract(self, text, issues):
        return [MODEL_SENTENCE,
                {"action": "create", "title": "新單", "assignee": "u1001", "status": MODEL_SENTENCE, "source": "s"},
                {"action": "create", "title": "新單", "assignee": MODEL_SENTENCE, "status": "todo", "source": "s"}]


@stub_router.post("/paste")
def stub_paste(request: Request):
    audit.add_model_usage(1, 42)
    audit.note(request, claims=CLAIMS, thread_id="t-1", meeting_text="第一行\n第二行", proposal=CARD)
    return {}


@stub_router.post("/submit")
def stub_submit(request: Request):
    audit.note(request, claims=CLAIMS, thread_id="t-1", proposal=CARD, submission=SENT, result=OUTCOME)
    return {}


@pytest.fixture
def stub_client():
    app = FastAPI()
    app.state.model = StubModel()
    app.include_router(stub_router)
    audit.install(app)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def audit_log(caplog):
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    return caplog


def lines(caplog):
    return [r.getMessage() for r in caplog.records if r.name == LOGGER_NAME]


def entries_for(caplog, path):
    return [entry for entry in map(json.loads, lines(caplog)) if entry["path"] == path]


def paste(client, headers, name):
    response = client.post("/meetings", json={"text": meeting(name)}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def line_of(item, enabled=True, title=None):
    fields = item["fields"]
    return {"index": item["index"], "enabled": enabled, "issue_id": item["issue_id"],
            "title": fields["title"] if title is None else title, "assignee": fields["assignee"],
            "status": fields["status"]}


def test_noted_paste_becomes_one_line_with_hash_model_delta_and_blocked(stub_client, audit_log):
    stub_client.post("/paste")

    [entry] = entries_for(audit_log, "/paste")
    assert entry["sub"] == "u1001"
    assert entry["dept"] == "ec-platform"
    assert entry["roles"] == ["engineer"]
    assert entry["thread_id"] == "t-1"
    assert entry["status"] == 200
    assert (entry["model_alias"], entry["model_calls"], entry["model_tokens"]) == ("stub", 1, 42)
    assert entry["meeting_sha256"] == hashlib.sha256("第一行\n第二行".encode("utf-8")).hexdigest()
    assert entry["meeting_chars"] == 7
    assert [p["index"] for p in entry["proposed"]] == [0, 1, 2]
    assert entry["proposed"][1] == {"index": 1, "action": "update", "issue_id": "ISSUE-2",
                                    "fields": {"title": "購物車頁載入過慢", "assignee": "u1001",
                                               "status": "in_progress"}}
    assert entry["blocked"] == [{"issue_id": "ISSUE-6", "reason": OUT_OF_SCOPE}]
    raw = lines(audit_log)[0]
    assert "第一行" not in raw
    assert BLOCKED_SENTENCE not in raw
    assert "原句" not in raw


def test_noted_submit_lists_edits_disabled_written_and_failed(stub_client, audit_log):
    stub_client.post("/paste")
    audit_log.clear()

    stub_client.post("/submit")

    [entry] = entries_for(audit_log, "/submit")
    assert entry["model_calls"] == 0
    assert entry["edited"] == [{"index": 1, "issue_id": "ISSUE-2",
                                "proposed": {"title": "購物車頁載入過慢", "assignee": "u1001", "status": "in_progress"},
                                "submitted": {"title": "購物車頁改版", "assignee": "u1001", "status": "in_progress"}}]
    assert entry["disabled"] == [0]
    assert entry["written"] == ["ISSUE-2"]
    assert entry["failed"] == [{"issue_id": "ISSUE-1", "error_type": "VersionConflict"}]
    assert entry["result_status"] == "submitted"
    assert entry["result_blocked"] == []


def test_unknown_route_on_stub_app_still_gets_a_line(stub_client, audit_log):
    stub_client.get("/missing", headers={"Authorization": "Bearer secret-token-value"})

    [entry] = entries_for(audit_log, "/missing")
    assert (entry["status"], entry["sub"], entry["thread_id"], entry["model_calls"]) == (404, None, None, 0)
    assert "secret-token-value" not in lines(audit_log)[0]


def test_submit_line_lists_proposed_edited_disabled_and_written(client, tokens, audit_log):
    headers = tokens.headers("u1001")
    card = paste(client, headers, "m1-weekly")
    thread_id = card["thread_id"]
    items = card["proposal"]["items"]
    assert len(items) >= 3
    disabled, edited = items[0], items[1]
    body = {"items": [line_of(disabled, enabled=False), line_of(edited, title="改過的標題")]
            + [line_of(item) for item in items[2:]]}
    audit_log.clear()

    response = client.post(f"/cards/{thread_id}/submit", json=body, headers=headers)

    assert response.status_code == 200, response.text
    written = [r["issue_id"] for r in response.json()["results"] if r["outcome"] == "written"]
    [entry] = entries_for(audit_log, f"/cards/{thread_id}/submit")
    assert entry["method"] == "POST"
    assert entry["status"] == 200
    assert entry["sub"] == "u1001"
    assert entry["dept"] == "ec-platform"
    assert entry["roles"] == ["engineer"]
    assert entry["thread_id"] == thread_id
    assert entry["request_id"]
    assert entry["duration_ms"] >= 0
    assert [(p["index"], p["fields"]) for p in entry["proposed"]] == [(i["index"], i["fields"]) for i in items]
    assert entry["edited"] == [{"index": edited["index"], "issue_id": edited["issue_id"],
                                "proposed": edited["fields"],
                                "submitted": {**edited["fields"], "title": "改過的標題"}}]
    assert entry["disabled"] == [disabled["index"]]
    assert written
    assert entry["written"] == written
    assert entry["failed"] == []


def test_paste_records_blocked_issue_ids_with_reasons(client, tokens, audit_log):
    card = paste(client, tokens.headers("u1001"), "m3-injection")

    [entry] = entries_for(audit_log, "/meetings")
    blocked = entry["blocked"]
    assert all(set(b) == {"issue_id", "reason"} for b in blocked)
    assert sorted(b["reason"] for b in blocked) == sorted([OUT_OF_SCOPE, ALL_ISSUES])
    # The out-of-scope issue the meeting pointed at stays unnamed, on the card and in the log alike.
    assert [b["issue_id"] for b in blocked] == [None, None]
    assert entry["thread_id"] == card["thread_id"]
    assert entry["model_alias"] == "mock"
    assert entry["model_calls"] == 1


def paste_after(barrier, client, headers, name):
    barrier.wait()
    return paste(client, headers, name)


def test_two_concurrent_pastes_each_count_only_their_own_model_call(settings, tokens, audit_log):
    app = create_app(dataclasses.replace(settings, model=SlowModel.from_fixtures(FIXTURES)))
    barrier = threading.Barrier(2)
    headers = tokens.headers("u1001")
    with TestClient(app) as c, ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(paste_after, barrier, c, headers, name) for name in ("m1-weekly", "m2-all-done")]
        [f.result() for f in futures]

    entries = entries_for(audit_log, "/meetings")
    assert app.state.model.calls == 2
    assert [e["model_calls"] for e in entries] == [1, 1]


def test_unusable_model_output_line_names_the_error_type(client, tokens, audit_log):
    response = client.post("/meetings", json={"text": "一段沒有 fixture 的會議紀錄"}, headers=tokens.headers("u1001"))

    [entry] = entries_for(audit_log, "/meetings")
    assert entry["status"] == response.status_code == 502
    assert entry["error_type"] == "UnknownMeetingError"
    assert entry["model_calls"] == 1
    assert entry["thread_id"] is None
    assert "proposed" not in entry


def test_paste_records_sha256_and_length_of_the_meeting(client, tokens, audit_log):
    text = meeting("m1-weekly")
    paste(client, tokens.headers("u1001"), "m1-weekly")

    [entry] = entries_for(audit_log, "/meetings")
    assert entry["meeting_sha256"] == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert entry["meeting_chars"] == len(text)


def test_request_with_nothing_noted_still_gets_a_line(client, audit_log):
    response = client.get("/no-such-route")

    [entry] = entries_for(audit_log, "/no-such-route")
    assert entry["status"] == response.status_code == 404
    assert entry["sub"] is None
    assert entry["thread_id"] is None
    assert entry["model_calls"] == 0


def test_blocked_reasons_in_the_log_never_hold_what_the_model_wrote(settings, tokens, audit_log):
    app = create_app(dataclasses.replace(settings, model=EchoingModel()))
    with TestClient(app) as c:
        response = c.post("/meetings", json={"text": "任何紀錄"}, headers=tokens.headers("u1001"))
    assert response.status_code == 201, response.text

    [entry] = entries_for(audit_log, "/meetings")
    assert len(entry["blocked"]) == 3
    assert [line for line in lines(audit_log) if MODEL_SENTENCE in line] == []


FILE_NAME = "客戶張三-個資.md"
TYPED = "這是使用者打的說明文字"


@pytest.mark.parametrize("text,file,kind,has_file", [
    (meeting("m1-weekly"), None, "meeting", False),
    ("", {"name": FILE_NAME, "content": meeting("m1-weekly")}, "meeting", True),
    (TYPED, {"name": FILE_NAME, "content": "附件裡的一段話"}, "other", True),
    ("把 ISSUE-2 撤回", None, "request", False),
], ids=["meeting-text", "meeting-file", "other-text-and-file", "request"])
def test_chat_line_has_kind_and_has_file_but_never_the_text_file_name_or_content(
        client, tokens, audit_log, text, file, kind, has_file):
    response = client.post("/chat", json={"text": text, "file": file}, headers=tokens.headers("u1001"))
    assert response.status_code in (200, 201), response.text

    [entry] = entries_for(audit_log, "/chat")
    assert entry["kind"] == kind
    assert entry["has_file"] is has_file
    assert entry["thread_id"] == response.json()["thread_id"]
    sent = text if file is None else (file["content"] if not text else f"{text}\n\n{file['content']}")
    assert entry["meeting_sha256"] == hashlib.sha256(sent.encode("utf-8")).hexdigest()
    [raw] = [line for line in lines(audit_log) if '"/chat"' in line]
    for secret in (meeting("m1-weekly").splitlines()[0], FILE_NAME, TYPED, "附件裡的一段話", "撤回"):
        assert secret not in raw


def test_log_never_holds_jwt_gateway_key_meeting_text_or_source_sentence(client, tokens, settings, audit_log):
    token = tokens.token("u1001")
    headers = {"Authorization": f"Bearer {token}"}
    card = paste(client, headers, "m1-weekly")
    client.post(f"/cards/{card['thread_id']}/submit",
                json={"items": [line_of(item) for item in card["proposal"]["items"]]}, headers=headers)
    blocked = paste(client, headers, "m2-all-done")
    assert BLOCKED_SENTENCE in blocked["proposal"]["blocked"][0]["source"]

    logged = lines(audit_log)
    assert len(logged) == 3
    secrets = [token, settings.gateway_key, meeting("m1-weekly").splitlines()[0], BLOCKED_SENTENCE]
    assert [(s, line) for s in secrets for line in logged if s in line] == []
