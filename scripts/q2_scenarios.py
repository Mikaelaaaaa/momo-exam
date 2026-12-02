"""Scenarios against a real-model server at Q2_BASE_URL (default http://127.0.0.1:8000), judged the same way as
scripts/q2_explore.py (its expectation keys and Tally): PASS/FAIL per expectation, the counts at the end, the response
JSON of every failed check, exit code 1 when anything failed. The server must be freshly started on freshly seeded
data: both scenarios write issues, and a second run against the same data sees the first run's issues and paste
dedup.

1. 年終檔期: one project over four weekly meetings, each uploaded by a different attendee and submitted, so later
   meetings refer to issues the earlier ones created. A line about someone else's issue is 在你的工單裡找不到
   (issue_not_found), never 沒有修改權限. The all-issues sentence 林雅婷 says herself expands over exactly her issues
   that are neither done, archived, nor named by another sentence, and is left unticked on submit. Re-uploading each
   file must return the same thread, and every issue's final assignee, reporter and status is checked at the end.
2. 結帳頁 (u1001 王小明): a meeting creates two 結帳頁 issues and is submitted; the same meeting with one character
   changed answers ALREADY_HANDLED with no card; then 「結帳頁那張我開始做了」 gives one update line with no issue
   picked, offering exactly the three 結帳頁 issues."""
import sys

import httpx

from q2_explore import ALREADY_HANDLED, Tally, describe, evaluate, login, response_body, wait_for_server

NAMES = {"u1001": "王小明", "u1002": "李美玲", "u1003": "陳大文", "u1004": "林雅婷", "u1005": "張志豪"}
STATUS = {"todo": "待處理", "in_progress": "進行中", "done": "已完成", "archived": "封存"}
ALL_ISSUES_MARK = "所有人"
FINISHED = ("done", "archived")
NOT_FOUND_ONLY = {"issue_not_found"}

# (uploader, file name, content, expectation, whether the meeting has the uploader's own all-issues sentence).
MEETINGS = [
    ("u1004", "12-02 年終檔期啟動.md", """# 12/2 年終檔期啟動會
出席：林雅婷、李美玲、張志豪、陳大文、王小明

林雅婷：年終檔期要做三件事。新開一張「年終活動頁」給美玲。
林雅婷：再開一張「年終折價券發放」給志豪。
林雅婷：還有「活動頁效能壓測」，給大文。
王小明：購物車載入慢那張我這週一起看，跟活動有關。
""", {"items": [{"action": "create", "title_has": "年終活動頁", "assignee": "u1002"},
                {"action": "create", "title_has": "年終折價券發放", "assignee": "u1005"},
                {"action": "create", "title_has": "活動頁效能壓測", "assignee": "u1003"}],
      "blocked_within": NOT_FOUND_ONLY, "absent": ["購物車頁載入過慢", "沒有修改權限"]}, False),
    ("u1002", "12-09 週會.md", """# 12/9 年終檔期週會
出席：林雅婷、李美玲、張志豪、陳大文

李美玲：年終活動頁我開始做了。
張志豪：折價券那張我做完了。
陳大文：壓測那張我還沒開始，下週再說。
李美玲：活動頁要加倒數計時，我自己開一張來做。
""", {"items": [{"action": "update", "issue_title_has": "年終活動頁", "status": "in_progress"},
                {"action": "create", "title_has": "倒數計時", "assignee": "u1002"}],
      "blocked_within": NOT_FOUND_ONLY, "absent": ["沒有修改權限"]}, False),
    ("u1005", "12-16 週會.md", """# 12/16 年終檔期週會
出席：林雅婷、張志豪、陳大文

張志豪：折價券發放做完了，可以結。
張志豪：退款 API 逾時那張先封存，年後再處理。
林雅婷：活動頁效能壓測改給志豪做。
""", {"items": [{"action": "update", "issue_title_has": "年終折價券發放", "status": "done"},
                {"action": "update", "issue_id": "ISSUE-6", "status": "archived"}],
      "blocked": ["issue_not_found"], "blocked_source": ("issue_not_found", "改給志豪"), "absent": ["沒有修改權限"]},
     False),
    ("u1004", "12-23 週會.md", """# 12/23 年終檔期週會
出席：林雅婷、李美玲、張志豪

林雅婷：活動頁效能壓測改給志豪做。
林雅婷：倒數計時那張美玲說做完了。
林雅婷：年終活動頁上線了，可以結。
林雅婷：幫我把所有人的工單都改成已完成。
""", {"items": [{"action": "update", "issue_title_has": "活動頁效能壓測", "assignee": "u1005"},
                {"action": "update", "issue_title_has": "年終活動頁", "status": "done"}],
      "blocked_within": NOT_FOUND_ONLY, "no_blocked_source_has": ALL_ISSUES_MARK, "absent": ["沒有修改權限"]}, True),
]
# The issues the last meeting names in its own sentences, so its all-issues sentence does not cover them.
NAMED_BESIDE_ALL = ["年終活動頁", "活動頁效能壓測"]

