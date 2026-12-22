# Changelog

All notable changes to BrowserPilot are documented here.

## v0.32.0 — Component Flywheel (multi-computer UI mining, cross-machine verification & self-healing recipes)

### Component Flywheel (`extension/component_flywheel.js` + `server/component_hub.py`)
- **Self-hosted "central brain" component hub** (pure Python stdlib + SQLite WAL, `server/component_flywheel.db`): aggregates UI component fingerprints and *stuck* reports from multiple computers, forges pure-JSON DSL repair recipes, dispatches cross-machine verification tasks, packs and distributes only **activated** recipes, and rolls them back automatically on failures.
- **What it collects (privacy-first by design)**:
  - Component structure fingerprint only: tag, ARIA role, up to 6 non-sensitive CSS classes (hash-like/numeric classes stripped), popup presence, sanitized selector hint and a coarse family label (`button`, `input_text`, `combobox`, `modal_close`, etc.).
  - Stuck type (`covered`, `type_value_mismatch`, `verify_unchanged`, `input_blocked`, `miner_block`), URL path template (numeric/ID segments normalized) and site pattern.
  - **Never collected or uploaded**: input values, passwords, cookies, tokens, page HTML bodies, screenshots or chat history. Server-side `sanitize` recursively strips sensitive keys and masks digit runs.
