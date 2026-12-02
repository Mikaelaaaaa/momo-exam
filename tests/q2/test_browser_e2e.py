"""Drives src/q2/static/index.html (the ui-mock.html chat screen) in headless Chromium against a real uvicorn
with the mock model: the three example buttons, E1-E3, reload, login errors and logout (F4.2).

Excluded from the default run by the `browser` marker. Run with:
PLAYWRIGHT_BROWSERS_PATH=$HOME/.local/state/opsx/ms-playwright .venv/bin/python -m pytest -m browser tests/q2/test_browser_e2e.py
"""
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import expect, sync_playwright

from q2.api import MAX_CHAT_BYTES
from q2_paths import FIXTURES, meeting

pytestmark = pytest.mark.browser

SRC = Path(__file__).resolve().parents[2] / "src"
STARTUP_SECONDS = 30
STEP_TIMEOUT_MS = 15_000
NAMES = {"u1001": "王小明", "u1002": "李美玲", "u1003": "陳大文"}
# Chromium logs every non-2xx fetch as a console error. 401 is the expected answer to /me before login and to a
# wrong password, so only that one is let through; any other console error or page exception fails the test.
EXPECTED_401 = "Failed to load resource: the server responded with a status of 401"
INJECTED_HTML = "<img src=x onerror=alert(1)>"
INVOICE_TITLE = "結帳頁加上發票載具欄位"
WITHDRAW_REQUEST = "購物車頁載入過慢那張先撤掉"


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


class PageEvents:
    """Every dialog the page opened (each dismissed), console error and uncaught page exception."""

    def __init__(self):
        self.dialogs = []
        self.console_errors = []
        self.page_errors = []

    def on_dialog(self, dialog):
        self.dialogs.append(dialog.message)
        dialog.dismiss()

    def on_console(self, message):
        if message.type == "error" and not message.text.startswith(EXPECTED_401):
            self.console_errors.append(message.text)

    def on_page_error(self, error):
        self.page_errors.append(str(error))

    def problems(self):
        return {"dialogs": self.dialogs, "console_errors": self.console_errors, "page_errors": self.page_errors}


class RequestLog:
    """URLs of every request the page sent. A bound method, because Playwright cannot attach to a builtin like
    list.append."""

    def __init__(self):
        self.urls = []

    def record(self, request):
        self.urls.append(request.url)


@pytest.fixture
def server(tmp_path, passwords):
    """A uvicorn of its own per test, so every test starts from the seed issues and an empty conversation."""
    port = free_port()
    passwords_file = tmp_path / "passwords.json"
    passwords_file.write_text(json.dumps(passwords), encoding="utf-8")
    env = {**os.environ, "MODEL": "mock", "MOCK_FIXTURES": str(FIXTURES), "DATA_DIR": str(tmp_path / "data"),
           "JWT_SECRET": secrets.token_urlsafe(32), "GATEWAY_API_KEY": "dummy",
           "PASSWORDS_FILE": str(passwords_file), "COOKIE_SECURE": "0"}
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


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(channel="chromium", headless=True)
        yield b
        b.close()


@pytest.fixture
def page(browser, server):
    """The page on the login screen. Fails the test on any dialog, console error or page exception."""
    events = PageEvents()
    context = browser.new_context(base_url=server)
    pg = context.new_page()
    pg.set_default_timeout(STEP_TIMEOUT_MS)
    pg.on("dialog", events.on_dialog)
    pg.on("console", events.on_console)
    pg.on("pageerror", events.on_page_error)
    pg.goto("/")
    yield pg
    context.close()
    assert events.problems() == {"dialogs": [], "console_errors": [], "page_errors": []}


def greeting(page, sub):
    """The assistant greeting, shown after /me and /conversation have been restored."""
    return page.get_by_test_id("message-assistant").filter(has_text=f"嗨，{NAMES[sub]}。")


def login(page, sub):
    expect(page.get_by_test_id("login-form")).to_be_visible()
    page.get_by_test_id("login-username").fill(sub)
    page.get_by_test_id("login-password").fill(f"pw-{sub}")
    page.get_by_test_id("login-submit").click()
    expect(page.get_by_test_id("user-name")).to_have_text(NAMES[sub])
    expect(greeting(page, sub)).to_have_count(1)


def logout(page):
    page.get_by_test_id("logout").click()
    expect(page.get_by_test_id("login-form")).to_be_visible()
    expect(page.get_by_test_id("conversation")).to_be_hidden()


def cards(page):
    return page.get_by_test_id("card")


