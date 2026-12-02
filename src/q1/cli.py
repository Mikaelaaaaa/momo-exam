"""Run the order agent by hand.

Needs OPENAI_API_KEY, LLM_MODEL, and JWT_SECRET. OPENAI_BASE_URL is optional and
points the SDK at an OpenAI-compatible gateway. The CLI signs a short-lived test JWT
for the given customer, so the agent still goes through full token verification.
"""
import argparse
import os
import sys
import time

import jwt
from openai import OpenAI

from q1.agent import AUDIENCE, AuthError, confirm_cancel, run
from q1.store import CancelError, OrderStore

DB_PATH = "q1.db"


def sign_test_token(customer_id, secret):
    claims = {"sub": customer_id, "aud": AUDIENCE, "exp": int(time.time()) + 300,
              "dept": "customer", "roles": ["customer"]}
    return jwt.encode(claims, secret, algorithm="HS256")


def main(argv):
    parser = argparse.ArgumentParser(prog="python -m q1.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    ask = sub.add_parser("ask", help="問訂單助理一個問題")
    ask.add_argument("--customer", required=True)
    ask.add_argument("message")
    confirm = sub.add_parser("confirm", help="用確認碼確認取消")
    confirm.add_argument("--customer", required=True)
    confirm.add_argument("code")
    args = parser.parse_args(argv)

    secret = os.environ["JWT_SECRET"]
    token = sign_test_token(args.customer, secret)
    store = OrderStore(DB_PATH)
    try:
        if args.command == "ask":
            print(run(args.message, token, client=OpenAI(), model=os.environ["LLM_MODEL"],
                      store=store, secret=secret, now=time.time()))
        else:
            order_id = confirm_cancel(token, args.code, store=store, secret=secret, now=time.time())
            print(f"訂單 {order_id} 已取消")
    except (AuthError, CancelError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
