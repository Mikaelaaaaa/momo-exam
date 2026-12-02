"""Password hashing (scrypt, per-user salt) and per-username login throttling (D16)."""

import hashlib
import hmac
import json
import secrets
import threading
import time

N, R, P, DKLEN = 2**14, 8, 1, 32
# scrypt needs 128 * n * r bytes (16 MiB at the defaults); OpenSSL's default cap is 32 MiB.
MAXMEM = 64 * 1024 * 1024
FIELDS = 6


def _scrypt(password, salt, n, r, p, dklen):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=MAXMEM, dklen=dklen)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, N, R, P, DKLEN)
    return f"scrypt${N}${R}${P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    parts = stored.split("$")
    if len(parts) != FIELDS:
        raise ValueError(f"stored hash has {len(parts)} fields, expected {FIELDS}")
    if parts[0] != "scrypt":
        raise ValueError("stored hash scheme is not scrypt")
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt, expected = bytes.fromhex(parts[4]), bytes.fromhex(parts[5])
    except ValueError:
        raise ValueError("stored hash parameters, salt or hash are not well-formed") from None
    return hmac.compare_digest(_scrypt(password, salt, n, r, p, len(expected)), expected)


def load_passwords(path):
    """sub to stored hash."""
    return json.loads(path.read_text(encoding="utf-8"))


# Verified against for unknown usernames so the response takes as long as for a real one.
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


class LoginThrottle:
    """Locks a username for lock_seconds after max_failures consecutive failures; any username counts."""

    def __init__(self, max_failures=5, lock_seconds=300, clock=time.monotonic):
        self._max_failures = max_failures
        self._lock_seconds = lock_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = {}
        self._locked_until = {}

    def locked(self, username) -> bool:
        with self._lock:
            if username not in self._locked_until:
                return False
            if self._clock() < self._locked_until[username]:
                return True
            del self._locked_until[username]
            return False

    def failed(self, username):
        with self._lock:
            count = self._failures.get(username, 0) + 1
            if count >= self._max_failures:
                self._locked_until[username] = self._clock() + self._lock_seconds
                count = 0
            self._failures[username] = count

    def succeeded(self, username):
        with self._lock:
            self._failures.pop(username, None)
            self._locked_until.pop(username, None)
