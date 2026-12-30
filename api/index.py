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
import json
import os
import re
import time
from collections import Counter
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
# A private Telegram chat where only explicitly submitted quality feedback is
# delivered. Leave blank to keep the feedback feature disabled.
FEEDBACK_CHAT_ID = env("FEEDBACK_CHAT_ID")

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
# A public, static project asset. Override this for a custom domain without a
# code change. Telegram fetches this URL directly when a user sends /start.
WELCOME_PHOTO_URL = env("WELCOME_PHOTO_URL") or (
    "https://imlo-bot-citrus-350c.vercel.app/imlo-welcome-v2.png"
)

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

# The 2026 reform (signed 2026-10-21, takes effect 2027-04-22):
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
_PROTECTED_TOKEN = re.compile(
    r"https?://\S+|www\.\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|"
    r"[@#][\w_]+|\+?\d[\d\s().-]{5,}\d|"
    r"(?:[$€£]\s?\d[\d,.]*|\b\d[\d,.]*\s?(?:UZS|USD|EUR|so[ʻ'’]m)\b)",
    re.IGNORECASE,
)


def protected_content(text: str) -> Counter:
    """Tokens a proofreader must never alter, delete, or invent."""
    tokens = Counter(_PROTECTED_TOKEN.findall(text))
    # Keep emoji code points intact too. Variation selectors and joiners are
    # harmless if the visible emoji itself remains present.
    tokens.update(
        char for char in text
        if "\U0001F000" <= char <= "\U0001FAFF" or "\U00002600" <= char <= "\U000027BF"
    )
    return tokens


def preserves_protected_content(original: str, corrected: str) -> bool:
    """Reject output that damages links, handles, numbers, prices, or emoji."""
    return protected_content(original) == protected_content(corrected)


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


# Kept local and deliberately boring: this is transliteration, not language
# generation.  That makes the button effectively instant and avoids a second
# paid/provider request after the user has already waited for correction.
_CYRILLIC_MULTI = (
    ("oʻ", "ў"), ("gʻ", "ғ"), ("ö", "ў"), ("ğ", "ғ"),
    ("sh", "ш"), ("ch", "ч"), ("ş", "ш"), ("ç", "ч"),
    ("yo", "ё"), ("yu", "ю"), ("ya", "я"), ("ng", "ң"), ("ts", "ц"),
)
_CYRILLIC_SINGLE = str.maketrans({
    "a": "а", "b": "б", "d": "д", "f": "ф", "g": "г", "h": "ҳ",
    "i": "и", "j": "ж", "k": "к", "l": "л", "m": "м", "n": "н",
    "o": "о", "p": "п", "q": "қ", "r": "р", "s": "с", "t": "т",
    "u": "у", "v": "в", "x": "х", "y": "й", "z": "з",
    "ʼ": "ъ",
})
_LATIN_MULTI = (
    ("ў", "oʻ"), ("ғ", "gʻ"), ("ш", "sh"), ("ч", "ch"),
    ("ё", "yo"), ("ю", "yu"), ("я", "ya"), ("ң", "ng"), ("ц", "ts"),
)
_LATIN_SINGLE = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e",
    "э": "e", "ж": "j", "з": "z", "и": "i", "й": "y", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "қ": "q",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "x",
    "ҳ": "h", "ъ": "ʼ",
}
# Script conversion is deliberately conservative. These are verified lexical
# spellings which cannot be recovered from a one-letter mapping. They only
# match at the start of a word, so e.g. "asirk" is never rewritten as "цирк".
_LATIN_CYRILLIC_EXCEPTIONS = (("sirk", "цирк"),)
_CYRILLIC_LATIN_EXCEPTIONS = (("цирк", "sirk"),)
_PROTECTED_TOKENS = re.compile(
    r"https?://\S+|www\.\S+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|[@#][\w_]+",
    re.IGNORECASE,
)


def _cyr_case(source: str, target: str) -> str:
    """Keep an initial capital for both title case and ALL-CAPS digraphs."""
    if source.isupper():
        return target.upper()
    if source[0].isupper():
        return target[0].upper() + target[1:]
    return target


def _latin_case(source: str, target: str) -> str:
    """Mirror Cyrillic title case when a letter expands to Latin text."""
    if source.isupper():
        return target.upper()
    if source[0].isupper():
        return target[0].upper() + target[1:]
    return target


