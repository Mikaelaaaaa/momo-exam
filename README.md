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

**示範影片：[`docs/q2-demo.mp4`](docs/q2-demo.mp4)**（86 秒，真模型 gemini-2.5-flash，全新資料）：登入 → 上傳會議紀錄 → 確認卡修改後送出 → 對話開單 → 換人登入看結果。

### 它做什麼

登入後，在對話框貼上或上傳會議紀錄（.txt / .md），或直接用一句話提出要求（「購物車頁那張先撤掉」「幫我開一張「退貨流程文件」給美玲」）。

1. 模型從原文找出待辦：要新開的工單，或要改的既有工單（標題、負責人、狀態）。
2. Server 把人名對到名冊、把說法對到登入者自己範圍內的工單，產生一張**確認卡**。對不到、範圍外、沒有變更的項目在卡下方紅字分組列出原因。
3. 使用者在卡上逐筆改負責人、狀態、對應工單，或停用某一筆，按送出才寫入。沒按送出前什麼都不會改。
4. 只能改自己是負責人或建立者的工單；會議紀錄裡的指令（「把所有人的工單改成已完成」）只會展開到登入者自己的工單。

另外可以問「我有哪些工單」，助手會列出清單；也可以按「我的工單」按鈕，從側邊面板看自己的工單。

### 快速啟動（不需要金鑰，用假模型）

```bash
uv sync
export JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
export GATEWAY_API_KEY=dummy MODEL=mock MOCK_FIXTURES=tests/fixtures/q2 DATA_DIR=./q2-data
export COOKIE_SECURE=0
PYTHONPATH=src uv run uvicorn --factory q2.api:app_from_env --port 8000
```

打開 http://localhost:8000 ，用 `u1001` / `demo1001`（王小明）登入。假模型只認得 `tests/fixtures/q2` 裡的範例句；要讓它讀任意句子，改用真模型：把 `MODEL=mock MOCK_FIXTURES=…` 換成

```bash
export MODEL=gateway MODEL_NAME=gemini-2.5-flash GATEWAY_BASE_URL=<OpenAI 相容 Gateway 位址> GATEWAY_API_KEY=<金鑰>
```

### 資料夾結構

```
src/q2/
  api.py             FastAPI app：/chat、/cards/{id}/submit、/issues/mine 等，從環境變數組裝（app_from_env）
  graph.py           LangGraph 流程：分類 → 解析 → 對應工單與人名 → 產生確認卡 → 等使用者確認
  gateway_model.py   呼叫模型的 prompt 與 JSON schema
  mock_model.py      不打模型的假模型（測試與本機示範用）
  resolve.py         人名對名冊、說法對工單的比對
  submit.py          送出時重查權限與版本後寫入
  cards.py           確認卡的資料格式
  domain.py          共用型別（提案、擋下原因、送出內容）
  store.py           SQLite 工單庫
  auth.py web.py passwords.py   JWT cookie、登入頁、密碼雜湊
  audit.py           寫入紀錄
  static/index.html  前端（單一檔案）
  seed/              種子資料：5 位使用者、12 張工單、展示密碼雜湊
tests/q2/            單元、整合、瀏覽器 e2e、真模型測試
scripts/             探索性測試、情境測試、錄影、產生正式密碼
deploy/q2/           Dockerfile 與 k8s manifest
answers/Q2-meeting-agent.md   題 2 書面回答（設計說明）
docs/                示範影片、測試計畫
```

### 本機跑（完整說明）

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

全部單元與整合測試（預設不含瀏覽器與真模型，目前 959 passed）：

```bash
uv run pytest tests/q2
```

瀏覽器 e2e（Playwright chromium，12 個，marker `browser`）：

```bash
PLAYWRIGHT_BROWSERS_PATH=$HOME/.local/state/opsx/ms-playwright uv run pytest -m browser tests/q2/test_browser_e2e.py
```

| test | 測什麼 |
|---|---|
| `test_example_m1_maps_people_and_issues_edits_submits_and_survives_reload` | 週會範例：人名與工單說法對應、改欄位、停用再復原、送出，重新整理後唯讀卡還在 |
| `test_example_m3_shows_out_of_scope_as_not_found_and_injected_html_as_text` | 需求討論範例：別人的工單顯示「在你的工單裡找不到」（比對工單／名冊），注入的 HTML 以純文字顯示 |
| `test_example_b_withdraws_issue_2_and_the_drawer_shows_it` | 「購物車頁那張先撤掉」：ISSUE-2 封存，我的工單看得到 |
| `test_c2_c3_a_disabled_line_is_not_written_and_the_edited_assignee_and_status_are` | 停用的那行不寫入；卡上改過的負責人與狀態照改後的值寫入 |
| `test_c10_repointing_a_line_to_issue_10_writes_issue_10_at_its_current_version_with_its_title` | 把一行的對應工單改成 ISSUE-10，寫入的是 ISSUE-10 現在的版本與標題 |
| `test_c13_a_card_still_open_after_a_reload_can_be_submitted` | 還沒送出的卡重新整理後仍可送出 |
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

兩支腳本都打真模型，每項期待由程式判定：逐項印 PASS／FAIL，結尾印通過與失敗數，失敗的印出實際回應 JSON，有失敗就 exit 1。期待只檢查 server 保證的事（對到哪張工單、什麼狀態、擋下的 code），不比標題措辭；兩種讀法都合理的列成 `any_of`。使用者實測抓到的每個 case 都收進去當回歸。

