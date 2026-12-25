# Changelog

All notable changes to BrowserPilot are documented here.

## v0.39.5 — Raw HTML Artifact Rescue, `max_tokens=16384` & Truncation Detection

- **Hard `create_artifact` routing rules (`server/ext_api.py`)**: strengthens `OPEN_SYSTEM_PROMPT` item 8 and the `create_artifact` tool description to require calling `create_artifact(kind="html", ...)` for web pages/dashboards instead of dumping raw HTML/CSS/JS source into chat text.
- **Higher output budget (`server/ext_api.py`)**: raises default `max_tokens` from `8192` to `16384` so thinking models can emit complete single-page HTML apps and long tables without cutting off mid-CSS.
- **`finish_reason` tracking (`server/ext_api.py`)**: tracks `finish_reason` / `done_reason` across both streaming and non-streaming OpenAI and Ollama responses.
- **Automatic raw HTML rescue & truncation guard (`server/ext_api.py`, `extension/sidepanel.js`)**: complete raw HTML documents dumped in chat are auto-converted into live preview `create_artifact` cards; truncated raw HTML triggers a single corrective nudge to re-emit via `create_artifact` (emitting `reset_stream: true` so the side panel clears transiently streamed CSS); other `finish_reason="length"` replies append a visible truncation warning instead of silently claiming completion.

## v0.39.4 — Web Studio Comparison Board, Embed Dock & Eval Wrapper Fixes

- **Embedded Studio dock collapse (`extension/artifact_studio_page.js`, `extension/studio_lab.js`)**: treat every non-top frame (`!IS_TOP`) as `EMBED` mode and pass `&studio_embed=1` on comparison iframe URLs so branch comparison previews collapse to a tiny corner pill instead of covering the page with full floating docks.
- **Eval normalization without `node` (`server/studio_planner.py`)**: detect statement-style JS (`return`, `var`, `let`, `const`, control flow, or multi-statement `;`) before wrapping in `return (...)`, eliminating false `Unexpected token 'return' / 'var'` test failures on servers without `node` on PATH.
- **Defensive executor unwrap (`extension/studio_main_eval.js`, `extension/artifact_studio_page.js`)**: unwrap legacy double-wrapped `return ( ... )` payloads on `SyntaxError` before reporting a test failure.
- **Desktop zoom-fit toggle (`extension/studio_lab.html`, `extension/studio_lab.js`)**: wrap comparison iframes in `.col-frame-wrap` with default `.zoom-fit` (`scale(0.72)` / `138.89%` viewport) and a `#bZoom` toolbar toggle (`72%` ↔ `100%`) so full desktop dashboards fit side by side without right-edge clipping.

## v0.39.3 — Toggle-State Perception, Smart Breaker & CSP Guidance, Long-Run Side Panel UX & Context Budget Guard

- **Toggle / active state perception (`extension/page_ops.js`, `server/ext_api.py`)**: `desc()` now exposes `pressed` (`aria-pressed`), `chk` (`aria-checked`), `selected` (`aria-selected`), and `active` (`data-state`/`data-active`/`data-selected`/selected classes, suppressed when explicitly `false`), with a prompt rule instructing the model not to re-click already-enabled toggles.
- **Smart dead-tab breaker & CSP guidance (`extension/sw.js`)**: `pageEval` catches Trusted Types / CSP blocks with structured `eval_csp_blocked` guidance; `browser_eval` runs with `noBadMark: true` so slow scripts never blacklist the whole tab; non-loading injection timeouts use a gentler 2-strike / 15s → 6s breaker.
- **Long-run side panel UX (`extension/sidepanel.js`, `extension/sidepanel.css`)**: smart sticky auto-scroll with a floating `#btn-scroll-bottom` ("↓ 最新进度") button, live 1s elapsed step timer (cleaned up on turn end), and automatic `.proc` folding keeping the latest 10 completed steps visible.
- **24h / 300+ step context budget guard (`server/ext_api.py`)**: adds `max_ctx_chars` (default `160000`) and `_enforce_ctx_budget()` archiving intermediate history into a compact digest while keeping system instructions, original goal, preserved data snippets, and intact `assistant(tool_calls)` / `tool` pairs.
- **Long-run resilience (from v0.39.2)**: `max_turn_sec=86400` (24h), `stall_limit=30`, `repeat_limit=0`, soft-hint retry/loop guards (excluding auto-injected `trace_dom` from `fail_streak` keys), `browser_eval` 30s/33s/36s/40s timeouts, and automatic LLM transient retry (×2, 2s backoff).

## v0.39.1 — Web Studio, Stuck-Send Guard, Cycle-Breaker `step_id` Fix & Reliability Hardening

- **Dead-loop cycle-breaker fix (`server/ext_api.py`)**: added `step_id` and `task_id` to `_FP_DROP_KEYS` so unique per-step ledger IDs no longer randomize result fingerprints and silently disable `stall_limit` / multi-step cycle detection (regression-verified: 3 identical unchanged clicks trip `stall_limit=3` immediately).
- **Anti-loop & stop reliability (from v0.38.x)**: `repeat_limit` (default `3`) stops repeated identical actions with the same payload across tabs/pages, automatic per-conversation write-op dedupe guard (`ai:sha1(conv|op|args)`), cooperative `_wait_with_stop` cancellation pushing `queue_cancel` immediately, `_js_syntax_check`, and `POST /api/ext/steps/reconcile`.
- **Web Studio (`server/studio_planner.py`, `extension/studio_lab.*`, `artifact_studio_page.js`, `studio_main_eval.js`)**: live visual artifact inspection, inline HTML/chart patching (`patch_ops` / `html_content`), version history & rollback (`/api/ext/artifact/meta|versions|update|rollback|studio/plan`), and sandboxed `allow_frame` preview.
- **Stuck-Send Guard (`BP_STUCK_GUARD_V1`)**: distinguishes `typed` (text in composer, not sent) from `unknown` (uncertain outcome) without permanently locking idempotency; adds toolbar orange badge, side-panel unconfirmed-send banner, Hub floating attention card (`hub_studio.py`), safe `/api/ext/im/commit_typed` 5-gate recovery, CDP trusted click/Enter with controlled retry, `manual_copy` mode, and `browser_type` `submit=true` readback fix to prevent duplicate typing.

