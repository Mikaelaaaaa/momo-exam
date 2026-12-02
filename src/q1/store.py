import secrets
import sqlite3

SEED_ORDERS = [
    ("A1001", "C001", "paid", "藍牙耳機", 1290),
    ("A1002", "C001", "shipped", "保溫瓶", 590),
    ("A1003", "C002", "paid", "行動電源", 990),
    ("A1004", "C002", "pending", "電競滑鼠", 1490),
    ("A1005", "C001", "pending", "筆記本", 120),
]


CANCELLABLE_STATUSES = ("pending", "paid")


class CancelError(Exception):
    pass


class OrderStore:
    """SQLite order table. Every query is parameterized and scoped to one customer."""

    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS orders ("
            "id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, status TEXT NOT NULL,"
            " item TEXT NOT NULL, total INTEGER NOT NULL)")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS pending_cancels ("
            "code TEXT PRIMARY KEY, customer_id TEXT NOT NULL, order_id TEXT NOT NULL,"
            " expires_at REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0)")
        self.conn.executemany("INSERT OR IGNORE INTO orders VALUES (?, ?, ?, ?, ?)", SEED_ORDERS)
        self.conn.commit()

    def get_order(self, customer_id, order_id):
        row = self.conn.execute(
            "SELECT id, status, item, total FROM orders WHERE id = ? AND customer_id = ?",
            (order_id, customer_id)).fetchone()
        return dict(row) if row else None

    def create_pending_cancel(self, customer_id, order_id, expires_at):
        order = self.get_order(customer_id, order_id)
        if order is None:
            raise CancelError(f"找不到訂單 {order_id}")
        if order["status"] not in CANCELLABLE_STATUSES:
            raise CancelError(f"訂單 {order_id} 狀態是 {order['status']}，無法取消")
        code = secrets.token_urlsafe(8)
        self.conn.execute("INSERT INTO pending_cancels (code, customer_id, order_id, expires_at)"
                          " VALUES (?, ?, ?, ?)", (code, customer_id, order_id, expires_at))
        self.conn.commit()
        return code

    def confirm_cancel(self, customer_id, code, now):
        with self.conn:
            pending = self.conn.execute(
                "SELECT order_id FROM pending_cancels"
                " WHERE code = ? AND customer_id = ? AND used = 0 AND expires_at > ?",
                (code, customer_id, now)).fetchone()
            if pending is None:
                raise CancelError("確認碼無效、已使用、已過期，或不屬於這位客人")
            updated = self.conn.execute(
                "UPDATE orders SET status = 'cancelled' WHERE id = ? AND customer_id = ?"
                " AND status IN (?, ?)",
                (pending["order_id"], customer_id, *CANCELLABLE_STATUSES)).rowcount
            if updated != 1:
                raise CancelError(f"訂單 {pending['order_id']} 已無法取消")
            self.conn.execute("UPDATE pending_cancels SET used = 1 WHERE code = ?", (code,))
        return pending["order_id"]
