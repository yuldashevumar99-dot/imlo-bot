#!/usr/bin/env python3
"""Set the bot's public identity: name, bio, description, command menu.

All copy is in Uzbek. Run after any wording change:
    python set_profile.py
"""
import os
import sys
from pathlib import Path

import httpx


def load_env():
    env_file = Path(__file__).with_name(".env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip().lstrip("﻿")
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


# Shown at the top of the chat list and profile header. Max 64 chars.
NAME = "Imlo — oʻzbek matnini toʻgʻrilash"

# The bio on the bot's profile page. Max 120 chars.
SHORT_DESCRIPTION = (
    "Matn yuboring — imlo, grammatika va tinish belgilarini toʻgʻrilayman. "
    "Yangi alifbo: Ş Ç Ö Ğ"
)

# Shown in an empty chat, before the first message. Max 512 chars.
DESCRIPTION = (
    "Men oʻzbekcha matningizdagi imlo, grammatika va tinish belgilari "
    "xatolarini toʻgʻrilayman.\n\n"
    "Uslubingizga, soʻz tanlovingizga va shevangizga tegmayman — faqat "
    "xatolarni tuzataman.\n\n"
    "Javob ostidagi tugmalar:\n"
    "\U0001f4cb Nusxa olish — bir bosishda nusxa oling\n"
    "\U0001f195 Yangi alifbo — Ş Ç Ö Ğ (2026-yil islohoti, loyiha)\n"
    "\U0001f524 Кирилл — kirill yozuviga oʻtkazish\n\n"
    "Matn yuboring va sinab koʻring."
)

COMMANDS = [
    {"command": "start", "description": "Botni ishga tushirish"},
    {"command": "help", "description": "Qanday ishlaydi?"},
]


def main():
    load_env()
    token = os.environ.get("BOT_TOKEN")
    if not token:
        sys.exit("BOT_TOKEN is not set. Put it in .env")

    api = f"https://api.telegram.org/bot{token}"
    calls = [
        ("setMyName", {"name": NAME}),
        ("setMyShortDescription", {"short_description": SHORT_DESCRIPTION}),
        ("setMyDescription", {"description": DESCRIPTION}),
        ("setMyCommands", {"commands": COMMANDS}),
    ]

    with httpx.Client(timeout=20.0) as c:
        for method, payload in calls:
            r = c.post(f"{api}/{method}", json=payload).json()
            status = "OK  " if r.get("ok") else "FAIL"
            detail = "" if r.get("ok") else f"  {r.get('description')}"
            print(f"{status} {method}{detail}")


if __name__ == "__main__":
    main()
