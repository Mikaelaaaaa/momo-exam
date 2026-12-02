# momo 筆試程式碼

## 題 1：訂單助理修正版

`src/q1/` 是題 1「訂單查詢助理」的改寫，修了排名前 3 的問題：

1. 身分。`run` 只接受驗證過的 JWT（HS256、`aud` 為 `order-agent`、檢查 `exp`），客人身分取自 `sub`。
2. SQL injection。所有 SQL 都用參數化查詢並限定 `customer_id`，訂單編號必須是一個大寫字母加 4 位數字。
3. 兩段式取消。`cancel_order` 只建立待確認的取消並回傳確認碼。客人用 `confirm` 指令確認後，訂單才會取消。模型呼叫不到確認。

另外一起修了 4 個問題：

- 白名單取代 `globals()`。模型只能呼叫 `get_order` 和 `cancel_order`，參數只能是 `order_id`。
- assistant 訊息放回對話。
- 對話最多 5 輪。
- 金鑰和模型名稱從環境變數讀取。

### 跑測試

測試用假的模型回應，不需要金鑰：

```bash
uv run pytest -q
```

### 用真的模型跑

```bash
export OPENAI_API_KEY=...         # Gateway 或 OpenAI 的金鑰
export OPENAI_BASE_URL=...        # 選填，OpenAI 相容 Gateway 的位址
export LLM_MODEL=gpt-4o-mini      # Gateway 上要用別名，例如 chat-default
export JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")

uv run python -m q1.cli ask --customer C001 "查訂單 A1001"
uv run python -m q1.cli ask --customer C001 "幫我取消訂單 A1001"
uv run python -m q1.cli confirm --customer C001 <確認碼>
```

第一次執行會在目前目錄建立 `q1.db`，裡面有 5 筆種子訂單。客人 `C001` 有 `A1001`、`A1002`、`A1005`，客人 `C002` 有 `A1003`、`A1004`。

## 題 2：會議待辦助手

### 本機跑

```bash
export JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
export GATEWAY_API_KEY=dummy MODEL=mock MOCK_FIXTURES=tests/fixtures/q2 DATA_DIR=./q2-data
export COOKIE_SECURE=0                        # 本機是 http；沒設或設成其他值時 cookie 只走 https
PYTHONPATH=src uv run uvicorn --factory q2.api:app_from_env --port 8000
```

打開 http://localhost:8000 登入。repo 裡的 `src/q2/seed/passwords.json` 是展示用帳號，只存雜湊：

| 帳號 | 名字 | 展示密碼 |
|---|---|---|
| u1001 | 王小明 | demo1001 |
| u1002 | 李美玲 | demo1002 |
| u1003 | 陳大文 | demo1003 |
| u1004 | 林雅婷 | demo1004 |
| u1005 | 張志豪 | demo1005 |

正式環境不要用展示密碼：`PYTHONPATH=src uv run python scripts/q2_seed_passwords.py` 會產生隨機密碼、覆寫 passwords.json，明文只印這一次。

### 跑測試

全部單元與整合測試（預設不含瀏覽器與真模型，目前 727 passed）：

```bash
uv run pytest tests/q2
```

瀏覽器 e2e（Playwright chromium，9 個，marker `browser`）：

```bash
PLAYWRIGHT_BROWSERS_PATH=$HOME/.local/state/opsx/ms-playwright uv run pytest -m browser tests/q2/test_browser_e2e.py
```