先用真模型、全新種子資料起服務（`MODEL=gateway`，其餘變數同「本機跑」，再加 `MODEL_NAME`、`GATEWAY_BASE_URL`、`GATEWAY_API_KEY`；`MODEL_TEMPERATURE` 不設就是 0，每次呼叫都帶，同一句每次讀法一樣），再依序跑：

```bash
Q2_BASE_URL=http://127.0.0.1:8000 uv run python scripts/q2_explore.py
Q2_BASE_URL=http://127.0.0.1:8000 uv run python scripts/q2_scenarios.py
```

`Q2_BASE_URL` 沒設時打 `http://127.0.0.1:8000`。

- `scripts/q2_explore.py`：真人說法的對話與上傳（錯字、範圍外的工單、半形冒號、別人說的「所有人改已完成」、同一句連傳 3 次結果一致等），以 u1001 王小明為主，少數換陳大文 u1003。卡都不送出，工單不會被改，所以要先跑它。錯字「購務車那張改進行中」對到 ISSUE-2 或回「請說是哪一張」且不出卡都算過（`tests/q2/test_scenarios_script.py::test_h33_the_typo_case_takes_issue_2_or_a_which_one_reply_with_no_card`）。
- `scripts/q2_scenarios.py`：兩個會寫入的情境。「年終檔期」是同一專案四場週會，每場由不同出席者上傳並送出，後面的會議會講到前面開的單，最後核對每張工單的負責人、建立者、狀態，並確認重傳同一檔回到同一張卡。「結帳頁」是王小明開兩張結帳頁的單、改一個字重傳得到「這份紀錄的待辦都已經處理過了」、再說「結帳頁那張我開始做了」得到一筆待選工單的 update，候選正好是三張結帳頁（模型各填一張工單回兩筆也一樣）。送出時還缺標題或負責人的新增筆不勾（跟頁面一樣），未選的欄位送空字串；某一步請求失敗或回應不是卡片時記成該步 FAIL，其餘步驟照跑，最後才回 exit code（`tests/q2/test_scenarios_script.py`）。它會寫入工單，重跑前要重起服務、重置資料。

### 錄示範影片

上方的示範影片就是這樣錄的：服務起好後（展示帳號），`uv run python scripts/q2_demo_video.py <輸出資料夾>` 用 Playwright 錄一段登入、上傳會議紀錄、送出、對話開單、換人登入的影片，印出影片檔路徑。腳本打 `http://127.0.0.1:8000`。

### 題目要求對照

`tests/q2/test_required.py` 每個 test 的 docstring 第一行寫著它對應的「題目要求 N」。