## v0.37.6 — Clean model switcher: no implicit local Ollama sources by default

- **No implicit `127.0.0.1:11434` group**: `_load_model_presets()` no longer injects a local Ollama source when no external presets are configured, so local Ollama models installed on a server never appear in the model picker unless explicitly listed in `model_presets.json` / `BP_MODEL_PRESETS` (or opted in via top-level `"auto_local_ollama": true`). Custom URL/Key input remains available in the picker.
- **Clear current-source label**: the current group header now uses the matched preset label (e.g. `当前接口 · My Preset`) instead of generic `当前接口 · 自定义接口`.
- Retains all v0.37.6 model-switching features (side-panel one-click switching, cross-protocol OpenAI/Ollama, verify-before-switch custom endpoints, cross-origin API-key non-leak protection).

## v0.37.5 — One-click AI model switching (side panel + Options) & cross-origin key protection

- **Side panel model picker**: click the model capsule to switch among grouped models discovered from the current endpoint and configured `model_presets.json` / `BP_MODEL_PRESETS` sources (`GET /api/ext/models`). Embedding models filtered out; thinking capability badges; cross-protocol (`openai` ↔ `ollama`) switching updates `ai_url`, `ai_protocol` and `model` atomically and clears stale `model_fast`/`model_heal`/`model_routes` via `reset_routes`.
- **Verify-before-switch custom endpoints**: inside the side panel, pull models from any OpenAI-compatible or Ollama URL and run a real `probe_models` + `ping_model` chat verification before applying; invalid models are rejected without changing the active configuration.
- **Options AI card**: preset selector auto-fills URL/protocol and provides model dropdown fetch + real ping before saving; saving a preset also passes `preset_id` so preset API keys are applied properly.
- **Cross-origin credential protection**: probing or switching to a different `host:port` without an explicit new API key no longer forwards the current endpoint's `Authorization: Bearer` token. Same-origin model switches preserve the key.
- **Robustness**: non-thinking Ollama models auto-disable `think` on switch; `chat_template_kwargs` HTTP 400 fallback retries without that field; `/v1` Ollama base URL normalization; `BP_CONFIG_FILE` env override for isolated config paths.

## v0.37.4 — Async-history `imOpen` settle floor (`thread.minSettleMs`)

- `im_engine.js`: `imOpen` supports opt-in `spec.thread.minSettleMs` (0–2500 ms, default `0` = unchanged). When a workbench renders cached live bubbles synchronously and fetches full history asynchronously, setting `minSettleMs` prevents `im_open` from declaring stability on a partial (e.g. 1-bubble) cache render before the history fetch completes.
- `server/im_policy.py`: `unknown` and `inflight` five-tuple idempotency guards now run *before* `check_limits` in `handle_send` (`409 E_UNKNOWN` with `needs_reconcile: true`, and `409 E_INFLIGHT`), so an immediate retry of an unknown-outcome send is never masked by `429 E_LIMIT` / `minSendGapMs`. Neither branch dispatches a job (zero extra sends).
- Verified end-to-end from a second machine's headed Chrome against a real IM workbench (remote custom IM spec with `activeClass`, `list.search`, `minSettleMs`): read-only primitives, live watch events, Hub approve-to-draft-action returning honest `typed`/`unknown` receipt, `409 E_UNKNOWN` on duplicate resubmission with zero extra clicks, and Hub reject gates.
- Builds on v0.37.3 (`list.activeClass`, `list.search`, `data-key` signatures, zombie poll supersession, TTL non-destructive cancels, CSRF keep-alive connection close).

## v0.37.3 — IM engine custom active class & data-key signatures (remote spec ready)

- `im_engine.js`: `spec.list.activeClass` lets a remote IM spec declare a custom active conversation class (e.g. `on`) in addition to `active`/`selected`/`is-active`/`is-selected`/`aria-selected`, so `currentPeerKey` resolves the active conversation straight from DOM.
- `im_engine.js`: list scroll-settle and thread-change signatures also include `data-key` (in addition to `data-peer`/`data-id`), supporting virtualized IM lists keyed by `data-key`.
- Internal deployments can push site-specific IM specs via `POST /api/ext/im/specs` (HMAC-signed, `min_extension` gated) and pull them via `_imPullRemoteSpecs()` without rebuilding the open package (built-in packages remain leak-audit clean).

## v0.37.2 — Hub Draft Approval UX, Read-only Lease Recovery & Real-Browser Verification

- **Hub draft approval card hardening (`server/hub_studio.py`)**:
  - `#im-drafts` is refreshed by `loadImSend()` on the environment matrix tab lifecycle (not only once at page load), so newly arriving drafts appear without a manual page reload.
  - Each draft row carries `data-draft-id` (full 16-character `draft_id`, never truncated in DOM attributes) and displays the full id alongside peer, reason, and expiry.
  - Inline edit protection: while an edit textarea inside `#im-drafts` is focused or non-empty, the 10-second auto-refresh skips replacing that editor (tracks active draft editing with a cancel control), so in-progress edits are never clobbered by background refreshes.
  - Inline `<script>` output verified with `node --check` and in real Chromium DOM clicks (approve, edit-and-send after >10 s refresh cycles, reject).
- **Read-only lease recovery (`server/ext_api.py JOBS.next`) & relay abort guard (`extension/sw.js`)**:
  - Root cause: on first cold start, `clientId` initialization in `chrome.storage.local` triggered the relay `onChanged` listener, aborting the in-flight `/api/ext/jobs/next` HTTP long-poll. If the centre had already popped a job and marked it `delivered` just before the abort, the extension never saw the response and the read-only job stalled until its 15 s timeout.
  - Fix on extension side: `clientId` first-time initialization (`oldValue` empty) no longer aborts the active relay poll; only genuine changes (`dash`/`token` value change, or non-empty `clientId` change) restart the relay.
  - Fix on centre side: only **non-write (read-only)** `delivered` jobs with no `cancel_requested` and no result after **6 s** of lease age are safely re-queued for the **same** `client_id`, **at most once** (`_lease_attempts < 2`). Write operations (`im_send` and all `is_write_op` operations) are **never** auto-redelivered (prevents any risk of duplicate side effects; SPEC-002 `unknown` + reconcile rules unchanged).