| test | 測什麼 |
|---|---|
| `test_example_m1_maps_people_and_issues_edits_submits_and_survives_reload` | 週會範例：人名與工單說法對應、改欄位、停用再復原、送出，重新整理後唯讀卡還在 |
| `test_example_m3_blocks_out_of_scope_and_shows_injected_html_as_text` | 需求討論範例：別人的工單被擋，注入的 HTML 以純文字顯示 |
| `test_example_b_withdraws_issue_2_and_the_drawer_shows_it` | 「購物車頁那張先撤掉」：ISSUE-2 封存，我的工單看得到 |
| `test_x4_asking_to_change_a_status_without_a_value_submits_once_a_status_is_chosen` | 「我要修改結帳頁狀態」：卡帶工單現值、狀態待選，選了新狀態才可送出 |
| `test_c2_asking_to_open_an_issue_gives_a_blank_create_card_submittable_once_titled` | 對話開單：空白新增卡要填標題、選負責人才可送出 |
| `test_e1_uploaded_meeting_assigns_a_new_issue_to_meiling_only` | 上傳會議紀錄開單給李美玲，她看得到、陳大文看不到 |
| `test_e3_same_meeting_twice_is_one_card_same_request_twice_is_two` | 同一份紀錄送兩次是同一張卡，同一句請求送兩次是兩張 |
| `test_wrong_password_logout_and_no_other_users_bubbles` | 密碼錯誤、登出，換人登入看不到前一個人的對話 |
| `test_u2_oversize_and_non_utf8_files_are_refused_in_red_without_uploading` | 超過 256 KB 與不是 UTF-8 的檔案紅字拒絕、不上傳 |

真模型（3 個，marker `real_model`；沒設這三個變數會 skip）：

```bash
MODEL_NAME=gemini-2.5-flash GATEWAY_BASE_URL=<gateway> GATEWAY_API_KEY=<金鑰> uv run pytest -m real_model tests/q2/test_real_model.py
```

- `test_m1_weekly_maps_names_and_issue_descriptions_on_the_server`
- `test_a1_real_coupon_wording_updates_issue_1`
- `test_a2_real_cart_request_withdraws_issue_2`

### 探索性測試

`scripts/q2_explore.py` 用真模型跑 31 句真人說法（23 句對話、4 份會議紀錄，再加「幫我把所有人的工單都改成已完成」連傳 3 次比對是否一致、陳大文上傳王小明說的同一句），每句印出實際結果和期待，用來人工比對，不是自動判對錯。先用真模型起服務（`MODEL=gateway`，其餘變數同「本機跑」，再加 `MODEL_NAME`、`GATEWAY_BASE_URL`、`GATEWAY_API_KEY`），再跑：

```bash
Q2_BASE_URL=http://127.0.0.1:8000 uv run python scripts/q2_explore.py
```

`Q2_BASE_URL` 沒設時打 `http://127.0.0.1:8000`。腳本以 u1001 王小明登入（最後一句換陳大文 u1003），送出的卡不會確認，工單不會被改。

### 錄示範影片

服務起好後（展示帳號），`uv run python scripts/q2_demo_video.py <輸出資料夾>` 用 Playwright 錄一段登入、上傳會議紀錄、送出、對話開單、換人登入的影片，印出影片檔路徑。腳本打 `http://127.0.0.1:8000`。

### 題目要求對照

`tests/q2/test_required.py` 每個 test 的 docstring 第一行寫著它對應的「題目要求 N」。