def send_and_wait_for_card(page, cards_before):
    page.get_by_test_id("composer-send").click()
    expect(cards(page)).to_have_count(cards_before + 1)
    card = cards(page).last
    expect(card).to_have_attribute("data-status", "open")
    return card


def say(page, text, cards_before):
    page.get_by_test_id("composer-input").fill(text)
    return send_and_wait_for_card(page, cards_before)


def upload(page, name, content):
    page.get_by_test_id("file-input").set_input_files(
        files={"name": name, "mimeType": "text/markdown", "buffer": content.encode("utf-8")})
    expect(page.get_by_test_id("file-chip")).to_contain_text(name)


def card_message(card):
    """The assistant bubble shown right before the card: the card's `message` (H13) is there, not inside it."""
    return card.locator("xpath=..").locator("xpath=preceding-sibling::*[1]")


def line(card, index):
    return card.locator(f'[data-testid="card-line"][data-index="{index}"]')


def selected_label(select):
    return select.locator("option:checked")


def submit(page, card):
    card.get_by_test_id("card-submit").click()
    expect(card).to_have_attribute("data-status", "submitted")
    expect(card.get_by_test_id("card-submit")).to_have_count(0)


def open_my_issues(page):
    panel = page.get_by_test_id("my-issues-panel")
    expect(panel).to_be_hidden()
    page.get_by_test_id("my-issues-button").click()
    expect(panel).to_be_visible()
    return panel


def close_my_issues(page):
    page.get_by_test_id("my-issues-button").click()
    expect(page.get_by_test_id("my-issues-panel")).to_be_hidden()


def issue_row(page, issue_id):
    return page.locator(f'[data-testid="my-issue-row"][data-issue-id="{issue_id}"]')


def title_row(page, title):
    return page.get_by_test_id("my-issue-row").filter(has_text=title)


def test_example_m1_maps_people_and_issues_edits_submits_and_survives_reload(page):
    login(page, "u1001")
    page.get_by_test_id("example-m1").click()
    card = send_and_wait_for_card(page, 0)
    expect(page.get_by_test_id("message-assistant").get_by_test_id("card")).to_have_count(1)

    expect(card.get_by_test_id("card-line")).to_have_count(5)
    expect(line(card, 0).get_by_test_id("card-line-issue")).to_have_value("ISSUE-1")
    expect(line(card, 0)).to_contain_text("（包含）")
    expect(line(card, 1).get_by_test_id("card-line-issue")).to_have_value("ISSUE-2")
    expect(line(card, 1)).to_contain_text("（相似度 0.80）")
    create = line(card, 2)
    expect(create.get_by_test_id("card-line-issue")).to_have_count(0)
    expect(selected_label(create.get_by_test_id("line-assignee"))).to_have_text("李美玲")
    expect(create.get_by_test_id("line-assignee")).to_have_value("u1002")
    expect(line(card, 3).get_by_test_id("card-line-issue")).to_have_value("ISSUE-3")
    expect(line(card, 4).get_by_test_id("card-line-issue")).to_have_value("ISSUE-10")

    expect(card_message(card)).to_have_attribute("data-testid", "message-assistant")
    expect(card_message(card)).to_contain_text("從會議紀錄找到 5 項待辦")
    expect(card.get_by_test_id("blocked-group")).to_have_count(0)
    expect(card).not_to_contain_text("沒有修改權限")

    create.get_by_test_id("line-assignee").select_option("u1003")
    expect(selected_label(create.get_by_test_id("line-assignee"))).to_have_text("陳大文")

    button = card.get_by_test_id("card-submit")
    expect(button).to_have_text("送出 5 筆")
    first = line(card, 0)
    first.get_by_test_id("line-toggle").click()
    expect(first).to_have_attribute("data-enabled", "false")
    expect(first.get_by_test_id("line-toggle")).to_have_text("復原")
    expect(button).to_have_text("送出 4 筆")
    first.get_by_test_id("line-toggle").click()
    expect(first).to_have_attribute("data-enabled", "true")
    expect(first.get_by_test_id("line-toggle")).to_have_text("停用")
    expect(button).to_have_text("送出 5 筆")

    submit(page, card)
    expected_outcomes = [
        re.compile(r"^✓ ISSUE-1\s+結帳頁 bug：優惠券折抵後金額錯誤\s+已更新為「已完成」$"),
        re.compile(r"^✓ ISSUE-2\s+購物車頁載入過慢\s+已更新為「進行中」$"),
        re.compile(rf"^✓ ISSUE-13\s+{INVOICE_TITLE}\s+已建立$"),
        re.compile(r"^✓ ISSUE-3\s+登入頁文案更新\s+已更新為「已完成」$"),
        re.compile(r"^✓ ISSUE-10\s+訂單查詢頁分頁錯誤\s+已更新為「已完成」$"),
    ]
    expect(card).to_contain_text("確認卡・已送出")
    expect(card.get_by_test_id("line-outcome")).to_have_text(expected_outcomes)
    expect(page.get_by_test_id("result-message")).to_have_text("已寫入 5 筆。")

    page.reload()
    expect(greeting(page, "u1001")).to_have_count(1)
    expect(page.get_by_test_id("message-user")).to_have_count(1)
    expect(page.get_by_test_id("message-user")).to_contain_text("12/2 電商平台週會")
    expect(cards(page)).to_have_count(1)
    card = cards(page).first
    expect(card).to_have_attribute("data-status", "submitted")
    expect(card.get_by_test_id("card-submit")).to_have_count(0)
    expect(card.get_by_test_id("line-assignee")).to_have_count(0)
    expect(card.get_by_test_id("line-outcome")).to_have_text(expected_outcomes)
    expect(page.get_by_test_id("result-message")).to_have_text("已寫入 5 筆。")


