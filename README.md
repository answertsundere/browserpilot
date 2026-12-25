<div align="center">

# ReplayPilot  <sub><sup>formerly BrowserPilot</sup></sub>

**Your own Chrome. Your own model. Teach it once — replay forever at 0 tokens.**

A local-first AI browser copilot that runs **inside your real Chrome side panel**, clicks with human timing (or native CDP input), compiles any completed run into a **deterministic skill** that costs **0 model tokens**, and **locks itself down before it gets your account banned**.

[![Release](https://img.shields.io/github/v/release/answertsundere/replaypilot?style=flat-square&color=2563eb)](https://github.com/answertsundere/replaypilot/releases)
[![License: MIT](https://img.shields.io/github/license/answertsundere/replaypilot?style=flat-square&color=16a34a)](LICENSE)
[![CI](https://github.com/answertsundere/replaypilot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/answertsundere/replaypilot/actions/workflows/ci.yml)
[![Manifest V3](https://img.shields.io/badge/Chrome-Manifest%20V3-4285F4?style=flat-square&logo=googlechrome&logoColor=white)](https://developer.chrome.com/docs/extensions/develop/migrate)
[![Python stdlib](https://img.shields.io/badge/Backend-Python%203.10%2B%20stdlib-0ea5e9?style=flat-square&logo=python&logoColor=white)](#-quick-start-2-minutes)

[**English**](README.md) · [简体中文](README_ZH.md) · [**⬇ Download Windows Bundle (.zip)**](https://github.com/answertsundere/replaypilot/releases/latest) · [**🧩 Get Extension (.zip)**](https://github.com/answertsundere/replaypilot/releases/latest) · [Quick Start](#-quick-start-2-minutes) · [Changelog](CHANGELOG.md) · [Issues](https://github.com/answertsundere/replaypilot/issues)

<br>

[![ReplayPilot live demo](docs/demo/replaypilot-demo.gif)](https://github.com/answertsundere/replaypilot/releases/latest/download/browserpilot-demo.mp4)

*Real Chrome recording: ① natural-language search &amp; page-2 data collection → ② one click compiles the run into a skill → ③ **0 Token** deterministic replay (0 model calls) → ④ platform hard-risk page triggers an **instant circuit breaker + 20-minute cooldown lock**. [**▶ Watch HD MP4 (24s, 2.2 MB)**](https://github.com/answertsundere/replaypilot/releases/latest/download/browserpilot-demo.mp4)*

</div>

> **About the name**: **ReplayPilot** was formerly named **BrowserPilot** (renamed to stand apart from similarly named repositories). GitHub automatically redirects all old repository, release and API URLs, and packages from `v0.37.6` and earlier may still display `BrowserPilot` in Chrome's toolbar — only the brand label changed, functionality and self-update checks are unaffected.


---

## Why ReplayPilot instead of another screenshot-clicking agent?

Most browser agents look impressive in a demo and get throttled, banned, or stuck in retry loops on real accounts. ReplayPilot is built for **running on accounts you actually care about**, on your own machine:

| | Typical cloud / vision-only browser agents | **ReplayPilot** |
|---|---|---|
| **Where it runs & where your cookies live** | Remote browser container — you hand over cookies or log in on their server | **Your own Chrome side panel** — cookies, passwords and login sessions never leave your machine |
| **Input fidelity** | Fixed JS `.click()` (0 ms press, `isTrusted: false`) or fragile pixel coordinates | **Two-tier input**: L1 humanized DOM (curved pointer, 55–115 ms hold, safe off-center point) + L2 **native CDP** `Input.*` (`isTrusted: true`, real Chinese IME insertion) |
| **Repeat cost** | Every run re-pays full LLM vision tokens | **Trace-to-Skill 2.0**: compile once, replay at **0 tokens**; only a broken step invokes the model to self-heal and hot-update `skills.json` |
| **When anti-bot fights back** | Keeps clicking through sliders/punish pages until the account is restricted | **Soft vs hard risk grading**: slider → polite human handoff; hard risk (`punish` / restriction banner) → **immediate circuit breaker, CDP detach, host cooldown lock** that only a human can clear |
| **API / network tapping** | Hooks `XMLHttpRequest` in `MAIN` world (page scripts can detect or break it) | **NetGuard passive `webRequest` capture** on stealth domains + **ISOLATED-world same-origin fetch** replay — zero MAIN-world globals or hooks |
| **Install friction** | Node/Docker/Playwright/browser binaries or cloud API keys | **Windows single-file `.exe`** (unzip → double-click `start.bat`) or **pure Python stdlib** (`python server/standalone.py` — zero `pip install` required) |

---

## 📸 Screenshots

<table>
  <tr>
    <td width="33.33%"><img src="docs/screenshots/09-skill-library.png" alt="Skill Library — 0-token Trace-to-Skill replay" width="100%"></td>
    <td width="33.33%"><img src="docs/screenshots/01-hero-takeover.png" alt="Side panel working on a live page" width="100%"></td>
    <td width="33.33%"><img src="docs/screenshots/10-sentinel-monitors.png" alt="Event Sentinel 24x7 monitors" width="100%"></td>
  </tr>
  <tr>
    <td align="center"><b>Skill Library</b> — compile once, replay at <b>0 tokens</b></td>
    <td align="center"><b>Live side panel</b> — works inside your real, logged-in Chrome</td>
    <td align="center"><b>Event Sentinel</b> — 7×24 monitors without stealing focus</td>
  </tr>
</table>

<table>
  <tr>
    <td width="33.33%" align="center"><img src="docs/screenshots/02-claude-light.png" alt="Warm-light side panel theme" height="420"></td>
    <td width="33.33%" align="center"><img src="docs/screenshots/03-apple-dark.png" alt="Dark side panel theme" height="420"></td>
    <td width="33.33%" align="center"><img src="docs/screenshots/06-workflow-record.png" alt="Record a run into a parameterized workflow" height="420"></td>
  </tr>
  <tr>
    <td align="center"><b>Warm-light theme</b> with 3-tier safety modes</td>
    <td align="center"><b>Dark theme</b> with model capsule</td>
    <td align="center"><b>Record &amp; replay</b> workflows with <code>{{variables}}</code></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%" align="center"><img src="docs/screenshots/05-safety-confirm.png" alt="Human confirmation gate before risky clicks" height="440"></td>
    <td width="50%" align="center"><img src="docs/screenshots/13-hard-risk-cooldown-card.png" alt="Hard-risk cooldown lock card" height="440"></td>
  </tr>
  <tr>
    <td align="center"><b>Human confirmation gate</b> — risky actions pause and ask before clicking</td>
    <td align="center"><b>Hard-risk cooldown lock</b> — instant circuit breaker + 20-min cooldown only a human can clear</td>
  </tr>
</table>

---

## 🚀 Quick Start (2 minutes)

You need two pieces: a **tiny local backend** on `127.0.0.1:18765` and the **unpacked Chrome extension**.

### Option A — Windows zero-install bundle (recommended, no Python required)

1. Open the [**Latest release page**](https://github.com/answertsundere/replaypilot/releases/latest) (green **Latest** badge — currently `v0.39.5`) and download **`browserpilot-full-<version>.zip`** (e.g. `browserpilot-full-0.39.5.zip`). Extract it anywhere (e.g. `D:\replaypilot`).
2. Double-click **`start.bat`**. It starts the bundled `browserpilot-server-windows-x64.exe` on `http://127.0.0.1:18765` and opens the local Hub.
3. Load the extension in Chrome:
   - Open `chrome://extensions` and enable **Developer mode** (top right).
   - Click **Load unpacked** and select the extracted **`extension`** folder.
4. Click the **ReplayPilot** puzzle-piece icon in Chrome's toolbar to open the side panel.

> Windows `start.bat` / macOS `start-mac.command` / Linux `start.sh` scripts are all included in the full bundle. If you already run the Python backend yourself, each release page also lists **`browserpilot-extension-<version>.zip`** (just unzip and load) and the standalone **`browserpilot-server-windows-x64.exe`**.
>
> Releases prior to `v0.37.6` are marked *Pre-release* for cleaner history browsing — they remain downloadable if you need them.

### Option B — Run from source (pure Python stdlib, no `pip install`)

Requires **Python 3.10+** and **Chrome / Chromium 116+** (Edge / Brave also work).

```bash
git clone https://github.com/answertsundere/replaypilot.git
cd replaypilot

# OpenAI-compatible endpoint (OpenAI, DeepSeek, Moonshot, Qwen/DashScope, vLLM, LM Studio, ...)
export OPENAI_BASE_URL=https://api.openai.com/v1
export OPENAI_API_KEY=sk-your-key
export OPENAI_MODEL=gpt-4.1-mini

python server/standalone.py
```

Windows PowerShell equivalent:

```powershell
$env:OPENAI_BASE_URL = "https://api.openai.com/v1"   # or https://api.deepseek.com/v1
$env:OPENAI_API_KEY  = "sk-your-key"
$env:OPENAI_MODEL    = "gpt-4.1-mini"                 # or deepseek-chat, qwen-plus, ...
python server/standalone.py
```

CLI flags also work (or set them later in **Options → AI 模型与技能**, which hot-reloads `/api/ext/config` **without restarting Python**):

```bash
python server/standalone.py --ai-url https://api.deepseek.com --api-key sk-your-key --model deepseek-chat --protocol openai
# Local Ollama (native Ollama protocol):
python server/standalone.py --ai-url http://127.0.0.1:11434 --protocol ollama --model qwen2.5:14b
```

Then load `extension/` via `chrome://extensions` → **Developer mode** → **Load unpacked**, and pin **ReplayPilot** to your toolbar.

### Your first 3 runs

1. **Chat in the side panel** (make sure it shows **连接中 / 已连接** to `http://127.0.0.1:18765`):
   > *Search for wireless keyboards on this shop site and export the top 10 prices to an Excel file.*
2. **Compile the finished run**: click **🧬 编译为技能** under the answer. Next time type `/skill ...` (or hit **0 Token 直跑** on the saved workflow card) — it replays deterministically and only calls a model if a step breaks.
3. **Open the Hub**: visit `http://127.0.0.1:18765/api/ext/hub` for live activity, issues/SOPs, the **⚡ 确定性技能库** (Skill Library) and **📡 事件哨兵** (Event Sentinel), plus **🧩 组件飞轮** (Component Flywheel).

---

## ✨ What's inside

### 🧬 Trace-to-Skill 2.0 — deterministic replay that heals itself
- **Compile** from conversation tool traces (`compile_conversation`), recorded browser steps (`from_record` / `from_steps`), or disk trace JSONL (`compile_trace`).
- **Typed parameter slots** (`{{keyword}}`, IDs) auto-bound from `key=value`, quoted strings or numbers in natural language.
- **Single-step self-heal**: if a selector breaks after a site redesign, a small fast model retries only that step (locator chain first, ≤3 healing rounds), atomically writes the fixed step back to `skills.json`, and resumes replay from `idx + 1`.
- **Human checkpoints**: password fields and live slider overlays pause at an exact step cursor (`_CHECKPOINTS`); after you finish in the page, one click resumes instead of restarting from scratch.

### 🛡️ Two-tier input + anti-ban guardrails (new in v0.31.0)

| Area | What it does |
|---|---|
| **L1 humanized DOM (`backend: "dom"`)** | Default on normal sites, zero debugger banner. Bezier-like pointer path, **55–115 ms press hold**, safe off-center coordinates (25–75% inside the box), `alt_point` fallback when partially covered. |
| **L2 native CDP input (`backend: "cdp"`)** | `chrome.debugger` `Input.dispatchMouseEvent` / `Input.insertText` / `Input.dispatchKeyEvent` produce **`isTrusted: true`** events. Chinese text goes via `Input.insertText` (never key-by-key `dispatchKeyEvent`), `Ctrl+A` never types a stray `a`, and it makes **zero `Runtime.*` calls**. Session pool auto-detaches after idle (`cdpIdleSec`), **re-measures coordinates after attach** (to account for the debugger infobar shifting `innerHeight`), and falls back to L1 (`cdp_fallback: true`) if F12 DevTools already occupies the tab. |
| **Stealth mode for strong-risk domains** | Built-in `stealthDomains` (`taobao.com`, `tmall.com`, `alipay.com`, `alimama.com`) plus custom `stealthDomainsExtra` (hot-applied in Options). On matching pages: **no takeover overlay DOM** (toolbar badge instead), **no MAIN-world API hooks** (`api_sense.js` registered via `chrome.scripting.registerContentScripts` with `excludeMatches` so custom domains also work at runtime), and **automatic CDP input with paced batch intervals**. |
| **NetGuard passive network capture** | Uses `chrome.webRequest` passively — never touches page `XMLHttpRequest`/`fetch`. Tracks in-flight XHR/fetch counts for smarter `waitready` network-idle detection, enforces a **per-tab per-minute request quota** (`quotaPerMin`, default 180), and captures sanitized read-only templates for `browser_api` replay **in the ISOLATED world** (same-origin cookies attached automatically; secrets/tokens/phones redacted; `allow_post: true` required for POST queries; non-readonly URLs rejected). |
| **Soft vs hard risk grading + hard cooldown lock** | `snapshot` reports `capabilities.risk_level` (`none` / `soft` / `hard`). **Soft** = live slider/captcha overlay → normal human verification handoff. **Hard** = punish URL (`_____tmd_____`, `/punish`) or restriction banners (「【安全提示】…限制访问 / 异常访问行为」). Hard risk **immediately** locks the host (`hardCooldownMin`, default 20 min, persisted in `chrome.storage.session`), **detaches CDP**, blocks `click`/`type`/`key`/`eval`/`api` replay while still allowing read-only `snapshot`/`extract`/`tabs`, **breaks out of `run_chat` without burning model retries**, and renders a red **cooldown card** with a live countdown and a single human-only **「我已了解风险 · 解除冷却并继续」** button. The model has **no tool** to clear a cooldown. |

### 📡 Event Sentinel — 7×24 browser-bound monitors
- Bind rules to an online browser's `client_id` (or `agent_id` label routing to multiple browsers). Sessions and cookies stay in that browser.
- Polls in a silent background tab (or reuses an open matching tab without stealing focus) and reads a CSS selector or page text.
- Four conditions: `change` (content hash change), `contains`, `not_contains`, `regex` — keyword rules use **False→True edge triggering** so they never spam you. Intervals from 30s.
- Fires a red `警` badge on the extension icon for 30s, logs to alert history, and can optionally `auto_run` a follow-up prompt or `/skill` playbook.

### 🧩 Component Flywheel — cross-computer UI mining & multi-verified self-healing (new in v0.32.0, opt-in)
When one operator's Chrome hits a UI quirk (a popup overlay covering the target, a redesigned close button, a stubborn input), other operators running the same site often hit the exact same component. Component Flywheel turns those isolated failures into **shared, verified recipes**:

- **Opt-in & self-hosted**: on the open-source build `flywheelEnabled` is **off by default**. Enable it in **Options → 组件飞轮** and point the extension's backend address (`dash`) to the local or team ReplayPilot server running `server/standalone.py` (or the bundled `.exe`). All hub data lives in a separate SQLite database (`server/component_flywheel.db`).
- **Structural fingerprints only — never your data**: uploads contain tag/role/safe CSS classes/selector hint/site pattern and stuck type. **No input values, passwords, cookies, tokens, HTML bodies, screenshots or chat messages** ever enter the hub (client + server double redaction). Stealth domains and password fields are excluded.
- **Central brain (`server/component_hub.py`)**:
  1. Aggregates stuck reports by `sig_id` into a signature pool and forges a **staging** candidate recipe using a strict **whitelisted JSON DSL** (`dismiss_overlays`, `click_once`, `type_human`, `press_key`, `wait_settle`, `assert`… — **never arbitrary JavaScript**, plus a risky-button filter that refuses submit/pay/delete labels).
  2. Dispatches cross-machine `verify_recipe` probes. **Dry-run verification is 100% read-only** (measures DOM visibility/overlay/editability, zero clicks or keystrokes). Each `node_id` gets **1 vote**; only after **≥2 distinct computers** pass (configurable `required_nodes`) does it promote to `active` and pack with **SHA-256** + HMAC signature.
  3. Admins can also dispatch `discover_components` mining tasks to **one specific computer** or the whole fleet, or override mode (`dry_run` vs `live`) and thresholds in the Hub UI.
- **Zero-LLM local self-heal**: once an `active` recipe is pulled (every 3 minutes via alarm, on demand, or after a probe completes), the extension uses it directly on the next matching stuck action — runs the recipe's live steps and retries once, **0 model tokens**. Success/failure feedback is reported back; recipes with repeated live failures roll back automatically, and manual rollback/reject removes them from every client on the next sync.
- **Hub & mining pools**: open `http://127.0.0.1:18765/api/ext/hub` → **「🧩 组件飞轮」** to see online computer nodes (click a name to set a friendly label like "运营-小张"), target a specific computer to mine components on its currently open pages, inspect recipe DSL JSON, dispatch verification, promote or rollback. Mined components also populate a shared component pool (`component_pool`) for future locator resolution.

### 🖥 Runtime Control Plane — one centre, many browsers, no focus stealing, real cancel, reliable execution kernel (v0.34.0, upgraded to v0.35.0)
When more than one Chrome profile / computer is attached to the same backend, ReplayPilot now treats each one as a named **environment** (`env_id` + stable `client_id` + `connection_id` + `generation`) instead of an anonymous `client_id`:
- **Registry & heartbeat with zero new polling**: `extension/runtime_agent.js` registers on startup (`POST /api/ext/envs/register`, idempotent per connection); the existing `jobs/next` long-poll carries `gen`/`conn`, and a stale generation is answered with `revoked` so a half-dead service worker can never execute tasks.
- **Centre-side gate**: `POST /api/ext/jobs/submit` accepts `target {env_id | client_id | tags}` and rejects **write** operations for paused / human-taken-over / cooling-down environments with `409 E_ENV_STATE` (read-only still passes), checks capability and spec versions before dispatch, and supports a `dedupe` key.
- **Cancel that actually interrupts**: `POST /api/ext/jobs/<id>/cancel` voids pending jobs and interrupts running ones (a parallel control poll + a cancel watcher inside the relay loop); late results are recorded as `done_late`, cancelled jobs stay `cancelled`.
- **Background mode** (Options → 「环境注册」): AI-opened tabs never steal focus — only genuine operator gestures do. Toggling applies on the next action.
- **Hub tab 「🖥 环境矩阵」**: KPI cards, multi-select table, pause / resume / cooldown / clear cooldown / sync bundle actions and a live event feed. CDP terminals (fleet companion) register through the same API and appear in the same matrix.
- **Reliable execution kernel (new in v0.35.0)**: durable step ledger (`steps` + `idempotency` tables in `server/runtime.db`), five-tuple idempotency (`E_INFLIGHT` 409 for concurrent duplicates, `replayed: true` for finished ones, `E_UNKNOWN` while a prior attempt is unknown), extension-side dedupe second gate (`replayed: true` without re-executing), persistent result outbox (`chrome.storage.local.resultOutbox`) that replays after a service-worker or server restart, late results after `unknown` still landing as `confirmed`/`completed`, cancel-after-send recorded as `completed` with `receipt.state="unknown"` (never blind-resend), stale-generation/connection results rejected with `409`, and lease expiry auto-`offline`.
- **Step ledger endpoints & Hub**: `GET /api/ext/steps`, `GET /api/ext/steps/<id>`, `GET /api/ext/steps/summary`, `POST /api/ext/envs/<id>/events` (CDP terminal/companion event forwarding); Hub 「🖥 环境矩阵」 adds an unknown-step KPI and the live task step table.
- **Speed, stability & timeout contract (v0.33.1 + v0.34.1 folded in)**: dead-tab breaker on real injection/job hard timeouts (4.5 s inject timeout), op-aware client budgets aligned with server relay caps, strict `open` URL+settle verification with `retryable`/`frame_swapped` classification, non-retryable `cancelled` and `cancelled_after_send` semantics, `_conv_prune_step` context compaction, self-restarting relay loop.
- **Endpoints**: `GET /api/ext/envs`, `GET /api/ext/envs/<id>`, `GET /api/ext/envs/events`, `GET /api/ext/envs/caps`; `POST /api/ext/envs/register`, `POST /api/ext/envs/<id>/action`. Only identity, labels, tags, capabilities and state are stored (`server/runtime.db`) — never page content or credentials. Run `python tests/test_v033_runtime.py` and `python tests/test_v035_reliability.py`. See [specs/](specs/) for SPEC-001/002/003.
- **Read-only IM primitives (new in v0.36.0 — SPEC-003 M3)**: `im_map`, `im_list`, `im_open`, `im_read`, `im_watch` (`POST /api/ext/im/watch` → `watch_set` hints, no job-slot occupancy) and `im_sync` normalize any conversation DOM via JSON specs (`extension/page_specs/im_demo.json` built in, or centre-pulled specs verified by `sha256` and declared in `caps.spec_versions`, stale terminals refused with `E_SPEC_STALE`). `im_map` never returns message bodies or input values; `im_open` / `im_list` restore focus and `scrollTop`; `im_send` follows the SPEC-004 policy engine in v0.37.0+ (see below); `policy=off` returns `E_IM_SEND_DISABLED`.
- **IM reliable event channel & isolation**: ISOLATED-world observers write deduplicated `event_id` events straight to `chrome.storage.local.imEventOutbox` (survives service-worker termination); the worker uploads batches of ≤50 to `/api/ext/im/events` with 5 s → 60 s exponential backoff and deletes only acked IDs after re-reading storage. Centre `im_store.db` uses `INSERT OR IGNORE` (`?since=` cursor reconciliation, 30-day event retention), redacts phone/email/ID-card numbers and caps `summary` to 60 chars, and scopes facts/context by `(env_id, peer_key)` with mandatory `source_event_id`. Control hints (`queue_hint`/`queue_cancel`) now wake waiting long-polls immediately instead of waiting up to 20 s. Run `python tests/test_v036_im.py --no-browser` (full real-Chrome E2E without the flag). See [specs/SPEC-003](specs/SPEC-003-im-event-protocol.md).
- **Controlled IM send & policy engine (new in v0.37.0 — SPEC-004 M4)**: `im_send` is now governed per environment by `off` / `approve` (default) / `draft` / `auto` (`POST /api/ext/im/policy`); unapproved or ungrounded messages become drafts (`GET /api/ext/im/drafts`, approve/edit/reject via `POST /api/ext/im/approve`, Hub `#im-drafts` card). Mandatory `dedupe_key` on every route, blacklist (`E_FORBIDDEN_TEXT`), rate limits (`E_LIMIT`), buyer-isolated number grounding, redacted `SendReceipt.text_hash` identical to JS, extension F8 second idempotency gate, before/after-act cancel discipline, and `POST /api/ext/im/reconcile` via `im_read` — timeout/unknown keys are never blind-resent. See `specs/SPEC-004-im-send-policy.md`.

- **v0.37.2 Hub approval & lease hardening**: Hub draft card (`#im-drafts`) auto-refreshes pending drafts with full `data-draft-id` and protects in-progress inline edits from refresh overwrites; read-only `im_*` jobs whose `jobs/next` response is lost are safely redelivered at most once after 6 s, while write ops (`im_send`) are never auto-redelivered.

- v0.37.3: `im_engine` supports `spec.list.activeClass` and `data-key` list/thread signatures so customer-specific IM workbench specs can be delivered remotely from `/api/ext/im/specs` without rebuilding the extension.
- v0.37.4: `im_open` supports opt-in `spec.thread.minSettleMs` (default `0`) so async-loading IM workbenches finish fetching full history before thread stability is declared.
- v0.37.5: switch AI models any time from the side-panel model capsule or Options — grouped live model list, cross-protocol OpenAI/Ollama switching, verify-before-switch custom endpoints, and cross-origin API-key leak protection.
- v0.37.6: model switcher no longer auto-adds local Ollama (`127.0.0.1:11434`) models unless explicitly configured in `model_presets.json`, and labels the current source by preset name.

### 🔌 API Sense Replay (`browser_api`)
- Records the read-only XHR/fetch templates a page already makes (headers `Cookie`, `Authorization`, `sign`, `token` stripped; URL credentials masked).
- Replays 1–10 pages with `page` / `pageSize` substitution at 300–3000 ms intervals, halting immediately on `401/403`, login redirects or non-JSON responses.
- On Stealth domains `browser_api` transparently uses **NetGuard templates + ISOLATED fetch** instead of MAIN-world hooks. Signed dynamic-signature APIs (`mtop` HMAC etc.) intentionally fall back to DOM or model steps rather than fragile blind replay.

### 📊 Grounded actions & deliverables
- **Before/after page fingerprint probes** (URL, title, form values, DOM signature) + top-layer modal analysis + non-idempotent protection (submit/pay/delete clicks are **never** blindly retried).
- **`browser_api` / `browser_extract` / `duck_generate` artifacts**: HTML reports, `.xlsx` workbooks (pure-stdlib OOXML writer built in; `openpyxl` used for styled formatting when available — pre-bundled in the Windows `.exe`), SVG charts, and a local **Hub** (`/api/ext/hub`) to inspect traces, skills, sentinels and evolution patterns.
- **Web Studio (`v0.39.x`)**: live visual preview for generated HTML pages/reports, 3-branch side-by-side comparison board (`studio_lab.html`) with **72% desktop zoom-fit toggle** and collapsed corner embed pills, automated DOM/eval testing without requiring `node` on PATH, plus **automatic raw-HTML-to-artifact rescue** (`max_tokens=16384` + `finish_reason="length"` detection so dumped code never breaks the side panel).
- **Three safety modes**: `readonly` (no page mutations), `confirm` (confirm gate before risky steps), `auto` (autonomous within guardrails) — switchable in the side panel. One-click **Stop** aborts both model turns and replay.

---

## 🧱 Architecture

```
┌──────────────────────── Chrome (your profile, your cookies) ────────────────────────┐
│  Side Panel (sidepanel.js)  ── SSE ──┐                                              │
│  Service Worker (sw.js)              │   chrome.runtime.sendMessage / chrome.scripting
│    ├─ L1: page_ops.js (ISOLATED)     │   ├─ NetGuard (webRequest) · 0 MAIN hooks     │
│    ├─ L2: CdpInput (cdp_input.js)    │   └─ api_sense.js (MAIN, non-stealth only)     │
│    └─ Task queue (client_id locked)  │                                               │
└──────────────────────────────────────┼──────────────────────────────────────────────┘
                                       │ HTTP + SSE (127.0.0.1:18765, Origin-guarded)
┌──────────────────────────────────────▼──────────────────────────────────────────────┐
│  server/standalone.py  (pure Python stdlib ThreadingHTTPServer, binds 127.0.0.1)      │
│    ├─ ext_api.py         18 tools · confirm gate · run_chat loop · hard-risk breaker │
│    ├─ skill_engine.py    Trace-to-Skill 2.0 compile / slot binding / self-heal       │
│    ├─ sentinel.py        Edge-triggered monitors & background probe dispatch        │
│    ├─ component_hub.py   Component flywheel: cross-PC verification & recipe packs    │
│    ├─ runtime_store.py   Environment registry / generation / gate (runtime.db)           │
│    ├─ hub_studio.py      Local Hub UI (/api/ext/hub)                                 │
│    └─ artifact_studio.py HTML / XLSX (stdlib OOXML fallback) / SVG deliverables      │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

| HTTP endpoint | Purpose |
|---|---|
| `GET /health`, `GET /api/ext/status` | Health check (`version`, `profile`, `tools`) and online browser clients |
| `POST /api/ext/ai/chat` (SSE) | Streaming agent turn (`step`, `think`, `delta`, `handoff`, `skill_*`, `answer`, `done` events) |
| `POST /api/ext/ai/stop`, `POST /api/ext/ai/decision` | Abort a running turn; resolve `confirm` mode gates |
| `GET/POST /api/ext/skills`, `GET /api/ext/skills/detail` | Skill list, compile (`compile_conversation`/`compile_trace`/`from_steps`/`from_record`), run, enable/disable, patch, delete |
| `GET/POST /api/ext/sentinel` | Monitor rules & alerts (`create`/`update`/`toggle`/`delete`/`run_now`/`clear_alerts`) |
| `GET/POST /api/ext/config`, `GET /api/ext/tools` | Live model / stealth / cooldown configuration and tool schemas |
| `GET /api/ext/hub` | Local management Hub (activity, issues, members, SOPs, skills, sentinel) |
| `GET /api/ext/release`, `GET /api/ext/release/download` | Extension self-update metadata and package download |
| `GET/POST /api/ext/components/*` | Component flywheel (`summary`/`nodes`/`recipes`/`signatures`/`reports`/`probes`/`pool`/`bundle` GET; `report`/`probe/claim`/`probe/result`/`recipe/feedback`/`admin` POST) |
| `GET /api/ext/envs*`, `POST /api/ext/envs/register`, `POST /api/ext/envs/<id>/action` | Runtime control plane: environment registry, events, caps; register / pause_ai / resume_ai / handover / cooldown / sync_bundle |
| `POST /api/ext/im/send`, `GET /api/ext/im/policies` + `POST /api/ext/im/policy`, `GET /api/ext/im/drafts` + `POST /api/ext/im/approve`, `GET /api/ext/im/sends`, `POST /api/ext/im/reconcile` | Controlled IM send (SPEC-004 M4): policy gate (default `approve` -> draft), approve/edit/reject drafts, blacklist/limits/grounding checks, dedupe_key idempotency & `im_read` reconciliation |
| `POST /api/ext/jobs/submit`, `POST /api/ext/jobs/<id>/cancel` | Dispatch to one environment (`target {env_id\|client_id\|tags}`, `dedupe`) with centre-side gating; cancel pending or in-flight jobs |

---

## 🔐 Security & privacy notes

- **Loopback-only by default**: `standalone.py` binds `127.0.0.1:18765` (`BP_PORT` overrides port). Do **not** expose it to a LAN without setting `BP_TOKEN` (`AUTH_TOKEN`) — every `/api/ext/*` call then requires `Authorization: Bearer <token>`.
- **Origin / Host CSRF & DNS-rebinding protection**: `Origin` headers are validated against extension origins (`chrome-extension://...`), loopback and same-Host origins; `Access-Control-Allow-Origin` reflects trusted origins only, never `*`. Evil cross-site pages get HTTP **403**.
- **Strict browser routing**: relay jobs require a non-empty `client_id` (no broadcast tasks) and job results are verified against the submitting `client_id` so two Chrome profiles can never steal each other's jobs.
- **Passwords stay local**: account passwords live in `chrome.storage.local`. Password fields trigger a human handoff (`password_field`) unless you explicitly allow auto-fill in your local policy; typed password values are masked in recorded workflows (`***`) and never written into skill files or traces in plaintext.
- **Component flywheel is opt-in and data-minimized**: open-source builds default `flywheelEnabled: false`. Even when enabled, only structural element fingerprints (tag/role/sanitized classes/selector hint) and stuck-type metadata go to the configured hub (`dash`) — never input values, passwords, cookies or screenshots. Recipes are pure JSON DSL (no JS) with SHA-256 integrity checks and multi-computer promotion.
- **Runtime control plane stores identity only**: `runtime.db` keeps `env_id`, `client_id`, `connection_id`, generation, label, tags, capability list and status words — never page content, input values or credentials. Registration and actions sit behind the same `BP_TOKEN` auth and Origin guard as every `/api/ext/*` route.
- **What goes to the model**: page snapshots (DOM summaries, item text, bounding boxes), tool results and conversation context go to **the model endpoint you configure** (`ai_url`). Set up a local Ollama/vLLM endpoint if you want zero data leaving your LAN.

---

## 🛠 Development & tests

```bash
# CI / headless server commands (exactly what .github/workflows/ci.yml runs)
python tests/test_suite.py --no-browser
python tests/test_v031.py --no-browser
python tests/test_v032_flywheel.py --no-browser
python tests/test_v033_runtime.py --no-browser
python tests/test_v035_reliability.py --no-browser
python tests/test_v036_im.py --no-browser
python tests/test_model_switch.py
python tests/test_v037_im_send.py --no-browser
python build.py
```

See [**CHANGELOG.md**](CHANGELOG.md) for full per-version release notes.

---

If ReplayPilot saves you tokens or protects an account you care about, a ⭐ helps other developers and operators find it.

## License

MIT — see [LICENSE](LICENSE).