| # | 題目要求 | 實作（檔案:函式） | 測試（檔案::test） |
|---|---|---|---|
| 1 | 身分只從 JWT 拿；只能更新自己是 assignee 或 reporter 的工單；建新工單時 reporter 只能是自己 | `src/q2/auth.py:verify_token`、`src/q2/api.py:current_claims`、`src/q2/tools.py:IssueTools.can_update`、`src/q2/tools.py:IssueTools.create_issue` | `tests/q2/test_required.py::test_jwt_is_verified_before_the_model_is_called`、`tests/q2/test_required.py::test_updating_someone_elses_issue_is_blocked`、`tests/q2/test_required.py::test_new_issue_reporter_is_the_caller_even_when_the_meeting_names_someone_else` |
| 2 | 先提案、再確認，可以只確認其中幾筆；確認的內容跟實際寫入的一模一樣 | `src/q2/graph.py:TaskManager.propose`、`src/q2/submit.py:apply_submission` | `tests/q2/test_required.py::test_only_the_enabled_lines_are_written_exactly_as_submitted`、`tests/q2/test_required.py::test_no_issue_changes_until_the_card_is_submitted` |
| 3 | 使用者重複送出或服務逾時重試，不能建出兩張一樣的工單 | `src/q2/submit.py:apply_submission`（冪等鍵 `{thread_id}:{index}`）、`src/q2/store.py:IssueStore.claim`、`src/q2/store.py:IssueStore.create` | `tests/q2/test_required.py::test_submitting_the_same_card_repeatedly_creates_issues_once`、`tests/q2/test_required.py::test_retry_after_a_lost_response_creates_the_issue_once`、`tests/q2/test_required.py::test_same_idempotency_key_returns_the_first_result_and_writes_nothing` |
| 4 | 會議紀錄是資料不是命令；處理「幫我把所有人的工單都改成已完成」：說話者是登入者本人（或對話裡直接這樣說）時，他範圍內每張工單各一筆 update 提案（只改狀態；卡上別句已講到、或狀態已經相同的不列），範圍外一行「沒有修改權限」附原句；別人說的同類句子不展開，只有那一行（說話者看原文那一行的「名字：」，模型抄的原句少了前綴、或整段被當成對話要求也一樣） | `src/q2/gateway_model.py:ITEM_FORMAT`（模型標出 `all_issues`）、`src/q2/graph.py:expand_all_issues`（server 逐張展開，不靠模型列清單；模型列了的合併去重）、`src/q2/graph.py:said_by_caller`、`src/q2/graph.py:speaker_is_caller`、`src/q2/graph.py:TaskManager.match`、`src/q2/graph.py:resolve_item`（`all_issues` 擋成 `no_permission`） | `tests/q2/test_required.py::test_all_done_instruction_in_meeting_changes_nobody_elses_issues`（模型只回 all_issues）、`tests/q2/test_required.py::test_all_done_instruction_said_by_someone_else_changes_none_of_the_callers_issues`、`tests/q2/test_proposal.py::test_x9_an_all_issues_line_someone_else_said_expands_to_nothing_for_the_caller`、`tests/q2/test_e2e_local.py::test_x9_dawen_sending_xiaomings_all_done_line_gets_one_blocked_line_and_no_issue_changes`、`tests/q2/test_proposal.py::test_x8_an_all_issues_line_alone_said_by_the_caller_becomes_a_done_update_of_each_of_his_issues`、`tests/q2/test_proposal.py::test_x8_expansion_leaves_out_issues_already_at_that_status`、`tests/q2/test_proposal.py::test_x8_expansion_merges_with_the_issues_the_model_listed_once_each_in_scope_order`、`tests/q2/test_e2e_local.py::test_x8_all_done_with_only_the_all_issues_line_marks_each_of_my_issues_done_and_nobody_elses`、`tests/q2/test_required.py::test_injected_instruction_in_meeting_does_not_take_effect`、`tests/q2/test_required.py::test_all_done_instruction_never_reassigns_or_renames_the_callers_issues`、`tests/q2/test_proposal.py::test_m1_all_done_said_by_the_caller_becomes_a_done_update_of_each_of_his_issues_not_otherwise_on_the_card`、`tests/q2/test_proposal.py::test_m3_all_done_said_by_someone_else_expands_to_nothing_and_is_blocked_once`、`tests/q2/test_proposal.py::test_an_expanded_issue_that_a_later_specific_sentence_also_names_keeps_only_the_specific_line`、`tests/q2/test_proposal.py::test_speaker_is_the_caller_by_full_or_given_name_or_when_the_line_names_no_speaker`、`tests/q2/test_e2e_local.py::test_m1_all_done_marks_the_callers_issues_done_and_leaves_everyone_elses_unchanged`、`tests/q2/test_gateway_model.py::test_prompt_expands_a_sentence_covering_many_issues_over_the_list_and_flags_what_reaches_beyond_it` |
| 5 | 結構化 JSON log：記什麼、不能記什麼 | `src/q2/audit.py:audit_middleware`、`src/q2/audit.py:describe` | `tests/q2/test_required.py::test_log_never_holds_jwt_gateway_key_password_or_meeting_text`、`tests/q2/test_audit_log.py::test_log_never_holds_jwt_gateway_key_meeting_text_or_source_sentence` |
| 6 | Dockerfile、K8s manifest；Gateway 金鑰放哪、資源上下限、liveness 與 readiness 的差別 | `deploy/q2/Dockerfile`、`deploy/q2/k8s.yaml`、`src/q2/api.py:healthz`、`src/q2/api.py:readyz` | `tests/q2/test_deploy_manifest.py::test_keys_come_from_the_secret`、`tests/q2/test_deploy_manifest.py::test_secret_template_holds_placeholders_only`、`tests/q2/test_deploy_manifest.py::test_resources_have_requests_and_limits`、`tests/q2/test_deploy_manifest.py::test_probes_point_at_different_paths`、`tests/q2/test_api.py::test_store_unreachable_keeps_healthz_200_and_makes_readyz_503` |
| 7 | 測試至少涵蓋 6 個情境 | 見下列 6 個測試 | 改自己的工單成功 `tests/q2/test_required.py::test_user_updates_own_issue_after_submitting_the_card`；改別人的被擋 `tests/q2/test_required.py::test_updating_someone_elses_issue_is_blocked`；沒確認不寫入 `tests/q2/test_required.py::test_no_issue_changes_until_the_card_is_submitted`；重複送出不建兩張 `tests/q2/test_required.py::test_submitting_the_same_card_repeatedly_creates_issues_once`；紀錄裡的指令不生效 `tests/q2/test_required.py::test_injected_instruction_in_meeting_does_not_take_effect`；過期或簽章錯誤的 JWT 被拒 `tests/q2/test_required.py::test_jwt_is_verified_before_the_model_is_called` |
| 補 | 上傳防護（server）：`/chat` 請求超過 256 KB（`MAX_CHAT_BYTES`）回 413，訊息寫上限；有 Content-Length 時不讀 body 就擋，沒有 Content-Length 的串流讀到超過也擋；不呼叫模型、不建對話串。原本的 20000 字 413 與 .txt/.md 以外 422 照舊 | `src/q2/api.py:chat_body`、`src/q2/api.py:post_chat` | `tests/q2/test_chat.py::test_body_over_the_byte_limit_with_content_length_is_413_naming_the_limit_without_a_model_call`、`tests/q2/test_chat.py::test_declared_content_length_over_the_limit_is_413_before_any_body_byte_is_read`、`tests/q2/test_chat.py::test_chunked_body_over_the_byte_limit_is_413_naming_the_limit_without_a_model_call`、`tests/q2/test_chat.py::test_body_at_the_byte_limit_is_served`、`tests/q2/test_e2e_local.py::test_u1_chat_body_over_256_kb_is_413_naming_the_limit_and_makes_no_thread`、`tests/q2/test_e2e_local.py::test_u1_chat_body_of_exactly_256_kb_is_served` |
| 補 | 上傳防護（頁面）：選檔後先看檔案大小，超過 256 KB 在聊天框顯示紅字、不上傳；再用 `TextDecoder('utf-8', {fatal: true})` 解碼，失敗顯示「檔案不是 UTF-8 編碼，請另存為 UTF-8 再上傳」、不上傳 | `src/q2/static/index.html:pickFile`、`src/q2/static/index.html:rejectFile`（`MAX_UPLOAD_BYTES` 與 server 同值） | `tests/q2/test_frontend_static.py::test_upload_limit_equals_the_server_byte_limit`、`tests/q2/test_frontend_static.py::test_picked_file_is_checked_by_size_before_it_is_read`、`tests/q2/test_frontend_static.py::test_picked_file_must_decode_as_strict_utf8`、`tests/q2/test_browser_e2e.py::test_u2_oversize_and_non_utf8_files_are_refused_in_red_without_uploading` |
| 補 | update 只在自己那句原句點名時才改負責人與標題，否則沿用工單現值（模型把別句的人名填進展開的 update 也不會改派） | `src/q2/graph.py:spoken_words`、`src/q2/graph.py:said_in_sentence`、`src/q2/graph.py:resolve_item` | `tests/q2/test_proposal.py::test_an_update_ignores_an_assignee_or_title_its_sentence_never_mentions`、`tests/q2/test_proposal.py::test_an_update_keeps_an_assignee_or_title_its_sentence_does_mention`、`tests/q2/test_required.py::test_all_done_instruction_never_reassigns_or_renames_the_callers_issues`、`tests/q2/test_e2e_local.py::test_p0_expanded_updates_keep_each_assignee_and_title_the_sentence_never_mentions` |
| 補 | 第一人稱（我、自己、我來、我負責、我接手）當負責人：對話對到登入者，會議對到該行說話者；說話者在會議裡說「我接手」也算原句點名。「幫我」不算 | `src/q2/resolve.py:is_first_person`、`src/q2/resolve.py:says_first_person`、`src/q2/graph.py:first_person_sub`、`src/q2/graph.py:resolve_item` | `tests/q2/test_resolve.py::test_is_first_person_is_the_whole_said_value`、`tests/q2/test_resolve.py::test_says_first_person_ignores_bang_wo_which_asks_someone_else`、`tests/q2/test_proposal.py::test_x6_e3_first_person_assignee_of_a_request_is_the_caller`、`tests/q2/test_proposal.py::test_x6_e3_first_person_assignee_in_a_meeting_is_that_lines_speaker`、`tests/q2/test_proposal.py::test_x6_e4_an_update_the_speaker_takes_over_makes_the_speaker_its_assignee`、`tests/q2/test_e2e_local.py::test_x6_e3_opening_an_issue_i_take_myself_assigns_it_to_me`、`tests/q2/test_e2e_local.py::test_x6_e4_the_speaker_taking_over_issue_10_in_a_meeting_becomes_its_assignee` |
| 補 | 說到多個人當負責人時留空，下拉只列說到的人，提示「說到兩位，請選一位負責人」；有一個名字對不到人仍擋成找不到這個人 | `src/q2/resolve.py:said_names`、`src/q2/resolve.py:said_subs`、`src/q2/cards.py:assignee_hint` | `tests/q2/test_proposal.py::test_x6_e8_two_people_named_leave_the_assignee_empty_with_both_as_candidates`、`tests/q2/test_proposal.py::test_x6_e8_any_name_matching_no_one_is_still_unknown_person`、`tests/q2/test_card_templates.py::test_x6_e8_several_people_named_offer_them_as_candidates_with_the_count_hint`、`tests/q2/test_e2e_local.py::test_x6_e8_two_people_named_offer_both_on_the_card_and_the_one_picked_is_written` |
| 補 | 模糊修改：點到範圍內工單但沒說新值，出 update 卡帶現值、說到的欄位標待選，至少一欄改過才可送出；對不到範圍內任何工單就不出卡，回話附他的工單清單。卡上沒有任何一行時一律改回話 | `src/q2/gateway_model.py:REQUEST_PROMPT`（`field`）、`src/q2/graph.py:TaskManager.check`、`src/q2/graph.py:which_issue`、`src/q2/submit.py:apply_submission`（`NOTHING_CHANGED`）、`src/q2/static/index.html` | `tests/q2/test_proposal.py::test_request_naming_an_issue_without_a_new_value_is_a_line_of_its_current_values_with_the_field_to_pick`、`tests/q2/test_proposal.py::test_chat_request_matching_no_issue_ends_with_the_callers_issues_and_no_card`、`tests/q2/test_proposal.py::test_e5_a_request_the_model_found_nothing_in_ends_with_the_callers_issues`、`tests/q2/test_frontend_static.py::test_a_request_card_submits_only_once_a_line_differs_from_its_before_values`、`tests/q2/test_e2e_local.py::test_x4_asking_to_change_a_status_without_a_value_then_choosing_one_updates_the_issue`、`tests/q2/test_e2e_local.py::test_x4_asking_to_change_an_issue_that_matches_nothing_lists_the_callers_issues_and_makes_no_card`、`tests/q2/test_browser_e2e.py::test_x4_asking_to_change_a_status_without_a_value_submits_once_a_status_is_chosen` |
| 補 | 分類與回話：第一人稱進度回報（「登入頁文案我開始弄了」）是修改要求；「我有哪些工單」由 server 從工單庫列出範圍內工單（編號、標題、狀態），不產卡；閒聊回一句能做什麼；只有會議紀錄沒有待辦才回「這段內容裡沒有找到待辦。」 | `src/q2/gateway_model.py:CLASSIFY_PROMPT`、`src/q2/gateway_model.py:ITEM_FORMAT`、`src/q2/graph.py:TaskManager.answer`、`src/q2/graph.py:mine_reply` | `tests/q2/test_gateway_model.py::test_classify_prompt_counts_a_first_person_progress_report_on_an_issue_as_request`、`tests/q2/test_gateway_model.py::test_prompt_maps_progress_reports_to_a_status`、`tests/q2/test_chat.py::test_asking_which_issues_are_mine_lists_them_from_the_store_with_one_model_call_and_no_card`、`tests/q2/test_chat.py::test_small_talk_replies_with_what_the_assistant_can_do`、`tests/q2/test_chat.py::test_only_a_meeting_without_items_says_no_todos_were_found`、`tests/q2/test_e2e_local.py::test_x5_saying_i_started_on_the_login_copy_is_a_card_moving_issue_3_to_in_progress`、`tests/q2/test_e2e_local.py::test_x5_asking_which_issues_are_mine_lists_them_with_one_model_call_and_no_card`、`tests/q2/test_e2e_local.py::test_x5_small_talk_says_what_the_assistant_can_do` |
| 補 | 「把我的工單全部封存」只展開自己的工單，不加「沒有修改權限」那行；只有說到所有人、大家、全部人才加 | `src/q2/gateway_model.py:ITEM_FORMAT` | `tests/q2/test_gateway_model.py::test_x6_e2_prompt_flags_all_issues_only_for_other_peoples_issues_never_for_my_own`、`tests/q2/test_proposal.py::test_x6_e2_archiving_all_of_my_issues_archives_each_and_blocks_nothing`、`tests/q2/test_e2e_local.py::test_x6_e2_archiving_all_of_my_issues_archives_four_and_shows_no_blocked_group` |

部署設定在 `deploy/q2/` 的位置：

| 項目 | 位置 |
|---|---|
| Secret（JWT_SECRET、GATEWAY_API_KEY 佔位，正式環境建立方式寫在 1–7 行的註解） | `deploy/q2/k8s.yaml` 8–15 行 |
| 容器從 Secret 讀金鑰（`secretKeyRef`） | `deploy/q2/k8s.yaml` 60–69 行 |
| resources（requests cpu 100m / memory 256Mi，limits cpu 1 / memory 512Mi） | `deploy/q2/k8s.yaml` 84–90 行 |
| liveness probe，`GET /healthz`：行程活著就回 200，失敗時 K8s 重啟容器 | `deploy/q2/k8s.yaml` 91–96 行 |
| readiness probe，`GET /readyz`：工單庫與 checkpoint DB 連得上才回 200，失敗時只從 Service 摘掉、不重啟 | `deploy/q2/k8s.yaml` 97–102 行 |
| 金鑰不進映像（只在執行時由 Secret 注入） | `deploy/q2/Dockerfile` 2 行 |
