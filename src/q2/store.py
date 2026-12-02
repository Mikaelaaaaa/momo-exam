import hashlib
import json
import sqlite3
import threading

FIELDS = ("issue_id", "title", "assignee", "reporter", "status", "version")
STATUSES = ("todo", "in_progress", "done", "withdrawn")
EDITABLE = ("title", "assignee", "status")


class VersionConflict(Exception):
    """The issue changed after the card was made."""


class IssueNotFound(Exception):
    pass


class ReplayConflict(Exception):
    """The idempotency key was already used to write different content."""


class AlreadyClaimed(Exception):
    """The thread was already claimed by a submission with different content."""


def digest(obj):
    """sha256 of the canonical JSON of `obj`."""
    canonical = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def update_digest(issue_id, changes):
    return digest({"action": "update", "issue_id": issue_id, "fields": changes})


class IssueStore:
    """Mock ticket system on SQLite. Every write carries an idempotency key, so a retry returns the first result."""

    def __init__(self, path):
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self.conn:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS issues (issue_id TEXT PRIMARY KEY, title TEXT NOT NULL,"
                " assignee TEXT NOT NULL, reporter TEXT NOT NULL, status TEXT NOT NULL, version INTEGER NOT NULL)")
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS writes (idem_key TEXT PRIMARY KEY, issue_id TEXT NOT NULL,"
                " digest TEXT NOT NULL)")
            self.conn.execute("CREATE TABLE IF NOT EXISTS claims (thread_id TEXT PRIMARY KEY, digest TEXT NOT NULL)")

    @classmethod
    def from_fixture(cls, db_path, json_path):
        rows = json.loads(json_path.read_text(encoding="utf-8"))
        for row in rows:
            missing = [f for f in FIELDS if f not in row]
            if missing:
                raise ValueError(f"工單缺少欄位 {missing}：{row.get('issue_id', '<沒有 issue_id>')}")
        store = cls(db_path)
        with store.lock, store.conn:
            if store.conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0] == 0:
                store.conn.executemany(
                    "INSERT INTO issues VALUES (:issue_id, :title, :assignee, :reporter, :status, :version)", rows)
        return store

    def all(self):
        with self.lock:
            return [dict(r) for r in self.conn.execute("SELECT * FROM issues ORDER BY rowid")]

    def get(self, issue_id):
        with self.lock:
            row = self.conn.execute("SELECT * FROM issues WHERE issue_id = ?", (issue_id,)).fetchone()
        if row is None:
            raise IssueNotFound(issue_id)
        return dict(row)

    def in_scope(self, sub):
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM issues WHERE assignee = ? OR reporter = ? ORDER BY rowid", (sub, sub))
            return [dict(r) for r in rows]

    def ping(self):
        with self.lock:
            self.conn.execute("SELECT 1").fetchone()

    def claim(self, thread_id, content_digest):
        """Reserve `thread_id` for one submission. The same content may claim again, so a retry after a crash
        continues; different content raises AlreadyClaimed."""
        with self.lock, self.conn:
            row = self.conn.execute("SELECT digest FROM claims WHERE thread_id = ?", (thread_id,)).fetchone()
            if row is None:
                self.conn.execute("INSERT INTO claims VALUES (?, ?)", (thread_id, content_digest))
            elif row["digest"] != content_digest:
                raise AlreadyClaimed(thread_id)

    def claimed_digest(self, thread_id):
        """Digest of the submission that claimed `thread_id`, or None when it was never claimed."""
        with self.lock:
            row = self.conn.execute("SELECT digest FROM claims WHERE thread_id = ?", (thread_id,)).fetchone()
        return None if row is None else row["digest"]

    def replayed_update(self, issue_id, changes, idem_key):
        """The row a stored update under `idem_key` returned, or None when the key is unused. Raises ReplayConflict
        when the key was used for other content."""
        with self.lock:
            return self._replayed(idem_key, update_digest(issue_id, changes))

    def _replayed(self, idem_key, content_digest):
        row = self.conn.execute("SELECT issue_id, digest FROM writes WHERE idem_key = ?", (idem_key,)).fetchone()
        if row is None:
            return None
        if row["digest"] != content_digest:
            raise ReplayConflict(idem_key)
        return dict(self.conn.execute("SELECT * FROM issues WHERE issue_id = ?", (row["issue_id"],)).fetchone())

    def create(self, title, assignee, reporter, status, idem_key):
        content = digest({"action": "create", "issue_id": None,
                          "fields": {"title": title, "assignee": assignee, "status": status}})
        with self.lock, self.conn:
            done = self._replayed(idem_key, content)
            if done is not None:
                return done
            count = self.conn.execute("SELECT COUNT(*) FROM issues").fetchone()[0]
            issue_id = f"ISSUE-{count + 1}"
            self.conn.execute("INSERT INTO issues VALUES (?, ?, ?, ?, ?, 1)",
                              (issue_id, title, assignee, reporter, status))
            self.conn.execute("INSERT INTO writes VALUES (?, ?, ?)", (idem_key, issue_id, content))
            return dict(self.conn.execute("SELECT * FROM issues WHERE issue_id = ?", (issue_id,)).fetchone())

    def update(self, issue_id, changes, expected_version, idem_key):
        unknown = set(changes) - set(EDITABLE)
        if unknown:
            raise ValueError(f"不能修改的欄位：{sorted(unknown)}")
        content = update_digest(issue_id, changes)
        with self.lock, self.conn:
            done = self._replayed(idem_key, content)
            if done is not None:
                return done
            row = self.conn.execute("SELECT version FROM issues WHERE issue_id = ?", (issue_id,)).fetchone()
            if row is None:
                raise IssueNotFound(issue_id)
            if row["version"] != expected_version:
                raise VersionConflict(f"{issue_id} 的 version 是 {row['version']}，卡片上是 {expected_version}")
            sets = ", ".join(f"{k} = ?" for k in changes)
            self.conn.execute(f"UPDATE issues SET {sets}, version = version + 1 WHERE issue_id = ?",
                              (*changes.values(), issue_id))
            self.conn.execute("INSERT INTO writes VALUES (?, ?, ?)", (idem_key, issue_id, content))
            return dict(self.conn.execute("SELECT * FROM issues WHERE issue_id = ?", (issue_id,)).fetchone())
