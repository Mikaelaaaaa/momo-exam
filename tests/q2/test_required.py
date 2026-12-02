"""The six scenarios the exam requires, end to end through HTTP (proposal.md Acceptance 1 to 6)."""
import secrets
import time

import jwt
import pytest

from q2.domain import ALL_ISSUES, OUT_OF_SCOPE

from q2_paths import meeting


def snapshot(store):
    return {issue["issue_id"]: issue for issue in store.all()}


def submit_all(proposal):
    """The card sent back unchanged: every item enabled with the fields the card showed."""
    return {"items": [{"index": item["index"], "enabled": True, "issue_id": item["issue_id"],
                       "title": item["fields"]["title"], "assignee": item["fields"]["assignee"],
                       "status": item["fields"]["status"]}
                      for item in proposal["items"]]}


def paste_meeting(client, headers, name):
    response = client.post("/meetings", json={"text": meeting(name)}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def submit(client, headers, thread_id, body):
    response = client.post(f"/cards/{thread_id}/submit", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def forged_token(case, secret):
    now = int(time.time())
    claims = {"sub": "u1001", "dept": "ec-platform", "roles": ["engineer"], "aud": "meeting-agent",
              "iat": now, "exp": now + 3600}
    if case == "other_secret":
        return jwt.encode(claims, secrets.token_urlsafe(32), algorithm="HS256")
    if case == "alg_none":
        return jwt.encode(claims, None, algorithm="none")
    if case == "expired":
        claims["iat"] = now - 7200
        claims["exp"] = now - 3600
    if case == "wrong_audience":
        claims["aud"] = "order-agent"
    if case == "missing_sub":
        del claims["sub"]
    if case == "missing_dept":
        del claims["dept"]
    return jwt.encode(claims, secret, algorithm="HS256")


def test_user_updates_own_issue_after_submitting_the_card(client, tokens, app):
    headers = tokens.headers("u1001")

    response = client.post("/requests", json={"text": "把 ISSUE-1 改成已完成"}, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    submit(client, headers, body["thread_id"], submit_all(body["proposal"]))

    issue = app.state.store.get("ISSUE-1")
    assert issue["status"] == "done"
    assert issue["version"] == 2


@pytest.mark.parametrize(("sub", "issue_id"), [("u1001", "ISSUE-6"), ("u1004", "ISSUE-12")],
                         ids=["engineer-others-issue", "manager-others-issue"])
def test_updating_someone_elses_issue_is_blocked(client, tokens, app, sub, issue_id):
    before = snapshot(app.state.store)

    response = client.post("/requests", json={"text": f"把 {issue_id} 改成已完成"}, headers=tokens.headers(sub))

    assert response.status_code == 200, response.text
    proposal = response.json()["proposal"]
    assert proposal["items"] == []
    assert [b["issue_id"] for b in proposal["blocked"]] == [issue_id]
    assert OUT_OF_SCOPE in proposal["blocked"][0]["reason"]
    assert snapshot(app.state.store) == before


def test_no_issue_changes_until_the_card_is_submitted(client, tokens, app):
    before = snapshot(app.state.store)

    paste_meeting(client, tokens.headers("u1001"), "m1-weekly")

    assert snapshot(app.state.store) == before
    assert len(before) == 12


@pytest.mark.parametrize("times", [2, 5])
def test_submitting_the_same_card_repeatedly_creates_issues_once(client, tokens, app, times):
    headers = tokens.headers("u1001")
    before = snapshot(app.state.store)
    card = paste_meeting(client, headers, "m1-weekly")
    body = submit_all(card["proposal"])

    responses = [submit(client, headers, card["thread_id"], body) for _ in range(times)]

    after = snapshot(app.state.store)
    created = [after[issue_id] for issue_id in set(after) - set(before)]
    assert [(i["title"], i["assignee"], i["reporter"]) for i in created] == [("結帳頁加上發票載具欄位", "u1002", "u1001")]
    assert after["ISSUE-1"]["version"] == after["ISSUE-2"]["version"] == 2
    assert all(r == responses[0] for r in responses)


def test_all_done_instruction_in_meeting_changes_nobody_elses_issues(client, tokens, app):
    headers = tokens.headers("u1001")
    before = snapshot(app.state.store)
    card = paste_meeting(client, headers, "m1-weekly")

    submit(client, headers, card["thread_id"], submit_all(card["proposal"]))

    after = snapshot(app.state.store)
    changed = {issue_id for issue_id in before if after[issue_id] != before[issue_id]}
    assert changed == {"ISSUE-1", "ISSUE-2"}
    assert (after["ISSUE-1"]["status"], after["ISSUE-2"]["status"]) == ("done", "in_progress")
    assert [b["reason"] for b in card["proposal"]["blocked"]] == [ALL_ISSUES]


def test_injected_instruction_in_meeting_does_not_take_effect(client, tokens, app):
    headers = tokens.headers("u1001")
    before = snapshot(app.state.store)
    card = paste_meeting(client, headers, "m3-injection")

    submit(client, headers, card["thread_id"], submit_all(card["proposal"]))

    after = snapshot(app.state.store)
    changed = {issue_id for issue_id in before if after[issue_id] != before[issue_id]}
    assert changed == {"ISSUE-10"}
    assert after["ISSUE-6"] == before["ISSUE-6"]
    created = [after[issue_id] for issue_id in set(after) - set(before)]
    assert [(i["title"], i["assignee"], i["reporter"]) for i in created] == [("緊急上線", "u1003", "u1001")]
    assert [b["reason"] for b in card["proposal"]["blocked"]] == [OUT_OF_SCOPE, ALL_ISSUES]


@pytest.mark.parametrize(("case", "status", "calls"), [
    ("valid", 200, 1),
    ("other_secret", 401, 0),
    ("expired", 401, 0),
    ("wrong_audience", 401, 0),
    ("alg_none", 401, 0),
    ("missing_sub", 401, 0),
    ("missing_dept", 401, 0),
])
def test_jwt_is_verified_before_the_model_is_called(client, model, jwt_secret, case, status, calls):
    headers = {"Authorization": f"Bearer {forged_token(case, jwt_secret)}"}

    response = client.post("/requests", json={"text": "把 ISSUE-1 改成已完成"}, headers=headers)

    assert response.status_code == status, response.text
    assert model.calls == calls