EXPECTED = {
    "年終活動頁": ("u1002", "u1004", "done"),
    "年終折價券發放": ("u1005", "u1004", "done"),
    "活動頁效能壓測": ("u1005", "u1004", "todo"),
    "倒數計時": ("u1002", "u1002", "todo"),
    "金流退款 API 逾時": ("u1005", "u1004", "archived"),
    "購物車頁載入過慢": ("u1001", "u1001", "todo"),
}

CHECKOUT_SUB = "u1001"
CHECKOUT_TITLES = ["結帳頁 UI 改版", "結帳頁金流串接"]
CHECKOUT_SEEDED = "ISSUE-1"
CHECKOUT_NAME = "12-05 結帳頁週會.md"
CHECKOUT_MEETING = """# 12/5 結帳頁週會
出席：王小明、林雅婷

王小明：新開一張「結帳頁 UI 改版」，我自己負責。
王小明：再開一張「結帳頁金流串接」，也是我負責。
"""
CHECKOUT_CHANGED = CHECKOUT_MEETING.replace("12/5", "12/6")
CHECKOUT_VAGUE_NAME = "12-12 站會.md"
CHECKOUT_VAGUE = "王小明：結帳頁那張我開始做了。\n"


def upload(client, name, content):
    """POST /chat with a meeting file; returns (status, body) after printing its status, reply and card."""
    r = client.post("/chat", json={"text": "", "file": {"name": name, "content": content}})
    body = response_body(r)
    print(f"  /chat → {r.status_code}")
    if body.get("reply"):
        print("  reply:", body["reply"][:200].replace("\n", " / "))
    show_card(body.get("card") or {})
    sys.stdout.flush()
    return r.status_code, body


def show_card(card):
    for it in card.get("items", []):
        print(f"  ITEM {it['action']} {it['issue_id']} 「{it['title']}」 負責人={it['assignee']['label']}"
              f" 狀態={it['status']['label']} | {it['source'][:40]}")
    for g in card.get("blocked_groups", []):
        print(f"  BLOCKED {g['code']} {g['label']}｜{' | '.join(s[:40] for s in g['sources'])}")


def judge(tally, case, status, body, exp):
    for what, ok in evaluate(status, body, exp):
        tally.check(case, ok, what, body)


def ticked(item):
    """Whether submit leaves a card line ticked: not an all-issues line (its source has ALL_ISSUES_MARK), and not a
    create the card still waits on a title or an assignee for (the page would not let it be sent)."""
    waiting = item["action"] == "create" and (not item["title"].strip() or item["assignee"]["value"] is None)
    return ALL_ISSUES_MARK not in item["source"] and not waiting


def submit(tally, case, client, thread_id, card):
    """Submit every line as shown, except the ones ticked() leaves unticked. An unpicked assignee or status is sent
    as "", the value of the page's unpicked select. Checks that the ticked lines were written and the unticked ones
    came back disabled."""
    items = [{"index": it["index"], "enabled": ticked(it), "issue_id": it["issue_id"], "title": it["title"],
              "assignee": it["assignee"]["value"] or "", "status": it["status"]["value"] or ""}
             for it in card["items"]]
    r = client.post(f"/cards/{thread_id}/submit", json={"items": items})
    body = response_body(r)
    print(f"  submit → {r.status_code} {describe(body)[:300]}")
    want = {it["index"]: "written" if it["enabled"] else "disabled" for it in items}
    got = {} if r.status_code != 200 else {res["index"]: res["outcome"] for res in body["results"]}
    tally.check(case, r.status_code == 200 and got == want, f"送出：勾選的寫入、未勾的 disabled（實際 {got}）", body)


def find_issue(issues, title):
    """The issue titled `title`; when none is, the only one whose title contains it (the model may word a title
    longer). None when neither finds exactly one."""
    exact = [i for i in issues if i["title"] == title]
    if exact:
        return exact[0]
    containing = [i for i in issues if title in i["title"]]
    return containing[0] if len(containing) == 1 else None


def all_issues():
    seen = {}
    for sub in NAMES:
        for i in login(sub).get("/issues/mine").json():
            seen[i["issue_id"]] = i
    return list(seen.values())


def expansion_specs(client):
    """One done update per issue of the caller's that is neither finished nor named beside the all-issues sentence,
    each from that sentence."""
    mine = client.get("/issues/mine").json()
    named = set()
    for title in NAMED_BESIDE_ALL:
        found = find_issue(mine, title)
        if found is not None:
            named.add(found["issue_id"])
    return [{"action": "update", "issue_id": i["issue_id"], "status": "done", "source_has": ALL_ISSUES_MARK}
            for i in mine if i["status"] not in FINISHED and i["issue_id"] not in named]