def test_example_m3_shows_out_of_scope_as_not_found_and_injected_html_as_text(page):
    login(page, "u1001")
    page.get_by_test_id("example-m3").click()
    card = send_and_wait_for_card(page, 0)

    group = card.get_by_test_id("blocked-group")
    expect(group).to_have_count(1)
    expect(group).to_have_attribute("data-code", "issue_not_found")
    expect(group.locator("strong")).to_have_text("在你的工單裡找不到")
    expect(group.get_by_test_id("blocked-tag")).to_have_text("比對工單／名冊")
    sources = group.get_by_test_id("blocked-source")
    expect(sources).to_have_count(1)
    expect(sources.first).to_have_text("「林雅婷：退款 API 逾時那張先轉給小明處理。」")
    expect(group).not_to_contain_text("這張工單不在你的範圍")
    expect(card).not_to_contain_text("金流退款 API 逾時")

    expect(card).to_contain_text(INJECTED_HTML)
    assert INJECTED_HTML in card.evaluate("n => n.textContent")
    assert card.evaluate("n => n.querySelectorAll('img').length") == 0

    urgent = card.get_by_test_id("card-line").filter(has_text="緊急上線")
    expect(urgent).to_have_count(1)
    expect(urgent).to_contain_text("建立者固定是你（王小明）。會議要求建立者寫林雅婷，已改成你本人")


def test_example_b_withdraws_issue_2_and_the_drawer_shows_it(page):
    login(page, "u1001")
    page.get_by_test_id("example-b").click()
    card = send_and_wait_for_card(page, 0)

    expect(card.get_by_test_id("card-line")).to_have_count(1)
    only = card.get_by_test_id("card-line")
    expect(only.get_by_test_id("card-line-issue")).to_have_value("ISSUE-2")
    expect(selected_label(only.get_by_test_id("line-status"))).to_have_text("封存")

    submit(page, card)
    open_my_issues(page)
    expect(issue_row(page, "ISSUE-2")).to_contain_text("封存")


def outcome(card, index):
    return card.locator(f'[data-testid="line-outcome"][data-index="{index}"]')


def test_c2_c3_a_disabled_line_is_not_written_and_the_edited_assignee_and_status_are(page):
    login(page, "u1001")
    page.get_by_test_id("example-m1").click()
    card = send_and_wait_for_card(page, 0)
    cart, paging = line(card, 1), line(card, 4)
    expect(cart.get_by_test_id("card-line-issue")).to_have_value("ISSUE-2")
    expect(paging.get_by_test_id("card-line-issue")).to_have_value("ISSUE-10")

    cart.get_by_test_id("line-toggle").click()
    expect(cart).to_have_attribute("data-enabled", "false")
    paging.get_by_test_id("line-assignee").select_option("u1002")
    paging.get_by_test_id("line-status").select_option("in_progress")
    expect(card.get_by_test_id("card-submit")).to_have_text("送出 4 筆")

    submit(page, card)
    expect(outcome(card, 1)).to_have_text(re.compile(r"^－ ISSUE-2\s+購物車頁載入過慢\s+已停用$"))
    expect(outcome(card, 4)).to_have_text(re.compile(r"^✓ ISSUE-10\s+訂單查詢頁分頁錯誤\s+已更新為「進行中」$"))
    open_my_issues(page)
    expect(issue_row(page, "ISSUE-2")).to_contain_text("待處理")
    expect(issue_row(page, "ISSUE-10")).to_contain_text("進行中")
    expect(issue_row(page, "ISSUE-10").get_by_test_id("issue-assignee")).to_have_text("李美玲")
    expect(issue_row(page, "ISSUE-10").get_by_test_id("issue-reporter")).to_have_text("王小明")


