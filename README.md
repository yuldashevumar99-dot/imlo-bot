# Imlo Bot

**Live: [@Imlo2026_bot](https://t.me/Imlo2026_bot)**

Telegram bot that fixes Uzbek spelling, grammar and punctuation — and renders text in the **2026 reformed Latin alphabet** (Ş Ç Ö Ğ), which no phone keyboard can type.

Runs as a **Telegram webhook on Vercel**. No server, no polling, no always-on process.

---

## What it does

Send it a message:

```
salom qalesan bugun uyga kelasanmi men seni kutaman
```

It replies with what changed, then the corrected text as its own clean message with three buttons:

| Button | What it does | Cost |
|---|---|---|
| 📋 Nusxa olish | One-tap copy to clipboard | free |
| 🆕 Yangi alifbo | `sh→ş  ch→ç  oʻ→ö  gʻ→ğ` | free, pure Python |
| 🔤 Кирилл | Latin → Cyrillic | 1 API call |

Both transform buttons are **idempotent and script-safe**, so they can be tapped in any order without corrupting the text — no server-side state needed, which is what makes this work on serverless.

---

## Setup

### 1. Credentials

```bash
cp .env.example .env
```

- `BOT_TOKEN` — from [@BotFather](https://t.me/BotFather)
- `WEBHOOK_SECRET` — any random string
- `PROVIDER` — `gemini` (default), `anthropic`, or `bedrock`
- `GEMINI_API_KEY` — from [aistudio.google.com](https://aistudio.google.com), free tier, no card

> ⚠️ Write `.env` **without a UTF-8 BOM**. PowerShell's `Set-Content -Encoding utf8` adds one, and it will ride into your deployed env vars and silently break every lookup. Use `[System.IO.File]::WriteAllLines` with `UTF8Encoding($false)`.

### 2. Test locally

```bash
pip install -r requirements.txt
python test_local.py          # 24 pure-function tests, no credentials needed
python test_local.py --live   # + 6 live quality tests
```

### 3. Deploy

```bash
vercel --prod --yes
vercel project protection disable imlo-bot --sso   # or Telegram gets an SSO page
```

Add the same variables under **Vercel → Settings → Environment Variables**, then redeploy.

### 4. Wire it up

```bash
python set_webhook.py https://your-app.vercel.app
python set_profile.py
```

The bot's **profile picture** has no Bot API method — set it manually via BotFather `/setuserpic`.

---

## Health check

`GET https://your-app.vercel.app/`

```json
{ "ok": true, "provider": "gemini",
  "models": ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.5-flash"],
  "bot_token_set": true, "model_key_set": true }
```

If `models` is `[]`, `PROVIDER` is misspelled or has a BOM. If `model_key_set` is `false`, the API key didn't reach the deployment.

---

## Design notes

**The alphabet conversion is not an LLM call.** Four substitutions in pure Python. Uzbek orthography already separates `s|h` and `c|h` across morpheme boundaries with the tutuq belgisi (`isʼhoq`), so a bare `sh`/`ch` is unambiguously the digraph. Cannot hallucinate, costs nothing, returns instantly.

**Cyrillic *is* an LLM call**, because the Latin→Cyrillic map has real exceptions (word-initial `e→э` vs `ye→е`, `ts→ц`, tutuq`→ъ`) that a hand-written table gets subtly wrong. Only fires when tapped.

**Model chain, not a single model.** Gemini's free tier returns 503/429 about 1 call in 5. `MODEL_CHAIN` is tried in order with one backoff retry, so a transient failure costs latency instead of breaking the bot.

**Structured outputs** guarantee JSON and stop the model prepending *"Mana toʻgʻrilangan matn:"*. Gemini's `response_schema` is an OpenAPI 3.0 subset and rejects `additionalProperties`, so it's stripped recursively — one schema feeds every provider.

**The webhook always returns 200**, even on failure. A non-200 makes Telegram redeliver the update and double-reply.

**The corrected text is sent as its own message** with no `parse_mode`, so tap-and-hold copies exactly the text and user content is never interpreted as markup.

---

## Switching providers

```bash
PROVIDER=bedrock     # Claude via AWS Bedrock, reads ~/.aws/bedrock_api_key
PROVIDER=anthropic   # console.anthropic.com (separate from a Claude Pro plan)
```

Uncomment the matching line in `requirements.txt` first.

---

## The alphabet reform

Approved by the Uzbek Senate on **2026-09-10**, awaiting presidential signature — so the button is labelled *loyiha* (draft).

| Old | New |
|---|---|
| `Sh` / `sh` | `Ş` / `ş` |
| `Ch` / `ch` | `Ç` / `ç` |
| `Oʻ` / `oʻ` | `Ö` / `ö` |
| `Gʻ` / `gʻ` | `Ğ` / `ğ` |

`ng` is dropped from the alphabet but still written, so it needs no substitution.

Sources: [gazeta.uz](https://www.gazeta.uz/en/2026/09/10/uzb-alphabet/) · [kursiv.media](https://uz.kursiv.media/en/2026-08-25/four-letter-reform-uzbekistans-new-latin-alphabet-wins-cautious-support/)
