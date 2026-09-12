"""
Imlo Bot - Uzbek text corrector for Telegram.

Single-file Vercel serverless function. Telegram POSTs updates here via webhook;
we correct the text with Claude and reply. No long-running process, no polling.

Endpoints:
    GET  /          health check
    POST /          Telegram webhook
"""
import copy
import hmac
import html
import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler

import httpx

# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def env(name: str, default: str = "") -> str:
    """Read an env var, stripping whitespace and any UTF-8 BOM.

    A BOM here is not hypothetical: PowerShell's `Set-Content -Encoding utf8`
    writes one, and it silently rode into the deployed PROVIDER value once,
    turning every lookup into a miss with no error anywhere.
    """
    return os.environ.get(name, default).strip().lstrip("﻿").strip()


BOT_TOKEN = env("BOT_TOKEN")
WEBHOOK_SECRET = env("WEBHOOK_SECRET")

# The model layer is swappable so today's provider is never a trap, and so
# Phase 2 can A/B them on a real Uzbek eval instead of guessing.
PROVIDER = (env("PROVIDER") or "gemini").lower()

# Ordered best-first. Gemini's free tier returns 503 "high demand" and 429
# "resource exhausted" often enough that a single-model bot visibly breaks;
# measured 2026-09-12, ~1 transient failure in 5 calls. The chain plus a short
# backoff turns that into a slower answer instead of no answer.
DEFAULT_CHAINS = {
    "gemini": ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash"],
    "anthropic": ["claude-opus-5"],
    "bedrock": [
        "us.anthropic.claude-sonnet-4-6",
        "us.anthropic.claude-opus-4-5-20251101-v1:0",
    ],
}
MODEL_CHAIN = [m.strip() for m in env("MODEL").split(",") if m.strip()]
MODEL_CHAIN = MODEL_CHAIN or DEFAULT_CHAINS.get(PROVIDER, [])
MODEL = MODEL_CHAIN[0] if MODEL_CHAIN else ""

TRANSIENT = ("503", "429", "500", "502", "504", "UNAVAILABLE",
             "RESOURCE_EXHAUSTED", "overloaded", "high demand", "rate limit")

TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

# Longest input we accept. Keeps latency under Telegram's webhook patience.
MAX_INPUT_CHARS = 3000
# Telegram's hard limit on an inline keyboard copy_text payload.
COPY_BUTTON_LIMIT = 256
# Telegram updates are small; anything larger is not a real update.
MAX_BODY_BYTES = 256 * 1024

_client = None

# --------------------------------------------------------------------------
# Uzbek orthography - pure functions, no API calls
# --------------------------------------------------------------------------

# The 2026 reform (Senate-approved 2026-09-10, awaiting presidential signature):
#   Sh -> S-cedilla, Ch -> C-cedilla, O` -> O-umlaut, G` -> G-breve
# `ng` is dropped from the alphabet but the combination is still written, so it
# needs no substitution here.
NEW_ALPHABET = [("oʻ", "ö"), ("gʻ", "ğ"), ("sh", "ş"), ("ch", "ç")]

# Every apostrophe-ish character people actually type, mapped to the standard
# forms: U+02BB (modifier turned comma) after o/g, U+02BC (modifier apostrophe)
# everywhere else as the tutuq belgisi.
_APOSTROPHES = "'‘’ʻʼ`´′"
# One pass, not two: a second sweep would overwrite the U+02BB the first one
# just wrote, since U+02BB is itself in the set.
_ANY_APOSTROPHE = re.compile(f"([oOgG])?[{re.escape(_APOSTROPHES)}]")


def normalize(text: str) -> str:
    """Standardise apostrophes so downstream matching is reliable.

    People type o' o` o’ o′ for the same letter. After o and g the mark is
    always the letter modifier (U+02BB); anywhere else it is the tutuq belgisi
    (U+02BC).
    """
    def repl(m):
        return m.group(1) + "ʻ" if m.group(1) else "ʼ"

    return _ANY_APOSTROPHE.sub(repl, text)


