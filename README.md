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
uv run python scripts/q2_seed_passwords.py   # 只跑一次：產生 src/q2/seed/passwords.json，明文密碼只印這一次
export JWT_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
export GATEWAY_API_KEY=dummy MODEL=mock MOCK_FIXTURES=tests/fixtures/q2 DATA_DIR=./q2-data
export COOKIE_SECURE=0                        # 本機是 http；沒設或設成其他值時 cookie 只走 https
PYTHONPATH=src uv run uvicorn --factory q2.api:app_from_env --port 8000
```

打開 http://localhost:8000 ，用 `u1001`–`u1005` 加上面印出的密碼登入。
