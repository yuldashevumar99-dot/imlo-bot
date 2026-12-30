# Imlo

<img src="docs/imlo.jpg" width="100%" alt="The word Imlo written with a fountain pen">

A Telegram bot that fixes Uzbek spelling, grammar and punctuation. It can also rewrite your text in Cyrillic, or in the new Latin alphabet (Ş Ç Ö Ğ) that takes effect on 22 April 2027.

It runs as a webhook on Vercel. No server, no polling, nothing to keep alive.

---

## What it does

Send it a message:

```
salom qalesan bugun uyga kelasanmi men seni kutaman
```

It replies with one clean corrected-text bubble and compact actions:

| Button | What it does | Cost |
|---|---|---|
| Nusxa | One-tap copy to clipboard | free |
| Alifbo | `sh→ş  ch→ç  oʻ→ö  gʻ→ğ` | free, pure Python |
| Кирилл | Latin → Cyrillic | free, pure Python |
| Notoʻgʻri | Optional quality feedback | free, appears only when configured |

Both transform buttons are script-aware: **Alifbo** can return a Cyrillic result
to the new Latin alphabet, and **Кирилл** renders a Latin result in Cyrillic.

---

## Setup

### 1. Credentials

```bash
cp .env.example .env
```

- `BOT_TOKEN` — from [@BotFather](https://t.me/BotFather)
- `WEBHOOK_SECRET` — any random string
- `FEEDBACK_CHAT_ID` — optional private Telegram chat ID that receives only
  feedback explicitly submitted through `Notoʻgʻri`; leave blank to hide it
- `PROVIDER` — `gemini` (default), `anthropic`, or `bedrock`
- `GEMINI_API_KEY` — from [aistudio.google.com](https://aistudio.google.com), free tier, no card
- `WELCOME_PHOTO_URL` — optional public URL for the `/start` image; defaults to this project's hosted `imlo-welcome-v2.png`

> ⚠️ Write `.env` **without a UTF-8 BOM**. PowerShell's `Set-Content -Encoding utf8` adds one, and it will ride into your deployed env vars and silently break every lookup. Use `[System.IO.File]::WriteAllLines` with `UTF8Encoding($false)`.

### 2. Test locally

```bash
pip install -r requirements.txt
python test_local.py          # offline behavior and UI tests, no credentials needed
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

The bot's **profile picture** has no Bot API method — set it manually via BotFather `/setuserpic`. Upload `public/imlo-avatar.png` (the gold “I” mark). `public/imlo-welcome-v2.png` is a separate editorial image shown above the `/start` greeting.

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

**Cyrillic conversion is also local.** It uses ordered Uzbek transliteration rules for digraphs, apostrophes, the new-alphabet letters and word-initial `e→э`, while preserving URLs, mentions and hashtags. It is immediate and does not make a second AI request.

**Conservative lexical exceptions.** Some accepted Uzbek Latin spellings are
not reversible character by character: `sirk` is rendered as `цирк` in Uzbek
Cyrillic. Such cases live in a small, tested exception list and are matched
only at word starts. Add an exception only after it is verified, with a test.

**Opt-in feedback.** When `FEEDBACK_CHAT_ID` is set, `Notoʻgʻri` asks the user
to explicitly reply with the expected correction. Only that voluntary report,
without the user ID or username, is sent to the private review chat. Normal
messages and chat history are never stored by the bot.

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

The President signed the law on 21 October 2026. It takes effect on 22 April 2027.

| Old | New |
|---|---|
| `Sh` / `sh` | `Ş` / `ş` |
| `Ch` / `ch` | `Ç` / `ç` |
| `Oʻ` / `oʻ` | `Ö` / `ö` |
| `Gʻ` / `gʻ` | `Ğ` / `ğ` |

`ng` is dropped from the alphabet but still written, so it needs no substitution.

Sources: [gov.uz](https://gov.uz/en/kongeotexnazorat/news/view/235969) · [uzdaily.uz](https://www.uzdaily.uz/en/uzbekistans-new-latin-alphabet-to-take-effect-in-2027/)

## License

[MIT](LICENSE)