def to_new_alphabet(text: str) -> str:
    """Render text in the reformed Latin alphabet.

    Deliberately NOT an LLM call - it is four substitutions and it must never
    hallucinate. Uzbek orthography already separates s|h and c|h across
    morpheme boundaries with the tutuq belgisi (is'hoq), so a bare `sh` or `ch`
    is always the digraph.

    Idempotent: the reformed letters contain no `sh`/`ch`/`o-turned-comma`
    sequences, so re-running it is a no-op. Cyrillic passes through untouched.
    """
    out = []
    i = 0
    lowered = text.lower()
    while i < len(text):
        for old, new in NEW_ALPHABET:
            if lowered.startswith(old, i):
                # First character's case decides the case of the replacement.
                out.append(new.upper() if text[i].isupper() else new)
                i += len(old)
                break
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def is_cyrillic(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return False
    cyr = sum(1 for c in letters if "Ѐ" <= c <= "ӿ")
    return cyr > len(letters) / 2


# --------------------------------------------------------------------------
# Claude
# --------------------------------------------------------------------------

SYSTEM_PROMPT = """You are an expert Uzbek (o'zbek tili) proofreader. You fix \
text that ordinary people write on Telegram: posts, messages, captions.

Fix ONLY these things:
- spelling and orthography (imlo)
- grammar and case endings
- punctuation (vergul, nuqta, so'roq belgisi, tire)
- capitalisation
- spacing (missing or doubled spaces)

NEVER do these things:
- NEVER change word choice, tone, register, or style
- NEVER rewrite or restructure sentences
- NEVER "improve" phrasing that is already grammatical
- NEVER standardise dialect. Tashkent, Fargona, Xorazm, Samarqand forms are \
all correct Uzbek. Leave them exactly as written.
- NEVER translate anything
- NEVER add or remove content, greetings, or sign-offs

The writer must still recognise their own voice in your output. When in doubt, \
change nothing.

Code-switching: Uzbek speakers mix in Russian and English words constantly. \
Leave those words alone unless they are plainly misspelled in their own language.

Preserve EXACTLY, byte for byte: emoji, #hashtags, @mentions, URLs, phone \
numbers, prices, line breaks and paragraph breaks.

Script: return the SAME script you were given. Latin in, Latin out. Cyrillic \
in, Cyrillic out. Never transliterate.

Apostrophes in Latin script: write o and g with U+02BB (oʻ, gʻ). Write the \
tutuq belgisi with U+02BC (sanʼat, isʼhoq).

If the input is already correct, return it completely unchanged with an empty \
changes list. Inventing corrections for correct text is the worst thing you \
can do.

For `changes`, list at most 8 items, shortest-first, each with the original \
fragment, the fixed fragment, and a 2-4 word reason in Uzbek (e.g. "vergul \
qoʻshildi", "imlo xatosi", "gap boshi")."""

CORRECTION_SCHEMA = {
    "type": "object",
    "properties": {
        "corrected": {"type": "string"},
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "before": {"type": "string"},
                    "after": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["before", "after", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["corrected", "changes"],
    "additionalProperties": False,
}

CYRILLIC_SCHEMA = {
    "type": "object",
    "properties": {"cyrillic": {"type": "string"}},
    "required": ["cyrillic"],
    "additionalProperties": False,
}


def _strip_unsupported(schema: dict) -> dict:
    """Gemini's response_schema is an OpenAPI 3.0 subset and rejects
    `additionalProperties`. Strip it recursively."""
    schema = copy.deepcopy(schema)

    def walk(node):
        if isinstance(node, dict):
            node.pop("additionalProperties", None)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    return schema


def _gemini(system: str, user: str, schema: dict, model: str) -> dict:
    global _client
    from google import genai
    from google.genai import types

    if _client is None:
        _client = genai.Client(api_key=env("GEMINI_API_KEY"))

    response = _client.models.generate_content(
        model=model,
        contents=user,
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=_strip_unsupported(schema),
            temperature=0,
        ),
    )
    return json.loads(response.text)


def _anthropic(system: str, user: str, schema: dict, model: str) -> dict:
    global _client
    import anthropic

    if _client is None:
        _client = anthropic.Anthropic()

    response = _client.messages.create(
        model=model,
        max_tokens=8000,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={
            "effort": "low",
            "format": {"type": "json_schema", "schema": schema},
        },
    )
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)


def _bedrock(system: str, user: str, schema: dict, model: str) -> dict:
    """Claude via AWS Bedrock. Bedrock has no structured-output parameter, so
    the schema is described in the prompt and the response is fenced-JSON."""
    global _client
    import boto3

    if _client is None:
        if not os.environ.get("AWS_BEARER_TOKEN_BEDROCK"):
            key_file = os.path.join(os.path.expanduser("~"), ".aws", "bedrock_api_key")
            if os.path.exists(key_file):
                with open(key_file, encoding="utf-8") as f:
                    os.environ["AWS_BEARER_TOKEN_BEDROCK"] = f.read().strip()
        _client = boto3.client(
            "bedrock-runtime",
            region_name=env("AWS_REGION") or "us-east-1",
        )

    response = _client.converse(
        modelId=model,
        system=[{"text": f"{system}\n\nReply with JSON matching this schema and "
                         f"nothing else:\n{json.dumps(schema)}"}],
        messages=[{"role": "user", "content": [{"text": user}]}],
        inferenceConfig={"maxTokens": 4000, "temperature": 0},
    )
    text = response["output"]["message"]["content"][0]["text"].strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    return json.loads(text)


PROVIDERS = {"gemini": _gemini, "anthropic": _anthropic, "bedrock": _bedrock}


def _is_transient(exc: Exception) -> bool:
    blob = f"{type(exc).__name__} {exc}"
    return any(marker in blob for marker in TRANSIENT)


def _json_call(system: str, user: str, schema: dict) -> dict:
    """Try each model in the chain, retrying once on a transient failure.

    A permanent error (bad key, bad schema) raises immediately rather than
    burning the whole chain on the same mistake three times over.
    """
    try:
        provider = PROVIDERS[PROVIDER]
    except KeyError:
        raise RuntimeError(
            f"Unknown PROVIDER {PROVIDER!r}. Expected one of {sorted(PROVIDERS)}."
        ) from None

    last = None
    for model in MODEL_CHAIN:
        for attempt in range(2):
            try:
                return provider(system, user, schema, model)
            except Exception as exc:  # noqa: BLE001
                last = exc
                if not _is_transient(exc):
                    raise
                print(f"transient on {model} (attempt {attempt + 1}): "
                      f"{type(exc).__name__}: {str(exc)[:120]}")
                if attempt == 0:
                    time.sleep(1.5)
    raise last or RuntimeError("no models configured")


def correct(text: str) -> dict:
    return _json_call(SYSTEM_PROMPT, text, CORRECTION_SCHEMA)


def to_cyrillic(text: str) -> str:
    """Latin -> Cyrillic. An LLM call because the mapping has real exceptions
    (word-initial e->э vs ye->е, ts->ц, tutuq->ъ) that a lookup table gets
    subtly wrong."""
    system = (
        "You transliterate Uzbek from the Latin script to the Cyrillic script. "
        "Output the Cyrillic transliteration and nothing else. Do not correct, "
        "translate or alter the text in any way - only change the script. "
        "Preserve emoji, #hashtags, @mentions, URLs, numbers and line breaks "
        "exactly. Text already in Cyrillic must be returned unchanged."
    )
    return _json_call(system, text, CYRILLIC_SCHEMA)["cyrillic"]


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------

def tg(method: str, **payload):
    with httpx.Client(timeout=20.0) as client:
        r = client.post(f"{TELEGRAM_API}/{method}", json=payload)
        return r.json()


def result_keyboard(text: str) -> dict:
    rows = []
    if len(text) <= COPY_BUTTON_LIMIT:
        rows.append([{"text": "\U0001f4cb Nusxa olish", "copy_text": {"text": text}}])
    rows.append([
        {"text": "\U0001f195 Yangi alifbo", "callback_data": "alpha"},
        {"text": "\U0001f524 Кирилл", "callback_data": "cyr"},
    ])
    return {"inline_keyboard": rows}


WELCOME = (
    "\U0001f44b <b>Imlo</b> — oʻzbek matnini toʻgʻrilaydi.\n\n"
    "Menga xabar yuboring — imlo, grammatika va tinish belgilarini "
    "toʻgʻrilab qaytaraman. Uslubingizga tegmayman.\n\n"
    "Javob ostidagi tugmalar:\n"
    "• \U0001f4cb <b>Nusxa olish</b> — bir bosishda nusxa oling\n"
    "• \U0001f195 <b>Yangi alifbo</b> — Ş Ç Ö Ğ "
    "(2026-yil islohoti, <i>loyiha</i>)\n"
    "• \U0001f524 <b>Кирилл</b> — kirill yozuviga oʻtkazish\n\n"
    "Hoziroq matn yuborib koʻring."
)


def handle_message(msg: dict):
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()

    if not text:
        tg("sendMessage", chat_id=chat_id,
           text="Menga <b>matn</b> yuboring — uni toʻgʻrilab beraman.",
           parse_mode="HTML")
        return

    if text.startswith("/start") or text.startswith("/help"):
        tg("sendMessage", chat_id=chat_id, text=WELCOME, parse_mode="HTML")
        return

    if text.startswith("/"):
        return

    if len(text) > MAX_INPUT_CHARS:
        tg("sendMessage", chat_id=chat_id,
           text=f"Matn juda uzun ({len(text)} belgi). "
                f"Iltimos, {MAX_INPUT_CHARS} belgidan qisqaroq yuboring.")
        return

    tg("sendChatAction", chat_id=chat_id, action="typing")

    try:
        result = correct(normalize(text))
    except Exception as exc:  # noqa: BLE001 - surface any failure to the user
        # Truncated: provider errors can echo the request back, which would
        # put the user's private message text into the logs.
        print(f"correct() failed: {type(exc).__name__}: {str(exc)[:200]}")
        tg("sendMessage", chat_id=chat_id,
           text="⚠️ Xatolik yuz berdi. Birozdan soʻng qayta urinib koʻring.")
        return

    corrected = result["corrected"]
    changes = result.get("changes") or []

    if changes:
        lines = [f"✅ <b>{len(changes)} ta oʻzgarish</b>"]
        for c in changes[:8]:
            lines.append(
                f"• <s>{html.escape(c['before'])}</s> → "
                f"<b>{html.escape(c['after'])}</b> "
                f"<i>({html.escape(c['reason'])})</i>"
            )
        header = "\n".join(lines)
    else:
        header = "✅ <b>Matn toʻgʻri yozilgan</b> — xato topilmadi."

    tg("sendMessage", chat_id=chat_id, text=header, parse_mode="HTML")
    # The corrected text goes out as its own clean message so tap-and-hold copy
    # gets exactly the text and nothing else. No parse_mode - user content must
    # never be interpreted as markup.
    tg("sendMessage", chat_id=chat_id, text=corrected,
       reply_markup=result_keyboard(corrected))


def handle_callback(cq: dict):
    data = cq.get("data")
    msg = cq.get("message") or {}
    chat_id = msg.get("chat", {}).get("id")
    message_id = msg.get("message_id")
    current = msg.get("text") or ""

    if not chat_id or not current:
        tg("answerCallbackQuery", callback_query_id=cq["id"])
        return

    try:
        if data == "alpha":
            # Idempotent and script-safe, so it needs no stored state.
            new_text = to_new_alphabet(current)
            notice = "Yangi alifbo (loyiha)"
        elif data == "cyr":
            new_text = to_cyrillic(current)
            notice = "Кирилл"
        else:
            tg("answerCallbackQuery", callback_query_id=cq["id"])
            return
    except Exception as exc:  # noqa: BLE001
        print(f"callback {data} failed: {type(exc).__name__}: {exc}")
        tg("answerCallbackQuery", callback_query_id=cq["id"],
           text="Xatolik yuz berdi", show_alert=False)
        return

    tg("answerCallbackQuery", callback_query_id=cq["id"], text=notice)

    if new_text != current:
        tg("editMessageText", chat_id=chat_id, message_id=message_id,
           text=new_text, reply_markup=result_keyboard(new_text))


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

class handler(BaseHTTPRequestHandler):
    """Vercel's Python entry point. The class must be named `handler`."""

    def _respond(self, status: int, body: dict):
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        key_var = {
            "gemini": "GEMINI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY",
            "bedrock": "AWS_BEARER_TOKEN_BEDROCK",
        }.get(PROVIDER, "")
        self._respond(200, {
            "ok": True,
            "service": "imlo-bot",
            "provider": PROVIDER,
            "models": MODEL_CHAIN,
            "bot_token_set": bool(BOT_TOKEN),
            "model_key_set": bool(env(key_var)),
            # Surfaced because an unset secret now hard-fails every update --
            # better to see it here than to wonder why the bot went silent.
            "webhook_secret_set": bool(WEBHOOK_SECRET),
        })

    def do_POST(self):
        # FAIL CLOSED. An earlier version skipped the check entirely when
        # WEBHOOK_SECRET was empty -- and env vars really do arrive mangled
        # here (a UTF-8 BOM silently broke PROVIDER once). Without this, an
        # unauthenticated POST could drive `chat_id` from its own body and
        # make the bot message arbitrary chats, and burn the API quota.
        if not WEBHOOK_SECRET:
            print("REFUSED: WEBHOOK_SECRET is not set; refusing all updates")
            self._respond(503, {"ok": False, "error": "not configured"})
            return

        sent = self.headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
        if not hmac.compare_digest(sent, WEBHOOK_SECRET):
            self._respond(403, {"ok": False})
            return

        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            self._respond(413, {"ok": False})
            return
        raw = self.rfile.read(length) if length else b"{}"

        # Answer 200 no matter what happens below. A non-200 makes Telegram
        # redeliver the same update, which would double-reply to the user.
        try:
            update = json.loads(raw)
            if "message" in update:
                handle_message(update["message"])
            elif "callback_query" in update:
                handle_callback(update["callback_query"])
        except Exception as exc:  # noqa: BLE001
            print(f"update handling failed: {type(exc).__name__}: {str(exc)[:200]}")

        self._respond(200, {"ok": True})

    def log_message(self, fmt, *args):
        pass  # Vercel captures stdout already; skip the default access log.