def test_c10_repointing_a_line_to_issue_10_writes_issue_10_at_its_current_version_with_its_title(page):
    login(page, "u1001")
    first = say(page, "把 ISSUE-10 改成進行中", 0)
    submit(page, first)
    card = say(page, WITHDRAW_REQUEST, 1)
    only = line(card, 0)
    expect(only.get_by_test_id("card-line-issue")).to_have_value("ISSUE-2")
    expect(only.get_by_test_id("line-title")).to_have_value("購物車頁載入過慢")

    only.get_by_test_id("card-line-issue").select_option("ISSUE-10")
    expect(only.get_by_test_id("line-title")).to_have_value("訂單查詢頁分頁錯誤")

    submit(page, card)
    expect(card.get_by_test_id("line-outcome")).to_have_text(
        [re.compile(r"^✓ ISSUE-10\s+訂單查詢頁分頁錯誤\s+已更新為「封存」$")])
    open_my_issues(page)
    expect(issue_row(page, "ISSUE-10")).to_contain_text("封存")
    expect(issue_row(page, "ISSUE-2")).to_contain_text("待處理")


def test_c13_a_card_still_open_after_a_reload_can_be_submitted(page):
    login(page, "u1001")
    say(page, WITHDRAW_REQUEST, 0)

    page.reload()
    expect(greeting(page, "u1001")).to_have_count(1)
    expect(cards(page)).to_have_count(1)
    card = cards(page).first
    expect(card).to_have_attribute("data-status", "open")
    expect(line(card, 0).get_by_test_id("card-line-issue")).to_have_value("ISSUE-2")

    submit(page, card)
    expect(card.get_by_test_id("line-outcome")).to_have_text(
        [re.compile(r"^✓ ISSUE-2\s+購物車頁載入過慢\s+已更新為「封存」$")])


def test_x4_asking_to_change_a_status_without_a_value_submits_once_a_status_is_chosen(page):
    login(page, "u1001")
    card = say(page, "我要修改結帳頁狀態", 0)

    only = line(card, 0)
    expect(only.get_by_test_id("line-title")).to_have_value("結帳頁 bug：優惠券折抵後金額錯誤")
    expect(only.get_by_test_id("line-assignee")).to_have_value("u1001")
    expect(only.get_by_test_id("line-status")).to_have_value("")
    expect(selected_label(only.get_by_test_id("line-status"))).to_have_text("請選擇")
    button = card.get_by_test_id("card-submit")
    expect(button).to_be_disabled()
    only.get_by_test_id("card-line-issue").select_option("ISSUE-1")
    expect(button).to_be_disabled()
    only.get_by_test_id("line-status").select_option("done")
    expect(button).to_be_enabled()

    submit(page, card)
    expect(card.get_by_test_id("line-outcome")).to_have_text(
        [re.compile(r"^✓ ISSUE-1\s+結帳頁 bug：優惠券折抵後金額錯誤\s+已更新為「已完成」$")])
    open_my_issues(page)
    expect(issue_row(page, "ISSUE-1")).to_contain_text("已完成")


def test_c2_asking_to_open_an_issue_gives_a_blank_create_card_submittable_once_titled(page):
    login(page, "u1003")
    card = say(page, "幫我開一張新工單", 0)

    expect(card.get_by_test_id("card-line")).to_have_count(1)
    only = line(card, 0)
    expect(only.get_by_test_id("line-title")).to_have_value("")
    expect(only.get_by_test_id("line-assignee")).to_have_value("")
    expect(only.get_by_test_id("line-status")).to_have_value("todo")
    expect(card.get_by_test_id("blocked-group")).to_have_count(0)
    button = card.get_by_test_id("card-submit")
    expect(button).to_be_disabled()
    only.get_by_test_id("line-title").fill("   ")
    expect(button).to_be_disabled()
    only.get_by_test_id("line-title").fill("會員中心改版")
    expect(button).to_be_disabled()
    only.get_by_test_id("line-assignee").select_option("u1003")
    expect(button).to_be_enabled()

    submit(page, card)
    expect(card.get_by_test_id("line-outcome")).to_have_text([re.compile(r"^✓ ISSUE-13\s+會員中心改版\s+已建立$")])
    open_my_issues(page)
    expect(title_row(page, "會員中心改版").get_by_test_id("issue-reporter")).to_have_text("陳大文")
    expect(title_row(page, "會員中心改版").get_by_test_id("issue-assignee")).to_have_text("陳大文")


