#!/usr/bin/env python3
"""Verification suite.

    python test_local.py          # pure-function tests only, no credentials
    python test_local.py --live   # also hits the Claude API (costs ~$0.05)

The pure-function tests cover the alphabet reform, which is the part that must
never be wrong. The live tests cover the part that can silently degrade:
over-correction, and mangling of emoji/hashtags/URLs.
"""
import os
import sys
from pathlib import Path

# Windows PowerShell often exposes a legacy console encoding (cp1252), which
# cannot print Uzbek punctuation such as U+2032.  The tests use those symbols
# in their labels, so make their output reliably UTF-8 before the first print.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

sys.path.insert(0, str(Path(__file__).parent / "api"))
import index  # noqa: E402


def load_env():
    env_file = Path(__file__).with_name(".env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


passed = failed = 0


def check(label, got, want):
    global passed, failed
    if got == want:
        passed += 1
        print(f"  PASS  {label}")
    else:
        failed += 1
        print(f"  FAIL  {label}\n          got:  {got!r}\n          want: {want!r}")


print("\n== normalize: apostrophe variants collapse to the standard forms ==")
for variant in ["o'zbek", "o`zbek", "o’zbek", "o′zbek", "oʻzbek"]:
    check(f"{variant!r}", index.normalize(variant), "oʻzbek")
check("g' -> U+02BB", index.normalize("g'alaba"), "gʻalaba")
check("tutuq -> U+02BC", index.normalize("san'at"), "sanʼat")

print("\n== to_new_alphabet: the four 2026 substitutions ==")
check("sh -> s-cedilla", index.to_new_alphabet("shahar"), "şahar")
check("ch -> c-cedilla", index.to_new_alphabet("chiroyli"), "çiroyli")
check("o-comma -> o-umlaut", index.to_new_alphabet("oʻzbek"), "özbek")
check("g-comma -> g-breve", index.to_new_alphabet("gʻalaba"), "ğalaba")

print("\n== to_new_alphabet: capitalisation ==")
check("Sh -> S-cedilla", index.to_new_alphabet("Shahar"), "Şahar")
check("SH -> S-cedilla", index.to_new_alphabet("SHAHAR"), "ŞAHAR")
check("Ch -> C-cedilla", index.to_new_alphabet("Chiroy"), "Çiroy")
check("O-comma -> O-umlaut", index.to_new_alphabet("Oʻzbekiston"), "Özbekiston")

print("\n== to_new_alphabet: the cases that must NOT change ==")
# The tutuq belgisi already separates s|h across a morpheme boundary, so this
# is not the `sh` digraph and must survive untouched.
check("is'hoq keeps s+h apart", index.to_new_alphabet("isʼhoq"), "isʼhoq")
check("ng is not in the reform", index.to_new_alphabet("keng"), "keng")
check("Cyrillic passes through", index.to_new_alphabet("шаҳар"), "шаҳар")
check("idempotent (run twice)",
      index.to_new_alphabet(index.to_new_alphabet("shahar")), "şahar")
check("URL survives", index.to_new_alphabet("https://t.me/imlo"), "https://t.me/imlo")

print("\n== full sentence ==")
check("sentence",
      index.to_new_alphabet(index.normalize("O'zbekiston Respublikasi shahri chiroyli")),
      "Özbekiston Respublikasi şahri çiroyli")

print("\n== is_cyrillic ==")
check("latin", index.is_cyrillic("salom qalaysan"), False)
check("cyrillic", index.is_cyrillic("салом қалайсан"), True)
check("emoji only", index.is_cyrillic("\U0001f600\U0001f600"), False)

print("\n== Telegram UI helpers ==")
check("copy button for short text",
      index.result_keyboard("salom")["inline_keyboard"][0][0]["copy_text"]["text"],
      "salom")
long_text = "x" * (index.COPY_BUTTON_LIMIT + 1)
check("no copy button beyond Telegram limit",
      len(index.result_keyboard(long_text)["inline_keyboard"]), 1)
check("alphabet button remains available",
      index.result_keyboard(long_text)["inline_keyboard"][0][0]["callback_data"],
      "alpha")

print("\n== latin_to_cyrillic: instant, deterministic conversion ==")
check("common Uzbek sentence",
      index.latin_to_cyrillic("Oʻzbekiston shaharlari chiroyli."),
      "Ўзбекистон шаҳарлари чиройли.")
check("reformed alphabet also converts",
      index.latin_to_cyrillic("Özbekiston şahri çiroyli, ğalaba!"),
      "Ўзбекистон шаҳри чиройли, ғалаба!")
check("word-initial e and ye",
      index.latin_to_cyrillic("ertaga yelkan"), "эртага йелкан")
check("tutuq and ts", index.latin_to_cyrillic("sanʼat, tsirk"),
      "санъат, цирк")
check("Uzbek sirk uses established Cyrillic spelling",
      index.latin_to_cyrillic("Sirkda nima gap?"), "Циркда нима гап?")
check("links, mentions and hashtags remain exact",
      index.latin_to_cyrillic("https://t.me/imlo @ustoz #dars"),
      "https://t.me/imlo @ustoz #dars")
check("Cyrillic remains unchanged", index.latin_to_cyrillic("Салом, дунё!"),
      "Салом, дунё!")

print("\n== cyrillic_to_latin: return path for the Alifbo button ==")
check("standard Uzbek Cyrillic", index.cyrillic_to_latin("Ўзбекистон шаҳри."),
      "Oʻzbekiston shahri.")
check("Cyrillic sirk returns its Uzbek Latin spelling",
      index.cyrillic_to_latin("Циркда нима гап?"), "Sirkda nima gap?")

print("\n== protected-content safety ==")
protected_source = (
    "Salom 👋 @ustoz, #dars uchun https://t.me/imlo ga yozing. "
    "Narxi 25 000 soʻm, tel: +998 90 123 45 67."
)
protected_fixed = (
    "Salom 👋 @ustoz, #dars uchun https://t.me/imlo ga yozing. "
    "Narxi 25 000 soʻm, tel: +998 90 123 45 67."
)
check("preserves links, handles, prices, phones and emoji",
      index.preserves_protected_content(protected_source, protected_fixed), True)
check("detects a missing URL",
      index.preserves_protected_content(protected_source,
                                        protected_fixed.replace("https://t.me/imlo", "")), False)
check("detects a changed phone number",
      index.preserves_protected_content(protected_source,
                                        protected_fixed.replace("123 45 67", "123 45 68")), False)
print("\n== conversion callbacks preserve the original message ==")
calls = []
original_tg = index.tg


def fake_tg(method, **payload):
    calls.append((method, payload))


index.tg = fake_tg
index.handle_callback({
    "id": "callback-test",
    "data": "alpha",
    "message": {"chat": {"id": 1}, "message_id": 42, "text": "Циркда нима гап?"},
})
index.tg = original_tg
check("conversion sends a message", calls[-1][0], "sendMessage")
check("conversion does not edit the original",
      all(method != "editMessageText" for method, _ in calls), True)
check("conversion is a clean new message", "reply_to_message_id" in calls[-1][1], False)
check("alphabet button returns from Cyrillic to Latin",
      calls[-1][1]["text"], "Sirkda nima gap?")

calls = []
index.tg = fake_tg
index.handle_callback({
    "id": "cyr-callback-test",
    "data": "cyr",
    "message": {"chat": {"id": 1}, "message_id": 44, "text": "Sirkda nima gap?"},
})
index.tg = original_tg
check("button converts the Gemini-corrected result to Cyrillic",
      calls[-1][1]["text"], "Циркда нима гап?")

print("\n== opt-in quality feedback ==")
calls = []
original_feedback_chat = index.FEEDBACK_CHAT_ID
index.FEEDBACK_CHAT_ID = "999"


def feedback_tg(method, **payload):
    calls.append((method, payload))
    return {"ok": True}


index.tg = feedback_tg
index.handle_callback({
    "id": "feedback-request", "data": "feedback",
    "message": {"chat": {"id": 1}, "message_id": 45, "text": "Salom, dunyo."},
})
index.tg = original_tg
prompt = calls[-1][1]["text"]
check("feedback asks for an explicit reply", prompt.startswith(index.FEEDBACK_PROMPT_PREFIX), True)
check("feedback prompt replies to the bot result", calls[-1][1]["reply_to_message_id"], 45)

calls = []
index.tg = feedback_tg
original_correct = index.correct
index.correct = lambda text: (_ for _ in ()).throw(AssertionError("must not call Gemini"))
index.handle_message({
    "chat": {"id": 1}, "text": "Aslida vergul kerak emas.",
    "reply_to_message": {"text": prompt},
})
index.tg = original_tg
index.correct = original_correct
index.FEEDBACK_CHAT_ID = original_feedback_chat
check("only explicitly submitted feedback reaches review chat", calls[0][1]["chat_id"], "999")
check("feedback report is anonymous", "user_id" in calls[0][1]["text"], False)
check("feedback submission skips Gemini", len(calls), 2)

print("\n== correction response is one compact reply ==")
calls = []
original_tg = index.tg
original_correct = index.correct
index.tg = fake_tg
index.correct = lambda text: {"corrected": "Salom, dunyo!"}
index.handle_message({"chat": {"id": 1}, "message_id": 99, "text": "salom dunyo"})
index.tg = original_tg
index.correct = original_correct
sent_messages = [payload for method, payload in calls if method == "sendMessage"]
check("only one result bubble", len(sent_messages), 1)
check("result is a clean standalone message", "reply_to_message_id" in sent_messages[0], False)
check("result has copy plus two script options",
      len(sent_messages[0]["reply_markup"]["inline_keyboard"]), 2)

print("\n== welcome experience ==")
calls = []


def successful_tg(method, **payload):
    calls.append((method, payload))
    return {"ok": True}


index.tg = successful_tg
index.send_welcome(1)
index.tg = original_tg
check("welcome is a photo message", calls[0][0], "sendPhoto")
check("welcome includes a flawed example", "❌" in calls[0][1]["caption"], True)
check("welcome includes its corrected version", "✅" in calls[0][1]["caption"], True)
check("welcome uses the versioned project image",
      calls[0][1]["photo"].endswith("/imlo-welcome-v2.png"), True)

print("\n== correction-output safety ==")
check("schema requires corrected text", "corrected" in index.CORRECTION_SCHEMA["required"], True)
check("schema omits unused change report", "changes" in index.CORRECTION_SCHEMA["properties"], False)
check("Gemini schema removes unsupported fields",
      "additionalProperties" in str(index._strip_unsupported(index.CORRECTION_SCHEMA)), False)
check("prompt normalises clear colloquialisms",
      "\"nimey\" to \"nega\"" in index.SYSTEM_PROMPT, True)
check("prompt preserves natural conversational tone",
      "\"unaqa\" may remain \"unaqa\"" in index.SYSTEM_PROMPT, True)

if "--live" in sys.argv:
    load_env()
    key_var = {
        "gemini": "GEMINI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "bedrock": "AWS_BEARER_TOKEN_BEDROCK",
    }.get(index.PROVIDER, "")
    if not os.environ.get(key_var) and index.PROVIDER != "bedrock":
        print(f"\n!! {key_var} not set - skipping live tests")
    else:
        print(f"\n   provider={index.PROVIDER}  chain={index.MODEL_CHAIN}")
        import time

        print("\n== LIVE: correction quality ==")
        t0 = time.time()
        r = index.correct(index.normalize("salom qalesan bugun uyga kelasanmi men seni kutaman"))
        print(f"  latency: {time.time() - t0:.1f}s")
        print(f"  corrected: {r['corrected']}")

        print("\n== LIVE: already-correct text must come back unchanged ==")
        clean = "Bugun havo juda yaxshi."
        r2 = index.correct(clean)
        check("unchanged", r2["corrected"], clean)

        print("\n== LIVE: standardise clear colloquialisms, preserve casual tone ==")
        colloquial = "bu kanaqasi boldi nimey unaqa yozvosan?"
        r_standard = index.correct(index.normalize(colloquial))
        check("standard Uzbek",
              r_standard["corrected"],
              "Bu qanaqasi boʻldi, nega unaqa yozyapsan?")

        print("\n== LIVE: emoji / hashtag / mention / URL preservation ==")
        src = "salom \U0001f44b bugun #dars bor @ustoz bilan https://t.me/imlo ga kiring"
        r3 = index.correct(index.normalize(src))
        out = r3["corrected"]
        for token in ["\U0001f44b", "#dars", "@ustoz", "https://t.me/imlo"]:
            check(f"{token} preserved", token in out, True)
        print(f"  corrected: {out}")

print(f"\n{'=' * 46}\n  {passed} passed, {failed} failed\n{'=' * 46}")
sys.exit(1 if failed else 0)
