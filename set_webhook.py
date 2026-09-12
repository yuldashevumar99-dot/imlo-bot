#!/usr/bin/env python3
"""Point the Telegram bot at the deployed Vercel URL.

    python set_webhook.py https://imlo-bot.vercel.app

Run once after the first deploy, and again if the URL ever changes.
Reads BOT_TOKEN and WEBHOOK_SECRET from .env (or the environment).
"""
import os
import sys
from pathlib import Path

import httpx


def load_env():
    env_file = Path(__file__).with_name(".env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def main():
    load_env()
    token = os.environ.get("BOT_TOKEN")
    secret = os.environ.get("WEBHOOK_SECRET", "")

    if not token:
        sys.exit("BOT_TOKEN is not set. Put it in .env")
    if len(sys.argv) < 2:
        sys.exit("usage: python set_webhook.py https://your-app.vercel.app")

    url = sys.argv[1].rstrip("/")
    api = f"https://api.telegram.org/bot{token}"

    payload = {
        "url": url,
        "allowed_updates": ["message", "callback_query"],
        "drop_pending_updates": True,
    }
    if secret:
        payload["secret_token"] = secret

    with httpx.Client(timeout=20.0) as c:
        r = c.post(f"{api}/setWebhook", json=payload).json()
        print("setWebhook ->", r)
        if not r.get("ok"):
            sys.exit(1)

        info = c.get(f"{api}/getWebhookInfo").json()
        print("getWebhookInfo ->", info)

        me = c.get(f"{api}/getMe").json()
        if me.get("ok"):
            print(f"\nBot is live: https://t.me/{me['result']['username']}")


if __name__ == "__main__":
    main()