- **Environment rebind continuity (from v0.37.1, included)**:
  - Extension keeps a stable per-browser environment identity and supports relabelling an environment (`envLabel`) without losing its queued control history; `pause_ai` / `resume_ai` state is preserved on reconnect/relabel, and stale connection jobs are not reused after relabelling.

## v0.37.1 — Environment Rebind Hotfix & IM Send Reliability (SPEC-004)

- Environment identity rebind fix: renaming `envLabel` on an already-registered browser rebinds the same `client_id` cleanly, marks the previous label offline/expired as appropriate, and never merges `pause_ai` human state into `idle` on re-register.
- Adds unit and browser end-to-end coverage for relabel rebind, `pause_ai` persistence, policy `off` / `approve` / `auto` gates, dedupe keys, idempotency replay and reconciliation.

## v0.37.0 — Controlled IM Sending & Policy Engine (SPEC-004 M4): drafts, grounding, human approval & safe reconciliation

Ships milestone **M4 (controlled `im_send`)** from `specs/SPEC-004-im-send-policy.md` and `specs/SPEC-003-im-event-protocol.md` on top of the v0.36.0 read-only IM primitives and v0.35.0 reliable execution kernel. **Safe-by-default**: any environment without an explicit policy defaults to `approve` (messages become review drafts and never touch the page automatically). `im_send` is `off`/`approve`/`draft`/`auto` per environment, configurable via `POST /api/ext/im/policy`.

