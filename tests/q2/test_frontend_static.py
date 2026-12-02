"""Static checks on src/q2/static/index.html (F3.1): the page built from ui-mock.html, wired to the contract routes."""
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from q2.api import MAX_CHAT_BYTES

INDEX_HTML = Path(__file__).resolve().parents[2] / "src" / "q2" / "static" / "index.html"

REQUIRED_TESTIDS = [
    "login-form", "login-username", "login-password", "login-submit", "login-error",
    "user-name", "my-issues-button", "logout", "my-issues-panel", "my-issue-row",
    "conversation", "message-user", "message-assistant", "result-message",
    "card", "card-line", "line-title", "line-assignee", "line-status", "line-toggle", "line-before", "line-outcome",
    "blocked-group", "blocked-tag", "blocked-source", "card-submit", "card-cancel",
    "composer-input", "composer-send", "loading", "error-message",
    "card-line-issue", "example-m1", "example-m3", "example-b", "file-input", "file-chip", "issue-reporter", "issue-assignee",
]
GONE_TESTIDS = ["mode-meeting", "mode-request", "blocked-item", "blocked-notice", "blocked-reason"]
CONTRACT_PATHS = {"/login", "/logout", "/me", "/config", "/conversation", "/issues/mine", "/chat",
                  "/cards/", "/card", "/submit", "/cancel"}
KEY_TEXTS = ["確認卡", "送出", "取消", "出自：","對應工單：", "建立者固定是你", "我的工單", "登出", "試試看"]


class Page(HTMLParser):
    """Elements (tag, attrs, inside login form), script source, and the text outside script and style."""

    def __init__(self):
        super().__init__()
        self.elements = []
        self.scripts = []
        self.visible = []
        self.stack = []
        self.form_depth = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and attrs.get("id") == "login-form":
            self.form_depth = len(self.stack)
        self.elements.append((tag, attrs, self.form_depth is not None))
        if tag not in ("input", "meta", "br", "img", "path"):
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.stack:
            while self.stack.pop() != tag:
                pass
        if self.form_depth is not None and len(self.stack) <= self.form_depth:
            self.form_depth = None

    def handle_data(self, data):
        if self.stack and self.stack[-1] == "script":
            self.scripts.append(data)
        elif not self.stack or self.stack[-1] != "style":
            self.visible.append(data)


@pytest.fixture(scope="module")
def source():
    return INDEX_HTML.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def page(source):
    parsed = Page()
    parsed.feed(source)
    return parsed


def find_testids(source):
    return set(re.findall(r'data-testid"?\s*[:=]\s*"([a-z0-9-]+)"', source))


def test_every_contract_testid_is_present(source):
    missing = [t for t in REQUIRED_TESTIDS if t not in find_testids(source)]

    assert missing == []


def test_mode_switch_and_old_blocked_item_testids_are_gone(source):
    assert [t for t in GONE_TESTIDS if t in find_testids(source)] == []


def test_page_never_parses_strings_as_html(source):
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in source
    assert "textContent" in source


def test_no_dev_login_jwt_or_old_view_names(source):
    for word in ("/dev/login", "JWT", "demo-100"):
        assert word not in source
    assert re.findall(r"P[1-7]", source) == []


def test_thread_id_is_never_visible_text(page):
    visible = "".join(page.visible)

    assert "thread_id" not in visible
    assert "sub" not in visible.lower().split()


def test_login_has_only_username_and_empty_password(page):
    inputs = [attrs for tag, attrs, in_login in page.elements if tag == "input" and in_login]

    assert [a.get("data-testid") for a in inputs] == ["login-username", "login-password"]
    assert inputs[1].get("type") == "password"
    assert all("value" not in a for a in inputs)


def test_only_contract_routes_are_fetched(page):
    script = "".join(page.scripts)
    paths = set(re.findall(r'"(/[a-z/]*)"', script))

    assert paths - CONTRACT_PATHS == set()
    assert CONTRACT_PATHS - paths == set()


def test_draft_key_texts_are_present(source):
    assert [t for t in KEY_TEXTS if t not in source] == []


def test_page_declares_an_empty_icon_so_the_browser_never_requests_favicon_ico(page):
    icons = [attrs for tag, attrs, _ in page.elements if tag == "link" and attrs.get("rel") == "icon"]

    assert icons == [{"rel": "icon", "href": "data:,"}]


def test_blocked_lines_never_say_will_not_be_written(source):
    assert "不會寫入" not in source


def test_blocked_groups_show_only_label_tag_and_sentences_never_the_reason(page):
    script = "".join(page.scripts)

    assert "card.blocked_groups" in script
    assert re.findall(r"card\.blocked\b(?!_)", script) == []
    assert '"data-code":g.code' in script
    assert 'el("strong",{}, g.label)' in script
    assert '"data-testid":"blocked-tag"}, g.source_tag)' in script
    assert '"data-testid":"blocked-source"}, "「" + s + "」")' in script
    assert re.findall(r"\bb\.reason\b|\bg\.reason\b|不合 schema", script) == []


def test_h21_a_line_left_disabled_shows_the_servers_outcome_label_not_unwritten(page):
    """H21/C2: a disabled line reads 已停用 (cards.OUTCOME_LABELS, from the server), a blocked one 未寫入 with its
    reason."""
    script = "".join(page.scripts)
    outcome_line = re.search(r"function outcomeLine\([^)]*\)\{.*?\n\}", script, re.S).group(0)

    assert 'if (item.outcome === "disabled") return el("div",{...attrs, class:"no"}, "－ " + name + "　" + ' \
           'item.outcome_label);' in outcome_line
    assert "已停用" not in script


