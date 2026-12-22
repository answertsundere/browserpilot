# BrowserPilot

> Open-source, local-first AI browser copilot for Chrome (Manifest V3).
> Turn natural-language goals into real browser actions, verify what actually happened, and compile repeated work into **0-Token deterministic skills**.

**Version:** `0.30.0` · **License:** MIT · **Chrome:** 116+ (Manifest V3)

[中文文档](README_ZH.md) · [Releases](https://github.com/answertsundere/browserpilot/releases) · [Issues](https://github.com/answertsundere/browserpilot/issues)

![BrowserPilot sidepanel](docs/screenshots/01-hero-takeover.png)

---

## Why BrowserPilot

Most browser agents either click blindly from screenshots or hallucinate data from scraped HTML. BrowserPilot runs a **local Python backend + Chrome side panel extension** pair:

- **Grounded execution, honest verification.** Every action returns a page fingerprint probe (`before`/`after` diff of URL, title, form values and DOM signature), top-layer dialog analysis and explicit failure reasons. Non-idempotent clicks (submit / pay / delete) are **never blindly retried**.
- **Trace-to-Skill 2.0 (0-Token replay + self-healing).** Compile a finished run or a recorded demo into a deterministic script with typed parameter slots. Re-running costs **zero model tokens**. If a site's DOM changes, only the broken step is repaired by a model and **hot-updated back into the skill library**.
- **Event Sentinel (7×24 browser-bound monitors).** Assign monitoring rules to an online browser (`client_id`). BrowserPilot quietly opens a background tab (or reuses an already-open tab — without stealing focus) on a schedule, reads a CSS selector or page text, and fires edge-triggered alerts (`change`, `contains`, `not_contains`, `regex`) that light up the extension badge and can optionally run a follow-up playbook or `/skill`.
- **API Sense Replay.** Capture the read-only XHR/fetch requests a page already makes, replace `page` / `pageSize` parameters, and replay pages gently (rate-limited, same-origin, secret-redacted) instead of scrolling endlessly.
- **Artifacts Studio.** Ask for a report or spreadsheet and get real `.xlsx` workbooks (openpyxl-style zip structure), clean HTML reports, or SVG line charts with **straight line segments** and peak/value badges.
- **Local-first & safety gates.** Your passwords stay in `chrome.storage.local` in your own browser profile. Three safety modes (`readonly` / `confirm` / `auto`), sensitive-page action guards, and a one-click panic stop.

---

## What's New in v0.30.0

| Area | Highlights |
|---|---|
| **Trace-to-Skill 2.0** | `server/skill_engine.py`: compile from trace JSONL, conversation history or recorded steps; slot binding (`key=value`, quoted phrases, numeric IDs); password/verification checkpoints with one-click resume; single-step AI self-healing with locator-chain fallback and atomic `skills.json` hot-update; Hub **⚡ Skill Library** tab + side panel **🧬 编译为技能** & **0 Token 直跑** buttons. |
| **Event Sentinel** | `server/sentinel.py` + background-tab `sentinel_probe` / `sentinel_notify` in `sw.js`: schedule-driven monitors bound to a specific online browser (`client_id`, so logged-in sessions stay local and never leak cookies). Supports optional CSS `selector` scoping, four conditions (`change`, `contains`, `not_contains`, `regex` — keyword rules are edge-triggered on False→True transitions), interval `30–86400s`, extension badge + alert history, and optional `auto_run` playbook execution (including `/skill` deterministic runs). Managed in Hub **📡 事件哨兵** tab. |
| **API Sense Replay** | New 18th tool **`browser_api`**: `api_sense.js` records sanitized request templates (strips `Cookie`, `Authorization`, `sign` headers) and replays read-only same-origin GET / safe POST queries with parameter substitution (`1–10` pages, `300–3000ms` interval, automatic stop on `401/403`, login redirect or non-JSON). |
| **Smart network idle** | `waitready` listens to `PerformanceObserver("resource")` across worlds so `browser_wait` and post-action settle return as soon as DOM **and** XHR/fetch traffic go quiet, instead of sleeping fixed 1.5s on every click. |
| **No more false verification loops** | `page_ops.js` now checks for **live interactive challenge widgets** (visible slider/canvas/input/iframe, excluding `验证成功` shells). Handoff cards verify with an independent snapshot and include a circuit breaker on repeated identical handoffs. |
| **Resumable SSE & handoff** | Clean-FIN stream drops (no `answer`/`done` before EOF) and network aborts now mark the run partial and show an inline **断点续跑** banner. Fixed the `busy=true` race that kept the resume button hidden after `finally`. Handoff cards avoid duplicate clicks and auto-verify before resuming. |
| **Cross-browser isolation & CSRF guard** | Atomic `clientId` allocation shared by service worker and side panel; job polling strictly matches `client_id` and results are rejected if posted by another client. `standalone.py` and `ext_api` enforce a Host / Origin allowlist (extensions, localhost, loopback) instead of `Access-Control-Allow-Origin: *` and reject cross-origin POSTs. |
| **OpenAI compatibility & model tiers** | Normalizes base URLs with or without `/v1`; sends `chat_template_kwargs` only when enabled (`OPENAI_CHAT_TEMPLATE_KWARGS=1` for vLLM/Ollama thinking toggle); reads both `reasoning_content` and `reasoning`; surfaces HTTP error bodies; supports `max_completion_tokens` fallback on newer OpenAI models; auto-retries without images when a model rejects vision input; optional `model_fast` / `model_heal` / `model_routes` tiering. |
| **Options AI settings** | Configure `ai_url`, protocol (`openai` / `ollama`), API key (in-memory by default, optional persist), main/fast/heal models, skill auto-run & self-healing from **Extension options → AI 模型与技能** and test connectivity without restarting Python. |
| **`eval` robustness** | `browser_eval` wraps code in an isolated `AsyncFunction` supporting top-level `return` and `await` — eliminating `SyntaxError: Illegal return statement` and `Identifier has already been declared` collisions. |

---

## Screenshots

| | |
|---|---|
| ![Claude light](docs/screenshots/02-claude-light.png) | ![Apple dark](docs/screenshots/03-apple-dark.png) |
| ![Streaming think & ledger](docs/screenshots/04-streaming-think-ledger.png) | ![Safety confirm](docs/screenshots/05-safety-confirm.png) |
| ![Workflow record](docs/screenshots/06-workflow-record.png) | ![Options vault](docs/screenshots/07-options-vault.png) |
| ![Artifacts Studio](docs/screenshots/08-artifacts-studio.png) | ![Skill Library](docs/screenshots/09-skill-library.png) |

![Sentinel monitors](docs/screenshots/10-sentinel-monitors.png)

![Options AI settings](docs/screenshots/11-options-ai-config.png)

---

## Quick Start

### 1. Start the local backend (Python 3.10+)

`standalone.py` uses **only the Python standard library** (Playwright is only needed for running E2E tests).

Default port is **`18765`** (override with `--port` or `BP_PORT`; it binds to `127.0.0.1` by default).

**Option A — Local Ollama (OpenAI-compatible endpoint):**

```bash
python server/standalone.py --ai-url http://127.0.0.1:11434 --protocol openai --model qwen2.5:14b
```

**Option B — OpenAI / DeepSeek / any OpenAI-compatible cloud API:**

```bash
# OpenAI
python server/standalone.py --ai-url https://api.openai.com --ai-key sk-YOUR_KEY --model gpt-4o

# DeepSeek
python server/standalone.py --ai-url https://api.deepseek.com --ai-key sk-YOUR_KEY --model deepseek-chat
```

**Option C — Ollama native protocol:**

```bash
python server/standalone.py --ai-url http://127.0.0.1:11434 --protocol ollama --model qwen2.5:14b
```

Both `https://api.openai.com` and `https://api.openai.com/v1` work — `/v1` is normalized automatically.

Optional environment variables (or copy `.env.example` and export them in your shell):

- `BP_PORT` (default `18765`), `BP_HOST` (default `127.0.0.1`), `BP_TOKEN` (optional bearer token for LAN exposure)
- `OPENAI_BASE_URL` / `AI_URL`, `OPENAI_API_KEY` / `AI_API_KEY`, `OPENAI_MODEL` / `AI_MODEL`, `AI_PROTOCOL` (`openai` / `ollama`)
- `BP_MODEL_FAST`, `BP_MODEL_HEAL` (model tiering for finishing/healing steps), `BP_TIERED_EXECUTION=1` (enable tiered routing)
- `BP_SKILLS_ENABLED=0` (disable automatic skill matching), `BP_SKILL_AUTO_HEAL=0` (disable single-step self-healing)

You can also set/change AI URL, protocol, API key and models later from **chrome://extensions → BrowserPilot → Details → Extension options → AI 模型与技能**.

### 2. Load the Chrome extension

**From Release ZIP:**

1. Download `browserpilot-extension-0.30.0.zip` from [Releases](https://github.com/answertsundere/browserpilot/releases).
2. Unzip it into a folder (you should see `manifest.json` directly inside that folder).
3. Open `chrome://extensions`, enable **Developer mode**, click **Load unpacked**, and select the unzipped folder.

**From source:**

1. Open `chrome://extensions` → **Developer mode** → **Load unpacked**.
2. Select this repository's `extension/` folder.
3. Click the BrowserPilot toolbar icon to open the side panel. Pin it for quick access.

### 3. Run a skill at 0 Token or set up a Sentinel

- Finish any multi-step task, then click **🧬 编译为技能** in the answer footer — or record a demo and click **存为工作流**.
- Next time, click **0 Token 直跑** on the workflow card (or say "运行技能 …" in chat). BrowserPilot replays the steps deterministically and repairs only a broken step if the page changed.
- Open the **进化总控台** (Hub, `http://127.0.0.1:18765/api/ext/hub`) to browse/edit skills, view sentinel monitors, or compile past runs into skills directly from the activity replay drawer.
- Set an `Authorization` / token on the server (`--token` / `BP_TOKEN`) if you expose `--host 0.0.0.0` on a LAN. **Sentinel monitors require at least one connected browser with its relay online** (open side panel or background relay) so `client_id` can run probes.

### Automatic extension updates

When your extension talks to a running `standalone.py`, `updateCheck` queries `/api/ext/release`:

1. It first looks for `server/static/browserpilot-extension-X.Y.Z.zip` on the server.
2. If none exists, it falls back to the public GitHub Releases API (proxied through your local backend so downloads work reliably, with SHA-256 verification when supplied in the release notes).
3. Updates are applied in place via Chrome's File System Access API and `chrome.runtime.reload()`.

---

## Architecture

```
┌──────────────────────────── Chrome (MV3) ───────────────────────────┐
│  sidepanel.js  ── SSE ──►  server/ext_api.py  (standalone.py)       │
│       │                          │                                  │
│  service worker (sw.js)          ├── skill_engine.py (0-Token)      │
│   ├── page_ops.js  (ISOLATED)    ├── sentinel.py     (7×24 monitors)│
│   ├── api_sense.js (MAIN world)  ├── artifact_studio.py             │
│   └── job relay (long-poll)      └── hub_studio.py (/api/ext/hub)    │
└─────────────────────────────────────────────────────────────────────┘
```

- **18 LLM tools:** `browser_open`, `browser_tabs`, `browser_snapshot`, `browser_click`, `browser_key`, `browser_type`, `browser_eval`, `browser_wait`, `browser_scroll`, `browser_close`, `browser_do` (1–12 batched steps), `browser_patch`, `browser_save_accounts`, `browser_login`, `browser_extract`, `browser_vision` (Set-of-Mark screenshots), `browser_api` (API Sense replay), `create_artifact`.
- **HTTP endpoints** (under `/api/ext/...`): `/chat` (SSE), `/ai/ask`, `/ai/stop`, `/ai/decision`, `/status`, `/config` (GET + POST), `/jobs/*`, `/skills`, `/sentinels`, `/artifact`, `/release`, `/release/download`, `/evolve/*`, `/trace/*`, `/hub`.

## Security & Privacy Notes

- **Passwords:** Stored locally in your browser profile (`chrome.storage.local`). Model prompts receive only non-secret account metadata (`label`, `domains`, `username`, `auto_login` flag), never passwords. Recorded password steps are masked as `{{密码}}` and paused for you or the local vault at execution time.
- **Origin & Host checks:** Local server rejects browser cross-site requests carrying untrusted `Origin` headers and non-local `Host` headers (DNS rebinding defense). Set `BP_TOKEN` when binding to non-loopback interfaces.
- **Clicks:** Payment/captcha/submit URLs and submit-type clicks block auto-retry and honor `sensitive_guard` / `readonly` / `confirm` modes.

## Development & Tests

```bash
# Full suite: zero-leak audit, syntax checks, v0.30 core contracts,
# server unit contracts, local HTTP server check, and real Chrome E2E
python tests/test_suite.py

# Skip Chrome E2E (e.g. minimal CI container without Chrome)
python tests/test_suite.py --no-browser

# Standalone v0.30 unit & contract suite
python tests/test_v030.py

# Build extension zip into dist/ with zero-leak audit
python build.py
```

## License

MIT — see [LICENSE](LICENSE).
