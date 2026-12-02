import importlib.util
import json
from pathlib import Path

import pytest

from q2.passwords import (
    DUMMY_HASH,
    LoginThrottle,
    hash_password,
    load_passwords,
    verify_password,
)
from q2_paths import SEED

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "q2_seed_passwords.py"
_spec = importlib.util.spec_from_file_location("q2_seed_passwords", SCRIPT)
seed_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(seed_script)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_hash_format_is_scrypt_with_params_salt_and_hash():
    parts = hash_password("pw-u1001").split("$")
    assert parts[:4] == ["scrypt", str(2**14), "8", "1"]
    assert len(bytes.fromhex(parts[4])) == 16
    assert len(bytes.fromhex(parts[5])) == 32


def test_same_password_gets_a_new_salt_each_time():
    first, second = hash_password("pw-u1001"), hash_password("pw-u1001")
    assert first != second
    assert first.split("$")[4] != second.split("$")[4]


def test_verify_accepts_the_right_password_and_rejects_a_wrong_one():
    stored = hash_password("pw-u1001")
    assert verify_password("pw-u1001", stored) is True
    assert verify_password("pw-u1002", stored) is False


def test_dummy_hash_is_a_valid_stored_hash():
    assert verify_password("anything", DUMMY_HASH) is False


@pytest.mark.parametrize(
    "stored",
    ["secret-garbage", "scrypt$16384$8$1$abcd", "bcrypt$16384$8$1$00$00", "scrypt$xx$8$1$00$00"],
)
def test_malformed_stored_hash_raises_without_echoing_it(stored):
    with pytest.raises(ValueError) as excinfo:
        verify_password("pw", stored)
    message = str(excinfo.value)
    assert stored not in message
    assert "garbage" not in message and "xx" not in message


def test_load_passwords_reads_sub_to_stored(tmp_path):
    path = tmp_path / "passwords.json"
    path.write_text(json.dumps({"u1001": "scrypt$1$2$3$aa$bb"}), encoding="utf-8")
    assert load_passwords(path) == {"u1001": "scrypt$1$2$3$aa$bb"}


def test_throttle_locks_at_the_fifth_failure_and_unlocks_after_300_seconds():
    clock = FakeClock()
    throttle = LoginThrottle(clock=clock)
    for _ in range(4):
        throttle.failed("u1001")
        assert throttle.locked("u1001") is False
    throttle.failed("u1001")
    assert throttle.locked("u1001") is True
    assert throttle.locked("u1002") is False
    clock.now += 299
    assert throttle.locked("u1001") is True
    clock.now += 1
    assert throttle.locked("u1001") is False


def test_throttle_success_resets_the_failure_count():
    throttle = LoginThrottle(clock=FakeClock())
    for _ in range(4):
        throttle.failed("u1001")
    throttle.succeeded("u1001")
    for _ in range(4):
        throttle.failed("u1001")
    assert throttle.locked("u1001") is False


def test_throttle_counts_unknown_usernames():
    throttle = LoginThrottle(clock=FakeClock())
    for _ in range(5):
        throttle.failed("nobody")
    assert throttle.locked("nobody") is True


def test_seed_script_writes_only_hashes_that_verify_against_printed_passwords(tmp_path, capsys):
    out = tmp_path / "passwords.json"
    seed_script.main(["--users", str(SEED / "users.json"), "--out", str(out)])
    printed = [line.split(" ") for line in capsys.readouterr().out.splitlines()]
    assert [sub for sub, _, _ in printed] == ["u1001", "u1002", "u1003", "u1004", "u1005"]
    text = out.read_text(encoding="utf-8")
    stored = json.loads(text)
    assert sorted(stored) == ["u1001", "u1002", "u1003", "u1004", "u1005"]
    for sub, _, password in printed:
        assert password not in text
        assert verify_password(password, stored[sub]) is True
    assert len({password for _, _, password in printed}) == 5