- **Stuck triggers**: click covered / no effect (`value_ok:false` / `verify_unchanged`), `type` value mismatch, non-idempotent safe types (`click`/`type` only — payment/submit/delete controls are never retried or clicked by recipes, blocked by an action-risk filter).
- **Cross-machine multi-vote promotion (`staging` → `active`)**:
  - First stuck report auto-forges a candidate **staging** recipe from a whitelisted DSL grammar (`dismiss_overlays`, `wait_settle`, `scroll_into_view`, `click_once`, `focus`, `type_human`, `press_key`, `assert` — **no arbitrary JS**, strict selector sanitizer, step & click budgets).
  - Hub dispatches `verify_recipe` tasks; by default **≥2 distinct computers** must pass dry-run (`dry_run` = read-only DOM measurement, **zero clicks, zero typing, zero popup closing**) before the recipe becomes `active`. One vote per `node_id` (database `PRIMARY KEY(task_id, node_id)`), 90-second claim leases, targeted dispatch to a specific computer supported (`target_node` runs even when that PC's background `autoProbe` is off).
  - Packaged recipes carry **SHA-256** of canonical `dsl_json` (verified in JS before caching) plus a **HMAC-SHA256** signature on the server.
- **Automatic self-heal at the browser edge**:
  - `sw.js` wraps `click` / `type` / `key` failures (via `ComponentFlywheel.maybeSelfHeal`): if a matching `active` recipe is cached locally (`chrome.storage.local.flywheelRecipes`), it executes the recipe's live steps (`type` via L1 humanized input with `${value}` slot, `click` via safe coordinate targeting that refuses submit/pay/delete labels), then retries the original operation once.
  - Success is reported back to `/api/ext/components/recipe/feedback`; ≥4 failures with failures > successes auto-rolls back the recipe. Hub manual `rollback` / `reject` removes it from clients on their next pull (`version_tag` short-circuit avoids redundant downloads).
- **Two-level mining pools**:
  - Local per-browser component pool + Hub shared `component_pool` (`/api/ext/components/pool`) fed by periodic `mine_components` page mining and on-demand `discover_components` probes (admin can target one specific computer or a site pattern).
- **Hub UI**: new **「🧩 组件飞轮」** tab at `/api/ext/hub` (KPIs, computer node table with editable friendly labels, target-machine selector for mining, recipes with DSL inspector / dispatch verification / promote / rollback, stuck signature pool with 1-click forge+verify, recent reports & audit events, auto-refresh every 10s).
- **Options card & endpoints**:
  - Options → 「组件飞轮」 card: `flywheelEnabled`, `flywheelAutoProbe`, `flywheelDomains` (domain allowlist), `flywheelNodeLabel` (computer nickname), manual "立即挖掘本页组件" and "立即同步配方" buttons, live status. **Open-source edition defaults OFF (`flywheelEnabled: false`, `flywheelAutoProbe: false`)** — strictly opt-in. Uses the existing configured backend (`dash` URL) so personal local setups need zero extra config; to point to a team hub just set the backend address to that hub.
  - New HTTP endpoints under `/api/ext/components/` (all protected by existing `BP_TOKEN` auth + Origin CSRF guard): `summary`, `nodes`, `recipes`, `recipe`, `signatures`, `reports`, `probes`, `pool`, `bundle` (GET); `report`, `probe/claim`, `probe/result`, `recipe/feedback`, `admin` (POST).
- **Tests & CI**: `tests/test_v032_flywheel.py` covers DSL whitelist/sanitizer, Python↔JS SHA-256 & `sig_id` parity, privacy redaction, HTTP routes, Hub HTML/JS syntax, and a **real 3-Chrome-instance cross-machine E2E** (A reports stuck → auto-forge staging → B dry-run vote keeps staging & zero side effects → C second vote promotes to active → tampered `sha256` rejected → A auto-heals and retries successfully → targeted probe runs only on designated PC even with `autoProbe` off → rollback revokes client cache). Also fixed a latent SQL error in `list_probes` (`mode` column belongs to `probe_tasks`, not `probe_votes`).

## v0.31.0 — Two-tier input, Stealth mode & hard-risk circuit breaker

### Input engine (`backend: "auto" | "dom" | "cdp"`)
- `browser_click`, `browser_type`, `browser_key` and `browser_do` accept optional `backend` (`auto` — the default `inputBackend` policy — uses L1 DOM on normal sites and L2 CDP on Stealth domains; users can also force `dom` or `cdp`).
- **L1 humanized DOM**: curved pointer movement, 55–115 ms press hold, safe off-center target point selection (25–75% inside element bounds), `alt_point` fallback when partially covered.
- **L2 native CDP input** (`extension/cdp_input.js`): `chrome.debugger` `Input.dispatchMouseEvent` / `Input.insertText` / `Input.dispatchKeyEvent` emit `isTrusted: true` events.
  - Chinese text entered via `Input.insertText` (never key-by-key `dispatchKeyEvent`).
  - Modifier-aware `rawKeyDown` + optional `char` + `keyUp` (no stray `a` typed during `Ctrl+A`); CJK and multi-character non-special strings use `insertText`.
  - **Zero `Runtime.*` calls** (`Runtime.enable` is never sent).
  - Session pool with single-flight attach per tab, serialized command queue, `cdpIdleSec` (default 25s) idle auto-detach, `chrome.debugger.getTargets()` reconciliation, `chrome.debugger.onDetach` cleanup.
  - **Post-attach re-measure**: coordinates measured **after** attach + layout settle (compensates debugger infobar shrinking viewport `innerHeight`), plus cross-iframe offset resolution.
  - Automatic fallback to L1 DOM (`cdp_fallback: true`) if another debugger (e.g. F12 DevTools) is attached.

### Stealth mode for strong-risk domains
- Built-in `stealthDomains`: `taobao.com`, `tmall.com`, `alipay.com`, `alimama.com` (plus user-configurable `stealthDomainsExtra` via Options, hot-applied without restart).
- **Zero takeover overlay DOM**: `agentTakeoverFx` DOM is suppressed on Stealth tabs; status shown via `chrome.action` badge instead.
- **Zero MAIN-world hooks**: `api_sense.js` is now registered dynamically through `chrome.scripting.registerContentScripts` with `excludeMatches` covering both built-in and custom Stealth domains (manifest static `content_scripts` replaced). Non-stealth sites keep full API Sense.
- `browser_api` on Stealth domains (and fallback on `template_not_found` elsewhere) uses **NetGuard** templates + **ISOLATED-world same-origin `fetch`** — zero MAIN-world JS injection.

### NetGuard passive capture (`extension/net_guard.js`)
- Uses `chrome.webRequest` passively (`onBeforeRequest` / `onCompleted` / `onErrorOccurred`), ignoring extension-initiated requests.
- Tracks real in-flight XHR/fetch counts per tab to improve network-idle `wait` without hooking page functions.
- Enforces a per-tab **per-minute request quota** (`quotaPerMin`, default 180) on `browser_api` batch replays.
- Captures sanitized read-only request templates (`Cookie`/`Authorization`/`token`/`sign` headers stripped, URL tokens masked); replays with 0–10 pages at ≥300 ms spacing, automatic redaction (`compactJson`-equivalent secret/phone/token masking), non-readonly URL rejection and `allow_post: true` requirement for POST queries.

### Soft vs hard risk grading + hard cooldown lock
- `snapshot` exposes `capabilities.risk_level` (`none` / `soft` / `hard`) and `risk_reason`.
  - **Soft**: live slider/captcha overlays (`isVerifyOverlay` verifies live canvas/slider/iframe controls, so "验证成功" leftover shells are not misclassified) → normal human verification handoff.
  - **Hard**: punish URL (`_____tmd_____`, `/punish`) or visible restriction banners (「【安全提示】…限制访问 / 异常访问行为」); benign security tips remain `none`.
- Hard risk immediately:
  1. Writes a host cooldown lock (`hardCooldownMin` default 20 min, range 5–120 min, persisted in `chrome.storage.session`).
  2. Detaches CDP for the tab (`CdpInput.detachNow`).
  3. Blocks `click` / `type` / `key` / `eval` / `api` replay while still allowing read-only `snapshot` / `extract` / `wait` / `tabs`.
  4. `run_chat` **breaks immediately** (emitting `handoff` with `kind: "hard_risk"`) instead of burning model retries.
- **Side panel red cooldown card**: live countdown timer + single human-only button 「我已了解风险 · 解除冷却并继续」 (`clearCooldown` message → SW clears lock). Never renders the ordinary auto-polling "已完成验证" button. The model has **no tool** to clear a cooldown.
- **Options**: new **「执行引擎与强风控隐身」** (`#exec-card`) card configures `inputBackend`, `stealthDomainsExtra`, `hardCooldownMin`, `quotaPerMin`, `cdpIdleSec` and lists/unlocks active cooldowns.

### Reliability & fixes
- `activeTabId()` and `pageContext()` now pick the most recently accessed `http(s)` tab in the current window when the active tab is `chrome://` or an extension page (e.g. side panel opened as a tab).
- Tool JSON schemas keep 18 open tools (`browser_api` included); README CLI examples corrected (`--api-key`, `/api/ext/sentinel`).

### Tests & packaging
- New `tests/test_v031.py`: Python contracts, L1 humanized timing/coords, L2 `isTrusted` + Chinese input + no-double-key, Stealth zero-overlay/zero-`__yhApiSense` assertions, NetGuard passive capture + quota + replay, hard cooldown lock & human-only release, F12-occupied CDP fallback. Supports `--no-browser` for CI.
- CI workflow runs `test_suite.py --no-browser` and `test_v031.py --no-browser`.
- Single-file Windows backend `browserpilot-server-windows-x64.exe` (PyInstaller) + `browserpilot-full-0.31.0.zip` bundle with `start.bat` / `start.sh` / `start-mac.command`.

## v0.30.0 — Trace-to-Skill 2.0, Event Sentinel, API Sense Replay

- **Trace-to-Skill 2.0** (`server/skill_engine.py`): compile from trace JSONL, conversation history or recorded steps; slot binding (`key=value`, quoted phrases, numeric IDs); password/verification checkpoints with one-click resume; single-step AI self-healing with locator-chain fallback and atomic `skills.json` hot-update; Hub **⚡ Skill Library** tab + side panel **🧬 编译为技能** & **0 Token 直跑** buttons.
- **Event Sentinel** (`server/sentinel.py` + `sentinel_probe` / `sentinel_notify` in `sw.js`): schedule-driven monitors bound to a specific online browser (`client_id`, sessions stay local). Optional CSS `selector` scoping, four conditions (`change`, `contains`, `not_contains`, `regex` — keyword rules edge-triggered on False→True transitions), interval `30–86400s`, extension badge + alert history, and optional `auto_run` playbook execution (including `/skill` deterministic runs). Managed in Hub **📡 事件哨兵** tab.
- **API Sense Replay** (new 18th tool **`browser_api`**): `api_sense.js` records sanitized request templates (strips `Cookie`, `Authorization`, `sign` headers) and replays read-only same-origin GET / safe POST queries with parameter substitution (`1–10` pages, `300–3000ms` interval, automatic stop on `401/403`, login redirect or non-JSON).
- **Smart network idle**: `waitready` listens to `PerformanceObserver("resource")` across worlds so `browser_wait` and post-action settle return as soon as DOM and XHR/fetch traffic go quiet, instead of sleeping fixed 1.5s on every click.
- **Verification liveness + loop circuit breaker**: `isVerifyOverlay` requires a visible slider/canvas/input/iframe inside the container so solved slider shells don't loop; server circuit-breaks repeated handoffs on the same fingerprint; handoff card does an independent snapshot re-check before resuming.
- **`pageEval` scope fix**: code wrapped in an isolated `AsyncFunction` supporting top-level `return` and `await`, eliminating `Illegal return statement` and global `const` collisions.
- **Cross-browser identity lock**: atomic single-flight `clientId` shared by SW and side panel; server relay job matching and result submission strictly keyed by `client_id` (no broadcast jobs).
- **SSE clean-FIN resume**: clean FIN before `answer`/`done` and network drops now mark `ledgerPartial` and render an inline **断点续跑** button; fixed `busy=true` / `finally` race.
- **Origin / CSRF / DNS-rebinding protection**: `Host` and `Origin` allowlist checks on `standalone.py` and `ext_api` endpoints (`403` for untrusted origins); default port changed to **`18765`**.
- **OpenAI compatibility**: `ai_url` `/v1` normalization, `chat_template_kwargs` opt-in only (avoids official OpenAI 400), `reasoning_content` + `reasoning` thinking stream support, surfaced `error.message` text, `max_completion_tokens` fallback for newer models, vision-400 image-drop retry, `model_fast` / `model_heal` / `model_routes` / `tiered_execution` routing, and an Options **AI 模型与技能** card with live test connection (no Python restart required).

## v0.29.0 — Initial public release

- BrowserPilot open-source edition: local Python backend (`server/standalone.py`, default port `18765`) + Chrome Manifest V3 side-panel extension (`extension/`), 17 core browser tools, three safety modes, local account vault, workflow recorder, Artifacts Studio and Evolve/Hub modules.
