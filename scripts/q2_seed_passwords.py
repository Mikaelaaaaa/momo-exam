"""Generate one random password per seed user; write only scrypt hashes, print plaintext once.

Run from the repo root:  PYTHONPATH=src uv run python scripts/q2_seed_passwords.py
Output lines are `sub name password`; they are shown once and stored nowhere.
"""

import argparse
import json
import secrets
import sys
from pathlib import Path

from q2.domain import load_users
from q2.passwords import hash_password

SEED = Path(__file__).resolve().parents[1] / "src" / "q2" / "seed"


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--users", type=Path, default=SEED / "users.json")
    parser.add_argument("--out", type=Path, default=SEED / "passwords.json")
    args = parser.parse_args(argv)

    users = load_users(args.users)
    passwords = {sub: secrets.token_urlsafe(12) for sub in sorted(users)}
    hashes = {sub: hash_password(password) for sub, password in passwords.items()}
    args.out.write_text(json.dumps(hashes, indent=2) + "\n", encoding="utf-8")
    for sub, password in passwords.items():
        print(f"{sub} {users[sub]['name']} {password}")


if __name__ == "__main__":
    main(sys.argv[1:])