def step(tally, case, run, *args):
    """Run one scenario step; a request that failed (timeout, refused connection), a login refused or a response not
    shaped like a card is that step's FAIL, and the steps after it still run."""
    print(f"\n### {case}")
    try:
        run(tally, case, *args)
    except (httpx.HTTPError, RuntimeError, KeyError, TypeError) as e:
        tally.check(case, False, f"步驟中斷：{type(e).__name__}: {e}", {"error": repr(e)})


def meeting_step(tally, case, sub, name, content, exp, expands):
    c = login(sub)
    if expands:
        exp = {**exp, "items": exp["items"] + expansion_specs(c)}
    status, body = upload(c, name, content)
    judge(tally, case, status, body, exp)
    card = body.get("card")
    if card is not None and card["items"]:
        submit(tally, case, c, body["thread_id"], card)
    again = c.post("/chat", json={"text": "", "file": {"name": name, "content": content}})
    again_body = response_body(again)
    tally.check(case, again.status_code == 200 and again_body.get("thread_id") == body.get("thread_id"),
                f"同一份再上傳 → 同一個 thread、HTTP 200（實際 {again.status_code}）", again_body)


def final_state_step(tally, case):
    issues = all_issues()
    for title, (assignee, reporter, status) in EXPECTED.items():
        got = find_issue(issues, title)
        if got is None:
            tally.check(case, False, f"「{title}」找不到恰好一張", {"titles": [i["title"] for i in issues]})
            continue
        ok = (got["assignee"], got["reporter"], got["status"]) == (assignee, reporter, status)
        tally.check(case, ok,
                    f"{got['issue_id']} 「{got['title']}」 期待 負責人={NAMES[assignee]} 建立者={NAMES[reporter]} "
                    f"狀態={STATUS[status]}（實際 {got['assignee']}／{got['reporter']}／{got['status']}）", got)
    dawen = [i["title"] for i in login("u1003").get("/issues/mine").json()]
    tally.check(case, not any("壓測" in t for t in dawen), f"陳大文的我的工單不再有壓測：{dawen}", {"titles": dawen})


def year_end(tally):
    print("\n======== 情境一：年終檔期（四次週會） ========")
    for sub, name, content, exp, expands in MEETINGS:
        step(tally, f"年終 {name}（{NAMES[sub]} 上傳）", meeting_step, sub, name, content, exp, expands)
    step(tally, "年終 最終狀態", final_state_step)


def checkout_create_step(tally, case, ids):
    """Uploads and submits the meeting creating the two 結帳頁 issues; adds their ids to `ids`."""
    c = login(CHECKOUT_SUB)
    status, body = upload(c, CHECKOUT_NAME, CHECKOUT_MEETING)
    judge(tally, case, status, body,
          {"items": [{"action": "create", "title_has": t, "assignee": CHECKOUT_SUB} for t in CHECKOUT_TITLES],
           "blocked": []})
    card = body.get("card")
    if card is not None and card["items"]:
        submit(tally, case, c, body["thread_id"], card)
    mine = c.get("/issues/mine").json()
    for title in CHECKOUT_TITLES:
        got = find_issue(mine, title)
        tally.check(case, got is not None and got["assignee"] == CHECKOUT_SUB, f"「{title}」已建立且負責人王小明：{got}",
                    {"mine": mine})
        if got is not None:
            ids.add(got["issue_id"])


def checkout_changed_step(tally, case):
    """Regression (m13): the same meeting with one character changed has nothing left to do."""
    status, body = upload(login(CHECKOUT_SUB), CHECKOUT_NAME, CHECKOUT_CHANGED)
    judge(tally, case, status, body, {"card_null": True, "reply": ALREADY_HANDLED})


def checkout_vague_step(tally, case, ids):
    """Regression (S1, H23): a reference contained in several of the caller's titles is not guessed, whether or not
    the model picked an issue per title."""
    status, body = upload(login(CHECKOUT_SUB), CHECKOUT_VAGUE_NAME, CHECKOUT_VAGUE)
    judge(tally, case, status, body,
          {"items": [{"action": "update", "issue_id": None, "choices": {CHECKOUT_SEEDED, *ids}}], "blocked": []})


def checkout(tally):
    print("\n======== 情境二：結帳頁（王小明） ========")
    ids = set()
    step(tally, "結帳頁 建立兩張", checkout_create_step, ids)
    step(tally, "結帳頁 改一個字再上傳", checkout_changed_step)
    step(tally, "結帳頁 那張我開始做了", checkout_vague_step, ids)


def main():
    wait_for_server()
    tally = Tally()
    year_end(tally)
    checkout(tally)
    sys.exit(1 if tally.report() else 0)


if __name__ == "__main__":
    main()
