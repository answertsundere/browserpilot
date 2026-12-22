<div align="center">

# BrowserPilot

**An Open-Source, General-Purpose AI Browser Copilot with a Flagship Dual-Theme UI**

*Visual takeover · Camera Follow & smart tab reuse · Real-time streaming thinking · Zero-request API Sense · Artifacts Studio (annotated straight-line charts, Excel, HTML reports) · Hub Studio operations console · 3-tier safety guardrails · Workflow recording*

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Manifest V3](https://img.shields.io/badge/Chrome%20%2F%20Edge-MV3%20116%2B-0d9488.svg)](extension/manifest.json)
[![Python 3.9+](https://img.shields.io/badge/Backend-Zero--Dep%20Python%203.9%2B-3776ab.svg)](server/standalone.py)
[![BYOM](https://img.shields.io/badge/Models-OpenAI%20%7C%20Ollama%20%7C%20vLLM%20%7C%20DeepSeek-c96442.svg)](#quick-start)

[English](README.md) · [简体中文](README_ZH.md)

<br/>

<img src="docs/screenshots/01-hero-takeover.png" alt="BrowserPilot Visual Takeover with Dynamic Island & Vector Cursor" width="92%" />

<sub><em>Live takeover overlay: whole-viewport breathing aura, crisp pure-vector SVG cursor, HUD target lock, and hover-interactive Stop Dynamic Island.</em></sub>

</div>

---

## Why BrowserPilot?

Most browser agents are either blind DOM scrapers or heavy headless scripts that lose your logged-in sessions. **BrowserPilot** lives directly inside **your real Chrome / Edge side panel** — keeping your existing cookies, showing every click visually, streaming its chain-of-thought live, and putting **zero-dependency self-hosting** and **strict local privacy** first.

### Dual-Theme Flagship UI (Claude Warm Editorial & Apple Crisp)

<table>
  <tr>
    <th width="50%">Claude Warm Editorial (Light)</th>
    <th width="50%">Apple Crisp (Dark)</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/02-claude-light.png" alt="Claude Warm Editorial Light Theme" width="320" /></td>
    <td align="center"><img src="docs/screenshots/03-apple-dark.png" alt="Apple Crisp Dark Theme" width="320" /></td>
  </tr>
</table>

---

## Core Features

<table>
  <tr>
    <th width="50%">Streaming Thinking + Live Data Ledger</th>
    <th width="50%">3-Tier Safety Guardrails &amp; L2 Confirm</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/04-streaming-think-ledger.png" alt="Streaming Thinking and Live Data Ledger" width="320" /></td>
    <td align="center"><img src="docs/screenshots/05-safety-confirm.png" alt="Safety Guardrails and Confirmation Card" width="320" /></td>
  </tr>
  <tr>
    <td>
      <ul>
        <li>Streams <code>think_delta</code> reasoning live &amp; auto-collapses when execution begins</li>
        <li>Editorial Markdown tables with one-click <b>Copy</b> &amp; <b>CSV Export</b></li>
        <li>Real-time <b>Live Ledger</b> with <b>Resume from Checkpoint</b> across restarts</li>
      </ul>
    </td>
    <td>
      <ul>
        <li>Switch instantly between <b>Auto</b>, <b>Confirm</b>, and <b>Read-Only</b> modes</li>
        <li>Enforced <b>server-side</b> — plus per-domain <b>Read-Only Locks</b></li>
        <li>Automatic protection against payment, OTP, and CAPTCHA submission</li>
      </ul>
    </td>
  </tr>
</table>

<table>
  <tr>
    <th width="34%">Record Mode &amp; Workflows</th>
    <th width="33%">Artifacts Studio (Charts / Excel / HTML)</th>
    <th width="33%">Settings &amp; Local Vault</th>
  </tr>
  <tr>
    <td align="center"><img src="docs/screenshots/06-workflow-record.png" alt="Workflow Cards and Record Mode Drawer" width="240" /></td>
    <td align="center"><img src="docs/screenshots/08-artifacts-studio.png" alt="Artifacts Studio: Straight-line Charts, Excel Exports, HTML Reports" width="240" /></td>
    <td align="center"><img src="docs/screenshots/07-options-vault.png" alt="Two-Column Settings and Local Account Vault" width="320" /></td>
  </tr>
  <tr>
    <td>Passively record clicks, inputs, and navigations across pages (passwords strictly masked as <code>{{密码}}</code>). Reuse workflows with inline <code>{{variable}}</code> forms.</td>
    <td>Generate <b>straight-line SVG charts</b> (<code>line</code>/<code>bar</code>/<code>area</code>/<code>pie</code>/<code>donut</code>), styled <b><code>.xlsx</code> + BOM CSV</b> workbooks, and sandboxed <b>HTML reports</b> with one-click download.</td>
    <td>Two-column settings panel synced in real time with the side panel: Claude/Apple themes, auto/light/dark scheme, read-only domain locks, and local-only account vault.</td>
  </tr>
</table>

### Built-In Capabilities

- **Smart Tab Reuse & Camera Follow Mode**: Reuses existing same-host tabs instead of spawning clutter, with a live clickable `AI: <tab>` focus chip and compact Camera Follow toggle in the side panel header.
- **Always-On Multi-Turn Context & Autonomous Fallback**: Carries recent conversation turns across requests and server restarts (`history_turns`), and falls back autonomously across extraction strategies without stalling to ask users to pick workarounds.
- **Zero-Request API Sense (`api_sense.js`)**: Passively intercepts XHR/Fetch JSON/JSONP responses on any site (`MAIN` world, `document_start`) with automatic recursive redaction of `password`, `token`, `cookie`, `session`, cards, and phone numbers.
- **Universal Deep Extraction (`browser_extract`)**: Extracts separated-header SPA tables, KPI cards, interactive `option_groups` (SKU/variant/tab selectors with live coordinates & selected state), `price_hints` (live vs strikethrough), and pagination metadata.
- **Set-of-Mark Visual Grounding (`browser_vision`)**: Annotates interactive elements with numbered bounding boxes and feeds screenshots directly to multimodal VLMs.
- **Multi-Session Persistence**: IndexedDB session history drawer (up to 60 conversations with full ledger snapshots).
- **Annotated Straight-Line Charts & Artifacts Studio (`create_artifact`)**: Zero-dependency server module generating **strictly straight-line SVG charts** (no spline smoothing) with bold color-matched point labels, collision-free multi-series vertical stacking, viewport-clamped peak callout badges, dashed reference series, and summary footers — plus styled `.xlsx` workbooks (`openpyxl` with stdlib OOXML fallback + UTF-8 BOM CSV) and sandboxed HTML reports.
- **Operations Hub Console (`/api/ext/hub`)**: Built-in zero-dependency web console (`http://127.0.0.1:8765/api/ext/hub`) featuring a Live Activity Feed, Slide-Over Step Replay Drawer, Clustered Issue Diagnostics with batch resolve, Member Aliases, and one-click UTF-8 BOM CSV export.
- **17 Clean Tools**: 16 `browser_*` tools (`open`, `tabs`, `snapshot`, `click`, `type`, `key`, `eval`, `wait`, `scroll`, `close`, `do`, `patch`, `save_accounts`, `login`, `extract`, `vision`) + `create_artifact`.

---

## Architecture

```mermaid
flowchart LR
    U["User / Side Panel<br/>(Claude & Apple Themes)"] -->|SSE Chat + Safety Mode| S["standalone.py<br/>(Zero-Dep Python 3.9+)"]
    S -->|OpenAI / Ollama / vLLM| M["Any LLM / VLM<br/>(think_delta + tool_calls)"]
    S -->|Job Queue + Relay| SW["MV3 Service Worker<br/>(sw.js)"]
    SW -->|DOM + Vision + Recorder| P["Active Web Page<br/>(Shadow DOM Takeover FX)"]
    AS["api_sense.js<br/>(Passive JSON Redaction)"] -.->|Zero Extra Requests| P
```

---

## Quick Start

### 1. Start the standalone server (zero third-party dependencies)

```bash
# Option A: Local Ollama
python server/standalone.py --ai-url http://127.0.0.1:11434 --protocol ollama --model qwen2.5:14b

# Option B: Any OpenAI-compatible API (OpenAI, DeepSeek, vLLM, LM Studio, etc.)
python server/standalone.py --ai-url https://api.openai.com --api-key sk-YOUR_KEY --model gpt-4o
```

Server listens on `http://127.0.0.1:8765` by default. Copy `.env.example` to customize defaults.

### 2. Load the Chrome / Edge Extension

1. Navigate to `chrome://extensions` (or `edge://extensions`).
2. Enable **Developer mode**.
3. Click **Load unpacked** and select the `extension/` folder (or run `python build.py` to generate a zip).
4. Click the **BrowserPilot** toolbar icon to open the side panel.

---

## Verified Stress-Test Results

Tested end-to-end with real Chrome + real `qwen4-35b-a3b` (OpenAI-compatible streaming + native thinking + VLM):

| Scenario | Result | Key Metrics |
|---|---|---|
| **A. Stacked Modals + 6 Interactive SKUs + API Sense** | **PASS** | `6/6` exact live & strikethrough prices extracted, `16` live `think_delta` chunks (first token `0.5s`), secret token redacted (`no_secret_leak=true`) |
| **B. Read-Only Safety Guardrail Live Enforcement** | **PASS** | Blocked dangerous `#danger-btn` click in `2.69s`, server-side click count strictly **`0`**, `blocked_event_seen=true` |
| **C. Set-of-Mark `browser_vision` Annotation** | **PASS** | Returned numbered bounding marks + base64 JPEG screenshot cleanly |
| **D. Self-Contained Suite & Zero-Leak Audit** | **PASS** | 100% pass across AST/JS checks, unit contracts, Chrome E2E, API Sense redaction, and password-masked recording |

Run the test suite yourself:

```bash
python tests/test_suite.py
python build.py
```

---

## Privacy & Security

- **Local-First Account Vault**: Site credentials live strictly in `chrome.storage.local` — never sent to snapshots, traces, or server logs.
- **Automatic Outbound Redaction**: API Sense and server-side `redact()` strip passwords, tokens, cookies, emails, phone numbers, and card numbers before entering model context.
- **Password-Masked Recording**: Record Mode never reads plaintext values from `type="password"` or credential-named fields.
- **Human-in-the-Loop Risk Handoff**: Automatically stops and hands off CAPTCHAs, SMS codes, and QR logins to the user.

---

## Contributing & License

PRs and feature proposals are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
Released under the [MIT License](LICENSE).