- **Policy engine (`server/im_policy.py`, pure stdlib)**:
  - Four modes: `off` (`403 E_IM_SEND_DISABLED`, short-circuits before parameter/gate checks on `/api/ext/im/send`, `/api/ext/im/invoke` and `/api/ext/jobs/submit` — `jobs/submit` and `invoke` cannot bypass policy), `approve` (default: `202 drafted: true` with `draft_id`), `draft` (always draft), `auto` (sends immediately only when every pre-send gate passes).
  - Pre-send gates in deterministic order: policy `off` → `dedupe_key` required (`400 E_DEDUPE_REQUIRED`; also `peer_key`/`text` required) → environment/capability/spec-version gate (`409 E_CAP_MISSING`, `409 E_SPEC_STALE`, `409 E_ENV_STATE` on paused/human `pause_ai` environments) → `input.selector` configured (`422 E_NO_INPUT`) → blacklist words/regex (`422 E_FORBIDDEN_TEXT`) → limits (`maxMsgLen` / `minSendGapMs` / `dailyMaxPerPeer` → `429 E_LIMIT`; `burstMergeMs` burst window forces a review draft `forced_by=burst_merge` unless approved) → **number grounding** (every numeric token in the message must come from `grounding` hints, policy `allowed_numbers`, or **that specific peer's** stored facts; numbers from other buyers never ground. Ungrounded numbers become a draft + `todos` entry `im_send_ungrounded`, or `422 E_NUMBER_UNGROUNDED` when `ungrounded_action="reject"`).
  - Draft lifecycle: SQLite tables `send_policies`, `send_drafts`, `im_sends` in `im_store.db` (TTL `needs_human_ttl_s`, default 3600 s, lazily expired). `POST /api/ext/im/approve` supports `decision` = `approve` | `reject` | `edit` (`edit` sends `text` after re-running policy/blacklist/limits/grounding; `reject` never touches the page). Second approve returns `409 E_DRAFT_NOT_PENDING`.
- **Idempotency, receipts & anti-double-send**:
  - Five-tuple idempotency (`env, account, im_send, peer, dedupe_key`) on the centre plus the extension F8 `chrome.storage.local.idem` second gate: completed keys return `replayed: true` without touching the DOM; concurrent in-flight keys return `409 E_INFLIGHT`.
  - `SendReceipt`: `receipt` (`typed`/`sent`/`unknown`) with `state`, `text_hash` (`sha256:` over phone/email-redacted normalized text — **identical regex & order to JS**), `chars`, `at`, `message_id`, and a ≤40-char redacted `preview`. `steps.result_json` and `idempotency.result_json` store only receipt + redacted summary, never full message text.
  - Timeouts / `E_UNKNOWN` / cancelled-after-act keep the idempotency key as `unknown` (`409 E_UNKNOWN` on immediate resubmission). Late results arriving via `resultOutbox` upgrade `im_sends` and `steps` to `confirmed` (`done_late`) without resending.
  - `POST /api/ext/im/reconcile` (or auto-reconcile via `im_read`): reads the real thread (`from_me` messages within window), compares normalized `text_hash` first and character similarity second: exact hash → `confirmed` (updates step + idempotency to `done` + emits `msg_out` with the same `event_id` as watch so centre dedupes); prefix-only high similarity → `needs_reconcile` + `todos` (idempotency untouched); absent (`final` or window elapsed) → `failed` and releases the failed idempotency key so an explicit retry with the same `dedupe_key` works.
- **Extension execution (`im_engine.js imSend`, `sw.js _imSendBrowserOp`)**:
  - Follows `spec.input` (`mode` = `contenteditable|input|textarea`, `send` = `enter` or `button:<selector>` / `sendButton`, `confirm.strategy` = `last_outgoing_contains|composer_cleared`, `stableMs`/`timeoutMs`). Separate `_imSendBrowserOp` path (never marked `readonly: true`, supports `input.urlAllow` allowlist).
  - Cancels cooperatively at every stage (`imOpen` includes cancel checks): before the send-action anchor (`imSendAct[job_id]` in `chrome.storage.local`) restores the previous composer value and returns `cancelled` (`before_act`) and releases idempotency; after the anchor (during bubble confirmation or result upload) returns `cancelled_after_send` with `receipt.state = unknown` and records via the result outbox (`unknown` ledger, reconcilable — never auto-retried).
  - `imOpen` switch-thread readiness hardened: checks peer header match and non-empty changed bubbles before declaring stability (avoids mistaking the empty mid-switch state for a ready thread).
  - `runtime_agent` declares `im_send` in `caps.tools` and `SPEC-004: 1` in `caps.spec_versions`. Bundled `extension/page_specs/im_send.json` ships with `min_extension: "0.37.0"` (and `im_demo.json` unchanged).
  - Input verification fix: compares composer text using the unredacted normalized input (`targetInputNorm`) so messages containing phone numbers or emails are not falsely rejected as `E_INPUT_REJECTED`, while receipt/bubble hashes stay redacted on both sides.
- **Hub UI**: dedicated IM 发送审批 card (`#im-send-card`, `#im-drafts`) on `/api/ext/hub` alongside the read-only IM summary (`#im-body`) and step ledger: lists pending drafts with reason, peer and redacted summary; buttons for approve, edit-and-send (inline textarea) and reject. Hub inline scripts verified with `node --check`.
- **Verification**:
  - New `tests/test_v037_im_send.py` (unit + real-Chrome E2E, runs in both private and open editions; CI runs `--no-browser`): U1–U45 cover schema, policy modes, parameter order, caps/stale/pause gates, limits, blacklist, grounding isolation across peers, approval/edit/reject/TTL, reconciliation truth table & idempotency transitions, CSRF; E1–E37 in real Chrome cover real sends (`enter` and `button`), policy draft→approve, phone redaction hash parity between JS and Python, F3 timeout→`unknown`→late confirmed, F1 `resultOutbox` survival across killing the service worker, killing the SW after click and reconciling via real `im_read`, before/after-act cancel, F8 extension `idem` replay, dedupe with watch `msg_out`.
  - Zero-leak audit `build.py` PASS; full regression across v0.31–v0.37 suites in both repos PASS.

## v0.36.0 — Read-only IM primitives (SPEC-003 M3): spec-driven DOM engine, watch_set subscriptions & reliable event channel

Ships milestone **M3 (read-only IM)** from `specs/SPEC-003-im-event-protocol.md` on top of the v0.35.0 reliable execution kernel and the v0.34.1 stability hardening. **No IM write operation is enabled in this release**: `im_send` is refused both centrally (`403 E_IM_SEND_DISABLED` on `/api/ext/im/invoke` and `/api/ext/jobs/submit`) and in the extension engine.

### Read-only IM primitives (`im_map`, `im_list`, `im_open`, `im_read`, `im_watch`, `im_sync`)

- **Platform-independent engine (`extension/im_engine.js`)**: runs in the page ISOLATED world and is also safe to `importScripts` in the service worker (where it exports only pure helpers `sha256Hex` / `summaryText` / `redactText` / `eventIdFor` via `self.IMShared`).
  - `im_map` — selector hit counts, frame info, virtualization flags, input element kind; **counts only, never returns message text or input values** (`E_NO_SPEC`, `E_FRAME`).
  - `im_list` — virtualized list traversal using `MessageChannel` macrotasks (not slowed down by background-tab `setTimeout` throttling), stops as soon as `search` matches a `peer_key` or name, restores `scrollTop` on exit; returns `E_LIST_STUCK` after 3 non-advancing scroll pages.
  - `im_open` — dispatches untrusted `pointer`/`mouse`/`click` events on the matching conversation item, waits `thread.stableMs` for a stable thread signature, restores the previously focused element; returns `E_PEER_NOT_FOUND` / `E_THREAD_UNSTABLE`.
  - `im_read` — normalizes bubbles into `Thread` (`messages`, `has_more`, `loaded_span`), deduplicates by `message_id` (`data-id` attr or `mh-<fnv1a64>` hash fallback so two identical text bubbles never collide), supports `limit` and `before_ts`, truncates text above 2,000 chars with `truncated:true`, never transports `raw_hint`.
  - `im_watch` — subscription managed through `POST /api/ext/im/watch` (`env` watch config + `watch_set[{op,spec,peers,kinds}]` hints delivered over `jobs/next` / `ctrl_only=1`); **occupies no per-env serial job slot**. Content script `bp-im-watch` is registered and back-injected into already-open matching tabs.
  - `im_sync` — cursor-based reconciliation pull from `GET /api/ext/im/events` stored in `chrome.storage.local.imSyncCursor`.
- **JSON specs + verified centre overrides**: `extension/page_specs/im_demo.json` (`kind: "im"`, `min_version`, `min_extension`) loads from the package; `GET/POST /api/ext/im/specs` serves canonical-JSON `spec_json` + `sha256` + HMAC `sig` envelopes. Terminals verify `sha256` in JS (`IMShared.sha256Hex`) before accepting any remote spec, cache verified specs locally, and report `spec_versions[spec_id]` through `caps.spec_versions` (merged from `imSpecVersions` in `runtime_agent.js`). Stale terminals receive **`E_SPEC_STALE`** (HTTP 409, `code: "E_SPEC_STALE"`) on both `/api/ext/im/invoke` and `/api/ext/jobs/submit` until they pull the spec and re-register (automatic via `storage.onChanged`).
- **Optional local adapters only**: pure local functions on `window.__yhIMAdapters[name]` — remote JavaScript is never downloaded or evaluated, matching the Component Flywheel rule.

### Reliable IM event channel & `im_store.db` (SPEC-003 §6–§8)

- **Extension outbox**: the ISOLATED-world observer writes events into `chrome.storage.local.imEventOutbox` (a map keyed by `event_id = sha256(env_id, peer_key, message_id, kind)`, idempotent overwrite, bounded to 5,000 newest) — events survive service-worker termination. Virtualized lists suppress false `peer_added` / `peer_removed` during scroll; first sight of a thread seeds message IDs without replaying history.
- **SW batch uploader**: triggered by `storage.onChanged` (200 ms debounce), a `im-event-flush` alarm, and a relay-loop piggyback every 3 s. Sends up to 50 events per POST to `/api/ext/im/events` with `{env_id, gen, events}`, treats a batch as delivered only when `status === 200` and `data.ok` and `Array.isArray(data.ack)` are true, re-reads storage before deleting acknowledged IDs (concurrent pushes are never clobbered), and backs off exponentially **5 s → 10 s → 20 s → 40 s → 60 s** on network/5xx errors or stale-generation rejections.
- **Centre storage (`server/im_store.py` → `im_store.db`, override path with `BP_IM_STORE_DB`)**: `events` (`event_id` PRIMARY KEY, `INSERT OR IGNORE`), `streams` (`rowid` cursor per env/spec), `peers`, `facts` (`source_event_id` mandatory), `todos`, plus `specs` and `subscriptions`. Returns `{ack, cursor}` so clients can confirm and resume with `?since=<cursor>`. Server re-applies phone/email/ID-card redaction and caps `summary` at 60 characters; message bodies and `raw_hint` are **never persisted** in `im_store.db`. Retention: events 30 days, facts 180 days.
- **Context isolation**: `GET /api/ext/im/context?env_id=&peer_key=` scopes every SQL query by `(env_id, peer_key)` and returns `conversation_id = "im:<env_id>:<peer_key>"` with that peer's fact card, events and open todos only.

### Fixed / hardened in this release

1. **Cancelled tasks and `im_watch` subscriptions no longer wait up to 20 s behind an idle long-poll** (`runtime_store.py` + `ext_api.py`): `queue_hint` / `queue_cancel` now fire control hooks that notify `JOBS.lock` waiters; `JOBS.next(..., env_id=)` returns immediately when `has_controls(env_id)` is true so `jobs/next` immediately delivers `cancels` / `watch_set`.
2. **`watch_set` and `cancels` no longer ignored on `200 OK` empty-poll bodies** (`extension/sw.js`): `jobs/next` empty responses carry `ok: false`, which makes `dashFetch`'s derived `r.ok` false; both the main `relayLoop` and `_watchCancelWhile` now read `r.data.cancels` / `r.data.watch_set` directly without gating on `r.ok`.
3. **`jobs/submit` consistency with `im_send` ban and spec gate**: `im_send` is rejected at `jobs/submit` (`403 E_IM_SEND_DISABLED`) before queueing; `spec_min_version` defaults to the centre spec's `min_version` when `spec_id` is present, and the centre attaches its authoritative `spec` JSON only for read-only `im_*` operations (`im_map/list/open/read/sync`).

### Hub & Ops Assistant page

- Hub **环境矩阵** tab adds a read-only **IM 事件流** summary table (`#im-body`, 20 latest summaries, redacted and ≤60 chars; raw message bodies never enter the Hub).
- Ops Assistant download page ships the v0.36.0 extension package (manifest version `0.36.0` verified, `im_engine.js` and `page_specs/im_demo.json` included).

### Tests & CI

- New `tests/test_v036_im.py`:
  - `--no-browser` unit suite (55 checks): spec schema validation, sha256 canonical hashing, HMAC signature fields, spec version monotonicity, watch `queue_hint` → `jobs/next` `watch_set` delivery, event ingest idempotency / ack / `INSERT OR IGNORE` / cursor pagination, redaction & length cap, batch size limit, stale generation / unknown env refusal, `im_send` blocked on both `/api/ext/im/invoke` and `/api/ext/jobs/submit`, fact context isolation, CSRF Origin guard on all IM routes, and control-hook wake latency (`queue_hint` wakes a 20 s long-poll in < 0.5 s).
  - Full real-Chrome E2E: mock IM page with a 500-conversation virtual list (reaches #480 via `im_list search`), no-`data-id` consecutive identical text bubbles get distinct `message_id`s, two-phase async thread render, V4 strict read-only invariants (`document.activeElement`, composer draft, send count, `.mine` bubble count and page POST count unchanged across all `im_*` primitives), V2 live delivery (`msg_in` and `unread`), 60 s centre outage with `Target.closeTarget` service-worker termination (outbox survives on disk, new worker's boot flush backs off, all events replay automatically after recovery with `env_total == env_distinct` exactly-once), V3 `E_SPEC_STALE` → verified `sha256` pull → automatic re-register with `spec_versions.im_demo = 2`, V6 peer fact isolation, `im_sync` cursor agreement, and Hub IM summary table.
- CI (`.github/workflows/ci.yml`): AST check includes `server/im_store.py` and runs `python tests/test_v036_im.py --no-browser`.

## v0.35.0 — Reliable Execution Kernel (SPEC-002 fault matrix F1–F8, dual-gate idempotency, persistent outbox & step ledger) + v0.34.1 stability hardening

*Ships the Reliable Execution Kernel (roadmap milestone M2; staged under working version 0.35.0 because v0.33.1/v0.34.0/v0.34.1 were used by hot-fix and control-plane releases) together with the v0.34.1 stability fixes folded in.*

### Reliable execution kernel (SPEC-002 F1–F8)
- **Durable step ledger & idempotency in `server/runtime.db`** (`steps` and `idempotency` tables alongside `envs`/`connections`/`env_events`): every job created with a dedupe/idempotency key writes a `step` row (`pending → delivered → completed/confirmed/failed/cancelled/expired`, plus `unknown`); survives process restarts (`BP_RUNTIME_DB` overrides the default path).
- **Five-tuple idempotency `(env_id, account_id, operation, peer_id, dedupe_key)`** (SPEC-002 §2):
  - Centre gate: concurrent duplicate submits get **409 `E_INFLIGHT`** with the in-flight `job_id` (exactly one job enqueued, proven by a two-thread barrier test and real-browser click counting). If the first attempt is already finished, the duplicate returns **`200 {"replayed": true, "first_result": ...}`** without touching the browser.
  - Extension second gate (`chrome.storage.local.idem`, LRU 500 entries / 7-day TTL, SHA-256 key, writes only): if a job carrying `request.idem.key` re-arrives at the service worker, `runJob` returns `{..., replayed: true, idem_key}` from cache **without calling `browserOp` a second time**.
  - Unknown guard: while a prior attempt is in `unknown` (timeout or centre restart), resubmitting the same five-tuple gets **409 `E_UNKNOWN`** — never a blind re-send. (Jobs that never left `pending` before a centre restart are marked `expired` and may be resubmitted.)
- **Timeout ≠ failure (`unknown`)**: `JOBS.wait` timeouts transition the step to `unknown` and return `error_code: "E_UNKNOWN"`, `unknown: true`, `retryable: false`, `step_status: "unknown"` and a 「结果未知，待对账」 message. `_Jobs.complete()` accepts results after `timeout` (delegates to `late()`); `/api/ext/jobs/<id>/result` reports `"late": true`.
- **Late results after centre restart (F2)**: on `ext_api` import, `recover_on_startup()` recovers the ledger — `delivered/running/cancel_requested → unknown` (`reason: centre_restart`) and `pending → expired` (idempotency row freed). Late results for recovered `unknown` steps are still accepted via `/result` even though in-memory `JOBS` is empty, landing as `confirmed` / `completed` with a `late_result` (`after_restart: true`) event; duplicate `/result` posts for already-final steps return `200 {"ok": true, "duplicate": true, "status": ...}`.
- **Extension persistent result outbox (F1)**: `runJob` results are pushed to `chrome.storage.local.resultOutbox` (max 50 entries, 7-day TTL) **before** the `/result` POST. Entries are removed only on a definitive HTTP answer (2xx or 4xx — e.g. 409 stale-connection rejection) and kept/retried on network failure (`status: 0`), `429` or `5xx`. `startRelayLoop()` and the relay loop flush the outbox automatically, so killing the MV3 service worker (`Target.closeTarget`) mid-return still ends in `confirmed` after restart — with the page side effect executed **exactly once**.
- **Cancel semantics aligned with SPEC-002 §4**:
  - Cancel after click/send before readback is reported by the extension as `{"error":"cancelled_after_send","receipt":"unknown"}` (service-worker side effect timestamp `_actTsMap` vs job start time — no page-world variable needed) and recorded on the step as **`completed` with `receipt.state = "unknown"`** (never `failed`, and the idempotency row stays `unknown` → resubmit gets `E_UNKNOWN`). Neither `_is_timeout_like` nor `_friendly_relay_error` converts `cancelled_after_send` into a retryable timeout.
  - Cancel before any side effect stays `cancelled` (a pre-dispatch cancel also wins over a later timeout/race: pending-cancelled steps and cancelled read-only tasks stay `cancelled` on late results).
  - Cancel on an already `confirmed/completed` job returns **409 `E_CANCEL_IGNORED`** and logs `cancel_ignored`; cancel while `unknown` returns **409 `E_UNKNOWN`**; cancel delivered sets `cancel_requested` and queues the control marker; if a write result then arrives with `ok:true` the step is `confirmed` and a `cancel_ignored` event is recorded.
- **Stale connection / generation result rejection (F6)**: `/result` bodies carrying `gen`/`conn` are checked by `runtime_store.check_connection()`; stale `gen` (`E_STALE_GENERATION`) or superseded/ended `conn` (`E_STALE_CONNECTION`) are rejected with **409**, move an active step to `unknown` (`reason: stale_connection_result`) and log a `stale_connection_result` event. (The extension attaches `conn`/`gen` to every result body.)
- **Lease reaping & companion terminal event bridge (F7)**:
  - Environments whose lease expires (`now - last_seen > 2 × lease_ms`, lease clamped 4–600 s) are persisted `offline` (`reason: lease_expired`) across `list_envs`/`get_env`/`env_by_client`/`resolve_target`, and their write ops are gated `409 E_ENV_STATE`. Heartbeats from a *valid* current generation revive `offline → online` (`reason: heartbeat_resumed`); **stale-generation / superseded-connection heartbeats never revive an offline environment** (they return `revoked` before touching `last_seen`).
  - Companion (`companion.mjs`) buffers `/v1/event` events into a durable on-disk outbox (`upstream-outbox.json`, max 2000), flushes in strict FIFO batches (≤100 per same-env group) to `POST /api/ext/envs/<env_id>/events`, survives companion restarts, triggers re-registration on 404 `E_ENV_UNKNOWN`, and delivers automatically on reconnect without manual intervention. `runtime_store.terminal_events` records `terminal_event` rows and brings an `offline` terminal environment back to `idle` (`reason: upstream_reconnected`). New companion endpoints: `POST /v1/upstream/config` (`setUpstream`), `POST /v1/upstream/flush`; `/v1/health` reports `upstream.{outbox, outboxFailures}`.
- **Step ledger & unknown KPI in Hub 「🖥 环境矩阵」**: new **unknown steps KPI card** and **任务步骤账本** table (`#step-body`, status / op / late-by / result / updated), backed by `GET /api/ext/steps`, `GET /api/ext/steps/<id>`, `GET /api/ext/steps/summary` (`needs_reconcile` counts `unknown` older than 24 h) and `POST /api/ext/envs/<id>/events`.

### Folded in: v0.34.1 stability & timeout-contract fixes
- No false dead-tab breaker marks from decorative `settle` / `pageFx` timeouts (`noBadMark: true`); only real `_execScript` injection timeouts and `runJob` hard timeouts mark a tab bad.
- `runJob` budgets are op-aware (`budgetMs`) and aligned with server relay caps (`batch 22–50 s`, `open|wait 28 s`, others `22 s`); extension hard-timeout errors carry `code: "job_hard_timeout"`, `timeout_scope: "job"`, `retryable: false`.
- `open` on all four branches verifies URL match (`_normUrlNoHash`) and settle readiness before reporting success (otherwise `page_load_timeout`, `url_matches_target: false`, `retryable: true`); frame/navigation/context races are wrapped as `navigation_in_progress` / `code: "frame_swapped"` with `retryable: true`.
- Timeout/error classification keeps `cancelled` non-retryable with a do-not-resend prompt; empty relay fallback is `browser_op_timeout` with `unknown: true` / `E_UNKNOWN` semantics.

### Fixed in this release (real defects found by F1–F8 tests)
- `relayLoop` tested `if (r.ok && r.data.revoked)` and `if (r.ok && ... r.data.cancels.length)` on `dashFetch` responses, but `dashFetch.ok` is `false` whenever the JSON body has `ok:false` — which is exactly what empty control polls (`{"ok":false,"empty":true,"cancels":[...]}`) and `revoked` replies carry. Result: **revoked connections never re-registered and main-poll cancel markers were silently dropped**. Fixed to inspect `r.data` and HTTP status, not `r.ok`.
- Changing `dash` / `token` / `clientId` in storage left `relayLoop` stuck in a 20-second long-poll against the old dashboard (up to 30 s). Added `_relayEpoch` + `AbortController` + `storage.onChanged` abort so a backend URL change takes effect within <1 s.
- Cancel side-effect checkpoint read `window.__yhLastActTs` which nothing wrote (and would live in MAIN world anyway) — replaced with SW-side `_actTsMap` stamped in `_act()`'s `finally` per tab.
- `JOBS.wait` overwrote `done_late` jobs back to `timeout` (`j["status"] == "done"` only) and overwrote `cancelled` pending jobs to `timeout`; both fixed.
- `JOBS.complete` delegated to `late()` internally on `timeout`, hiding `late: True` from the HTTP `/result` response; handler now detects prior `timeout`/`unknown` step state and returns `late: true`.

### Tests & CI
- New `tests/test_v035_reliability.py` (runs in CI with `--no-browser`): real subprocess hub kill & cold-restart ledger recovery (F2), concurrent duplicate submit `1×200 + 1×409 E_INFLIGHT` (F4), SPEC-002 §4 five-row cancel table (F5), stale gen/ended-conn result 409 (F6), lease expiry → offline gate → terminal event bridge → `idle` (F7 centre); real-Chrome E2E F1 (proxy cut on `/result` + `Target.closeTarget` SW kill → persistent outbox replay → `confirmed`, exactly-once click), F8 (extension `replayed:true` second gate), F4 (real browser clicked once), F5 (real click then cancel → `completed` + `receipt.state="unknown"`), F3 (timeout `unknown` → late result recorded), F6 (real extension result under stale `gen`/`conn` rejected 409).
- New `tests/companion_upstream.test.mjs` (Node, runs inside the suite when `companion/` is present): F7 outage buffering across companion restart (17 events kept across multiple retry rounds over 4.6 s), automatic ordered flush within seconds of hub recovery, 404 re-register & deliver.

## v0.34.0 — Runtime Control Plane (environment registry, generation-guarded heartbeat, centre-side gating, in-flight cancel & late results) + v0.33.1 speed & anti-stall hardening

*Ships the Runtime Control Plane (staged internally as v0.33.0) together with the v0.33.1 speed & anti-stall hot-fix line and the v0.32.1 hot-fixes — both folded in, see the end of this section.*

### Environment registry (`server/runtime_store.py` + `extension/runtime_agent.js`, SPEC-001)
- **Every browser (and every CDP terminal) is a first-class *environment*** with a stable identity: `env_id` (normalised label, e.g. `pc-a`), `client_id` (`ext-xxxxxxxx`, derived from a persisted per-install `installId` — never from the profile path), `connection_id` (new on every service-worker start) and a monotonically increasing `generation`.
- **Registration is idempotent per `connection_id`**. A new connection for the same `env_id` bumps the generation and marks the old connection `superseded`; if a `client_id` is re-bound to another environment the older one goes `offline` (`client_id_rebound`). Every transition is written to `env_events`.
- **Heartbeat rides the existing `jobs/next` long-poll** (`&gen=&conn=`), zero new polling endpoints. A poll with a stale generation / ended connection is answered with `{"revoked":true,"reason":"E_STALE_GENERATION"|"E_STALE_CONNECTION"}` and the extension re-registers itself. Legacy clients that never registered (no `gen`/`conn`) keep the exact 0.32 behaviour.
- **Capability handshake**: `caps` carries `protocol_version: 3`, the extension's tool list (`open/click/type/key/extract/...`), `spec_versions` (`SPEC-001/002`), `background_capture`, `persistent_outbox` and `transports`. **Open-source edition defaults `envRegistry: true`, `envMode: "focus"`**; it uses the already-configured backend (`dash`), so a personal local setup needs zero extra configuration.
- **Centre-side gate before dispatch** (`POST /api/ext/jobs/submit`): `target {env_id | client_id | tags}` resolves exactly one environment (ambiguous tag sets → `400 E_TARGET_AMBIGUOUS`), then `gate()` checks caps (`E_CAP_MISSING`, `E_SPEC_STALE`) and state (`E_ENV_STATE`): paused / human-taken-over / cooling-down / offline environments reject **write** operations with **409** while read-only ops (`snapshot`, `extract`, `tabs`, …) still pass. Submitting by bare `client_id` hits the same gate.
- **Environment actions**: `pause_ai`, `resume_ai`, `handover`, `handback`, `cooldown {seconds}`, `clear_cooldown`, `sync_bundle` → `POST /api/ext/envs/<id>/action`; `GET /api/ext/envs`, `/api/ext/envs/<id>`, `/api/ext/envs/events?limit=`, `/api/ext/envs/caps`.
- **Background mode (no focus stealing)**: Options → 「环境注册」 → *background* (`envMode`). In that mode every path that used to bring a tab to the front — `open` (reuse, update, create), `followTab`, `vision`, `regionPick`, `record` — is gated by `_mayBringToFront(reason)`; only genuine operator gestures (`reason === "operator"`) still focus. The mode is re-read on every `browserOp` and on `chrome.storage.onChanged`, so switching takes effect on the next action. The open-source extension registers itself on startup via the relay loop (`RuntimeAgent.ensure()`), no UI step required.
- **Hub tab 「🖥 环境矩阵」** at `/api/ext/hub`: KPI cards (total / online / human / cooldown / background), multi-select environment table, action dropdown (pause / resume / cooldown / clear cooldown / sync bundle), live event feed, 10 s auto-refresh.
- **CDP terminals (fleet companion) register through the same API** with `transports: ["cdp-terminal"]`, `mode: "background"`, `background_capture: true` — so scripted terminals and operator browsers appear in one matrix and obey the same gate.

### Job lifecycle: cancel, late results, idempotency (`_Jobs` in `server/ext_api.py`, SPEC-002)
- **Cancel**: `POST /api/ext/jobs/<id>/cancel`. *Pending* jobs are voided immediately; *delivered* jobs get `cancel_requested: true` and the centre queues a control marker that is delivered on the environment's next poll (`cancels: [{id}]`).
- **In-flight cancel really interrupts running work**: while a job executes, the relay loop no longer blocks the only long-poll — it runs a parallel `jobs/next?wait=0&ctrl_only=1` control poll every 400 ms (the server answers it **without** dequeuing jobs, so new jobs are never swallowed), and `runJob` races the operation against a 150 ms cancel watcher. A 12-second `wait` is cancelled and reported as `{"ok":false,"cancelled":true}` within ~0.5 s.
- **Late results**: a result arriving after the centre's `job_timeout` is still recorded (`done_late`), unless the job was cancelled → `cancelled` (a cancel never revives).
- **Idempotency key**: `jobs/submit {dedupe: "<key>"}` returns the same job for the same key, so retries after a client timeout do not double-send.

### Fixed in this release
- `runtime_store.register` wrote no `connections` row on first insert, so re-registering the same connection bumped the generation (fixed).
- `POST /api/ext/envs/<id>/action` crashed the handler (`too many values to unpack`) because `env_action` returns a bare dict on success (fixed).
- `jobs/submit` by bare `client_id` bypassed the pause/cooldown gate (fixed).
- Background mode was only read at service-worker start, so toggling it in Options did not apply to the next `open` (fixed).
- The cancel watcher mis-read the control poll as failed because `dashFetch.ok` was `false` for the (normal) `{"ok":false,"empty":true}` control body (fixed).
- `test_v031` 1b asserted the *extra* Stealth domain before the asynchronous `storage.onChanged → updateContentScripts` re-sync had landed (test now polls ≤5 s for the domain to appear; intent unchanged).

### v0.32.1 hot-fixes (folded in)
- Slider/captcha detector no longer flags ordinary search/filter/login dialogs as a verification challenge (requires a slider-specific role/class/handle), avoiding false human-handoff stops.
- Page settle: `net_idle_ms: 0` (or `network_idle: false`) disables network-idle waiting; `interactive: true` accepts `document.readyState === "interactive"`; MutationObserver ignores the extension's own overlay/marks DOM; DOM signature is a stable FNV-1a hash over the whole text instead of a length/prefix heuristic.
- Side-panel handoff: the resume message carries the handoff tab id and the verified URL so the model continues on the right tab.
- Client-side hard timeout for `runJob` so a hung `executeScript` can never block the relay queue (final budgets in the v0.33.1 section below).

### v0.33.1 hot-fixes — speed & anti-stall (folded in)
- **Speed discipline in the model prompts** (zh + en, rules 10/13): no routine `browser_wait` after actions that already settle and verify; batch 2–6 predictable steps into one `browser_do`; reuse the current `tab_id` via in-place `goto`; ordinary pop-overs (search drop-downs, command palettes) are **not** captcha challenges — dismiss with Escape and continue; after any timeout never re-send the same click/type/key blindly (check `browser_tabs` + `browser_snapshot(tab_id=…)` first).
- **Dead-tab breaker (client)**: a tab whose `executeScript` channel hangs is marked bad for a short window (`_tabBadUntil`); `_pageCall` short-circuits subsequent page ops with `tab_unresponsive` / `timeout_scope: "tab_breaker"` instead of piling up 4.5 s injection timeouts. `open` on that tab clears the breaker. Injection budget tightened to 4.5 s.
- **Faster settle, same safety**: adaptive re-probe 220 ms (was 450 ms); click / key / type settle budgets 350 / 260 / 240 ms (clamped 60–1500 ms); batch sub-steps get their own `_subB` timeout and report `step_timeout`.
- **Snapshot guard**: an empty page response is reported as `snapshot_page_not_ready` (never as a successful empty snapshot). Takeover FX runs fully async in all phases (800 ms).
- **Relay loop never dies silently**: `startRelayLoop()` guard (single instance, restart 2 s after a crash, `finally` clears the flag); the normal empty heartbeat `{"ok":false,"empty":true}` is no longer counted as a relay failure.
- **Client hard timeout budgets** (`runJob`): single op 16 s, batch 18–48 s (4.5 s × steps), other kinds 30 s; a timed-out tab is marked bad so the next action does not repeat the dead path.
- **Server relay timeouts** (`_run_relay`): `job_timeout` default 30 s, per-op caps — ordinary 22 s, `open`/`wait` 25 s, batch 12–42 s — so a stalled extension no longer pins a conversation for 150 s × 2.
- **Clearer failure wording** (`_friendly_relay_error`): condition timeout ≠ dead tab ≠ relay timeout; `tab_breaker` / `sub_step` scopes are transient; `message` is rewritten while the raw `error` is preserved for the model.
- **Conversation pruning** `_conv_prune_step(keep=8, batch=8)`: tool results are folded in bounded chunks so long sessions shrink without truncating the newest steps.
- **Tool schema polish**: `browser_open timeout_ms` clamped 1000–20000; `browser_click wait_ms` default 500, `browser_key wait_ms` 300/260 documented.

### Tests & CI
- `tests/test_v033_runtime.py`: unit contracts (register idempotency & generation bump, revoked heartbeat, gate matrix, `resolve_target`, job cancel / late / dedupe, HTTP routes incl. Origin 403, submit gate, cancel marker delivery, stale-generation revoked, companion-style registration) plus a **real 2-Chrome E2E** (two environments register from one centre → background mode keeps the operator's tab in front → `pause_ai` rejects writes with 409 while read-only passes → an in-flight job is cancelled and reported `cancelled` → stale generation is revoked and re-register bumps → Hub renders the environment matrix with parseable inline JS).
- CI runs `python tests/test_v033_runtime.py --no-browser`; `server/runtime_store.py` is AST-checked like the other modules.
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