def _transliterate_segment(text: str) -> str:
    out = []
    i = 0
    lowered = text.lower()
    while i < len(text):
        matched_exception = False
        if i == 0 or not text[i - 1].isalpha():
            for latin, cyrillic in _LATIN_CYRILLIC_EXCEPTIONS:
                if lowered.startswith(latin, i):
                    out.append(_cyr_case(text[i:i + len(latin)], cyrillic))
                    i += len(latin)
                    matched_exception = True
                    break
        if matched_exception:
            continue
        for latin, cyrillic in _CYRILLIC_MULTI:
            if lowered.startswith(latin, i):
                out.append(_cyr_case(text[i:i + len(latin)], cyrillic))
                i += len(latin)
                break
        else:
            char = text[i]
            # Uzbek `e` at the beginning of a word is Э; after a letter it is
            # Е. `ye` has already been handled by the normal y + e pass.
            if char.lower() == "e":
                at_word_start = i == 0 or not text[i - 1].isalpha()
                out.append(_cyr_case(char, "э" if at_word_start else "е"))
            elif "Ѐ" <= char <= "ӿ":
                out.append(char)
            else:
                out.append(char.lower().translate(_CYRILLIC_SINGLE))
                if char.isupper() and out[-1] != char.lower():
                    out[-1] = out[-1].upper()
            i += 1
    return "".join(out)


def latin_to_cyrillic(text: str) -> str:
    """Fast Uzbek Latin→Cyrillic transliteration preserving links and handles."""
    normalized = normalize(text)
    out = []
    cursor = 0
    for match in _PROTECTED_TOKENS.finditer(normalized):
        out.append(_transliterate_segment(normalized[cursor:match.start()]))
        out.append(match.group())
        cursor = match.end()
    out.append(_transliterate_segment(normalized[cursor:]))
    return "".join(out)


def _latinise_segment(text: str) -> str:
    out = []
    i = 0
    lowered = text.lower()
    while i < len(text):
        matched_exception = False
        if i == 0 or not text[i - 1].isalpha():
            for cyrillic, latin in _CYRILLIC_LATIN_EXCEPTIONS:
                if lowered.startswith(cyrillic, i):
                    out.append(_latin_case(text[i:i + len(cyrillic)], latin))
                    i += len(cyrillic)
                    matched_exception = True
                    break
        if matched_exception:
            continue
        for cyrillic, latin in _LATIN_MULTI:
            if lowered.startswith(cyrillic, i):
                out.append(_latin_case(text[i:i + len(cyrillic)], latin))
                i += len(cyrillic)
                break
        else:
            char = text[i]
            latin = _LATIN_SINGLE.get(char.lower())
            if latin is None:
                out.append(char)
            else:
                out.append(_latin_case(char, latin))
            i += 1
    return "".join(out)


def cyrillic_to_latin(text: str) -> str:
    """Render Uzbek Cyrillic back to standard Latin, preserving web tokens."""
    out = []
    cursor = 0
    for match in _PROTECTED_TOKENS.finditer(text):
        out.append(_latinise_segment(text[cursor:match.start()]))
        out.append(match.group())
        cursor = match.end()
    out.append(_latinise_segment(text[cursor:]))
    return "".join(out)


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
- clear colloquial or dialect contractions when their standard Uzbek form is
  unambiguous

NEVER do these things:
- NEVER change the intended meaning, tone, register, or style
- NEVER rewrite or restructure sentences beyond what standard Uzbek requires
- NEVER make a casual message bureaucratic, literary, or overly formal
- NEVER translate anything
- NEVER add or remove content, greetings, or sign-offs

Use contemporary standard Uzbek (adabiy oʻzbek tili). The writer must still \
recognise their own voice: casual language may stay casual, but clear \
nonstandard contractions should be normalised. For example, correct \
"nimey" to "nega", "yozvosan" to "yozyapsan", and "boldi" to "boʻldi" \
when the surrounding meaning makes the correction clear. Do not replace a \
natural conversational word merely to sound more formal: for example, \
"unaqa" may remain "unaqa" when it matches the speaker's casual tone.

For example, correct `bu kanaqasi boldi nimey unaqa yozvosan?` to \
`Bu qanaqasi boʻldi, nega unaqa yozyapsan?`.

Code-switching: Uzbek speakers mix in Russian and English words constantly. \
Leave those words alone unless they are plainly misspelled in their own language.

Preserve EXACTLY, byte for byte: emoji, #hashtags, @mentions, URLs, phone \
numbers, prices, line breaks and paragraph breaks.