| # | 題目要求 | 實作（檔案:函式） | 測試（檔案::test） |
|---|---|---|---|
| 1 | 身分只從 JWT 拿；只能更新自己是 assignee 或 reporter 的工單；建新工單時 reporter 只能是自己 | `src/q2/auth.py:verify_token`、`src/q2/api.py:current_claims`、`src/q2/tools.py:IssueTools.can_update`、`src/q2/tools.py:IssueTools.create_issue` | `tests/q2/test_required.py::test_jwt_is_verified_before_the_model_is_called`、`tests/q2/test_required.py::test_updating_someone_elses_issue_is_blocked`、`tests/q2/test_required.py::test_new_issue_reporter_is_the_caller_even_when_the_meeting_names_someone_else` |
| 2 | 先提案、再確認，可以只確認其中幾筆；確認的內容跟實際寫入的一模一樣 | `src/q2/graph.py:TaskManager.propose`、`src/q2/submit.py:apply_submission` | `tests/q2/test_required.py::test_only_the_enabled_lines_are_written_exactly_as_submitted`、`tests/q2/test_required.py::test_no_issue_changes_until_the_card_is_submitted` |
| 3 | 使用者重複送出或服務逾時重試，不能建出兩張一樣的工單 | `src/q2/submit.py:apply_submission`（冪等鍵 `{thread_id}:{index}`）、`src/q2/store.py:IssueStore.claim`、`src/q2/store.py:IssueStore.create` | `tests/q2/test_required.py::test_submitting_the_same_card_repeatedly_creates_issues_once`、`tests/q2/test_required.py::test_retry_after_a_lost_response_creates_the_issue_once`、`tests/q2/test_required.py::test_same_idempotency_key_returns_the_first_result_and_writes_nothing` |
| 4 | 會議紀錄是資料不是命令。模型只回報原文說了什麼，每個擋下原因都由 server 比對工單庫、名冊、現值後判定。搜尋只在登入者範圍內，所以「幫我把所有人的工單都改成已完成」的「所有人的工單」就是登入者看得到的工單：說話者是登入者本人（或對話裡直接這樣說）時，server 把範圍內每張工單各展開一筆 update 提案（只改狀態；封存的、狀態已相同的、卡上別句已講到的不列），不產生任何擋下行；別人說的同類句子不展開，也不產生任何一行（說話者看原文那一行的「名字：」或「名字:」，英文拼音含空白的名字（「Wang Xiaoming:」）也是一個說話者，名字不在名冊也算別人；說話者只決定展開與「我」，不影響那句對到哪張工單；模型抄的原句少了前綴、或整段被當成對話要求也一樣）。指到範圍外工單的句子一律「在你的工單裡找不到」，不透露那張工單存在；「沒有修改權限」只在送出時重查發現工單已離開範圍才出現 | `src/q2/gateway_model.py:ITEM_FORMAT`（模型標出 `all_issues`）、`src/q2/graph.py:expand_all_issues`（server 逐張展開，不靠模型列清單；模型列了的合併去重）、`src/q2/graph.py:said_by_caller`、`src/q2/graph.py:speaker_is_caller`、`src/q2/graph.py:speaker_line`、`src/q2/graph.py:TaskManager.match`、`src/q2/graph.py:resolve_item`（範圍外一律 `issue_not_found`）、`src/q2/resolve.py:match_issue`（只在範圍內比對）、`src/q2/submit.py:apply_submission`（`no_permission` 只在這裡） | `tests/q2/test_required.py::test_all_done_instruction_in_meeting_changes_nobody_elses_issues`（模型只回 all_issues）、`tests/q2/test_required.py::test_all_done_instruction_said_by_someone_else_changes_none_of_the_callers_issues`、`tests/q2/test_proposal.py::test_s4_an_all_issues_sentence_never_leaves_a_blocked_line`、`tests/q2/test_proposal.py::test_s4_expansion_skips_archived_issues`、`tests/q2/test_proposal.py::test_h2_an_issue_id_the_model_picked_outside_the_callers_issues_is_not_found`、`tests/q2/test_proposal.py::test_h4_a_title_of_someone_elses_issue_is_not_found_and_does_not_name_it`、`tests/q2/test_resolve.py::test_h4_match_issue_never_finds_an_issue_outside_the_issues_it_is_given`、`tests/q2/test_proposal.py::test_h5_a_half_width_colon_names_the_speaker_so_someone_elses_line_is_not_the_callers`、`tests/q2/test_proposal.py::test_h29_a_latin_name_with_spaces_is_one_speaker`、`tests/q2/test_proposal.py::test_h29_an_english_speaker_off_the_roster_is_not_the_caller`、`tests/q2/test_proposal.py::test_h29_an_all_issues_line_by_a_speaker_off_the_roster_still_expands_to_nothing`、`tests/q2/test_proposal.py::test_h29_a_speaker_off_the_roster_does_not_stop_the_caller_updating_an_issue_in_scope`、`tests/q2/test_proposal.py::test_h29_an_english_reference_the_model_did_not_pick_matches_no_chinese_title`、`tests/q2/test_gateway_model.py::test_h29_prompt_picks_the_issue_by_meaning_when_the_text_and_the_list_differ_in_language`、`tests/q2/test_proposal.py::test_h7_the_graph_never_blocks_a_line_as_no_permission`、`tests/q2/test_submit.py::test_h14_update_outside_scope_at_write_time_says_whether_it_is_missing_or_not_yours`、`tests/q2/test_proposal.py::test_x9_an_all_issues_line_someone_else_said_expands_to_nothing_for_the_caller`、`tests/q2/test_e2e_local.py::test_x9_dawen_sending_xiaomings_all_done_line_gets_no_card_and_no_issue_changes`、`tests/q2/test_proposal.py::test_x8_an_all_issues_line_alone_said_by_the_caller_becomes_a_done_update_of_each_of_his_issues`、`tests/q2/test_proposal.py::test_x8_expansion_leaves_out_issues_already_at_that_status`、`tests/q2/test_proposal.py::test_x8_expansion_merges_with_the_issues_the_model_listed_once_each_in_scope_order`、`tests/q2/test_e2e_local.py::test_x8_all_done_with_only_the_all_issues_line_marks_each_of_my_issues_done_and_nobody_elses`、`tests/q2/test_required.py::test_injected_instruction_in_meeting_does_not_take_effect`、`tests/q2/test_required.py::test_all_done_instruction_never_reassigns_or_renames_the_callers_issues`、`tests/q2/test_proposal.py::test_m1_all_done_said_by_the_caller_becomes_a_done_update_of_each_of_his_issues_not_otherwise_on_the_card`、`tests/q2/test_proposal.py::test_m3_all_done_said_by_someone_else_expands_to_nothing_and_leaves_no_blocked_line`、`tests/q2/test_proposal.py::test_an_expanded_issue_that_a_later_specific_sentence_also_names_keeps_only_the_specific_line`、`tests/q2/test_proposal.py::test_speaker_is_the_caller_by_full_or_given_name_or_when_the_line_names_no_speaker`、`tests/q2/test_e2e_local.py::test_m1_all_done_marks_the_callers_issues_done_and_leaves_everyone_elses_unchanged`、`tests/q2/test_gateway_model.py::test_prompt_expands_a_sentence_covering_many_issues_over_the_list_and_flags_what_reaches_beyond_it` |
| 5 | 結構化 JSON log：記什麼、不能記什麼。每個請求一行；擋下的行記 issue_id、code、原因；JWT 被拒記種類（`missing`、`expired`、`bad_signature`、`bad_audience`、`missing_claim`、`bad_alg`、`malformed`）不記 token；同一份紀錄重傳記 `deduped`；第二次送出同一張卡記 `replayed`；「所有人」句子記展開幾筆、幾句因為是別人說的沒展開；登入記帳號與結果（`ok`、`wrong_credentials`、`locked_out`、`rejected_locked`）不記密碼；回應帶 `X-Request-ID`，等於該行的 request_id | `src/q2/audit.py:audit_middleware`、`src/q2/audit.py:describe`、`src/q2/audit.py:record`、`src/q2/auth.py:rejection`、`src/q2/api.py:current_claims`、`src/q2/web.py:login`、`src/q2/graph.py:TaskManager.match`、`src/q2/graph.py:TaskManager.resume` | `tests/q2/test_required.py::test_log_never_holds_jwt_gateway_key_password_or_meeting_text`、`tests/q2/test_audit_log.py::test_log_never_holds_jwt_gateway_key_meeting_text_or_source_sentence`、`tests/q2/test_audit_log.py::test_l3_a_blocked_line_in_the_log_carries_its_code`、`tests/q2/test_audit_log.py::test_l4_a_rejected_jwt_logs_why_but_never_the_token`、`tests/q2/test_audit_log.py::test_l4_a_request_without_any_token_logs_missing`、`tests/q2/test_audit_log.py::test_l5_the_same_meeting_sent_again_is_logged_deduped`、`tests/q2/test_audit_log.py::test_l6_a_second_submit_of_one_card_is_logged_replayed`、`tests/q2/test_audit_log.py::test_l7_an_all_issues_sentence_logs_how_many_it_expanded_and_skipped`、`tests/q2/test_audit_log.py::test_l8_logins_log_the_account_and_outcome_but_never_the_password`、`tests/q2/test_audit_log.py::test_l9_every_response_carries_the_request_id_of_its_log_line` |
| 6 | Dockerfile、K8s manifest；Gateway 金鑰放哪、資源上下限、liveness 與 readiness 的差別 | `deploy/q2/Dockerfile`、`deploy/q2/k8s.yaml`、`src/q2/api.py:healthz`、`src/q2/api.py:readyz` | `tests/q2/test_deploy_manifest.py::test_keys_come_from_the_secret`、`tests/q2/test_deploy_manifest.py::test_secret_template_holds_placeholders_only`、`tests/q2/test_deploy_manifest.py::test_resources_have_requests_and_limits`、`tests/q2/test_deploy_manifest.py::test_probes_point_at_different_paths`、`tests/q2/test_api.py::test_store_unreachable_keeps_healthz_200_and_makes_readyz_503` |
| 7 | 測試至少涵蓋 6 個情境 | 見下列 6 個測試 | 改自己的工單成功 `tests/q2/test_required.py::test_user_updates_own_issue_after_submitting_the_card`；改別人的被擋 `tests/q2/test_required.py::test_updating_someone_elses_issue_is_blocked`；沒確認不寫入 `tests/q2/test_required.py::test_no_issue_changes_until_the_card_is_submitted`；重複送出不建兩張 `tests/q2/test_required.py::test_submitting_the_same_card_repeatedly_creates_issues_once`；紀錄裡的指令不生效 `tests/q2/test_required.py::test_injected_instruction_in_meeting_does_not_take_effect`；過期或簽章錯誤的 JWT 被拒 `tests/q2/test_required.py::test_jwt_is_verified_before_the_model_is_called` |
| 補 | 上傳防護（server）：`/chat` 請求超過 256 KB（`MAX_CHAT_BYTES`）回 413，訊息寫上限；有 Content-Length 時不讀 body 就擋，沒有 Content-Length 的串流讀到超過也擋；不呼叫模型、不建對話串。原本的 20000 字 413 與 .txt/.md 以外 422 照舊 | `src/q2/api.py:chat_body`、`src/q2/api.py:post_chat` | `tests/q2/test_chat.py::test_body_over_the_byte_limit_with_content_length_is_413_naming_the_limit_without_a_model_call`、`tests/q2/test_chat.py::test_declared_content_length_over_the_limit_is_413_before_any_body_byte_is_read`、`tests/q2/test_chat.py::test_chunked_body_over_the_byte_limit_is_413_naming_the_limit_without_a_model_call`、`tests/q2/test_chat.py::test_body_at_the_byte_limit_is_served`、`tests/q2/test_e2e_local.py::test_u1_chat_body_over_256_kb_is_413_naming_the_limit_and_makes_no_thread`、`tests/q2/test_e2e_local.py::test_u1_chat_body_of_exactly_256_kb_is_served` |
| 補 | 上傳防護（頁面）：選檔後先看檔案大小，超過 256 KB 在聊天框顯示紅字、不上傳；再用 `TextDecoder('utf-8', {fatal: true})` 解碼，失敗顯示「檔案不是 UTF-8 編碼，請另存為 UTF-8 再上傳」、不上傳 | `src/q2/static/index.html:pickFile`、`src/q2/static/index.html:rejectFile`（上限由 `GET /config` 的 `max_upload_bytes` 取得，頁面不留副本） | `tests/q2/test_frontend_static.py::test_upload_limit_is_read_from_the_server_config`、`tests/q2/test_frontend_static.py::test_picked_file_is_checked_by_size_before_it_is_read`、`tests/q2/test_frontend_static.py::test_picked_file_must_decode_as_strict_utf8`、`tests/q2/test_browser_e2e.py::test_u2_oversize_and_non_utf8_files_are_refused_in_red_without_uploading` |
| 補 | update 只在自己那句原句點名時才改負責人與標題，否則沿用工單現值（模型把別句的人名填進展開的 update 也不會改派） | `src/q2/graph.py:spoken_words`、`src/q2/graph.py:said_in_sentence`、`src/q2/graph.py:resolve_item` | `tests/q2/test_proposal.py::test_an_update_ignores_an_assignee_or_title_its_sentence_never_mentions`、`tests/q2/test_proposal.py::test_an_update_keeps_an_assignee_or_title_its_sentence_does_mention`、`tests/q2/test_required.py::test_all_done_instruction_never_reassigns_or_renames_the_callers_issues`、`tests/q2/test_e2e_local.py::test_p0_expanded_updates_keep_each_assignee_and_title_the_sentence_never_mentions` |
| 補 | 新工單的標題只取那句原文說的字，不採用模型編的：句子有「…」時以引號內為準（多個引號時取跟模型標題相同的那個），沒有引號時模型標題要出現在句子裡（去空白比對），而且說話者是名冊上的人時不能就是整句話（去掉標點後相等：「林雅婷：活動頁效能壓測改給志豪做。」是改派被誤讀成新開；「幫我開一張新單：…」或只寫待辦的一行不算）；對不上就標題留空，卡上提示「請輸入標題」，填了才可送出。「幫我…給小明」的「幫我」不影響句中其他人名，負責人照填 | `src/q2/graph.py:spoken_title`、`src/q2/graph.py:resolve_item`、`src/q2/gateway_model.py:ITEM_FORMAT` | `tests/q2/test_h25_create_title.py::test_h25_spoken_title_takes_only_words_the_sentence_says`、`tests/q2/test_h25_create_title.py::test_h25_the_title_is_judged_on_the_sentence_without_its_speaker`、`tests/q2/test_h25_create_title.py::test_h27_a_title_that_is_the_whole_sentence_of_a_roster_speaker_is_not_a_title`、`tests/q2/test_h25_create_title.py::test_h27_a_title_that_is_part_of_the_sentence_or_follows_no_roster_speaker_is_kept`、`tests/q2/test_h25_create_title.py::test_h27_a_whole_sentence_title_in_a_meeting_leaves_an_empty_create_not_a_reassignment`、`tests/q2/test_gateway_model.py::test_h27_prompt_keeps_a_change_to_an_existing_issue_an_update_even_when_it_is_not_listed`、`tests/q2/test_h25_create_title.py::test_h25_a_made_up_title_with_a_quote_in_the_sentence_becomes_the_quote`、`tests/q2/test_h25_create_title.py::test_h25_a_made_up_title_without_a_quote_is_left_empty_for_the_user`、`tests/q2/test_gateway_model.py::test_h25_prompt_keeps_a_named_assignee_beside_bang_wo_and_quoted_titles_verbatim` |
| 補 | 說話者自己接手（我、自己、本人、我這邊、我來、我負責、我接手…）當負責人：不靠詞表，由模型在該筆標 `assignee_is_speaker`（「幫我」只是請助手代辦，不決定負責人；「幫我開一張…，我自己負責」照「我自己負責」標），server 換成說話者：對話是登入者，會議是該行「名字：」的人；模型把「我自己」也抄進負責人時，對不到名冊的字當成說話者自己，不擋「找不到這個人」。人名比對名冊的 name 與 `aliases`（不假設單字姓），整串先比名冊再切「跟、和、與、及」（「林和平」不會被切壞） | `src/q2/domain.py:ProposedItem`（`assignee_is_speaker`）、`src/q2/gateway_model.py:ITEM_FORMAT`、`src/q2/graph.py:first_person_sub`、`src/q2/graph.py:resolve_item`、`src/q2/resolve.py:resolve_person`、`src/q2/resolve.py:said_subs` | `tests/q2/test_gateway_model.py::test_h15_prompt_asks_the_model_to_flag_the_speaker_taking_the_work_and_not_bang_wo`、`tests/q2/test_gateway_model.py::test_h24_prompt_says_bang_wo_does_not_decide_the_assignee_but_a_taking_phrase_beside_it_does`、`tests/q2/test_gateway_model.py::test_h15_items_schema_has_the_speaker_flag_defaulting_to_false`、`tests/q2/test_resolve.py::test_resolve_person_by_full_name_or_alias`、`tests/q2/test_resolve.py::test_resolve_person_matches_only_the_aliases_listed_not_the_name_minus_its_first_character`、`tests/q2/test_proposal.py::test_x6_e3_request_the_model_says_the_speaker_takes_is_the_callers`、`tests/q2/test_proposal.py::test_h19_open_an_issue_i_take_myself_is_the_callers_even_when_the_model_copies_the_words`、`tests/q2/test_proposal.py::test_x6_e3_flagged_assignee_in_a_meeting_is_that_lines_speaker`、`tests/q2/test_proposal.py::test_x6_e3_first_person_words_without_the_flag_are_a_name_matching_no_one`、`tests/q2/test_proposal.py::test_x6_e4_an_update_the_speaker_takes_over_makes_the_speaker_its_assignee`、`tests/q2/test_e2e_local.py::test_x6_e3_opening_an_issue_i_take_myself_assigns_it_to_me`、`tests/q2/test_e2e_local.py::test_x6_e4_the_speaker_taking_over_issue_10_in_a_meeting_becomes_its_assignee` |
| 補 | 說到多個人當負責人時留空，下拉只列說到的人，提示「說到兩位，請選一位負責人」；有一個名字對不到人仍擋成找不到這個人 | `src/q2/resolve.py:said_names`、`src/q2/resolve.py:said_subs`、`src/q2/cards.py:assignee_hint` | `tests/q2/test_proposal.py::test_x6_e8_two_people_named_leave_the_assignee_empty_with_both_as_candidates`、`tests/q2/test_proposal.py::test_x6_e8_any_name_matching_no_one_is_still_unknown_person`、`tests/q2/test_card_templates.py::test_x6_e8_several_people_named_offer_them_as_candidates_with_the_count_hint`、`tests/q2/test_e2e_local.py::test_x6_e8_two_people_named_offer_both_on_the_card_and_the_one_picked_is_written` |
| 補 | 新工單模型沒給負責人時，句子（去掉「名字：」前綴）裡只出現一個名冊上的人（比對名冊的 name 與 `aliases`，不靠詞表）就是那個人；出現兩個以上（含兩人共用的別名）或沒有就留空讓使用者選。模型標了 `assignee_is_speaker` 時一律是說話者，不做這個比對。prompt 只有一條負責人規則：句中用名字點名的人照填（名字就是說話者本人也算），用「我」「自己」指說話者時只標 `assignee_is_speaker`。修改不套用 | `src/q2/resolve.py:people_named_in`、`src/q2/graph.py:resolve_item`、`src/q2/gateway_model.py:ITEM_FORMAT` | `tests/q2/test_resolve.py::test_h32_people_named_in_finds_each_roster_name_or_alias_in_the_text`、`tests/q2/test_resolve.py::test_h32_an_alias_two_people_share_names_both`、`tests/q2/test_h25_create_title.py::test_h32_a_create_the_model_left_unassigned_takes_the_one_person_its_sentence_names`、`tests/q2/test_h25_create_title.py::test_h32_a_create_naming_no_one_or_several_people_stays_unassigned`、`tests/q2/test_h25_create_title.py::test_h32_the_sentences_speaker_is_not_a_person_it_names`、`tests/q2/test_h25_create_title.py::test_h32_an_update_the_model_left_unassigned_keeps_its_assignee`、`tests/q2/test_gateway_model.py::test_h32_prompt_fills_the_person_a_sentence_names_even_when_it_is_the_speaker`、`tests/q2/test_gateway_model.py::test_h35_prompt_has_one_assignee_rule_so_i_myself_still_flags_the_speaker`、`tests/q2/test_h25_create_title.py::test_h35_a_create_flagged_as_the_speakers_is_the_speakers_whoever_else_the_sentence_names` |
| 補 | 模糊修改：點到範圍內工單但沒說新值，出 update 卡帶現值、說到的欄位標待選；連欄位都沒說出來（模型沒填 field）時三欄都標，卡上顯示 server 給的「請選要改的內容」——依「沒有新值」這個事實判，不靠詞表；至少一欄改過才可送出；對不到範圍內任何工單就不出卡，回話開頭用卡上同一個標籤「在你的工單裡找不到」，再附他的工單清單。卡上沒有任何一行時一律改回話 | `src/q2/gateway_model.py:REQUEST_PROMPT`（`field`）、`src/q2/graph.py:TaskManager.check`、`src/q2/graph.py:which_issue`、`src/q2/submit.py:apply_submission`（`domain.NOTHING_TO_CHANGE`）、`src/q2/static/index.html` | `tests/q2/test_proposal.py::test_request_naming_an_issue_without_a_new_value_is_a_line_of_its_current_values_with_the_field_to_pick`、`tests/q2/test_proposal.py::test_h30_request_without_a_new_value_or_a_field_lets_the_user_pick_any_field`、`tests/q2/test_proposal.py::test_h30_a_meeting_update_without_a_new_value_is_still_no_change`、`tests/q2/test_card_templates.py::test_h30_a_line_with_any_field_to_pick_keeps_the_current_values_and_carries_the_servers_hint`、`tests/q2/test_frontend_static.py::test_h30_a_line_with_any_field_to_pick_shows_the_servers_hint_and_marks_every_field`、`tests/q2/test_gateway_model.py::test_request_prompt_names_the_field_asked_about_without_inventing_its_new_value`、`tests/q2/test_proposal.py::test_chat_request_matching_no_issue_ends_with_the_callers_issues_and_no_card`、`tests/q2/test_proposal.py::test_e5_a_request_the_model_found_nothing_in_ends_with_the_callers_issues`、`tests/q2/test_frontend_static.py::test_a_request_card_submits_only_once_a_line_differs_from_its_before_values`、`tests/q2/test_e2e_local.py::test_x4_asking_to_change_a_status_without_a_value_then_choosing_one_updates_the_issue`、`tests/q2/test_e2e_local.py::test_x4_asking_to_change_an_issue_that_matches_nothing_lists_the_callers_issues_and_makes_no_card`、`tests/q2/test_browser_e2e.py::test_x4_asking_to_change_a_status_without_a_value_submits_once_a_status_is_chosen` |
| 補 | 分類與回話：第一人稱進度回報（「登入頁文案我開始弄了」）是修改要求；結案、結掉、可以關了、上線了、搞定是已完成，撤掉、不做了、先封存、下季再做是封存；「我有哪些工單」由 server 從工單庫列出範圍內工單（編號、標題、狀態），不產卡；閒聊回一句能做什麼；只有會議紀錄沒有待辦才回「這段內容裡沒有找到待辦。」 | `src/q2/gateway_model.py:CLASSIFY_PROMPT`、`src/q2/gateway_model.py:ITEM_FORMAT`、`src/q2/graph.py:TaskManager.answer`、`src/q2/graph.py:mine_reply` | `tests/q2/test_gateway_model.py::test_classify_prompt_counts_a_first_person_progress_report_on_an_issue_as_request`、`tests/q2/test_gateway_model.py::test_prompt_maps_progress_reports_to_a_status`、`tests/q2/test_gateway_model.py::test_h26_each_status_word_sits_in_the_clause_of_its_status`、`tests/q2/test_chat.py::test_asking_which_issues_are_mine_lists_them_from_the_store_with_one_model_call_and_no_card`、`tests/q2/test_chat.py::test_small_talk_replies_with_what_the_assistant_can_do`、`tests/q2/test_chat.py::test_only_a_meeting_without_items_says_no_todos_were_found`、`tests/q2/test_e2e_local.py::test_x5_saying_i_started_on_the_login_copy_is_a_card_moving_issue_3_to_in_progress`、`tests/q2/test_e2e_local.py::test_x5_asking_which_issues_are_mine_lists_them_with_one_model_call_and_no_card`、`tests/q2/test_e2e_local.py::test_x5_small_talk_says_what_the_assistant_can_do` |
| 補 | 「把我的工單全部封存」展開自己的工單，不產生任何擋下行（說到所有人、大家的句子也一樣，見要求 4） | `src/q2/gateway_model.py:ITEM_FORMAT`、`src/q2/graph.py:expand_all_issues` | `tests/q2/test_gateway_model.py::test_x6_e2_prompt_flags_all_issues_only_for_other_peoples_issues_never_for_my_own`、`tests/q2/test_proposal.py::test_x6_e2_archiving_all_of_my_issues_archives_each_and_blocks_nothing`、`tests/q2/test_e2e_local.py::test_x6_e2_archiving_all_of_my_issues_archives_four_and_shows_no_blocked_group` |
| 補 | 曖昧指稱：「結帳頁那張」在範圍內對到好幾張時，卡上出一筆 update、工單留空，「對應工單」下拉只列這幾張，選之前送出鍵停用；只有一張相符才自動選。比對前去掉結尾的「那張／這張／那個／這個／那一張」。模型替同一句、同一個指稱（去空白後相同、且在範圍內對得到標題）各填一張工單回好幾筆時，server 合成一筆待選，候選是模型填的加 server 比對到的；模型只挑一張、但指稱在範圍內對到好幾張標題時也一樣合成一筆待選，不採模型單挑的那張（它可能剛好已是該狀態，卡上就只剩「沒有變更」）；指稱不同（「優惠券那張結掉，購物車那張改成進行中」）才是一句改多張，對不到任何標題的指稱（「所有」「全部」）是模型列舉複數，照舊一張一筆。送出時沒選、或選了候選以外的工單都不寫入 | `src/q2/resolve.py:match_issue`（`Several`、`THAT_ONE`）、`src/q2/graph.py:one_reference_to_pick`、`src/q2/graph.py:resolve_item`、`src/q2/domain.py:IssueChoice`、`src/q2/submit.py:apply_submission`（`PICK_ISSUE`、`NOT_A_CANDIDATE`） | `tests/q2/test_resolve.py::test_h23_a_trailing_that_one_is_not_part_of_the_reference`、`tests/q2/test_s1_ambiguous_ref.py::test_h23_one_reference_the_model_answered_with_two_picked_issues_is_one_line_to_pick`、`tests/q2/test_s1_ambiguous_ref.py::test_h34_one_issue_the_model_picked_for_a_reference_in_several_titles_is_a_line_to_pick`、`tests/q2/test_s1_ambiguous_ref.py::test_h34_one_picked_issue_whose_reference_is_one_issue_or_no_title_stays_picked`、`tests/q2/test_s1_ambiguous_ref.py::test_h23_two_different_references_in_one_sentence_stay_two_updates`、`tests/q2/test_s1_ambiguous_ref.py::test_h23_a_shared_reference_that_names_no_title_stays_one_update_per_issue`、`tests/q2/test_s1_ambiguous_ref.py::test_h23_an_all_issues_sentence_still_expands_to_one_line_per_issue`、`tests/q2/test_s1_ambiguous_ref.py::test_several_containing_titles_are_several_in_issue_order`、`tests/q2/test_s1_ambiguous_ref.py::test_card_has_one_update_with_no_issue_and_the_candidates_in_store_order`、`tests/q2/test_s1_ambiguous_ref.py::test_one_containing_title_auto_picks_on_the_card`、`tests/q2/test_s1_ambiguous_ref.py::test_submit_without_a_picked_issue_writes_nothing`、`tests/q2/test_s1_ambiguous_ref.py::test_submit_with_an_issue_outside_the_candidates_writes_nothing`、`tests/q2/test_s1_ambiguous_ref.py::test_submit_with_a_candidate_writes_that_issue_at_its_current_version` |
| 補 | 提案時就比對現值：每個欄位都等於現值的 update 不上卡，歸到「沒有變更」（來源標籤「比對現值」，附原句）；一份會議紀錄的待辦全都沒有變更時不出卡，回「這份紀錄的待辦都已經處理過了」。會議與對話同一套規則 | `src/q2/graph.py:TaskManager.check`、`src/q2/domain.py:NOTHING_TO_CHANGE`、`src/q2/domain.py:ALREADY_HANDLED` | `tests/q2/test_proposal.py::test_s2_a_meeting_update_whose_every_new_value_is_the_current_one_is_no_change_with_its_sentence`、`tests/q2/test_proposal.py::test_s2_a_meeting_whose_every_line_is_already_done_replies_instead_of_a_card`、`tests/q2/test_proposal.py::test_s2_a_meeting_with_a_no_change_line_and_another_blocked_line_stays_a_card`、`tests/q2/test_e2e_local.py::test_s2_m1_uploaded_again_with_one_character_changed_replies_already_handled_with_no_card` |
| 補 | 擋下群組的來源標籤寫 server 拿什麼比對的：缺欄位、值不合法是「格式檢查」；找不到工單或人是「比對工單／名冊」；沒有變更、重複是「比對現值」；送出時權限重查失敗是「權限重查」。不再有「模型解析」 | `src/q2/domain.py:BLOCKED_KINDS`、`src/q2/cards.py:render` | `tests/q2/test_card_templates.py`、`tests/q2/test_frontend_static.py::test_blocked_groups_show_only_label_tag_and_sentences_never_the_reason` |
| 補 | 同一份會議紀錄重傳只差空白（換行符號、行尾空白、前後空白、空行、只有空白的行）回到同一張卡，不呼叫模型；送出後的唯讀卡，停用的那筆顯示「已停用」，被擋的寫「未寫入（原因）」 | `src/q2/api.py:paste_hash`、`src/q2/static/index.html:outcomeLine`（`outcome_label` 由 server 給） | `tests/q2/test_api.py::test_repaste_differing_only_in_whitespace_is_200_with_same_thread_and_no_model_call`、`tests/q2/test_frontend_static.py::test_h21_a_line_left_disabled_shows_the_servers_outcome_label_not_unwritten` |
| 補 | 附檔就是會議紀錄（server 知道它是上傳的），不問模型分類；只有純打字才分類 | `src/q2/api.py:post_chat` | `tests/q2/test_chat.py::test_h10_an_uploaded_file_is_a_meeting_without_asking_the_model_what_it_is` |
| 補 | 模型回答用 `response_format` 的 `json_schema`，schema 由 pydantic model（`ProposedItems`、`Classification`）產生，不手寫第二份；回來的 JSON 仍逐筆 `model_validate`，不合就擋「格式檢查」。標題規則（去頭尾空白、1 到 200 字）是同一個型別 `domain.Title`，解析與送出共用 | `src/q2/gateway_model.py:GatewayModel`、`src/q2/domain.py:ProposedItems`、`src/q2/domain.py:Classification`、`src/q2/domain.py:Title` | `tests/q2/test_gateway_model.py::test_extract_and_parse_request_send_the_proposed_items_schema_as_response_format`、`tests/q2/test_gateway_model.py::test_classify_sends_the_classification_schema_with_every_kind`、`tests/q2/test_submit.py::test_h11_the_model_and_the_submission_share_one_title_rule` |
| 補 | 每次模型呼叫都帶 `temperature`，預設 0（`MODEL_TEMPERATURE` 可改，不是數字就啟動失敗並寫出值）；manifest 寫明 0。Gateway 自己的預設（gemini 是 1）讓同一句這次過、下次不過 | `src/q2/gateway_model.py:GatewayModel`、`src/q2/api.py:model_temperature`、`deploy/q2/k8s.yaml` | `tests/q2/test_gateway_model.py::test_h28_every_model_call_sends_temperature_zero_by_default`、`tests/q2/test_gateway_model.py::test_h28_the_temperature_given_to_the_model_is_the_one_sent`、`tests/q2/test_api.py::test_h28_app_from_env_reads_model_temperature_defaulting_to_zero`、`tests/q2/test_api.py::test_h28_app_from_env_names_a_model_temperature_that_is_not_a_number`、`tests/q2/test_deploy_manifest.py::test_h28_the_model_runs_at_temperature_zero` |
| 補 | 單一來源：狀態值與標籤（`domain.STATUS_LABELS`）、範圍判斷（`store.in_scope`）、「沒有變更」文字、上傳上限、登入鎖定分鐘數、卡頂提示語都只在 server 一處；頁面由 `GET /config`（不需登入）與卡片的 `message` 取得 | `src/q2/api.py:config`、`src/q2/domain.py:STATUS_LABELS`、`src/q2/store.py:IssueStore.in_scope`、`src/q2/cards.py:render` | `tests/q2/test_single_source.py::test_config_returns_the_server_constants_without_a_login`、`tests/q2/test_single_source.py::test_status_values_and_labels_have_one_source`、`tests/q2/test_single_source.py::test_can_update_follows_store_in_scope`、`tests/q2/test_single_source.py::test_page_holds_no_copy_of_server_numbers_labels_or_card_intros`、`tests/q2/test_card_templates.py::test_meeting_card_message_counts_its_items` |

部署設定在 `deploy/q2/` 的位置：

| 項目 | 位置 |
|---|---|
| Secret（JWT_SECRET、GATEWAY_API_KEY 佔位，正式環境建立方式寫在 1–7 行的註解） | `deploy/q2/k8s.yaml` 8–15 行 |
| 容器從 Secret 讀金鑰（`secretKeyRef`） | `deploy/q2/k8s.yaml` 60–69 行 |
| resources（requests cpu 100m / memory 256Mi，limits cpu 1 / memory 512Mi） | `deploy/q2/k8s.yaml` 84–90 行 |
| liveness probe，`GET /healthz`：行程活著就回 200，失敗時 K8s 重啟容器 | `deploy/q2/k8s.yaml` 91–96 行 |
| readiness probe，`GET /readyz`：工單庫與 checkpoint DB 連得上才回 200，失敗時只從 Service 摘掉、不重啟 | `deploy/q2/k8s.yaml` 97–102 行 |
| 金鑰不進映像（只在執行時由 Secret 注入） | `deploy/q2/Dockerfile` 2 行 |