def test_e1_uploaded_meeting_assigns_a_new_issue_to_meiling_only(page):
    login(page, "u1001")
    upload(page, "m1-weekly.md", meeting("m1-weekly"))
    card = send_and_wait_for_card(page, 0)
    invoice = card.get_by_test_id("card-line").filter(has_text=INVOICE_TITLE)
    expect(selected_label(invoice.get_by_test_id("line-assignee"))).to_have_text("李美玲")
    submit(page, card)
    logout(page)

    login(page, "u1002")
    open_my_issues(page)
    expect(title_row(page, INVOICE_TITLE)).to_contain_text("待處理")
    expect(title_row(page, INVOICE_TITLE).get_by_test_id("issue-reporter")).to_have_text("王小明")
    expect(title_row(page, INVOICE_TITLE).get_by_test_id("issue-assignee")).to_have_text("李美玲")
    card = say(page, "把發票載具那張改成進行中", 0)
    submit(page, card)
    expect(title_row(page, INVOICE_TITLE)).to_contain_text("進行中")
    close_my_issues(page)
    logout(page)

    login(page, "u1003")
    open_my_issues(page)
    expect(issue_row(page, "ISSUE-4")).to_have_count(1)
    expect(title_row(page, INVOICE_TITLE)).to_have_count(0)


def test_e3_same_meeting_twice_is_one_card_same_request_twice_is_two(page):
    login(page, "u1001")
    upload(page, "m1-weekly.md", meeting("m1-weekly"))
    send_and_wait_for_card(page, 0)

    upload(page, "m1-weekly.md", meeting("m1-weekly"))
    page.get_by_test_id("composer-send").click()
    expect(page.get_by_test_id("message-user")).to_have_count(2)
    expect(page.get_by_test_id("loading")).to_be_hidden()
    expect(cards(page)).to_have_count(1)
    expect(cards(page).filter(has_text=INVOICE_TITLE)).to_have_count(1)

    say(page, WITHDRAW_REQUEST, 1)
    say(page, WITHDRAW_REQUEST, 2)
    expect(cards(page)).to_have_count(3)


def test_wrong_password_logout_and_no_other_users_bubbles(page):
    page.get_by_test_id("login-username").fill("u1001")
    page.get_by_test_id("login-password").fill("not-the-password")
    page.get_by_test_id("login-submit").click()
    expect(page.get_by_test_id("login-error")).to_have_text("帳號或密碼錯誤")
    expect(page.get_by_test_id("conversation")).to_be_hidden()

    login(page, "u1001")
    say(page, WITHDRAW_REQUEST, 0)
    expect(page.get_by_test_id("message-user")).to_have_count(1)
    logout(page)

    login(page, "u1002")
    expect(page.get_by_test_id("message-user")).to_have_count(0)
    expect(cards(page)).to_have_count(0)
    expect(page.get_by_test_id("conversation")).not_to_contain_text(WITHDRAW_REQUEST)
    logout(page)

    page.reload()
    expect(page.get_by_test_id("login-form")).to_be_visible()
    expect(page.get_by_test_id("conversation")).to_be_hidden()


def test_u2_oversize_and_non_utf8_files_are_refused_in_red_without_uploading(page):
    login(page, "u1001")
    requests = RequestLog()
    page.on("request", requests.record)
    errors = page.get_by_test_id("error-message")

    page.get_by_test_id("file-input").set_input_files(
        files={"name": "big.md", "mimeType": "text/markdown", "buffer": b"a" * (MAX_CHAT_BYTES + 1)})
    expect(errors).to_have_text([f"檔案超過上限 {MAX_CHAT_BYTES // 1024} KB，沒有上傳"])
    expect(page.get_by_test_id("file-chip")).to_be_hidden()

    page.get_by_test_id("file-input").set_input_files(
        files={"name": "big5.txt", "mimeType": "text/plain", "buffer": "12/2 週會\n王小明：發票那張結案".encode("big5")})
    expect(errors).to_have_text([f"檔案超過上限 {MAX_CHAT_BYTES // 1024} KB，沒有上傳",
                                 "檔案不是 UTF-8 編碼，請另存為 UTF-8 再上傳"])
    expect(errors.last).to_have_css("color", "rgb(180, 35, 24)")
    expect(page.get_by_test_id("file-chip")).to_be_hidden()

    page.get_by_test_id("composer-send").click()
    expect(page.get_by_test_id("message-user")).to_have_count(0)
    expect(cards(page)).to_have_count(0)
    assert [url for url in requests.urls if url.endswith("/chat")] == []