Script: return the SAME script you were given. Latin in, Latin out. Cyrillic \
in, Cyrillic out. Never transliterate.

Apostrophes in Latin script: write o and g with U+02BB (oʻ, gʻ). Write the \
tutuq belgisi with U+02BC (sanʼat, isʼhoq).

If the input is already correct, return it completely unchanged. Inventing \
corrections for correct text is the worst thing you can do."""

CORRECTION_SCHEMA = {
    "type": "object",
    "properties": {
        "corrected": {"type": "string"},
    },
    "required": ["corrected"],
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
    """Compatibility wrapper for the fast local transliterator."""
    return latin_to_cyrillic(text)


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------

def tg(method: str, **payload):
    with httpx.Client(timeout=20.0) as client:
        r = client.post(f"{TELEGRAM_API}/{method}", json=payload)
        return r.json()


def result_keyboard(text: str) -> dict:
    """Copy plus the two script-rendering options below every result."""
    rows = []
    if len(text) <= COPY_BUTTON_LIMIT:
        rows.append([{"text": "Nusxa", "copy_text": {"text": text}}])
    rows.append([
        {"text": "Alifbo", "callback_data": "alpha"},
        {"text": "Кирилл", "callback_data": "cyr"},
    ])
    if FEEDBACK_CHAT_ID:
        rows.append([{"text": "Notoʻgʻri", "callback_data": "feedback"}])
    return {"inline_keyboard": rows}


FEEDBACK_PROMPT_PREFIX = "Imlo-feedback-v1"
FEEDBACK_ANSWER_MARKER = "Bot javobi:\n"
FEEDBACK_INSTRUCTION = (
    "\n\nNima notoʻgʻri ekanini va kutilgan variantni shu xabarga javob qilib "
    "yozing. Zarur boʻlsa asl matnni ham qoʻshing. Bu ixtiyoriy fikr faqat "
    "Imlo sifatini yaxshilash uchun ko‘rib chiqiladi."
)


def _feedback_answer_from_reply(msg: dict) -> str | None:
    """Return the bot answer only for an explicit reply to our feedback prompt."""
    reply_text = (msg.get("reply_to_message") or {}).get("text") or ""
    if not reply_text.startswith(FEEDBACK_PROMPT_PREFIX + "\n"):
        return None
    body = reply_text.removeprefix(FEEDBACK_PROMPT_PREFIX + "\n")
    if not body.startswith(FEEDBACK_ANSWER_MARKER):
        return None
    return body.removeprefix(FEEDBACK_ANSWER_MARKER).removesuffix(FEEDBACK_INSTRUCTION)


def handle_feedback_submission(msg: dict) -> bool:
    """Forward only a voluntarily submitted report, without identity metadata."""
    bot_answer = _feedback_answer_from_reply(msg)
    if bot_answer is None:
        return False

    chat_id = msg["chat"]["id"]
    if not FEEDBACK_CHAT_ID:
        tg("sendMessage", chat_id=chat_id,
           text="Fikr qabul qilish hozircha yoqilmagan.")
        return True

    report = (
        "Imlo uchun ixtiyoriy sifat fikri\n\n"
        f"Bot javobi:\n{bot_answer}\n\n"
        f"Foydalanuvchi izohi:\n{(msg.get('text') or '').strip()}"
    )
    delivered = tg("sendMessage", chat_id=FEEDBACK_CHAT_ID, text=report)
    if delivered.get("ok"):
        tg("sendMessage", chat_id=chat_id,
           text="Rahmat. Fikringiz sifatni yaxshilash uchun yuborildi.")
    else:
        tg("sendMessage", chat_id=chat_id,
           text="Fikrni yuborib boʻlmadi. Keyinroq qayta urinib koʻring.")
    return True


WELCOME = (
    "<b>Imlo</b> — oʻzbekcha matningizni toʻgʻrilaydi.\n\n"
    "Imlo, grammatika va tinish belgilarini tuzataman. Uslubingiz, soʻz "
    "tanlovingiz o‘zgarishsiz qoladi.\n\n"
    "<b>Masalan</b>\n"
    "❌ <i>salom ustoz bugun darsga borolmayman</i>\n"
    "✅ <b>Salom, ustoz. Bugun darsga bora olmayman.</b>\n\n"
    "<b>Javobdagi tugmalar</b>\n"
    "Nusxa olish · Alifbo (Ş Ç Ö Ğ) · Kirill\n\n"
    "Matningizni yuboring va sinab koʻring."
)

PRIVACY = (
    "<b>Maxfiylik</b>\n\n"
    "Imlo xabarlaringizni alohida maʼlumotlar bazasida saqlamaydi va chat "
    "tarixini yuritmaydi. Matn faqat tuzatish uchun Gemini xizmatiga yuboriladi, "
    "javob qaytarilgach bot tomonidan saqlanmaydi.\n\n"
    "Telegram, Vercel va Gemini o‘z xizmat siyosatlariga muvofiq texnik "
    "maʼlumotlarni qayta ishlashi mumkin. Parol, karta raqami yoki boshqa juda "
    "maxfiy maʼlumotlarni yubormang.\n\n"
    "<b>Notoʻgʻri</b> tugmasi bo‘lsa, faqat siz ixtiyoriy yuborgan fikr bot "
    "sifatini yaxshilash uchun alohida ko‘rib chiqishga yuboriladi."
)


def send_welcome(chat_id: int):
    """Send a visual, compact welcome with a graceful text-only fallback."""
    response = tg(
        "sendPhoto", chat_id=chat_id, photo=WELCOME_PHOTO_URL,
        caption=WELCOME, parse_mode="HTML",
    )
    if not response.get("ok"):
        # A temporary Telegram image-fetch failure must not make /start silent.
        tg("sendMessage", chat_id=chat_id, text=WELCOME, parse_mode="HTML")


def handle_message(msg: dict):
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()

    if handle_feedback_submission(msg):
        return

    if not text:
        tg("sendMessage", chat_id=chat_id,
           text="Menga <b>matn</b> yuboring — uni toʻgʻrilab beraman.",
           parse_mode="HTML")
        return

    if text.startswith("/start") or text.startswith("/help"):
        send_welcome(chat_id)
        return

    if text.startswith("/privacy"):
        tg("sendMessage", chat_id=chat_id, text=PRIVACY, parse_mode="HTML")
        return

    if text.startswith("/"):
        return

    if len(text) > MAX_INPUT_CHARS:
        tg("sendMessage", chat_id=chat_id,
           text=f"Matn juda uzun ({len(text)} belgi). "
                f"Iltimos, {MAX_INPUT_CHARS} belgidan qisqaroq yuboring.")
        return

    source = normalize(text)
    tg("sendChatAction", chat_id=chat_id, action="typing")

    try:
        result = correct(source)
        # Prompt instructions alone are not enough for the things users most
        # need preserved. One retry handles a rare model slip; the safe
        # fallback is the user's normalised original rather than damaged data.
        if not preserves_protected_content(source, result["corrected"]):
            result = correct(source)
        if not preserves_protected_content(source, result["corrected"]):
            result = {"corrected": source}
    except Exception as exc:  # noqa: BLE001 - surface any failure to the user
        # Truncated: provider errors can echo the request back, which would
        # put the user's private message text into the logs.
        print(f"correct() failed: {type(exc).__name__}: {str(exc)[:200]}")
        tg("sendMessage", chat_id=chat_id,
           text="⚠️ Xatolik yuz berdi. Birozdan soʻng qayta urinib koʻring.")
        return

    corrected = result["corrected"]
    # The result is intentionally one clean reply, rather than a report card,
    # text card and button card. The user's original message provides the
    # before-state; the reply is the after-state and is easy to scan or copy.
    # No parse_mode: user content must never be interpreted as markup.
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

    if data == "feedback":
        tg("answerCallbackQuery", callback_query_id=cq["id"], text="Fikr yuborish")
        tg(
            "sendMessage", chat_id=chat_id,
            text=(FEEDBACK_PROMPT_PREFIX + "\n" + FEEDBACK_ANSWER_MARKER + current
                  + FEEDBACK_INSTRUCTION),
            reply_to_message_id=message_id,
        )
        return

    try:
        if data == "alpha":
            latin = cyrillic_to_latin(current) if is_cyrillic(current) else current
            new_text = to_new_alphabet(latin)
            notice = "Yangi alifbo (2027-yil 22-apreldan)"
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

    # Keep the original correction intact. A conversion is a new, clean
    # message so users can compare versions and choose either one. Send even
    # when the chosen representation is already active: a tap should never
    # look as if it was ignored.
    tg("sendMessage", chat_id=chat_id, text=new_text,
       reply_markup=result_keyboard(new_text))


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
