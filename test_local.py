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
        for c in r["changes"]:
            print(f"    - {c['before']} -> {c['after']} ({c['reason']})")

        print("\n== LIVE: already-correct text must come back unchanged ==")
        clean = "Bugun havo juda yaxshi."
        r2 = index.correct(clean)
        check("unchanged", r2["corrected"], clean)
        check("no invented changes", len(r2["changes"]), 0)

        print("\n== LIVE: emoji / hashtag / mention / URL preservation ==")
        src = "salom \U0001f44b bugun #dars bor @ustoz bilan https://t.me/imlo ga kiring"
        r3 = index.correct(index.normalize(src))
        out = r3["corrected"]
        for token in ["\U0001f44b", "#dars", "@ustoz", "https://t.me/imlo"]:
            check(f"{token} preserved", token in out, True)
        print(f"  corrected: {out}")

print(f"\n{'=' * 46}\n  {passed} passed, {failed} failed\n{'=' * 46}")
sys.exit(1 if failed else 0)