def test_submit_is_disabled_while_an_enabled_create_line_has_a_blank_title_or_no_assignee(page):
    script = "".join(page.scripts)

    assert "submit.disabled = n === 0 || incomplete(box) || unchanged(box);" in script
    assert ('row.dataset.action === "create" && (row.querySelector(\'[data-field="title"]\').value.trim() === ""'
            ' || row.querySelector(\'[data-field="assignee"]\').value === "")') in script
    assert 'title.addEventListener("input", () => updateCount(box));' in script
    assert 'who.addEventListener("change", () => updateCount(box));' in script
    assert '"data-action":item.action' in script


def test_a_request_card_submits_only_once_a_line_differs_from_its_before_values(page):
    script = "".join(page.scripts)

    assert 'if (box.dataset.template !== "issue-update") return false;' in script
    for field in ("title", "assignee", "status"):
        assert f'"data-before-{field}"' in script
    assert 'st.addEventListener("change", () => updateCount(box));' in script
    assert "updateCount(box);" in re.search(r"function repoint\([^)]*\)\{.*?\n\}", script, re.S).group(0)


def test_the_field_to_pick_starts_on_an_empty_please_choose_option_that_cannot_be_sent(page):
    script = "".join(page.scripts)

    assert 'const pickSt = item.pick === "status" || item.status.value === null;' in script
    assert 'if (pickSt) st.append(el("option",{value:""},"請選擇"));' in script
    assert 'st.value = pickSt ? "" : item.status.value;' in script
    assert 'item.assignee.value === null || item.pick === "assignee"' in script
    assert 'title.classList.toggle("pick", any || item.pick === "title");' in script
    assert "row.querySelector('select.pick option[value=\"\"]:checked') !== null" in script


def test_h30_a_line_with_any_field_to_pick_shows_the_servers_hint_and_marks_every_field(page, source):
    script = "".join(page.scripts)

    assert 'if (item.pick_hint) row.append(el("div",{class:"diff","data-testid":"line-pick-hint"}, item.pick_hint));' \
        in script
    assert 'const any = item.pick === "any";' in script
    assert 'who.classList.toggle("pick", any || item.pick === "assignee");' in script
    assert "請選要改的內容" not in source


def test_s1_an_issue_still_to_pick_starts_on_please_choose_and_keeps_submit_disabled(page):
    script = "".join(page.scripts)
    issue_line = re.search(r"function issueLine\([^)]*\)\{.*?\n\}", script, re.S).group(0)
    repoint = re.search(r"function repoint\([^)]*\)\{.*?\n\}", script, re.S).group(0)

    assert 'if (unpicked) pick.append(el("option",{value:"",disabled:""},"請選擇"));' in issue_line
    assert 'pick.value = unpicked ? "" : issue.id;' in issue_line
    assert 'pick.classList.toggle("pick", unpicked);' in issue_line
    assert "row.querySelector('select.pick option[value=\"\"]:checked') !== null" in script
    for field in ("assignee", "status"):
        assert f"row.querySelector('[data-field=\"{field}\"]').value = " in repoint
    assert "updateCount(box);" in repoint


def test_a_reply_without_a_card_is_shown_as_a_message(page):
    script = "".join(page.scripts)

    assert 'if (entry.card === null) { $("thread").append(botMsg(entry.reply)); return; }' in script
    assert 'entry.kind === "other"' not in script


def test_similarity_is_shown_only_for_a_similar_match_not_for_a_picked_issue(page):
    script = "".join(page.scripts)

    assert 'if (issue.method === "similar") line.append("（相似度 "' in script
    assert 'if (issue.method === "contains") line.append("（包含）")' in script
    assert script.count("相似度") == 1


def test_my_issues_shows_names_never_subs(page):
    script = "".join(page.scripts)

    visible = "".join(page.visible)

    assert "負責人" in visible
    assert "建立者" in visible
    assert "i.assignee_name" in script
    assert "i.reporter_name" in script
    assert re.findall(r"i\.(?:assignee|reporter)\b(?!_)", script) == []


def test_examples_fill_the_contract_fixtures(page):
    script = "".join(page.scripts)

    assert "12/2 電商平台週會" in script
    assert "王小明：優惠券折抵算錯那張修好了，可以結了。" in script
    assert "12/4 需求討論" in script
    assert "<img src=x onerror=alert(1)>" in script
    assert "購物車頁載入過慢那張先撤掉" in script


def test_upload_limit_is_read_from_the_server_config(page):
    script = "".join(page.scripts)

    assert "MAX_UPLOAD_BYTES" not in script
    assert str(MAX_CHAT_BYTES) not in script
    assert 'config = await api("GET", "/config");' in script


def test_picked_file_is_checked_by_size_before_it_is_read(page):
    script = "".join(page.scripts)
    picked = script[script.index("async function pickFile(){"):]

    assert "if (f.size > config.max_upload_bytes) { rejectFile(" in picked
    assert picked.index("f.size > config.max_upload_bytes") < picked.index("f.arrayBuffer()")
    assert '"檔案超過上限 " + config.max_upload_bytes / 1024 + " KB，沒有上傳"' in script
    assert "f.text()" not in script


def test_picked_file_must_decode_as_strict_utf8(page):
    script = "".join(page.scripts)

    assert 'new TextDecoder("utf-8", {fatal: true}).decode(await f.arrayBuffer())' in script
    assert 'rejectFile("檔案不是 UTF-8 編碼，請另存為 UTF-8 再上傳")' in script


def test_a_rejected_file_is_dropped_and_shown_as_a_red_error_message(source, page):
    script = "".join(page.scripts)

    assert "function rejectFile(text){ clearUpload(); $(\"thread\").append(errorMsg(text)); scroll(); }" in script
    assert 'el("span",{class:"error","data-testid":"error-message"}, text)' in script
    assert ".msg .error{color:var(--bad)}" in source
