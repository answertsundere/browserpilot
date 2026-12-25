// AI Browser Copilot —— MV3 Service Worker (Enterprise & Open Edition shared core)
// Responsibilities: backend HTTP proxy, browser automation relay, takeover overlay, recorder, job polling.
"use strict";
importScripts("runtime_config.js");
try { importScripts("cdp_input.js", "net_guard.js", "component_flywheel.js", "runtime_agent.js"); } catch (_) {}
try { importScripts("im_engine.js"); } catch (_) {}   // v0.36.0 SPEC-003 只读 IM 引擎（SW 侧只用 IMShared.sha256Hex；页面侧由 _imBrowserOp 注入）
const RUNTIME_CFG = self.__RUNTIME_CFG || { edition: "open", brandName: "ReplayPilot", defaultDash: "http://127.0.0.1:18765", enableFleet: false, extraScripts: [], aiGroupTitle: "ReplayPilot", pageSpecs: ["baidu_search.json"] };
if (Array.isArray(RUNTIME_CFG.extraScripts)) {
  for (const _sc of RUNTIME_CFG.extraScripts) {
    try { importScripts(_sc); } catch (_) {}
  }
}

const DEF_CFG = { dash: RUNTIME_CFG.defaultDash || "http://127.0.0.1:18765", token: "", clientId: "" };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function _withTimeout(promise, ms, code) {
  let t = null;
  const c = code || "op_timeout";
  return Promise.race([
    Promise.resolve(promise),
    new Promise((_, rej) => { t = setTimeout(() => { const e = new Error(c); e.code = c; rej(e); }, Math.max(100, Number(ms) || 8000)); })
  ]).finally(() => { if (t) clearTimeout(t); });
}
async function waitComplete(tabId, ms) {
  const t0 = Date.now();
  const budget = Math.max(500, Number(ms) || 9000);
  while (Date.now() - t0 < budget) {
    try { const t = await chrome.tabs.get(tabId); if (t.status === "complete") return true; } catch (_) { return false; }
    await sleep(100);
  }
  return false;
}

async function cfg() { return await chrome.storage.local.get(DEF_CFG); }
let _clientIdCache = "";
let _clientIdPromise = null;
async function clientId() {
  // v0.30.0：chrome.storage.local 读写串行化 + 二次回读确认，杜绝 SW 冷启动与侧栏同时生成两个 clientId 后互相覆盖/串号。
  if (_clientIdCache) return _clientIdCache;
  if (!_clientIdPromise) {
    _clientIdPromise = (async () => {
      const s = await chrome.storage.local.get({ clientId: "" });
      let cid = String(s.clientId || "");
      if (!cid) {
        cid = "ext-" + Math.random().toString(36).slice(2, 10);
        await chrome.storage.local.set({ clientId: cid });
      }
      const back = await chrome.storage.local.get({ clientId: "" });
      if (back.clientId && back.clientId !== cid) {
        // 另一上下文已先写入 → 以后写入者为准，本上下文切换并同步给侧栏
        cid = String(back.clientId);
      } else if (back.clientId === cid) {
        cid = String(back.clientId);
      } else {
        await chrome.storage.local.set({ clientId: cid });
      }
      _clientIdCache = cid;
      try { chrome.storage.onChanged.addListener((ch, area) => { if (area === "local" && ch.clientId && ch.clientId.newValue) _clientIdCache = String(ch.clientId.newValue); }); } catch (_) {}
      return cid;
    })().finally(() => { _clientIdPromise = null; });
  }
  return _clientIdPromise;
}

// ---------------------------------------------------------------- 看板请求
async function dashFetch(path, opts = {}) {
  const c = await cfg();
  const url = c.dash.replace(/\/$/, "") + path;
  const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
  if (c.token) headers["Authorization"] = "Bearer " + c.token;
  const t0 = Date.now();
  try {
    const body = opts.body == null ? undefined : (typeof opts.body === "string" || opts.raw ? opts.body : JSON.stringify(opts.body));
    const _sig = opts.signal || AbortSignal.timeout(Number(opts.timeoutMs || (opts.raw ? 60000 : 20000)));
    const res = await fetch(url, { method: opts.method || "GET", headers: opts.raw ? { Accept: "application/zip" } : headers, body, signal: _sig });
    if (opts.raw) {
      const ab = await res.arrayBuffer();
      return { ok: res.ok, status: res.status, buf: ab, ms: Date.now() - t0, url, ctype: res.headers.get("content-type") };
    }
    const text = await res.text();
    let data = null; try { data = JSON.parse(text); } catch (_) { /* non-json */ }
    return { ok: res.ok && !!data && data.ok !== false, status: res.status, text, data, ms: Date.now() - t0, url };
  } catch (e) {
    return { ok: false, status: 0, error: "看板连接失败：" + (e && e.message || e) + "（" + url + "）", ms: Date.now() - t0, url };
  }
}


// ---------------------------------------------------------------- 网页工作室（v0.39.0）
const STUDIO_PAGE_FILE = "artifact_studio_page.js";
function _isArtifactStudioUrl(u) {
  const s = String(u || "");
  if (!/^https?:\/\/[^/]+\/api\/ext\/artifact(?:\?|$)/.test(s)) return false;
  if (/[?&]download=1(?:&|$)/.test(s)) return false;
  return /[?&]id=[a-f0-9]{16}(?:&|$)/.test(s);
}
async function studioInjectTab(tabId, allFrames) {
  const tid = Number(tabId);
  if (!tid) return { ok: false, error: "no_tabId" };
  try {
    if (allFrames) {
      let frameIds = [];
      if (chrome.webNavigation && chrome.webNavigation.getAllFrames) {
        const frames = await chrome.webNavigation.getAllFrames({ tabId: tid });
        frameIds = (frames || []).filter((f) => f.frameId !== 0 && _isArtifactStudioUrl(f.url)).map((f) => f.frameId);
      }
      if (!frameIds.length) return { ok: false, error: "no_matching_subframes", code: "no_subframes" };
      await _execScript({ target: { tabId: tid, frameIds }, world: "ISOLATED", files: [STUDIO_PAGE_FILE] }, 18000, "studio_inject_timeout", true);
      return { ok: true, tabId: tid, frameIds };
    }
    await _execScript({
      target: { tabId: tid },
      world: "ISOLATED",
      files: [STUDIO_PAGE_FILE],
    }, 18000, "studio_inject_timeout", true);
    return { ok: true, tabId: tid };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e), code: (e && e.code) || "inject_error" };
  }
}
async function studioOpenPage(msg, sender) {
  const c = await cfg();
  const dash = String(c.dash || DEF_CFG.dash || "http://127.0.0.1:8765").replace(/\/$/, "");
  let aid = String(msg.artifactId || "").trim().toLowerCase();
  let baseUrl = String(msg.url || "").trim();
  if (!aid && baseUrl) {
    try { aid = String(new URL(baseUrl).searchParams.get("id") || "").toLowerCase(); } catch (_) {}
  }
  if (!baseUrl && aid) baseUrl = dash + "/api/ext/artifact?id=" + encodeURIComponent(aid);
  if (!baseUrl) return { ok: false, error: "studioOpen 缺少 url 或 artifactId" };
  try {
    const u = new URL(baseUrl);
    if (!u.searchParams.get("studio")) u.searchParams.set("studio", "1");
    if (msg.branch) u.searchParams.set("branch", String(msg.branch));
    if (msg.extraQuery) {
      const eq = String(msg.extraQuery).replace(/^\?/, "").split("&");
      for (const kv of eq) {
        const idx = kv.indexOf("=");
        if (idx > 0) u.searchParams.set(decodeURIComponent(kv.slice(0, idx)), decodeURIComponent(kv.slice(idx + 1)));
      }
    }
    baseUrl = u.toString();
  } catch (_) {}
  const focus = msg.focus !== false;
  const wantBranch = msg.branch ? String(msg.branch) : "";
  let existing = null;
  try {
    const tabs = await chrome.tabs.query({ url: ["http://*/api/ext/artifact*", "https://*/api/ext/artifact*"] });
    for (const t of tabs) {
      const s = String(t.url || "");
      if (!s.includes("id=" + aid) || /[?&]download=1/.test(s)) continue;
      const hasBranch = /[?&]branch=/.test(s);
      if (wantBranch) {
        if (s.includes("branch=" + wantBranch)) { existing = t; break; }
        if (!existing) existing = t;
      } else if (!hasBranch || !existing) {
        existing = t;
        if (!hasBranch) break;
      }
    }
  } catch (_) {}
  let tabId = 0;
  let reused = false;
  if (existing && existing.id) {
    tabId = existing.id;
    reused = true;
    const curUrl = String(existing.url || "");
    const needNav = curUrl.indexOf("studio=1") < 0 || (wantBranch && curUrl.indexOf("branch=" + wantBranch) < 0);
    try {
      if (needNav) await chrome.tabs.update(tabId, { url: baseUrl, active: focus });
      else if (focus) await chrome.tabs.update(tabId, { active: true });
    } catch (_) {}
    if (focus && _mayBringToFront("operator")) { try { await focusTabNow(tabId, true); } catch (_) {} }
  } else {
    const t = await chrome.tabs.create({ url: baseUrl, active: focus });
    tabId = t && t.id ? t.id : 0;
    if (focus && tabId && _mayBringToFront("operator")) { try { await focusTabNow(tabId, true); } catch (_) {} }
  }
  if (!tabId) return { ok: false, error: "无法打开工作室标签页" };
  try { await waitComplete(tabId, 15000); } catch (_) {}
  let inj = await studioInjectTab(tabId, false);
  if (!inj.ok && !reused) {
    await new Promise((r) => setTimeout(r, 800));
    inj = await studioInjectTab(tabId, false);
  }
  return { ok: true, tabId, reused, injected: !!inj.ok, inject_error: inj.ok ? "" : inj.error, url: baseUrl };
}

// Optional enterprise domain bridges are loaded via RUNTIME_CFG.extraScripts.

// ---------------------------------------------------------------- 浏览器接管
// 页面原语在 page_ops.js；操作名由 inject() 路由，MV3 Service Worker 不执行 eval。
function pageFn(name) { return name; }

// Agentic Browser Takeover：只读目标坐标，视觉覆层放在独立 Shadow DOM。
// 不派发真实输入、不修改页面业务样式，也不参与 snapshot 的可点击元素枚举。
function agentTakeoverFx(a) {
  a = a || {};
  // 0.23.0 纯矢量高 DPI 虚拟光标 + 可交互灵动岛 + HUD 目标锁定（零栅格模糊，宿主 pointer-events: none）
  const HOST = "__yh-agent-takeover__";
  let host = document.getElementById(HOST);
  if (!host) {
    host = document.createElement("div"); host.id = HOST; host.setAttribute("aria-hidden", "true");
    host.style.cssText = "position:fixed;inset:0;z-index:2147483646;pointer-events:none;display:block;";
    document.documentElement.appendChild(host);
    const root = host.attachShadow({ mode: "open" });
    root.innerHTML = `<style>
      :host{all:initial}.aura,.cursor,.target,.ripple{position:fixed;pointer-events:none;box-sizing:border-box}
      /* 0.23.1 全程呼吸接管光晕（Apple Intelligence 启发式）：整页轻染氛围色 + 鲜明边缘流光呼吸，穿透半透明弹窗蒙层也清晰可见 */
      .aura{inset:0;opacity:0;overflow:hidden;transition:opacity .35s ease,background .35s ease,box-shadow .35s ease;background:
        radial-gradient(110% 90% at 50% 50%,rgba(20,184,166,.04) 44%,rgba(45,212,191,.16) 80%,rgba(16,185,129,.34) 100%),
        linear-gradient(rgba(20,184,166,.06),rgba(20,184,166,.06));
        box-shadow:inset 0 0 0 3px rgba(45,212,191,.78),inset 0 0 42px 8px rgba(20,184,166,.34),inset 0 0 110px 12px rgba(56,189,248,.18)}
      .aura::before{content:"";position:absolute;inset:0;pointer-events:none;opacity:.85;background:
        linear-gradient(125deg,rgba(45,212,191,.22) 0%,transparent 28%,transparent 72%,rgba(56,189,248,.24) 100%);
        background-size:220% 220%;animation:yhSweep 4.8s ease-in-out infinite alternate}
      .aura.on{opacity:1;animation:yhAura 2.6s ease-in-out infinite}
      .aura.think{background:
        radial-gradient(110% 90% at 50% 50%,rgba(99,102,241,.05) 44%,rgba(99,102,241,.18) 80%,rgba(56,189,248,.34) 100%),
        linear-gradient(rgba(99,102,241,.07),rgba(99,102,241,.07));
        box-shadow:inset 0 0 0 3px rgba(129,140,248,.82),inset 0 0 46px 8px rgba(99,102,241,.36),inset 0 0 115px 14px rgba(56,189,248,.22)}
      .aura.think::before{background:
        linear-gradient(125deg,rgba(129,140,248,.28) 0%,transparent 28%,transparent 72%,rgba(34,211,238,.26) 100%);
        background-size:220% 220%;animation:yhSweep 3.8s ease-in-out infinite alternate}
      .aura.confirm{background:
        radial-gradient(110% 90% at 50% 50%,rgba(245,158,11,.05) 44%,rgba(245,158,11,.19) 80%,rgba(217,119,6,.36) 100%),
        linear-gradient(rgba(245,158,11,.08),rgba(245,158,11,.08));
        box-shadow:inset 0 0 0 3.5px rgba(251,191,36,.88),inset 0 0 48px 10px rgba(245,158,11,.36),inset 0 0 110px 14px rgba(217,119,6,.20)}
      .aura.confirm::before{background:
        linear-gradient(125deg,rgba(251,191,36,.26) 0%,transparent 28%,transparent 72%,rgba(249,115,22,.22) 100%);
        background-size:220% 220%;animation:yhSweep 2.4s ease-in-out infinite alternate}
      .aura.confirm.on{animation-duration:1.6s}
      .aura.done{opacity:0;animation:none}.aura.done::before{animation:none}
      .aura.error{background:radial-gradient(115% 95% at 50% 50%,rgba(239,68,68,.04) 48%,rgba(239,68,68,.20) 100%);box-shadow:inset 0 0 0 3px rgba(239,68,68,.78),inset 0 0 42px 8px rgba(239,68,68,.30)}
      /* 顶部可交互灵动岛（保持 top:0 / rgb(11,11,12) / confirm rgb(26,18,8) / idle 34px 契约） */
      .notch{position:fixed;top:0;left:50%;translate:-50% 0;height:34px;min-width:206px;max-width:min(420px,calc(100% - 96px));padding:0 12px 0 7px;display:flex;align-items:center;gap:8px;background:#0b0b0c;color:#fff;border-radius:0 0 15px 15px;box-shadow:0 1px 0 rgba(255,255,255,.10) inset,0 8px 24px rgba(0,0,0,.30),0 0 0 1px rgba(255,255,255,.06);font:400 12px/16px -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased;user-select:none;white-space:nowrap;opacity:0;transition:opacity .2s ease,translate .26s cubic-bezier(.22,1,.36,1),background-color .2s,padding .2s ease;pointer-events:auto;z-index:2;overflow:visible}
      .notch.on{opacity:1;translate:-50% 0}.notch:not(.on){translate:-50% -6px;pointer-events:none}
      .ear{position:absolute;top:0;width:14px;height:14px;pointer-events:none}.ear.l{right:calc(100% - 1px);background:radial-gradient(circle 13px at 0 100%,transparent 12.5px,#0b0b0c 13px)}.ear.r{left:calc(100% - 1px);background:radial-gradient(circle 13px at 100% 100%,transparent 12.5px,#0b0b0c 13px)}
      /* 液态光球徽标 */
      .avatar{position:relative;width:22px;height:22px;border-radius:50%;flex:none;display:grid;place-items:center;background:linear-gradient(135deg,#2dd4bf 0%,#0ea5e9 52%,#0f766e 100%);color:#fff;box-shadow:0 0 0 1px rgba(255,255,255,.32),0 0 10px rgba(45,212,191,.36);transition:background .25s,box-shadow .25s}
      .avatar svg{width:12px;height:12px;display:block}
      .notch.work .avatar,.notch.think .avatar{animation:yhOrb 2.4s ease-in-out infinite}
      .ncopy{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;display:flex;align-items:baseline;gap:6px}
      .nname{flex:none;font-weight:600;max-width:96px;overflow:hidden;text-overflow:ellipsis;letter-spacing:-.01em}
      .nact{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;color:rgba(255,255,255,.76);transition:opacity .16s}
      /* 底部极细流光进度线 */
      .nbar{position:absolute;left:14px;right:14px;bottom:0;height:1.5px;border-radius:99px;opacity:0;overflow:hidden;pointer-events:none;transition:opacity .2s}
      .notch.work .nbar,.notch.think .nbar{opacity:1}
      .nbar::after{content:"";position:absolute;inset:0;background:linear-gradient(90deg,transparent,rgba(94,234,212,.95),rgba(56,189,248,.95),transparent);background-size:200% 100%;animation:yhBeam 1.9s linear infinite}
      .notch.think .nbar::after{background:linear-gradient(90deg,transparent,rgba(129,140,248,.95),rgba(56,189,248,.95),transparent);background-size:200% 100%}
      /* 悬停展开的页内急停按钮 */
      .nstop{display:inline-flex;align-items:center;justify-content:center;gap:4px;height:22px;max-width:0;padding:0;opacity:0;overflow:hidden;border:0;border-radius:999px;background:rgba(239,68,68,.20);color:#fca5a5;font:600 11px/1 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;cursor:pointer;flex:none;transition:max-width .2s cubic-bezier(.22,1,.36,1),opacity .16s,padding .2s,background .15s}
      .nstop::before{content:"";width:6px;height:6px;border-radius:1.5px;background:currentColor;flex:none}
      .notch.work:hover .nstop,.notch.think:hover .nstop,.notch.confirm:hover .nstop,.nstop:focus-visible{max-width:64px;padding:0 9px;opacity:1}
      .nstop:hover{background:rgba(239,68,68,.36);color:#fff}
      .notch.idle .nstop,.notch.done .nstop,.notch.error .nstop{display:none}
      .notch.work .nact{background:linear-gradient(100deg,rgba(255,255,255,.76) 0%,rgba(255,255,255,.76) 38%,#5eead4 48%,#bae6fd 52%,rgba(255,255,255,.76) 62%,rgba(255,255,255,.76) 100%) 0 0/300% 100%;-webkit-background-clip:text;background-clip:text;color:transparent;animation:yhSheen 2.5s cubic-bezier(.4,0,.3,1) infinite}
      .notch.think .avatar{background:linear-gradient(135deg,#818cf8 0%,#22d3ee 100%);box-shadow:0 0 0 1px rgba(255,255,255,.32),0 0 10px rgba(99,102,241,.42)}
      .notch.confirm{background:#1a1208;box-shadow:0 0 0 1px rgba(245,158,11,.50) inset,0 8px 24px rgba(0,0,0,.34)}.notch.confirm .ear.l{background:radial-gradient(circle 13px at 0 100%,transparent 12.5px,#1a1208 13px)}.notch.confirm .ear.r{background:radial-gradient(circle 13px at 100% 100%,transparent 12.5px,#1a1208 13px)}
      .notch.confirm .avatar{background:linear-gradient(135deg,#fbbf24,#d97706);box-shadow:0 0 0 1px rgba(255,255,255,.3),0 0 10px rgba(245,158,11,.4)}.notch.confirm .nact{color:#fcd34d;font-weight:500}
      .notch.done .nact{color:#5eead4;font-weight:600}.notch.error .nact{color:#fca5a5;font-weight:600}
      .notch.idle{min-width:0;max-width:min(360px,calc(100% - 96px));height:34px;padding:0 12px 0 7px;gap:7px;border-radius:0 0 15px 15px}
      .notch.idle .avatar{width:20px;height:20px;animation:yhIdle 2.8s ease-in-out infinite}
      .notch.idle .avatar svg{width:11px;height:11px}
      .notch.idle .nname{font-weight:500;max-width:96px}.notch.idle .nact{color:rgba(255,255,255,.64);font-size:11.5px}
      /* HUD 锁定框：精致圆角 + 四角高光微晕 */
      .target{left:0;top:0;min-width:8px;min-height:8px;border:1.5px solid rgba(45,212,191,.92);border-radius:8px;background:rgba(45,212,191,.06);box-shadow:0 0 0 3px rgba(45,212,191,.14),0 0 18px rgba(20,184,166,.20);opacity:0;transition:transform .22s cubic-bezier(.22,1,.36,1),width .22s cubic-bezier(.22,1,.36,1),height .22s cubic-bezier(.22,1,.36,1),opacity .16s}
      .target.on{opacity:1}
      /* 纯矢量 SVG 虚拟光标（20x23px，锐利无锯齿，针尖精确对齐 (x,y)） */
      .cursor{left:0;top:0;width:20px;height:23px;opacity:0;transform:translate3d(40px,40px,0);transition:opacity .15s;filter:drop-shadow(0 2px 5px rgba(15,23,42,.34));will-change:transform}
      .cursor.on{opacity:1}
      .cursor svg{display:block;width:20px;height:23px;margin:-1px 0 0 -1px;overflow:visible;pointer-events:none;user-select:none;transform-origin:1px 1px}
      .pill{position:absolute;left:16px;top:15px;max-width:176px;padding:3px 9px;border:1px solid rgba(255,255,255,.18);border-radius:999px;background:rgba(11,11,14,.84);backdrop-filter:saturate(160%) blur(12px);-webkit-backdrop-filter:saturate(160%) blur(12px);box-shadow:0 4px 14px rgba(0,0,0,.24);color:#fff;font:500 11px/14px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;letter-spacing:.01em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .cursor.flip-x .pill{left:auto;right:6px}.cursor.flip-y .pill{top:auto;bottom:19px}
      .cursor .halo{position:absolute;left:-9px;top:-9px;width:18px;height:18px;border-radius:50%;background:radial-gradient(closest-side,rgba(45,212,191,.42),rgba(45,212,191,0));animation:yhHalo 1.5s ease-in-out infinite}
      .cursor.click svg{animation:yhPress .2s cubic-bezier(.22,1,.36,1)}
      .cursor.typing .pill::after{content:"";display:inline-block;width:1.5px;height:10px;margin-left:4px;background:#5eead4;vertical-align:-1.5px;animation:yhCaret .65s steps(1) infinite}
      /* 双层同心点击波纹 */
      .ripple{width:10px;height:10px;margin:-5px 0 0 -5px;border:1.5px solid rgba(45,212,191,.92);border-radius:50%;animation:yhRipple .52s cubic-bezier(.16,1,.3,1) forwards}
      .ripple.r2{border-color:rgba(56,189,248,.65);animation-delay:.08s;animation-duration:.6s}
      .scrollarrow{position:fixed;margin:-14px 0 0 -14px;width:28px;height:28px;border-radius:50%;background:rgba(11,11,14,.86);backdrop-filter:blur(8px);border:1px solid rgba(255,255,255,.16);color:#5eead4;display:grid;place-items:center;font:700 14px/1 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;animation:yhArrow .7s ease-out forwards;pointer-events:none}
      .ghost{position:fixed;left:0;top:0;min-width:8px;min-height:8px;border:2px dashed rgba(245,158,11,.95);border-radius:10px;background:rgba(245,158,11,.10);box-shadow:0 0 0 3px rgba(245,158,11,.18),0 0 24px rgba(245,158,11,.28);opacity:0;transition:opacity .18s,transform .24s cubic-bezier(.22,1,.36,1),width .24s,height .24s;pointer-events:none;box-sizing:border-box}
      .ghost.on{opacity:1;animation:yhGhost 1.4s ease-in-out infinite}
      .gcard{position:absolute;left:0;top:100%;margin-top:8px;max-width:300px;padding:8px 11px;border-radius:10px;background:rgba(11,11,14,.92);backdrop-filter:blur(12px);border:1px solid rgba(245,158,11,.32);color:#fff;font:500 12px/17px -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;box-shadow:0 8px 24px rgba(0,0,0,.30);white-space:normal;overflow-wrap:anywhere}
      .ghost.up .gcard{top:auto;bottom:100%;margin-top:0;margin-bottom:8px}.gcard b{color:#fcd34d;font-weight:600;margin-right:6px}
      @keyframes yhGhost{0%,100%{box-shadow:0 0 0 3px rgba(245,158,11,.14),0 0 14px rgba(245,158,11,.18)}50%{box-shadow:0 0 0 5px rgba(245,158,11,.30),0 0 28px rgba(245,158,11,.38)}}
      @keyframes yhIdle{0%,100%{box-shadow:0 0 0 1px rgba(255,255,255,.28),0 0 6px rgba(45,212,191,.18)}50%{box-shadow:0 0 0 1px rgba(255,255,255,.44),0 0 12px rgba(45,212,191,.48)}}
      @keyframes yhOrb{0%,100%{transform:scale(1);filter:brightness(1)}50%{transform:scale(1.06);filter:brightness(1.14)}}
      @keyframes yhBeam{0%{background-position:200% 0}100%{background-position:-200% 0}}
      @keyframes yhAura{0%,100%{opacity:.66;filter:saturate(.95) brightness(.96)}50%{opacity:1;filter:saturate(1.35) brightness(1.12)}}
      @keyframes yhSweep{0%{background-position:0% 0%}100%{background-position:100% 100%}}
      @keyframes yhPress{50%{transform:scale(.82)}}
      @keyframes yhCaret{50%{opacity:0}}
      @keyframes yhRipple{to{transform:scale(5.2);opacity:0}}
      @keyframes yhSheen{0%{background-position:100% 0}70%,to{background-position:0 0}}
      @keyframes yhHalo{0%,100%{opacity:.52;transform:scale(.88)}50%{opacity:1;transform:scale(1.12)}}
      @keyframes yhArrow{0%{opacity:0;transform:translateY(6px) scale(.8)}30%{opacity:1}100%{opacity:0;transform:translateY(-18px) scale(1.05)}}
      .scrollarrow[data-dir=down]{animation-name:yhArrowDown}@keyframes yhArrowDown{0%{opacity:0;transform:translateY(-6px) scale(.8)}30%{opacity:1}100%{opacity:0;transform:translateY(18px) scale(1.05)}}
      @media(prefers-reduced-motion:reduce){.aura,.cursor,.target,.cursor .halo,.notch.idle .avatar,.notch .avatar,.nbar::after,.ghost{animation:none!important;transition-duration:.01ms!important}.ripple,.scrollarrow{display:none}.notch{transition-duration:.01ms!important}.notch.work .nact{animation:none;color:rgba(255,255,255,.72)}}
    </style><div class="aura"></div><div class="notch"><span class="ear l"></span><span class="ear r"></span><span class="avatar"><svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2.5L14.4 9.6L21.5 12L14.4 14.4L12 21.5L9.6 14.4L2.5 12L9.6 9.6L12 2.5Z"/></svg></span><span class="ncopy"><span class="nname"></span><span class="nact"></span></span><button type="button" class="nstop" title="立即停止 AI 操作">停止</button><span class="nbar"></span></div><div class="target"></div><div class="ghost"><div class="gcard"></div></div><div class="cursor"><span class="halo"></span><svg viewBox="0 0 20 23" fill="none" aria-hidden="true"><path d="M1.8 1.5L17.2 10.6C18.1 11.1 17.9 12.5 16.9 12.7L10.3 14.1L7.2 20.1C6.7 21 5.3 20.8 5.1 19.8L1.2 2.6C1 1.7 1.2 1.1 1.8 1.5Z" fill="#0f172a" stroke="#ffffff" stroke-width="1.5" stroke-linejoin="round"/><path d="M4.6 5.2L10.2 9.2L7.4 11.2L4.6 5.2Z" fill="#2dd4bf" opacity=".88"/></svg><span class="pill"></span></div>`;
    const nn = root.querySelector(".nname");
    if (nn) nn.textContent = a.brandName || "ReplayPilot";
    const nstop = root.querySelector(".nstop");
    if (nstop) {
      nstop.addEventListener("click", (ev) => {
        ev.preventDefault(); ev.stopPropagation();
        const actEl = root.querySelector(".nact");
        if (actEl) actEl.textContent = "正在停止…";
        try { chrome.runtime.sendMessage({ type: "fxStop" }); } catch (_) {}
      });
    }
    window.__yhAgentTakeover = { host, root, aura: root.querySelector(".aura"), notch: root.querySelector(".notch"), nact: root.querySelector(".nact"), target: root.querySelector(".target"), ghost: root.querySelector(".ghost"), gcard: root.querySelector(".gcard"), cursor: root.querySelector(".cursor"), pill: root.querySelector(".pill"), timers: [], pos: { x: 40, y: 40 }, raf: 0 };
  }
  const s = window.__yhAgentTakeover;
  if (!s) return { ok: false, error: "fx_state_missing" };
  const nnEl = s.root.querySelector(".nname");
  if (nnEl && a.brandName) nnEl.textContent = a.brandName;
  const phase = a.phase || "start";
  // 没有挂着确认框 / 幽灵预览时，迟到或误发的 ghost-hide 不能清掉 done/error 的自动收起定时器，更不能把页面锁回绿色「已收到你的决定」。
  if (phase === "ghost-hide" && !s.ghost.classList.contains("on") && !s.aura.classList.contains("confirm")) {
    return { ok: true, phase, skipped: true };
  }
  for (const t of s.timers) clearTimeout(t); s.timers = [];
  if (s.raf) { cancelAnimationFrame(s.raf); s.raf = 0; }
  const later = (fn, ms) => { const t = setTimeout(fn, ms); s.timers.push(t); };
  const vw = window.innerWidth, vh = window.innerHeight;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  // 顶部缺口栏：mode = work|think|confirm|done|error；文字淡出→换字→淡入，避免跳字
  const setNotch = (mode, text) => {
    if (!text) { s.notch.classList.remove("on"); return; }
    const wasOn = s.notch.classList.contains("on");
    s.notch.className = "notch " + mode + (wasOn ? " on" : "");
    const swap = () => { s.nact.textContent = text; s.nact.style.opacity = ""; s.notch.classList.add("on"); };
    if (wasOn && s.nact.textContent !== text) { s.nact.style.opacity = "0"; later(swap, 160); } else swap();
  };
  // 光标沿缓动路径真实移动（~380ms），而不是瞬移；用户能看见它从哪到哪
  const glide = (x, y, ms) => {
    const from = { x: s.pos.x, y: s.pos.y }, to = { x: clamp(x, 8, vw - 8), y: clamp(y, 8, vh - 8) };
    s.glideTo = to;
    s.cursor.classList.toggle("flip-x", to.x > vw - 190);
    s.cursor.classList.toggle("flip-y", to.y > vh - 48);
    const t0 = performance.now(); const dur = Math.max(120, Math.min(600, ms || 380));
    const ease = (t) => 1 - Math.pow(1 - t, 3);
    const step = (now) => {
      const k = ease(Math.min(1, (now - t0) / dur));
      s.pos.x = from.x + (to.x - from.x) * k; s.pos.y = from.y + (to.y - from.y) * k;
      s.cursor.style.transform = `translate3d(${s.pos.x}px,${s.pos.y}px,0)`;
      if (k < 1) s.raf = requestAnimationFrame(step); else { s.raf = 0; s.glideTo = null; }
    };
    if (s.raf) { cancelAnimationFrame(s.raf); s.raf = 0; }
    s.raf = requestAnimationFrame(step);
    return to;
  };
  if (phase === "idle") {
    // 灵动岛待命态：AI 工作台打开后即出现在当前页顶部，缩成小胶囊；不铺蒙层、不显示光标，一直挂到 idle-hide 或下一次动作
    s.idle = true; s.idleText = a.label || "待命中 · 在右侧栏告诉我做什么";
    s.host.style.display = "block"; s.host.style.zIndex = "2147483646";
    s.aura.className = "aura"; s.target.classList.remove("on"); s.ghost.classList.remove("on");
    s.cursor.classList.remove("on", "typing", "click"); s.pill.textContent = "";
    setNotch("idle", s.idleText);
    return { ok: true, phase };
  }
  if (phase === "idle-hide") {
    s.idle = false; s.notch.classList.remove("on");
    later(() => { if (!s.aura.classList.contains("on") && !s.cursor.classList.contains("on")) s.host.style.display = "none"; }, 300);
    return { ok: true, phase };
  }
  if (phase === "start") {
    s.host.style.display = "block"; s.aura.className = "aura on" + (a.thinking ? " think" : "");
    setNotch(a.thinking ? "think" : "work", a.label || "AI 正在查看页面");
    // 0.22.0：等待/读取页面时只在顶部缺口栏显示状态，不再把大光标停在屏幕中央遮挡内容；只有锁定真实元素（target/click）时才出现
    if (!a.keepTarget) {
      s.target.classList.remove("on");
      s.cursor.classList.remove("on", "typing", "click");
      s.pill.textContent = "";
    }
    return { ok: true, phase };
  }
  if (phase === "target") {
    const x = Number(a.x) || 0, y = Number(a.y) || 0, w = Math.max(8, Number(a.w) || 8), h = Math.max(8, Number(a.h) || 8);
    const left = Math.max(2, x - w / 2), top = Math.max(2, y - h / 2);
    s.target.style.width = w + "px"; s.target.style.height = h + "px"; s.target.style.transform = `translate3d(${left}px,${top}px,0)`; s.target.classList.add("on");
    if (!s.cursor.classList.contains("on")) {
      const tx0 = clamp(x, 8, vw - 8), ty0 = clamp(y, 8, vh - 8);
      s.pos = { x: tx0, y: ty0 };
      s.cursor.style.transform = `translate3d(${tx0}px,${ty0}px,0)`;
    }
    s.cursor.classList.add("on");
    glide(x, y, 280);
    s.cursor.classList.toggle("typing", !!a.typing); s.pill.textContent = a.label || (a.typing ? "正在输入" : "正在点击");
    if (!s.aura.classList.contains("on")) s.aura.className = "aura on";
    setNotch("work", a.label || (a.typing ? "正在输入" : "正在点击"));
    return { ok: true, phase, x, y, w, h };
  }
  if (phase === "move") {
    s.cursor.classList.add("on"); s.cursor.classList.remove("typing");
    glide(Number(a.x) || 0, Number(a.y) || 0, Number(a.ms) || 300);
    s.pill.textContent = a.label || "移动光标";
    return { ok: true, phase };
  }
  if (phase === "click") {
    const x = Number(a.x) || s.pos.x, y = Number(a.y) || s.pos.y;
    glide(x, y, 140);
    const ring = document.createElement("div"); ring.className = "ripple"; ring.style.left = x + "px"; ring.style.top = y + "px";
    const ring2 = document.createElement("div"); ring2.className = "ripple r2"; ring2.style.left = x + "px"; ring2.style.top = y + "px";
    s.root.appendChild(ring); s.root.appendChild(ring2); s.cursor.classList.remove("click"); void s.cursor.offsetWidth; s.cursor.classList.add("click");
    s.pill.textContent = "已点击"; setNotch("work", "已点击" + (a.label && a.label !== "正在点击" ? " · " + a.label : ""));
    later(() => { ring.remove(); ring2.remove(); }, 720); return { ok: true, phase, x, y };
  }
  if (phase === "scroll") {
    s.cursor.classList.add("on"); s.cursor.classList.remove("typing");
    glide(Number(a.x) || vw * 0.5, Number(a.y) || vh * 0.55, 220);
    s.pill.textContent = a.label || "正在滚动页面";
    setNotch("work", a.label || "正在滚动页面");
    const dy = Number(a.dy) || 0; const ring = document.createElement("div"); ring.className = "scrollarrow"; ring.style.left = (s.pos.x) + "px"; ring.style.top = (s.pos.y) + "px"; ring.dataset.dir = dy < 0 ? "up" : "down";
    s.root.appendChild(ring); later(() => ring.remove(), 700);
    return { ok: true, phase };
  }
  if (phase === "ghost") {
    // 幽灵预览：把「即将执行」的目标框出来并挂一张说明卡；决策在侧栏完成（覆层不接收点击）
    const x = Number(a.x) || vw / 2, y = Number(a.y) || vh / 2, w = Math.max(28, Number(a.w) || 160), h = Math.max(28, Number(a.h) || 40);
    const left = Math.max(2, Math.min(x - w / 2, vw - w - 2)), top = Math.max(2, Math.min(y - h / 2, vh - h - 2));
    s.host.style.display = "block"; s.host.style.zIndex = "2147483647";
    if (s.raf) { cancelAnimationFrame(s.raf); s.raf = 0; }
    s.target.classList.remove("on"); s.cursor.classList.remove("on", "typing", "click");   // 预览态：只留幽灵框，不显示 AI 光标（还没动手）
    // 等待确认期间：整页蒙层切琥珀色（与侧栏一致），缺口栏变成「需要你确认 · 动作」
    s.aura.className = "aura on confirm";
    const head = !a.title || String(a.title).startsWith("待确认") ? "需要你确认" : String(a.title);
    setNotch("confirm", head + " · " + (a.label || ""));
    s.ghost.style.width = w + "px"; s.ghost.style.height = h + "px"; s.ghost.style.transform = `translate3d(${left}px,${top}px,0)`;
    s.ghost.classList.toggle("up", top + h + 70 > vh);
    s.gcard.textContent = ""; const b = document.createElement("b"); b.textContent = a.title || "待确认"; s.gcard.appendChild(b);
    s.gcard.appendChild(document.createTextNode(String(a.label || "")));
    s.ghost.classList.add("on");
    return { ok: true, phase, x, y, w, h };
  }
  if (phase === "ghost-hide") {
    s.ghost.classList.remove("on"); s.host.style.zIndex = "2147483646";
    if (a.dismiss) {
      s.target.classList.remove("on"); s.cursor.classList.remove("on", "typing", "click");
      if (s.idle || a.idleOn) {
        if (!s.idle) { s.idle = true; s.idleText = s.idleText || a.idleLabel || "待命中 · 在右侧栏告诉我做什么"; }
        s.aura.className = "aura"; setNotch("idle", s.idleText || "待命中");
      } else {
        s.aura.className = "aura"; s.notch.classList.remove("on");
        later(() => { if (!s.ghost.classList.contains("on") && !s.cursor.classList.contains("on") && !s.aura.classList.contains("on")) s.host.style.display = "none"; }, 300);
      }
    } else {
      s.aura.className = "aura on";   // 决策后：蒙层回到青绿执行态（随后的 target/click 阶段会继续）
      setNotch("work", "已收到你的决定");
      later(() => { if (!s.ghost.classList.contains("on") && !s.cursor.classList.contains("on") && !s.aura.classList.contains("on")) s.host.style.display = "none"; }, 300);
    }
    return { ok: true, phase };
  }
  if (phase === "done" || phase === "error") {
    if (s.glideTo) { s.pos = { x: s.glideTo.x, y: s.glideTo.y }; s.cursor.style.transform = `translate3d(${s.pos.x}px,${s.pos.y}px,0)`; s.glideTo = null; }
    s.pill.textContent = a.label || (phase === "done" ? "操作完成" : "操作未完成");
    s.target.classList.remove("on"); s.cursor.classList.remove("typing");
    // 0.23.1：任务进行中（sessionActive）的单步 done/error 不熄灭整页呼吸光晕，也不退回「待命中」，平滑回到思考态蓝紫呼吸
    if (a.sessionActive) {
      s.host.style.display = "block";
      s.aura.className = phase === "error" ? "aura on error" : "aura on think";
      setNotch(phase, a.label || (phase === "done" ? "步骤完成" : "步骤未完成"));
      later(() => {
        s.cursor.classList.remove("on"); s.target.classList.remove("on");
        s.aura.className = "aura on think";
        setNotch("think", a.sessionLabel || "AI 正在思考下一步…");
      }, phase === "error" ? 900 : 750);
      return { ok: true, phase, sessionActive: true };
    }
    s.aura.className = "aura " + phase;
    setNotch(phase, a.label || (phase === "done" ? "操作完成" : "操作未完成"));
    // 光标与缺口栏多停留 1.6s 再淡出，让用户看清「最后停在哪」；幽灵预览还挂着时不隐藏宿主；待命态（灵动岛）下缩回小胶囊而不是消失
    later(() => {
      s.cursor.classList.remove("on"); s.target.classList.remove("on");
      if (s.idle || a.idleOn) {
        if (!s.idle) { s.idle = true; s.idleText = s.idleText || a.idleLabel || "待命中 · 在右侧栏告诉我做什么"; }
        s.aura.className = "aura"; setNotch("idle", s.idleText || "待命中");
      }
      else { s.notch.classList.remove("on"); if (!s.ghost.classList.contains("on")) s.host.style.display = "none"; }
    }, phase === "error" ? 2000 : 1600);
    return { ok: true, phase };
  }
  return { ok: false, error: "unknown fx phase" };
}
// 0.23.1：整轮任务接管态保活（fxSession），避免每个微步 done 都熄灭呼吸光晕、或页面跳转/切标签被覆盖成 idle
let fxActive = false, fxActiveState = "thinking", fxActiveLabel = "", fxActiveTabId = 0;
// 0.29.0：视角跟随（followAi）+ 当前 AI 正在操作的标签页广播
let followAi = true;
let aiFocusTab = { tabId: 0, title: "", url: "", label: "", at: 0 };
(async () => { try { const s = await chrome.storage.local.get({ followAi: true }); followAi = s.followAi !== false; } catch (_) {} })();
try {
  chrome.storage.onChanged.addListener((ch, area) => {
    if (area === "local" && ch && ch.followAi) followAi = ch.followAi.newValue !== false;
  });
} catch (_) {}
function _normUrlNoHash(u) {
  try {
    const x = new URL(String(u || ""));
    const p = (x.pathname || "/").replace(/\/+$/, "") || "/";
    return x.origin.toLowerCase() + p + x.search;
  } catch (_) {
    return String(u || "").split("#")[0].replace(/\/+$/, "");
  }
}
// v0.33.0：后台模式统一置前闸门（SPEC-001 §4.3）。env.mode=background 时 AI 不置前、不聚焦窗口；
// 显式调用 _bringToFront(tabId, "operator") 的只有用户手势链路（followTab 由运营点击触发时 reason=operator）。
let _envBackground = false;
let _envModeAt = 0;
async function _envLoadMode() {
  try { const s = await chrome.storage.local.get({ envMode: "" }); const rc = (typeof self !== "undefined" && self.__RUNTIME_CFG) || {}; _envBackground = String(s.envMode || rc.envMode || "focus") === "background"; _envModeAt = Date.now(); } catch (_) { _envBackground = false; }
  return _envBackground;
}
try { chrome.storage.onChanged.addListener((ch, area) => { if (area === "local" && ch.envMode) { _envModeAt = 0; _envLoadMode().catch(() => {}); } }); } catch (_) {}
// 轮询间隔内（relayLoop 每 20s 长轮询会刷一次）也尊重 storage 变化：超过 1s 的缓存一律重读，保证 Options 切换后下一个动作即生效。
async function _envModeNow() { if (Date.now() - _envModeAt > 1000) return await _envLoadMode(); return _envBackground; }
function _mayBringToFront(reason) { return !_envBackground || reason === "operator"; }
async function _bringToFront(tabId, reason) {
  if (!_mayBringToFront(reason)) return { ok: false, skipped: true, reason: "background_mode" };
  return await focusTabNow(tabId, true);
}
async function focusTabNow(tabId, uncollapse = true) {
  const tid = Number(tabId) || 0;
  if (!tid) return null;
  const t = await chrome.tabs.get(tid);
  if (uncollapse && Number.isInteger(t.groupId) && t.groupId >= 0) {
    try { await chrome.tabGroups.update(t.groupId, { collapsed: false }); } catch (_) {}
  }
  const switched = !t.active;
  if (switched) {
    try { await chrome.tabs.update(tid, { active: true }); } catch (_) {}
  }
  if (t.windowId != null) {
    try { await chrome.windows.update(t.windowId, { focused: true }); } catch (_) {}
  }
  return { tab: t, switched };
}
async function followTab(tabId, label) {
  const tid = Number(tabId) || 0;
  if (!tid) return;
  let t = null;
  try { t = await chrome.tabs.get(tid); } catch (_) { return; }
  if (fxActiveTabId && fxActiveTabId !== tid) {
    const oldId = fxActiveTabId;
    fxActiveTabId = tid;
    pageFx(oldId, fxIdleOn ? "idle" : "idle-hide", { label: fxIdleLabel || "待命中" }).catch(() => {});
  } else if (fxActive) {
    fxActiveTabId = tid;
  }
  aiFocusTab = { tabId: tid, title: String(t.title || "").slice(0, 80), url: String(t.url || ""), label: String(label || ""), at: Date.now() };
  try { chrome.runtime.sendMessage({ type: "aiFocusTab", ...aiFocusTab }).catch(() => {}); } catch (_) {}
  if (followAi && _mayBringToFront("ai")) {
    try {
      const res = await focusTabNow(tid, true);
      if (res && res.switched) await sleep(60);
    } catch (_) {}
  }
}
async function fxSessionSet(a) {
  a = a || {};
  if (a.active) {
    fxActive = true;
    fxActiveState = a.state === "acting" ? "acting" : "thinking";
    fxActiveLabel = a.label || (fxActiveState === "acting" ? "AI 正在操作页面…" : "AI 正在思考…");
    let tabId = Number(a.tabId) || 0;
    if (!tabId) { try { tabId = await activeTabId(); } catch (_) { tabId = 0; } }
    if (tabId) {
      try {
        await assertWebTab(tabId);
        fxActiveTabId = tabId;
        await pageFx(tabId, "start", { thinking: fxActiveState === "thinking", label: fxActiveLabel, keepTarget: true });
      } catch (_) {}
    }
    return { ok: true, active: true, state: fxActiveState, tabId: fxActiveTabId };
  }
  const prevTab = fxActiveTabId;
  fxActive = false; fxActiveTabId = 0;
  let tid = Number(a.tabId) || prevTab || 0;
  if (!tid) { try { tid = await activeTabId(); } catch (_) { tid = 0; } }
  if (tid) {
    try {
      await assertWebTab(tid);
      await pageFx(tid, a.error ? "error" : "done", { label: a.label || (a.error ? "任务未完成" : "任务完成"), forceEnd: true });
    } catch (_) {}
  }
  return { ok: true, active: false, tabId: tid };
}
// ===== v0.31.0 Stealth 强风控隐身策略 + 分层 CDP/DOM 输入调度 + 硬风控冷却锁 =====
let _execPolicyCache = null, _execPolicyAt = 0, _execPolicyLoading = null, _policyEpoch = 0;
const _cooldownMem = new Map();
let _cooldownLoaded = null;

function _hostOf(u) { try { return String(new URL(String(u || "")).hostname || "").toLowerCase(); } catch (_) { return ""; } }
function _domainList(v) {
  const arr = Array.isArray(v) ? v : String(v || "").split(/[,，\s\n]+/);
  return arr.map((x) => String(x || "").trim().toLowerCase().replace(/^https?:\/\//, "").split("/")[0].replace(/:\d+$/, "").replace(/^\.+/, "")).filter(Boolean);
}
function _domainMatch(host, list) {
  if (!host) return false;
  return (list || []).some((d) => host === d || host.endsWith("." + d));
}

async function getExecPolicy() {
  const now = Date.now();
  if (_execPolicyCache && now - _execPolicyAt < 4000) return _execPolicyCache;
  if (_execPolicyLoading) return _execPolicyLoading;
  const _ep = _policyEpoch;
  _execPolicyLoading = chrome.storage.local.get({
    inputBackend: (typeof RUNTIME_CFG !== "undefined" && RUNTIME_CFG.inputBackend) || "auto",
    stealthDomainsExtra: "",
    hardCooldownMin: 20,
    quotaPerMin: 180,
    cdpIdleSec: 25,
    stealthPaceMs: 1100
  }).then((s) => {
    const _epOk = (_ep === _policyEpoch);
    const policy = {
      inputBackend: ["auto", "cdp", "dom"].includes(String(s.inputBackend || "").toLowerCase()) ? String(s.inputBackend).toLowerCase() : "auto",
      stealthExtra: _domainList(s.stealthDomainsExtra),
      hardCooldownMin: Math.max(5, Math.min(Number(s.hardCooldownMin) || 20, 120)),
      quotaPerMin: Math.max(30, Math.min(Number(s.quotaPerMin) || 180, 600)),
      cdpIdleSec: Math.max(10, Math.min(Number(s.cdpIdleSec) || 25, 120)),
      stealthPaceMs: Math.max(600, Math.min(Number(s.stealthPaceMs) || 1100, 5000))
    };
    if (typeof CdpInput !== "undefined") CdpInput.configure({ idleMs: policy.cdpIdleSec * 1000 });
    if (_epOk) { _execPolicyCache = policy; _execPolicyAt = Date.now(); }
    _execPolicyLoading = null;
    return policy;
  }).catch(() => {
    _execPolicyLoading = null;
    return { inputBackend: "auto", stealthExtra: [], hardCooldownMin: 20, quotaPerMin: 180, cdpIdleSec: 25, stealthPaceMs: 1100 };
  });
  return _execPolicyLoading;
}
try {
  chrome.storage.onChanged.addListener((ch, area) => { if (area === "local") { _policyEpoch++; _execPolicyCache = null; _execPolicyLoading = null; } });
} catch (_) {}

// v0.31.0 API Sense 动态注册：内置强风控域 + 用户自定义 stealthDomainsExtra 全部走 Chrome 原生 excludeMatches
// 静态 manifest content_scripts 不支持动态域排除，因此 api_sense.js 由 SW 在这里按策略注册（仍在 document_start MAIN 执行）。
const API_SENSE_SCRIPT_ID = "bp-api-sense-main";
let _csSyncChain = Promise.resolve();
function _stealthExcludePatterns(domains) {
  const out = [];
  for (const raw of (domains || [])) {
    let s = String(raw || "").trim().toLowerCase();
    if (!s) continue;
    s = s.replace(/^https?:\/\//, "").split("/")[0].replace(/:\d+$/, "");
    if (s.startsWith("*://")) continue;
    s = s.replace(/^\.+|\.+$/g, "");
    if (s.startsWith("*.")) s = s.slice(2);
    if (!s || s.includes("*")) continue;
    for (const pat of ["*://" + s + "/*", "*://*." + s + "/*"]) { if (!out.includes(pat)) out.push(pat); }
  }
  return out;
}
async function _doSyncApiSenseScript() {
  if (typeof chrome.scripting.registerContentScripts !== "function") return { ok: false, error: "registerContentScripts_unavailable" };
  const rawCfg = await chrome.storage.local.get({ stealthDomainsExtra: "" });
  const extraList = _domainList(rawCfg.stealthDomainsExtra);
  const builtin = (typeof RUNTIME_CFG !== "undefined" && Array.isArray(RUNTIME_CFG.stealthDomains) && RUNTIME_CFG.stealthDomains.length)
    ? RUNTIME_CFG.stealthDomains.slice() : [];
  for (const d of ["taobao.com", "tmall.com", "alipay.com", "alimama.com"]) if (!builtin.includes(d)) builtin.push(d);
  const excludeMatches = _stealthExcludePatterns(builtin.concat(extraList));
  const spec = {
    id: API_SENSE_SCRIPT_ID,
    matches: ["http://*/*", "https://*/*"],
    excludeMatches,
    js: ["api_sense.js"],
    runAt: "document_start",
    world: "MAIN",
    allFrames: false,
    persistAcrossSessions: true
  };
  const existing = await chrome.scripting.getRegisteredContentScripts({ ids: [API_SENSE_SCRIPT_ID] });
  if (existing && existing.length) await chrome.scripting.updateContentScripts([spec]);
  else await chrome.scripting.registerContentScripts([spec]);
  return { ok: true, excludeMatches };
}
function syncApiSenseScript() {
  _csSyncChain = _csSyncChain.then(() => _doSyncApiSenseScript()).catch((e) => ({ ok: false, error: String((e && e.message) || e) }));
  return _csSyncChain;
}
syncApiSenseScript();
try {
  chrome.storage.onChanged.addListener((ch, area) => {
    if (area === "local" && ch.stealthDomainsExtra) {
      syncApiSenseScript();
      const prev = _stealthExcludePatterns(_domainList(ch.stealthDomainsExtra.oldValue || ""));
      const next = _stealthExcludePatterns(_domainList(ch.stealthDomainsExtra.newValue || ""));
      // 对已打开但新被纳入 Stealth 的标签页：标记禁用已挂载的采集钩子（下次刷新/导航起彻底不注入）
      for (const p of next) {
        if (prev.includes(p)) continue;
        const m = p.match(/^\*:\/\/\*\.(.+)\/\*$/);
        if (!m) continue;
        const dom = m[1];
        chrome.tabs.query({}, (tabs) => {
          for (const t of (tabs || [])) {
            const h = _hostOf(t.url || "");
            if (h && (h === dom || h.endsWith("." + dom))) {
              inject(t.id, "MAIN", function () {
                try {
                  window.__yhApiSenseDisabled = true;
                  if (window.__yhApiSenseApi) window.__yhApiSenseApi.disabled = true;
                  return { ok: true };
                } catch (_) { return { ok: false }; }
              }, []).catch(() => {});
            }
          }
        });
      }
    }
  });
} catch (_) {}

async function isStealthUrl(u) {
  const host = _hostOf(u);
  if (!host) return false;
  const base = (typeof RUNTIME_CFG !== "undefined" && Array.isArray(RUNTIME_CFG.stealthDomains)) ? RUNTIME_CFG.stealthDomains : [];
  const pol = await getExecPolicy();
  return _domainMatch(host, base) || _domainMatch(host, pol.stealthExtra);
}
async function isStealthTab(tabId) {
  try { const t = await chrome.tabs.get(tabId); return await isStealthUrl(t.url || t.pendingUrl || ""); } catch (_) { return false; }
}

async function _loadCooldowns() {
  if (_cooldownLoaded) return _cooldownLoaded;
  _cooldownLoaded = (async () => {
    try {
      if (chrome.storage.session) {
        const r = await chrome.storage.session.get({ cooldownMap: {} });
        const cm = (r && r.cooldownMap) || {};
        const now = Date.now();
        for (const k of Object.keys(cm)) { if (cm[k] && Number(cm[k].until) > now) _cooldownMem.set(k, cm[k]); }
      }
    } catch (_) {}
    return true;
  })();
  return _cooldownLoaded;
}
async function _saveCooldowns() {
  try {
    const obj = {};
    const now = Date.now();
    for (const [k, v] of _cooldownMem.entries()) if (v && v.until > now) obj[k] = v;
    if (chrome.storage.session) await chrome.storage.session.set({ cooldownMap: obj });
  } catch (_) {}
}
async function getCooldownForHost(host) {
  await _loadCooldowns();
  const k = String(host || "").toLowerCase();
  if (!k) return null;
  const cd = _cooldownMem.get(k);
  if (!cd) return null;
  if (cd.until <= Date.now()) { _cooldownMem.delete(k); await _saveCooldowns(); return null; }
  return cd;
}
async function triggerCooldown(tabId, host, reason) {
  await _loadCooldowns();
  const h = String(host || "").toLowerCase();
  if (!h) return null;
  const pol = await getExecPolicy();
  const until = Date.now() + pol.hardCooldownMin * 60000;
  const rec = { host: h, until, reason: String(reason || "hard_risk").slice(0, 80), created_at: Date.now(), cooldown_min: pol.hardCooldownMin };
  // 新硬风控覆盖旧剩余时间（取较晚者，不缩短保护）
  const prev = _cooldownMem.get(h);
  if (prev && prev.until > rec.until) { rec.until = prev.until; }
  _cooldownMem.set(h, rec);
  await _saveCooldowns();
  // 立即断开该标签 CDP 调试器，避免顶部黄条持续刺激风控
  try { if (typeof CdpInput !== "undefined") CdpInput.detachNow(tabId); } catch (_) {}
  return rec;
}
async function clearCooldown(host) {
  await _loadCooldowns();
  _cooldownMem.delete(String(host || "").toLowerCase());
  await _saveCooldowns();
  return true;
}
async function listCooldowns() {
  await _loadCooldowns();
  const now = Date.now(), out = [];
  for (const [k, v] of _cooldownMem.entries()) {
    if (v && v.until > now) out.push(Object.assign({}, v, { cooldown_sec: Math.ceil((v.until - now) / 1000) }));
  }
  return out;
}

function _callPageInFrame(tabId, fm, opName, args) {
  return fm ? injectAt(tabId, opName, args, fm.frameId) : inject(tabId, "ISOLATED", pageFn(opName), args);
}

async function _ensureCdpAttached(tabId) {
  if (typeof CdpInput === "undefined") throw new Error("cdp_input_module_missing");
  const already = CdpInput.isAttached(tabId);
  await CdpInput.attach(tabId);
  // attach 首次会弹出顶部调试提示条，页面视口上移；必须等布局稳定后再测量元素坐标
  await sleep(already ? 35 : 280);
}

async function pickInputBackend(tabId, a, op) {
  const ex = a && a.backend ? String(a.backend).toLowerCase() : "";
  if (ex === "dom" || ex === "cdp") return ex;
  const pol = await getExecPolicy();
  if (pol.inputBackend === "dom" || pol.inputBackend === "cdp") return pol.inputBackend;
  return (await isStealthTab(tabId)) ? "cdp" : "dom";
}

async function dispatchClickAction(tabId, fm, a, cx, cy, dbl, off) {
  const backend = await pickInputBackend(tabId, a, "click");
  if (backend === "dom") {
    return await _callPageInFrame(tabId, fm, "click", fm ? [fm.local, "", "", "", null, null, dbl] : [a.index || 0, a.selector || "", a.text || "", a.near || "", cx, cy, dbl]);
  }
  // CDP 真实输入（isTrusted=true）：先 attach 等布局稳定 → 页内 measure_click 算偏心安全点 → Input.dispatchMouseEvent
  const offX = off ? (Number(off.dx != null ? off.dx : off.x) || 0) : 0, offY = off ? (Number(off.dy != null ? off.dy : off.y) || 0) : 0;
  try {
    await _ensureCdpAttached(tabId);
    const m = await _callPageInFrame(tabId, fm, "measure_click", [fm ? fm.local : (a.index || 0), a.selector || "", a.text || "", a.near || "", cx, cy]);
    if (!m || !m.ok) return m || { ok: false, error: "measure_failed" };
    const r = await CdpInput.click(tabId, Number(m.x) + offX, Number(m.y) + offY, { double: dbl });
    return {
      ok: true, backend: "cdp", is_trusted: true, humanized: true, press_ms: r.press_ms, move_ms: r.move_ms,
      target: Object.assign({}, m.target || {}, { x: Math.round(m.x), y: Math.round(m.y) }),
      anchor: m.anchor || "cdp", double: dbl || undefined,
      alt_point: m.alt_point || undefined, healed: m.healed || undefined
    };
  } catch (e) {
    const msg = String((e && e.message) || e);
    const fb = await _callPageInFrame(tabId, fm, "click", fm ? [fm.local, "", "", "", null, null, dbl] : [a.index || 0, a.selector || "", a.text || "", a.near || "", cx, cy, dbl]);
    if (fb && typeof fb === "object") { fb.cdp_fallback = true; fb.cdp_fallback_reason = msg; }
    return fb || { ok: false, error: msg, cdp_fallback: true };
  }
}

async function dispatchTypeAction(tabId, fm, a, allowPass, doClear) {
  const backend = await pickInputBackend(tabId, a, "type");
  if (backend === "dom") {
    return await _callPageInFrame(tabId, fm, "type", fm ? [fm.local, "", "", a.text, !!a.submit, doClear && a.clear !== false, "", allowPass]
                                                      : [a.index || 0, a.selector || "", a.locate_text || "", a.text, !!a.submit, doClear && a.clear !== false, a.near || "", allowPass]);
  }
  const off = fm ? await frameOffset(tabId, fm.frameId).catch(() => null) : null;
  const offX = off ? (Number(off.dx != null ? off.dx : off.x) || 0) : 0, offY = off ? (Number(off.dy != null ? off.dy : off.y) || 0) : 0;
  try {
    await _ensureCdpAttached(tabId);
    const m = await _callPageInFrame(tabId, fm, "measure_type", [fm ? fm.local : (a.index || 0), a.selector || "", a.locate_text || "", a.text, !!a.submit, doClear && a.clear !== false, a.near || "", allowPass]);
    if (!m || !m.ok) return m || { ok: false, error: "measure_type_failed" };
    if (m.kind && m.kind !== "text") {
      const rSel = await _callPageInFrame(tabId, fm, "type", [fm ? fm.local : (a.index || 0), "", a.locate_text || "", a.text, false, true, "", allowPass]);
      if (rSel && typeof rSel === "object") rSel.cdp_fallback = "non_text_input";
      return rSel;
    }
    const r = await CdpInput.typeText(tabId, Number(m.x) + offX, Number(m.y) + offY, String(a.text != null ? a.text : ""), {
      clear: doClear && a.clear !== false, submit: !!a.submit, isPassword: !!m.is_password
    });
    let vr = { value_ok: true };
    if (!a.submit) {
      vr = await _callPageInFrame(tabId, fm, "read_type_value", [fm ? fm.local : (a.index || 0), a.selector || "", a.locate_text || "", a.near || "", String(a.text != null ? a.text : ""), !!m.is_password]) || {};
    }
    const out = { ok: true, backend: "cdp", is_trusted: true, target: m.target, anchor: m.anchor, value_ok: vr.value_ok !== false, len: vr.len, submit: !!a.submit || undefined, is_password: m.is_password || undefined };
    if (vr.text_ok !== undefined) out.text_ok = vr.text_ok;
    if (m.healed) out.healed = true;
    return out;
  } catch (e) {
    const msg = String((e && e.message) || e);
    const fb = await _callPageInFrame(tabId, fm, "type", fm ? [fm.local, "", "", a.text, !!a.submit, doClear && a.clear !== false, "", allowPass]
                                                         : [a.index || 0, a.selector || "", a.locate_text || "", a.text, !!a.submit, doClear && a.clear !== false, a.near || "", allowPass]);
    if (fb && typeof fb === "object") { fb.cdp_fallback = true; fb.cdp_fallback_reason = msg; }
    return fb || { ok: false, error: msg, cdp_fallback: true };
  }
}

async function dispatchKeyAction(tabId, a, keyName) {
  const backend = await pickInputBackend(tabId, a, "key");
  const mods = Array.isArray(a.modifiers) ? a.modifiers : [];
  if (backend === "dom") {
    return await inject(tabId, "ISOLATED", pageFn("key"), [keyName, mods, a.index || 0, a.selector || ""]);
  }
  try {
    await _ensureCdpAttached(tabId);
    const m = await inject(tabId, "ISOLATED", pageFn("measure_key"), [keyName, mods, a.index || 0, a.selector || ""]);
    if (!m || !m.ok) return m || { ok: false, error: "measure_key_failed" };
    if (m.x != null && m.y != null && (a.selector || a.index)) {
      await CdpInput.click(tabId, Number(m.x), Number(m.y), {});
    }
    await CdpInput.key(tabId, keyName, mods);
    return { ok: true, key: keyName, backend: "cdp", is_trusted: true, modifiers: mods };
  } catch (e) {
    const msg = String((e && e.message) || e);
    const fb = await inject(tabId, "ISOLATED", pageFn("key"), [keyName, mods, a.index || 0, a.selector || ""]);
    if (fb && typeof fb === "object") { fb.cdp_fallback = true; fb.cdp_fallback_reason = msg; }
    return fb || { ok: false, error: msg, cdp_fallback: true };
  }
}

async function pageFx(tabId, phase, data) {
  // v0.31.0 Stealth：强风控域名页面零 DOM 注入（不画灵动岛/光标/光晕），仅用工具栏原生角标提示状态
  try {
    if (await isStealthTab(tabId)) {
      try {
        const txt = (phase === "done" || phase === "idle" || phase === "idle-hide") ? "" : "AI";
        await chrome.action.setBadgeBackgroundColor({ tabId, color: phase === "error" ? "#dc2626" : (phase === "done" ? "#059669" : "#d97706") });
        await chrome.action.setBadgeText({ tabId, text: txt });
      } catch (_) {}
      if (phase !== "idle-hide") {
        try {
          await inject(tabId, "ISOLATED", function () {
            const h = document.getElementById("__yh-agent-takeover__"); if (h) h.remove();
            try { window.__yhAgentTakeover = null; } catch (_) {}
            return true;
          }, [], { timeoutMs: 800, noBadMark: true });
        } catch (_) {}
      }
      return { ok: true, stealth: true, badge: true };
    }
    try { await chrome.action.setBadgeText({ tabId, text: "" }); } catch (_) {}
  } catch (_) {}
  // 0.13.0：工作台开着（fxIdleOn）时把待命态带给 done/error —— 慢加载页面上页面可能还没 complete、
  // 从未收到过 idle 相位（onUpdated 才补挂），s.idle 就会是假，done 停留 1.6s 后灵动岛被隐藏而不是缩回。这里按 SW 侧真实开关兜底。
  const d = Object.assign({ phase, brandName: RUNTIME_CFG.brandName || "ReplayPilot" }, data || {});
  if (phase === "start" || phase === "target" || phase === "click" || phase === "scroll") {
    if (fxActive) fxActiveTabId = tabId;
  }
  if ((phase === "done" || phase === "error") && fxActive && !d.forceEnd) {
    d.sessionActive = true;
    d.sessionLabel = fxActiveLabel || "AI 正在思考下一步…";
  }
  if (phase === "done" || phase === "error" || (phase === "ghost-hide" && d.dismiss)) { d.idleOn = !!fxIdleOn; d.idleLabel = fxIdleLabel; }
  try {
    const p = _withTimeout(inject(tabId, "ISOLATED", agentTakeoverFx, [d], { timeoutMs: 800, noBadMark: true }), 800, "fx_timeout");
    // v0.32.1 全相位异步派发装饰层：动画照画但绝不卡住工具返回或中继队列（done/error 原先最多白等 1.5s）
    p.catch(() => {});
    return { ok: true, fx_async: true };
  }
  catch (_) { return { ok: false, error: "fx_unavailable" }; }
}
// 灵动岛常驻：AI 工作台（侧栏）打开期间，当前页顶部挂待命胶囊；切换标签页 / 新页面加载完自动跟过去；侧栏关闭即撤
let fxIdleOn = false, fxIdleLabel = "";
(async () => { try { const s = await chrome.storage.session.get(["fxIdle", "fxIdleLabel"]); fxIdleOn = !!s.fxIdle; fxIdleLabel = s.fxIdleLabel || ""; } catch (_) {} })();
async function fxIdleSet(on, label) {
  fxIdleOn = !!on; fxIdleLabel = on ? (label || "待命中 · 在右侧栏告诉我做什么") : "";
  try { await chrome.storage.session.set({ fxIdle: fxIdleOn, fxIdleLabel }); } catch (_) {}
  if (fxActive && fxIdleOn) return { ok: true, on: fxIdleOn, deferred: true };
  if (fxIdleOn) await fxIdleApply().catch(() => {}); else await fxIdleClear().catch(() => {});
  return { ok: true, on: fxIdleOn };
}
async function fxIdleApply(tabId) {
  let id = tabId;
  if (!id) { const [t] = await chrome.tabs.query({ active: true, currentWindow: true }); id = t && t.id; }
  if (!id) return false;
  try { const t = await assertWebTab(id); if (t.status && t.status !== "complete") return false; } catch (_) { return false; }
  if (fxActive) {
    fxActiveTabId = id;
    await pageFx(id, "start", { thinking: fxActiveState === "thinking", label: fxActiveLabel });
  } else {
    await pageFx(id, "idle", { label: fxIdleLabel });
  }
  return true;
}
async function fxIdleClear() {
  const ts = await chrome.tabs.query({ url: ["http://*/*", "https://*/*"] });
  for (const t of ts) { try { await pageFx(t.id, "idle-hide", {}); } catch (_) {} }
}
chrome.tabs.onActivated.addListener(({ tabId }) => {
  if (fxActive) fxIdleApply(tabId).catch(() => {});
  else if (fxIdleOn) fxIdleApply(tabId).catch(() => {});
});
chrome.tabs.onRemoved.addListener((tabId) => { _clearPageOpsTab(tabId); delete _frameMap[tabId]; _clearTabBad(tabId); });
chrome.tabs.onUpdated.addListener((tabId, info, tab) => {
  if (info.status === "loading" || info.url) { delete _frameMap[tabId]; _clearPageOpsTab(tabId); _clearTabBad(tabId); }
  if (info.status === "complete" && (fxActive || fxIdleOn)) fxIdleApply(tabId).catch(() => {});
  if (recState.active && tabId === recState.tabId && info.status === "complete" && tab && /^https?:\/\//i.test(tab.url || "")) {
    const lastOpen = recState.steps.slice().reverse().find((x) => x && (x.op === "open" || x.url));
    if (!lastOpen || lastOpen.url !== tab.url) {
      const latest = { op: "open", url: tab.url, title: String(tab.title || "").slice(0, 60), at: Date.now() };
      if (recState.steps.length < 80) recState.steps.push(latest);
      try { chrome.runtime.sendMessage({ type: "recordTick", count: recState.steps.length, latest }).catch(() => {}); } catch (_) {}
    }
    injectRecorder(tabId, recState.steps.length).catch(() => {});
  }
});

// AI 打开的标签页进 AI 标签组（一眼看出哪些页是 AI 开的；用户拖拽中会失败，跳过即可）
// tabGroups 颜色只接受 blue/cyan/green/grey/orange/pink/purple/red/yellow（teal 会被拒绝）
const AI_GROUP = { title: RUNTIME_CFG.aiGroupTitle || "ReplayPilot", color: "cyan" };
async function aiGroupTab(tabId, windowId) {
  try {
    const existing = windowId != null ? await chrome.tabGroups.query({ windowId, title: AI_GROUP.title }) : [];
    const gid = existing.length ? await chrome.tabs.group({ tabIds: [tabId], groupId: existing[0].id })
      : await chrome.tabs.group({ tabIds: [tabId], createProperties: windowId != null ? { windowId } : {} });
    await chrome.tabGroups.update(gid, AI_GROUP);
    return gid;
  } catch (e) { console.warn("[sw] tab group skipped:", e && e.message); return -1; }
}
async function aiGroupIds() {
  try { return new Set((await chrome.tabGroups.query({ title: AI_GROUP.title })).map((g) => g.id)); } catch (_) { return new Set(); }
}
// 幽灵预览（L2 动作确认）：在目标页上框出即将点击/输入的元素，说明卡写明动作；真正的确认/终止在侧栏完成
async function ghostPreview(a) {
  a = a || {};
  try {
    const tabId = a.tab_id || await activeTabId();
    await assertWebTab(tabId);
    const act = a.action || {};
    if (a.phase === "hide") return await pageFx(tabId, "ghost-hide", { dismiss: !!a.dismiss });
    await followTab(tabId, "待确认操作");
    const isType = act.tool === "browser_type";
    const locateText = isType ? (act.args && (act.args.locate_text || act.args.text) || "") : (act.args && act.args.text || "");
    const idx = (act.args && act.args.index) || 0;
    const fm = idx ? ((_frameMap[tabId] || {})[idx]) : null;
    let loc = null;
    try {
      loc = fm ? await injectAt(tabId, "locate", [fm.local, "", "", ""], fm.frameId)
               : await inject(tabId, "ISOLATED", pageFn("locate"), [idx, (act.args && act.args.selector) || "", locateText]);
    } catch (_) {}
    const off = (fm && loc && loc.target) ? await frameOffset(tabId, fm.frameId) : null;
    const t = offsetTarget((loc && loc.target) || null, off);
    const label = isType
      ? "输入「" + String((act.args && act.args.text) || "").slice(0, 60) + "」" + ((act.args && act.args.submit) ? "，然后提交表单" : "")
      : "点击「" + ((t && t.text) || (act.args && act.args.text) || (act.args && act.args.selector) || "目标元素") + "」";
    await pageFx(tabId, "ghost", { x: t ? t.x : 0, y: t ? t.y : 0, w: t ? Math.max(t.w, 28) : 0, h: t ? Math.max(t.h, 28) : 0, title: "待确认 · " + (isType ? "输入" : "点击"), label, found: !!t });
    return { ok: true, tab_id: tabId, found: !!t, label };
  } catch (e) { return { ok: false, error: (e && e.message) || String(e) }; }
}

async function activeTabId() {
  const [t] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (t && /^https?:/i.test(t.url || "")) return t.id;
  try {
    const all = await chrome.tabs.query({ currentWindow: true });
    const web = (all || []).filter((x) => x && /^https?:/i.test(x.url || ""))
      .sort((a, b) => (b.lastAccessed || 0) - (a.lastAccessed || 0));
    if (web.length) return web[0].id;
  } catch (_) {}
  return t ? t.id : null;
}
async function assertWebTab(tabId) {
  const t = await chrome.tabs.get(tabId);
  const url = t.url || "";
  if (!/^https?:\/\//i.test(url)) throw new Error("该页面不允许接管（" + (url.split(":")[0] || "空") + "），只能是 http/https 页面");
  return t;
}
const _INJECT_TIMEOUT_MS = 4500;
const _tabBadUntil = {};
const _tabToStrikes = {};   // v0.34.1 loading 页面首次注入超时记一次，20s 内连续第 2 次超时才熔断（防慢加载误杀）
function _markTabBad(tabId, ms) { const id = Number(tabId) || 0; if (id) _tabBadUntil[id] = Date.now() + (ms || 12000); }
function _tabIsBad(tabId) { const id = Number(tabId) || 0; return !!(id && (_tabBadUntil[id] || 0) > Date.now()); }
function _clearTabBad(tabId) { const id = Number(tabId) || 0; if (id) delete _tabBadUntil[id]; }
const _PAGEJS_OPS = { click: 1, type: 1, key: 1, hover: 1, drag: 1, snapshot: 1, extract: 1, eval: 1, scroll: 1, patch: 1, vision: 1, replay_step: 1, mine_components: 1,
  im_map: 1, im_list: 1, im_open: 1, im_read: 1 };   // v0.36.0：只读 IM 原语同样走页面引擎，卡死页同规则短路
async function _execScript(spec, timeoutMs, code, noBadMark) {
  const codeStr = code || "inject_timeout";
  const tid = (spec && spec.target && spec.target.tabId) ? Number(spec.target.tabId) : 0;
  const reqMs = Number(timeoutMs) || _INJECT_TIMEOUT_MS;
  // v0.34.1：noBadMark（装饰动画 pageFx / 智能等待 settle）走更短的内层超时且绝不写标签熔断表，
  // 彻底消除「外层 0.8s/3s 已放弃返回，内层 4.5s _execScript 超时后再把健康页标坏 12s」的延时炸弹。
  let effTo = reqMs;
  if (tid && !noBadMark && reqMs >= _INJECT_TIMEOUT_MS) {
    try {
      const t = await chrome.tabs.get(tid);
      if (t && t.status === "loading" && effTo < 12000) effTo = 12000;   // 正常加载中页面（子资源慢/SPA 跳转）注入预算放宽到 12s
    } catch (_) {}
  }
  try {
    const r = await _withTimeout(chrome.scripting.executeScript(spec), effTo, codeStr);
    if (tid && _tabToStrikes[tid]) delete _tabToStrikes[tid];
    return r;
  } catch (e) {
    const c = (e && (e.code || e.message)) || codeStr;
    const isTo = String(c).indexOf("inject_timeout") >= 0 || String(e && e.code || "").indexOf("inject_timeout") >= 0;
    if (tid && isTo && !noBadMark) {
      try {
        let curStatus = "";
        try { curStatus = String(((await chrome.tabs.get(tid)) || {}).status || ""); } catch (_) {}
        // v0.39.3：统一温和熔断策略——15s 内连续 2 次非 eval 注入超时才短熔断 6s，避免画布/WebRTC 等重页偶发抖动被反复拉黑 12s
        const prev = _tabToStrikes[tid];
        const strikeWin = (curStatus === "loading") ? 20000 : 15000;
        if (prev && Date.now() - prev < strikeWin) { delete _tabToStrikes[tid]; _markTabBad(tid, 6000); }
        else _tabToStrikes[tid] = Date.now();
      } catch (_) {}
    }
    const err = new Error(String(c).indexOf("inject_timeout") >= 0 || String(c) === codeStr ? codeStr : ((e && e.message) || String(e)));
    err.code = String(c).indexOf("inject_timeout") >= 0 || String(e && e.code || "") === "inject_timeout" ? codeStr : "exec_error";
    if (isTo) err.timeout_ms = effTo;
    throw err;
  }
}
function _pageCall(op, values) { try { return window.__yhOpsPageApi2026 ? window.__yhOpsPageApi2026(op, ...(values || [])) : null; } catch (_) { return null; } }
function _pageCallSafe(op, values) {
  if (typeof window.__yhOpsPageApi2026 !== "function") return { __po_missing__: true };
  try { return window.__yhOpsPageApi2026(op, ...(values || [])); } catch (_) { return null; }
}
const _pageOpsReady = new Set();   // `${tabId}:${frameId}:${world}`：当前文档已确认注入 page_ops.js，避免每次 2~3 次 IPC 重传 147KB
function _poKey(tabId, frameId, world) { return String(tabId) + ":" + String(frameId || 0) + ":" + String(world || "ISOLATED"); }
function _clearPageOpsTab(tabId) { for (const k of Array.from(_pageOpsReady)) { if (k.indexOf(String(tabId) + ":") === 0) _pageOpsReady.delete(k); } }
async function inject(tabId, world, fn, args, opts) {
  if (typeof fn === "string") return await injectPageFn(tabId, world, fn, args, opts);
  const o = opts || {};
  const toMs = Number(o.timeoutMs) || _INJECT_TIMEOUT_MS;
  const noBad = !!o.noBadMark;
  const res = await _execScript({ target: { tabId }, world, func: fn, args: args || [] }, toMs, "inject_timeout", noBad);
  return res && res[0] ? res[0].result : null;
}
async function injectPageFn(tabId, world, name, args, opts) {
  const o = opts || {};
  const toMs = Number(o.timeoutMs) || _INJECT_TIMEOUT_MS;
  const noBad = !!o.noBadMark;
  const key = _poKey(tabId, 0, world);
  if (_pageOpsReady.has(key)) {
    const res1 = await _execScript({ target: { tabId }, world, func: _pageCallSafe, args: [name, args || []] }, toMs, "inject_timeout", noBad);
    const r = res1 && res1[0] ? res1[0].result : null;
    if (!r || !r.__po_missing__) return r;
    _pageOpsReady.delete(key);   // 文档已换（bfcache/SPA 隔离世界重建）→ 重新注入文件
  }
  await _execScript({ target: { tabId }, world, files: ["page_ops.js"] }, toMs, "inject_timeout", noBad);
  _pageOpsReady.add(key);
  const res2 = await _execScript({ target: { tabId }, world, func: _pageCallSafe, args: [name, args || []] }, toMs, "inject_timeout", noBad);
  const r2 = res2 && res2[0] ? res2[0].result : null;
  if (r2 && r2.__po_missing__) return null;
  return r2;
}
// 0.15.0 跨域 iframe 可操作：主帧 + 各跨域帧的元素统一全局编号；_frameMap[tabId][globalIndex] = { frameId, local }
const _frameMap = {};
async function injectAt(tabId, name, args, frameId, opts) {
  const o = opts || {};
  const toMs = Number(o.timeoutMs) || _INJECT_TIMEOUT_MS;
  const noBad = !!o.noBadMark;
  const target = frameId ? { tabId, frameIds: [frameId] } : { tabId };
  const key = _poKey(tabId, frameId, "ISOLATED");
  if (_pageOpsReady.has(key)) {
    const res = await _execScript({ target, world: "ISOLATED", func: _pageCallSafe, args: [name, args || []] }, toMs, "inject_timeout", noBad);
    const r = res && res[0] ? res[0].result : null;
    if (!r || !r.__po_missing__) return r;
    _pageOpsReady.delete(key);
  }
  try { await _execScript({ target, world: "ISOLATED", files: ["page_ops.js"] }, toMs, "inject_timeout", noBad); _pageOpsReady.add(key); } catch (_) {}
  const res = await _execScript({ target, world: "ISOLATED", func: _pageCall, args: [name, args || []] }, toMs, "inject_timeout", noBad);
  return res && res[0] ? res[0].result : null;
}
function offsetTarget(target, off) {
  if (!target || !off || !off.matched) return target;
  return Object.assign({}, target, { x: (Number(target.x) || 0) + off.dx, y: (Number(target.y) || 0) + off.dy });
}
async function frameOffset(tabId, frameId) {
  if (!frameId) return { dx: 0, dy: 0, matched: false };
  try {
    const fi = await chrome.scripting.executeScript({
      target: { tabId, frameIds: [frameId] }, world: "ISOLATED",
      func: function () { return { url: location.href, origin: location.origin, name: window.name || "", w: window.innerWidth, h: window.innerHeight }; }
    });
    const info = fi && fi[0] && fi[0].result;
    if (!info) return { dx: 0, dy: 0, matched: false };
    const top = await chrome.scripting.executeScript({
      target: { tabId }, world: "ISOLATED",
      args: [info],
      func: function (info) {
        function norm(u) { try { const x = new URL(u, location.href); x.hash = ""; return x.href; } catch (_) { return String(u || "").split("#")[0]; } }
        function parse(u) { try { return new URL(u, location.href); } catch (_) { return null; } }
        const wantUrl = norm(info.url), wantParsed = parse(info.url);
        const queue = [{ doc: document, baseX: 0, baseY: 0 }];
        const seen = new Set([document]);
        const cands = [];
        for (let qi = 0; qi < queue.length && qi < 40; qi++) {
          const cur = queue[qi];
          let all = [];
          try { all = cur.doc.querySelectorAll("*"); } catch (_) { continue; }
          for (const el of all) {
            try {
              if (el.shadowRoot && !seen.has(el.shadowRoot)) {
                seen.add(el.shadowRoot);
                queue.push({ doc: el.shadowRoot, baseX: cur.baseX, baseY: cur.baseY });
              }
            } catch (_) {}
            const tag = el.tagName;
            if (tag !== "IFRAME" && tag !== "FRAME") continue;
            const r = el.getBoundingClientRect();
            if (r.width < 2 || r.height < 2) continue;
            let cs = null;
            try { cs = (el.ownerDocument.defaultView || window).getComputedStyle(el); } catch (_) {}
            const dx = cur.baseX + r.left + (el.clientLeft || 0) + (cs ? (parseFloat(cs.paddingLeft) || 0) : 0);
            const dy = cur.baseY + r.top + (el.clientTop || 0) + (cs ? (parseFloat(cs.paddingTop) || 0) : 0);
            let sameDoc = null;
            try { sameDoc = el.contentDocument; } catch (_) {}
            if (sameDoc && !seen.has(sameDoc)) {
              seen.add(sameDoc);
              queue.push({ doc: sameDoc, baseX: dx, baseY: dy });
            }
            let score = 0;
            const rawSrc = el.src || el.getAttribute("src") || "";
            const normSrc = rawSrc ? norm(rawSrc) : "";
            const srcParsed = rawSrc ? parse(rawSrc) : null;
            if (wantUrl && normSrc && normSrc === wantUrl) score += 100;
            if (info.name && el.name && el.name === info.name) score += 80;
            if (wantParsed && srcParsed) {
              if (srcParsed.origin === wantParsed.origin) score += 50;
              if (srcParsed.pathname === wantParsed.pathname) score += 20;
            }
            const dw = Math.abs((el.clientWidth || r.width) - (info.w || 0));
            const dh = Math.abs((el.clientHeight || r.height) - (info.h || 0));
            if (dw <= 6 && dh <= 6) score += 40;
            else if (dw <= 20 && dh <= 20) score += 15;
            if (!sameDoc) score += 10;
            cands.push({ dx, dy, score, cross: !sameDoc });
          }
        }
        let best = null;
        for (const c of cands) {
          if (c.score > 0 && (!best || c.score > best.score)) best = c;
        }
        if (!best) {
          const crossOnly = cands.filter((c) => c.cross);
          if (crossOnly.length === 1) best = crossOnly[0];
        }
        if (!best) return { dx: 0, dy: 0, matched: false };
        return { dx: Math.round(best.dx), dy: Math.round(best.dy), matched: true };
      }
    });
    return (top && top[0] && top[0].result) || { dx: 0, dy: 0, matched: false };
  } catch (_) {
    return { dx: 0, dy: 0, matched: false };
  }
}
function _blockedFxLabel(r) {
  const reason = r && r.reason;
  if (reason === "password_field") return "密码框需手动输入";
  if (reason === "file_input") return "文件框需手动选择";
  return String((r && r.note) || "需手动完成").slice(0, 32);
}

// ---------------------------------------------------------------- 0.17.0 本机站点账号库（密码仅存本机 chrome.storage.local，绝不进快照/上下文/轨迹）
function normDomain(s) {
  let v = String(s || "").trim().toLowerCase();
  if (!v) return "";
  try {
    if (/^https?:\/\//i.test(v)) v = new URL(v).hostname.toLowerCase();
  } catch (_) {}
  v = v.replace(/^\*\./, "").replace(/\/.*$/, "").replace(/:\d+$/, "").replace(/^\.+|\.+$/g, "");
  return v;
}
function hostOfUrl(u) {
  try { return new URL(String(u || "")).hostname.toLowerCase(); } catch (_) { return ""; }
}
function domainMatchesHost(domain, host) {
  const d = normDomain(domain), h = String(host || "").toLowerCase();
  if (!d || !h) return false;
  return h === d || h.endsWith("." + d) || d.endsWith("." + h);
}
async function getAccountStore() {
  const s = await chrome.storage.local.get({ siteAccounts: [], allowPasswordAutoFill: true });
  return {
    siteAccounts: Array.isArray(s.siteAccounts) ? s.siteAccounts : [],
    allowPasswordAutoFill: s.allowPasswordAutoFill !== false
  };
}
function _accountMeta(item, urls) {
  const domains = Array.isArray(item.domains) ? item.domains.map(normDomain).filter(Boolean) : [];
  const hosts = (urls || []).map(hostOfUrl).filter(Boolean);
  const matched = domains.some((d) => hosts.some((h) => domainMatchesHost(d, h)));
  return {
    id: String(item.id || ""),
    label: String(item.label || domains[0] || item.username || "未命名账号"),
    domains,
    username: String(item.username || ""),
    note: String(item.note || ""),
    auto_login: item.autoLogin !== false,
    matched
  };
}
async function listAccountsMeta(urls, onlyMatched) {
  const store = await getAccountStore();
  const list = store.siteAccounts.map((it) => _accountMeta(it, urls));
  return onlyMatched ? list.filter((x) => x.matched) : list;
}
async function saveAccountItem(raw) {
  if (!raw || typeof raw !== "object") return { ok: false, error: "参数无效" };
  const store = await getAccountStore();
  const arr = store.siteAccounts.slice();
  const rawDomains = Array.isArray(raw.domains) ? raw.domains : String(raw.domains || "").split(/[,，\s;；]+/);
  const domains = Array.from(new Set(rawDomains.map(normDomain).filter(Boolean)));
  const username = String(raw.username || "").trim();
  const idRaw = String(raw.id || "").trim();
  let idx = idRaw ? arr.findIndex((x) => x && x.id === idRaw) : -1;
  if (idx < 0) {
    // 0.19.1：未传 id 时按「同用户名 + 域名重叠」自动去重覆盖更新
    idx = arr.findIndex((x) => x && String(x.username || "").trim() === username && Array.isArray(x.domains) && x.domains.some((d) => domains.includes(normDomain(d))));
  }
  const prev = idx >= 0 ? arr[idx] : null;
  const id = idRaw || (prev && prev.id ? String(prev.id) : ("acct_" + Math.random().toString(36).slice(2, 10)));
  const pwdInput = raw.password != null ? String(raw.password) : "";
  const password = pwdInput !== "" ? pwdInput : (prev ? String(prev.password || "") : "");
  if (!domains.length) return { ok: false, error: "请至少填写一个域名（如 example.com）" };
  if (!username) return { ok: false, error: "请填写登录账号" };
  if (!password) return { ok: false, error: "请填写登录密码" };
  const entry = {
    id,
    label: String(raw.label || "").trim() || domains[0],
    domains,
    username,
    password,
    note: String(raw.note || "").trim().slice(0, 120),
    autoLogin: raw.autoLogin !== false,
    updatedAt: Date.now()
  };
  if (idx >= 0) arr[idx] = entry; else arr.push(entry);
  await chrome.storage.local.set({ siteAccounts: arr });
  return { ok: true, id, accounts: arr };
}
async function deleteAccountItem(id) {
  const key = String(id || "").trim();
  const store = await getAccountStore();
  const arr = store.siteAccounts.filter((x) => x && x.id !== key);
  await chrome.storage.local.set({ siteAccounts: arr });
  return { ok: true, accounts: arr };
}
function pickAccount(accounts, urls, accountId, query) {
  const list = Array.isArray(accounts) ? accounts : [];
  const aid = String(accountId || "").trim();
  if (aid) {
    const hit = list.find((x) => x && x.id === aid);
    if (hit) return hit;
  }
  const q = String(query || "").trim().toLowerCase();
  if (q) {
    const hit = list.find((x) => x && (
      String(x.label || "").toLowerCase().includes(q)
      || String(x.username || "").toLowerCase().includes(q)
      || (Array.isArray(x.domains) && x.domains.some((d) => String(d || "").toLowerCase().includes(q)))
    ));
    if (hit) return hit;
  }
  const hosts = Array.from(new Set((urls || []).map(hostOfUrl).filter(Boolean)));
  let best = null, bestScore = 0;
  for (const item of list) {
    if (!item || item.autoLogin === false) continue;
    const domains = Array.isArray(item.domains) ? item.domains.map(normDomain).filter(Boolean) : [];
    for (const d of domains) {
      for (const h of hosts) {
        let score = 0;
        if (h === d) score = 100 + d.length;
        else if (h.endsWith("." + d)) score = 50 + d.length;
        else if (d.endsWith("." + h)) score = 20 + h.length;
        if (score > bestScore) { bestScore = score; best = item; }
      }
    }
  }
  return best;
}
async function getAllFrameUrls(tabId, fallbackUrl) {
  const out = [];
  if (fallbackUrl) out.push(String(fallbackUrl));
  try {
    const res = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true }, world: "ISOLATED",
      func: function () { try { return location.href; } catch (_) { return ""; } }
    });
    for (const r of (res || [])) {
      if (r && r.result && out.indexOf(r.result) < 0) out.push(String(r.result));
    }
  } catch (_) {}
  return out;
}
async function probeLoginStatesAllFrames(tabId) {
  try { await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, world: "ISOLATED", files: ["page_ops.js"] }); } catch (_) {}
  try {
    const res = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true }, world: "ISOLATED",
      func: _pageCall, args: ["login_state", []]
    });
    return (res || []).filter((x) => x && x.result && x.result.ok).map((x) => Object.assign({ frameId: x.frameId }, x.result));
  } catch (_) {
    return [];
  }
}
async function frameItems(tabId, maxClicks, spec) {
  // allFrames：先把 page_ops.js 注入每个帧，再逐帧收集可点元素；主帧（frameId 0）已有 items，跳过
  try { await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, world: "ISOLATED", files: ["page_ops.js"] }); } catch (_) {}
  let out = [];
  try {
    const res = await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, world: "ISOLATED", func: _pageCall, args: ["frame_items", [maxClicks || 60, spec || {}]] });
    out = (res || []).filter((x) => x && x.frameId !== 0 && x.result && !x.result.skip && (x.result.ok || x.result.not_ready)).map((x) => Object.assign({ frameId: x.frameId }, x.result));
  } catch (_) {}
  return out;
}
async function frameItemsReady(tabId, maxClicks, minFrames, spec) {
  // 0.15.0：跨域帧常在 open 后还没加载完（snapshot 紧跟 open 时帧尚未提交导航，allFrames 结果里就没有该帧，或 readyState=loading），
  // 以期望帧数 minFrames（主帧 rootInfo.cross_origin_iframes 或上次 _frameMap 的帧数）为准，最多等 1.5s 重试
  const want = Math.max(0, Number(minFrames) || 0);
  let out = [];
  for (let k = 0; k < 5; k++) {
    out = await frameItems(tabId, maxClicks, spec);
    if ((!out.some((x) => x.not_ready) && out.length >= want) || k === 4) break;
    await new Promise((r) => setTimeout(r, 300));
  }
  return out.filter((x) => !x.not_ready);
}
function _knownFrames(tabId) {
  const m = _frameMap[tabId] || {};
  const ids = {};
  for (const k in m) ids[m[k].frameId] = 1;
  return Object.keys(ids).length;
}
async function marksClearAll(tabId) {
  try { await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, world: "ISOLATED", files: ["page_ops.js"] }); } catch (_) {}
  try { await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, world: "ISOLATED", func: _pageCall, args: ["marks_clear", []] }); } catch (_) {}
  try { await inject(tabId, "ISOLATED", pageFn("marks_clear"), []); } catch (_) {}
}
async function _notFound(tabId, a, loc) {
  // 0.15.0：目标未找到不能静默早退——trace_dom 时同样抓页面 HTML 落夹具，并给页面错误提示
  let e = loc || { ok: false, error: "not_found" };
  try { if (a && a.trace_dom && e && !e.ok) e = await _traceDom(tabId, e); if (e && !e.ok && !e.blocked) e = await _failShot(tabId, e); await pageFx(tabId, "error", { label: "目标未找到" }); } catch (_) {}
  return e;
}
async function _traceDom(tabId, r) {
  // 0.15.0 自进化：动作失败时取页面 HTML（服务端脱敏后落盘成回归夹具）
  try { const h = await inject(tabId, "ISOLATED", pageFn("page_html"), []); if (h && h.ok && h.html) { r.page_html = h.html; r.page_url = h.url; r.page_title = h.page_title || h.title; } } catch (_) {}
  return r;
}
async function pageEval(code) {
  try {
    // v0.30.0：把模型给的代码片段包进隔离的 async Function（支持顶层 return / await，不污染页面全局词法环境，杜绝 Illegal return statement 与 const 重复声明）
    const AsyncFn = Object.getPrototypeOf(async function(){}).constructor;
    const src = String(code || "");
    let fn;
    try {
      fn = new AsyncFn('"use strict";\nreturn (\n' + src + '\n);');
    } catch (_) {
      fn = new AsyncFn('"use strict";\n' + src);
    }
    let r = await Promise.race([
      fn(),
      new Promise(function (_, rej) { setTimeout(function () { rej(new Error("eval_async_timeout")); }, 30000); })
    ]);
    if (r && (typeof r === "object" || typeof r === "function") && typeof r.then === "function") {
      r = await Promise.race([
        r,
        new Promise(function (_, rej) { setTimeout(function () { rej(new Error("eval_async_timeout")); }, 30000); })
      ]);
    }
    let out;
    try { const s = JSON.stringify(r === undefined ? null : r); out = s === undefined ? String(r) : JSON.parse(s); } catch (_) { out = String(r); }
    return { ok: true, result: out };
  } catch (e) {
    const _em = String((e && e.message) || e || "");
    if (/TrustedScript|Trusted Types|unsafe-eval|Content Security Policy|Evaluating a string as JavaScript/i.test(_em)) {
      return { ok: false, error: "eval_csp_blocked", csp_blocked: true, message: "该页面启用了 Trusted Types / CSP 策略，禁止动态执行 JS 字符串。请改用 browser_extract / browser_snapshot / browser_click 等结构化工具，不要重复尝试 browser_eval。" };
    }
    return { ok: false, error: _em };
  }
}

// ---- 0.8.0 声明式页面规格（page_specs/*.json，扩展源读取）：按 urlPattern 匹配当前 URL，返回给页面面板/侧栏
const PAGE_SPEC_FILES = Array.isArray(RUNTIME_CFG.pageSpecs) ? RUNTIME_CFG.pageSpecs : ["baidu_search.json"];
let _specCache = null;
async function loadPageSpecs() {
  if (_specCache) return _specCache;
  const out = [];
  for (const f of PAGE_SPEC_FILES) {
    try {
      const r = await fetch(chrome.runtime.getURL("page_specs/" + f));
      if (r.ok) { const s = await r.json(); if (s && s.urlPattern) out.push(s); }
    } catch (_) {}
  }
  _specCache = out;
  return out;
}
function specMatches(spec, url) { try { return new RegExp(String(spec.urlPattern), "i").test(String(url || "")); } catch (_) { return false; } }
async function pageSpecFor(url) {
  const specs = await loadPageSpecs();
  const hit = specs.find((s) => specMatches(s, url));
  return hit ? { ok: true, spec: hit, all: specs.map((s) => s.id) } : { ok: false, error: "no spec for url", spec: null, all: specs.map((s) => s.id) };
}

// ---- 0.6.0 遥测：把每个动作拆成 观察（定位/读快照）/ 动作（点击输入滚动）/ 等待（settle/wait）
// 返回给模型的结果带 telemetry，step 事件带 t_observe/t_act/t_wait，真是瓶颈就能按数据改（P7）。
let _tel = { observe_ms: 0, act_ms: 0, wait_ms: 0 };
async function _observe(p) { const s = Date.now(); try { return await p; } finally { _tel.observe_ms += Date.now() - s; } }
const _actTsMap = {};
let _curOpTabId = 0;
async function _act(p) { const s = Date.now(); try { return await p; } finally { _tel.act_ms += Date.now() - s; try { _actTsMap[Number(_curOpTabId || 0)] = Date.now(); } catch (_) {} } }
async function _wait(ms) { const s = Date.now(); await sleep(ms); _tel.wait_ms += Date.now() - s; }
// 页面稳定：page_ops.waitready（readyState=complete + 条件/静默窗口，Promise 返回）；页面禁止注入时退化成短 sleep
async function settle(tabId, spec, timeoutMs) {
  const s = Date.now();
  const bud = Math.max(60, Number(timeoutMs) || 1200);
  const sp = Object.assign({ net_idle_ms: 0, interactive: true }, spec || {});
  try {
    const _inTo = Math.max(900, bud + 300);
    const r = await _withTimeout(inject(tabId, "ISOLATED", pageFn("waitready"), [sp, bud], { timeoutMs: _inTo, noBadMark: true }), Math.max(900, bud + 500), "settle_timeout");
    _tel.wait_ms += Date.now() - s;
    return r || { ok: false };
  } catch (_) { _tel.wait_ms += Date.now() - s; return { ok: false }; }
}
// 0.15.0 动作验证：操作前后各读一次页面指纹（probe），比较 URL/标题/正文/表单/元素数，告诉模型「变没变」
async function _probe(tabId, frameId) {
  let main = null;
  try { main = await inject(tabId, "ISOLATED", pageFn("probe"), []); } catch (_) { main = null; }
  if (!frameId) return main;
  let fr = null;
  try { fr = await injectAt(tabId, "probe", [], frameId); } catch (_) { fr = null; }
  if (!fr) return main;
  return Object.assign({}, main || {}, {
    frame_sig: fr.sig,
    frame_vsum: fr.vsum,
    frame_len: fr.len,
    frame_head: fr.head,
    frame_url: fr.url
  });
}
async function _stepShot(tabId, r) {
  // 0.15.0 逐步截图：shot=true 时动作后截一张当前可见页，交给侧栏回放（base64 不进模型上下文）
  try {
    const t = await chrome.tabs.get(tabId);
    const d = await chrome.tabs.captureVisibleTab(t.windowId, { format: "jpeg", quality: 50 });
    if (d) r.image = d;
  } catch (_) {}
  return r;
}
async function _failShot(tabId, r) {
  // 0.16.0 失败自动截图：目标未找到 / 被遮挡 / 写入未生效 时截当前可见页（不激活标签页；后台标签截不到就不带图），服务端落盘到 fixtures/shots
  try {
    const t = await chrome.tabs.get(tabId);
    if (t.active) { const d = await chrome.tabs.captureVisibleTab(t.windowId, { format: "jpeg", quality: 40 }); if (d && !r.image) { r.image = d; r.shot_fail = true; } }
  } catch (_) {}
  return r;
}
async function _shadowPierce(tabId, r, maxChars) {
  // 0.16.0 closed shadow root 穿透：page_ops 的 deepRoots 只能进 open shadow；这里临时 attach chrome.debugger，用 CDP DOM.getDocument(depth:-1, pierce:true)
  // 读闭合影子树里的文本与控件（只读；attach 期间浏览器顶部会显示「已开始调试此浏览器」提示条，用完立即 detach）
  const out = { shadow_roots: 0, shadow_items: [], shadow_text: "" };
  try {
    await chrome.debugger.attach({ tabId }, "1.3");
    try {
      const doc = await chrome.debugger.sendCommand({ tabId }, "DOM.getDocument", { depth: -1, pierce: true });
      const texts = [], items = [];
      let roots = 0;
      const walk = (n, inShadow, pn) => {
        if (!n) return;
        const isShadow = !!n.shadowRootType;
        if (isShadow) roots += 1;
        const nm = String(n.nodeName || "").toUpperCase();
        if (n.nodeType === 3 && inShadow) {
          if (pn !== "STYLE" && pn !== "SCRIPT") { const d = String(n.nodeValue || "").trim(); if (d) texts.push(d); }   // 影子树里的 <style>/<script> 文本不算页面内容（扩展自己的提示层影子根会带样式）
        } else if (n.nodeType === 1 && inShadow) {
          if (nm === "A" || nm === "BUTTON" || nm === "INPUT" || nm === "SELECT" || nm === "TEXTAREA") {
            let attrs = n.attributes || {};
            if (Array.isArray(attrs)) { attrs = {}; const arr = n.attributes || []; for (let i = 0; i + 1 < arr.length; i += 2) attrs[arr[i]] = arr[i + 1]; }
            const own = (n.children || []).filter((c) => c && c.nodeType === 3).map((c) => String(c.nodeValue || "").trim()).join(" ");
            const lab = attrs["aria-label"] || attrs.placeholder || (nm === "INPUT" ? attrs.value : "") || own;
            if (items.length < 20) items.push({ tag: nm.toLowerCase(), type: attrs.type || undefined, text: String(lab).slice(0, 40) });
          }
        }
        for (const c of (n.children || [])) walk(c, inShadow || isShadow, nm);
        if ((n.shadowRoots || []).length) {
          // 扩展自己注入的提示层 / 光效 / 编号层（宿主 id 以 __yh 开头）是 open shadow，不算页面内容
          let ha = n.attributes || {}; if (Array.isArray(ha)) { ha = {}; const arr = n.attributes || []; for (let i = 0; i + 1 < arr.length; i += 2) ha[arr[i]] = arr[i + 1]; }
          if (!String(ha.id || "").startsWith("__yh")) { for (const c of n.shadowRoots) walk(c, true, nm); }
        }
        if (n.contentDocument) walk(n.contentDocument, inShadow, nm);
      };
      walk(doc && doc.root ? doc.root : doc, false);   // sendCommand 返回 {root}，要从 root 走（真浏览器测试抓出：传 doc 本身会一个节点都遍历不到）
      out.shadow_roots = roots; out.shadow_items = items;
      out.shadow_text = texts.join(" ").replace(/\s+/g, " ").slice(0, 600);
    } finally { try { await chrome.debugger.detach({ tabId }); } catch (_) {} }
    if (out.shadow_text) {
      let txt = String(r.text || "");
      const cap = Math.max(200, Math.min(Number(maxChars) || 3500, 6000));
      if (txt.length + out.shadow_text.length + 10 > cap) r.text_more = true;
      r.text = (txt + "\n[shadow] " + out.shadow_text).slice(0, cap);
    }
  } catch (e) {
    const msg = String(e && e.message || e);
    out.error = /Another debugger|already attached|Cannot attach|debugger/i.test(msg) ? "debugger_attached" : msg.slice(0, 120);
  }
  r.shadow = out;
  return r;
}
const SIDE_EFFECT_RE = /(提交|支付|付款|下单|结算|确认购买|立即购买|删除|移除|清空|卸载|发送|发布|发货|退款|退货|注销|转账|充值|绑定|解绑|授权|确认支付|submit|pay|checkout|purchase|order|delete|remove|clear|send|publish|refund|transfer)/i;
function _isSideEffectClick(a, r) {
  if (a && (a.no_retry === true || a.double === true)) return true;
  if (r && r.target && String(r.target.type || "").toLowerCase() === "submit") return true;
  const txt = [a && a.text, a && a.selector, r && r.target && r.target.text].filter(Boolean).join(" ");
  return SIDE_EFFECT_RE.test(txt);
}
async function _locateWithRetry(tabId, fm, args, locText, maxRetries) {
  const delays = [350, 650];
  let loc = await _observe(fm ? injectAt(tabId, "locate", [fm.local, "", "", ""], fm.frameId)
                              : inject(tabId, "ISOLATED", pageFn("locate"), [args.index || 0, args.selector || "", locText || "", args.near || "", args.x != null ? Number(args.x) : null, args.y != null ? Number(args.y) : null]));
  let locRetries = 0;
  const tries = (args && args.no_retry) ? 0 : Math.min(Number(maxRetries) || 0, delays.length);
  while ((!loc || !loc.ok) && locRetries < tries && !_stopped()) {
    await _wait(delays[locRetries]);
    locRetries++;
    loc = await _observe(fm ? injectAt(tabId, "locate", [fm.local, "", "", ""], fm.frameId)
                            : inject(tabId, "ISOLATED", pageFn("locate"), [args.index || 0, args.selector || "", locText || "", args.near || "", args.x != null ? Number(args.x) : null, args.y != null ? Number(args.y) : null]));
  }
  return { loc, locRetries };
}
function _cmpProbe(p, q) {
  const v = { changed: false, url_changed: false, title_changed: false, text_changed: false, form_changed: false, dom_changed: false };
  if (p && q) {
    v.url_changed = String(p.url) !== String(q.url) || String(p.frame_url || "") !== String(q.frame_url || "");
    v.title_changed = String(p.title) !== String(q.title);
    v.text_changed = String(p.head) !== String(q.head) || Number(p.len) !== Number(q.len)
      || String(p.frame_head || "") !== String(q.frame_head || "") || Number(p.frame_len || 0) !== Number(q.frame_len || 0);
    v.form_changed = Number(p.vsum || 0) !== Number(q.vsum || 0) || Number(p.frame_vsum || 0) !== Number(q.frame_vsum || 0);
    v.dom_changed = String(p.sig) !== String(q.sig) || String(p.frame_sig || "") !== String(q.frame_sig || "");
    v.changed = v.url_changed || v.title_changed || v.text_changed || v.form_changed || v.dom_changed;
  }
  return v;
}
async function _attachVerify(tabId, pre, r, extraWait, frameId) {
  if (!r || !r.ok) return r;
  let v = _cmpProbe(pre, await _probe(tabId, frameId));
  if (!v.changed && extraWait !== false) {
    // v0.32.1 自适应等待：首轮未变只补等 220ms 轻探一次
    await _wait(220);
    const v2 = _cmpProbe(pre, await _probe(tabId, frameId));
    v2.retried = true;
    v = v2;
  }
  r.verify = v;
  if (!v.changed) r.note = r.note || "页面没有可见变化；若操作未生效，请重新 browser_snapshot 确认目标后再试，不要原样重复。";
  return r;
}

// Panic Stop：运营在侧栏点「停止」后，SW 立即拒绝后续浏览器动作，直到运营再发一条消息
let _panicUntil = 0;
function _stopped() { return Date.now() < _panicUntil; }
let relayFails = 0;

// 0.16.0 可推进功能全量：批内 open/close/vision + curTab 跟随；标签组 >8 自动折叠；wait url_contains/selector；hover/drag/scroll container 帧路由；
// verify 未变自动再探（≤1.2s）；失败自动截图（shot_fail）；snapshot pierce（chrome.debugger 读 closed shadow）；帧内元素按重要性排序并带 score。
async function browserOp(op, a) {
  a = a || {};
  try { const _ot = Number(a.tab_id || 0); if (_ot) _curOpTabId = _ot; } catch (_) {}
  // v0.33.0：每个动作前刷新一次后台/前台模式（缓存 1s 内复用），Options 切换后下一个动作立即生效
  try { await _envModeNow(); } catch (_) {}
  // v0.31.0 硬风控冷却预检：冷却期内拦截一切写入/动作/接口重放，仅放行只读感知与标签管理
  if (["open", "tabs", "snapshot", "extract", "wait", "scroll", "vision", "close", "im_map", "im_list", "im_open", "im_read", "im_sync", "read_composer"].indexOf(op) < 0) {
    if (!(op === "api" && String(a.action || "") === "list")) {
      try {
        const tid = a.tab_id || await activeTabId();
        const tab = tid ? await chrome.tabs.get(tid) : null;
        const host = _hostOf(tab && tab.url);
        if (host) {
          const cd = await getCooldownForHost(host);
          if (cd) {
            const sec = Math.max(1, Math.ceil((cd.until - Date.now()) / 1000));
            return { ok: false, tab_id: tid, error: "cooldown_active", needs_human: "cooldown", cooldown: true, host, cooldown_until: cd.until, cooldown_sec: sec, cooldown_min: Math.ceil(sec / 60), message: "站点 " + host + " 处于硬风控冷却保护期（剩余 " + Math.ceil(sec / 60) + " 分钟），已暂停自动点击/输入/页面脚本执行与接口重放以防加重风控（只读快照 extract/snapshot 仍可用）。如需提前恢复，请运营在侧栏冷却卡手动确认解除。" };
          }
        }
      } catch (_) {}
    }
  }
  // v0.32.1 卡死页熔断短路：某标签刚发生注入/操作超时后 12s 内，对该页的 DOM/JS 操作直接 1ms 短路返回（不排队、不等超时）。
  // tabs / open / close 不执行页面脚本（或仅导航），始终放行，方便立刻换标签或刷新恢复。
  if (_PAGEJS_OPS[op] || (op === "wait" && (a.network_idle !== false || a.selector || a.text))) {
    try {
      const _btid = a.tab_id || await activeTabId();
      if (_tabIsBad(_btid)) {
        return { ok: false, error: "tab_unresponsive", timeout_scope: "tab_breaker", retryable: false, tab_id: _btid,
                 message: "目标标签页（tab_id=" + _btid + "）脚本刚发生超时，已启用短路保护防止整队卡死。请先用 browser_tabs 查看标签列表，用 browser_open 在该标签重新导航刷新或换标签页继续任务，切勿连续重发 snapshot/click。" };
      }
    } catch (_) {}
  }
  if (op === "open" && a.tab_id) _clearTabBad(Number(a.tab_id));
  // BP_STUCK_GUARD_V1：只读输入框残留探测（供 run_chat 收尾核对未发出文字，不抢前台焦点、零点击零写入）
  if (op === "read_composer") {
    try {
      const tid = Number(a.tab_id || 0) || (await activeTabId());
      if (!tid) return { ok: false, error: "no_tab_id" };
      const rr = await inject(tid, "ISOLATED", (args) => {
        try {
          const sel = args[0], txt = args[1], idx = args[2];
          const pickEd = (n) => (n && (n.isContentEditable || n.tagName === "INPUT" || n.tagName === "TEXTAREA")) ? n : null;
          let el = null;
          if (sel) { try { el = document.querySelector(sel); } catch (_) {} }
          if (!el) {
            const ae = pickEd(document.activeElement);
            if (ae) {
              const av = String(ae.isContentEditable ? (ae.textContent || "") : (ae.value || ""));
              if (!txt || av.indexOf(txt.slice(0, Math.min(8, txt.length))) >= 0) el = ae;
            }
          }
          if (!el) {
            const eds = Array.from(document.querySelectorAll("textarea, [contenteditable=true], [contenteditable=''], input[type=text]")).map(pickEd).filter(Boolean);
            for (const cand of eds) {
              const cv = String(cand.isContentEditable ? (cand.textContent || "") : (cand.value || ""));
              if (txt && cv.indexOf(txt.slice(0, Math.min(12, txt.length))) >= 0) { el = cand; break; }
            }
            if (!el && eds.length) el = eds[0];
          }
          if (!el) return { ok: false, error: "composer_not_found" };
          const v = String(el.isContentEditable ? (el.textContent || "") : (el.value != null ? el.value : ""));
          const still = (v.trim().length > 0) && (txt ? v.indexOf(txt.slice(0, Math.min(12, txt.length))) >= 0 : v.trim().length > 0);
          return { ok: true, still: still, len: v.length, preview: v.slice(0, 60), tab_id: tid };
        } catch (e) { return { ok: false, error: String((e && e.message) || e) }; }
      }, [String(a.selector || ""), String(a.text || ""), (a.index != null ? Number(a.index) : null)], { timeoutMs: 2500, noBadMark: true });
      return rr && typeof rr === "object" ? rr : { ok: false, error: "read_composer_empty" };
    } catch (e) { return { ok: false, error: String((e && e.message) || e) }; }
  }

  // 0.7.0 Macro-Batching：一次 relay 里顺序跑多步（最多 12 步，遇错即停，聚合四段 telemetry），减少模型往返
  if (op === "do" || op === "batch") {
    const spec = a || {};
    const steps = Array.isArray(spec.steps) ? spec.steps.slice(0, 12) : [];
    const t0 = Date.now();
    const tel = { observe_ms: 0, act_ms: 0, wait_ms: 0 };
    const results = [];
    let okAll = steps.length > 0;
    let curTab = Number(spec.tab_id) || null;   // 0.16.0：批内 open 的标签页自动成为后续步骤的 tab_id（close 关闭它）
    let prevBatchActionAt = 0;
    for (let i = 0; i < steps.length; i++) {
      const s = steps[i] || {};
      if (_stopped()) { results.push({ op: String(s.op || ""), ok: false, error: "运营已停止操作", stopped: true }); okAll = false; break; }
      const sop = String(s.op || ""), sargs = Object.assign({}, s.args || {});
      if (!sargs.tab_id && curTab != null && ((sop !== "open" && sop !== "tabs") || (sop === "open" && sargs.action && sargs.action !== "goto"))) sargs.tab_id = curTab;
      if (s.backend && !sargs.backend) sargs.backend = s.backend;
      if (["click", "type", "key", "hover", "drag", "open"].indexOf(sop) >= 0 && prevBatchActionAt) {
        try {
          const btid = sargs.tab_id || curTab || 0;
          const isSt = btid ? await isStealthTab(btid) : false;
          const polB = await getExecPolicy();
          const minGap = isSt ? polB.stealthPaceMs + Math.floor(Math.random() * 900) : 90 + Math.floor(Math.random() * 120);
          const gapNow = Date.now() - prevBatchActionAt;
          if (gapNow < minGap) await sleep(minGap - gapNow);
        } catch (_) {}
      }
      const _btidSub = Number(sargs.tab_id || curTab || spec.tab_id || 0) || 0;
      let r = null;
      if (_btidSub && (_PAGEJS_OPS[sop] || (sop === "wait" && sargs.network_idle !== false)) && _tabIsBad(_btidSub)) {
        r = { ok: false, error: "tab_unresponsive", timeout_scope: "tab_breaker", retryable: false, tab_id: _btidSub, message: "目标标签页刚超时无响应，批量任务已短路停止，避免后续步骤排大队。" };
      } else {
        const _subB = sop === "open" ? (Number(sargs.timeout_ms || 8000) + 3000) : (sop === "wait" ? (Number(sargs.ms || 2000) + 4000) : 6500);
        try {
          r = await _withTimeout(browserOp(sop, sargs), Math.min(20000, Math.max(4500, _subB)), "step_timeout");
        } catch (_eSub) {
          if (String((_eSub && _eSub.message) || "") === "step_timeout" && _btidSub && sop !== "wait") _markTabBad(_btidSub, 12000);
          r = { ok: false, error: "step_timeout", timeout_scope: "sub_step", message: "批量中第 " + (i + 1) + " 步（" + sop + "）超过子步时限已中止" };
        }
      }
      if (["click", "type", "key", "hover", "drag", "open"].indexOf(sop) >= 0) prevBatchActionAt = Date.now();
      if (sop === "open" && r && r.ok && r.tab && r.tab.id) curTab = r.tab.id;
      if (sop === "close" && r && r.ok) curTab = null;
      const t = (r && r.telemetry) || {};
      tel.observe_ms += t.observe_ms || 0; tel.act_ms += t.act_ms || 0; tel.wait_ms += t.wait_ms || 0;
      if (r && typeof r === "object" && r.tab_id == null && sargs.tab_id) r.tab_id = sargs.tab_id;
      results.push(Object.assign({ op: String(s.op || "") }, r || {}));
      if (sop === "snapshot" && r && r.ok && r.capabilities && (r.capabilities.risk_level === "hard" || r.capabilities.hard_risk)) {
        okAll = false;
        const htid = curTab || sargs.tab_id;
        const hhost = _hostOf(r.url);
        const hcd = hhost ? await triggerCooldown(htid, hhost, r.capabilities.risk_reason || "hard_snapshot") : null;
        return { ok: false, needs_human: "hard_risk", hard_risk: true, risk_level: "hard", error: "hard_risk_block", host: hhost, cooldown_until: hcd ? hcd.until : undefined, cooldown_sec: hcd ? Math.ceil((hcd.until - Date.now()) / 1000) : undefined, message: "页面检测到平台硬风控/限制访问提示（非普通滑块），已自动开启保护性冷却并断开调试器。请勿立即点击重试，需由运营在侧栏冷却卡确认解除。", results: results, steps_done: results.length, telemetry: { total_ms: Date.now() - t0, observe_ms: tel.observe_ms, act_ms: tel.act_ms, wait_ms: tel.wait_ms } };
      }
      if (sop === "snapshot" && r && r.ok && r.capabilities && r.capabilities.verification_overlay) {
        okAll = false;
        return { ok: false, needs_human: "verification", message: "当前页面检测到安全验证/滑块弹层，请在页面中手动完成验证，完成后点击下方按钮继续。", results: results, steps_done: results.length, telemetry: { total_ms: Date.now() - t0, observe_ms: tel.observe_ms, act_ms: tel.act_ms, wait_ms: tel.wait_ms } };
      }
      if (!(r && r.ok)) {
        okAll = false;
        if (r && r.needs_human) {
          const nhOut = { ok: false, needs_human: r.needs_human, error: r.error || "", message: r.message || "", results: results, steps_done: results.length, telemetry: { total_ms: Date.now() - t0, observe_ms: tel.observe_ms, act_ms: tel.act_ms, wait_ms: tel.wait_ms } };
          for (const kk of ["cooldown_until", "cooldown_sec", "cooldown_min", "host", "risk_level", "risk_reason", "hard_risk"]) { if (r[kk] !== undefined) nhOut[kk] = r[kk]; }
          return nhOut;
        }
        // 0.21.0 透传失败子步骤的关键诊断信息（错误原因、遮挡与弹窗关闭坐标），避免上层只看到笼统的 ok=false
        const failOut = { ok: false, results: results, steps_done: results.length, telemetry: { total_ms: Date.now() - t0, observe_ms: tel.observe_ms, act_ms: tel.act_ms, wait_ms: tel.wait_ms } };
        if (r) {
          if (r.error) failOut.error = r.error;
          if (r.stopped) failOut.stopped = true;
          if (r.covered) failOut.covered = true;
          if (r.dismiss_targets) failOut.dismiss_targets = r.dismiss_targets;
          if (r.top_layer_title) failOut.top_layer_title = r.top_layer_title;
          if (r.hint) failOut.hint = r.hint;
          for (const kk of ["cooldown_until", "cooldown_sec", "cooldown_min", "host", "risk_level", "hard_risk"]) { if (r[kk] !== undefined) failOut[kk] = r[kk]; }
        }
        return failOut;
      }
    }
    return { ok: okAll, tab_id: curTab != null ? curTab : undefined, results: results, steps_done: results.length, telemetry: { total_ms: Date.now() - t0, observe_ms: tel.observe_ms, act_ms: tel.act_ms, wait_ms: tel.wait_ms } };
  }
  _tel = { observe_ms: 0, act_ms: 0, wait_ms: 0 };
  const t0 = Date.now();
  let out;
  if (_stopped()) out = { ok: false, error: "运营已停止操作", stopped: true };
  else {
    try { out = await _browserOp(op, a); }
    catch (_eNav) {
      const _mNav = String((_eNav && _eNav.message) || _eNav || '');
      if (/Frame with ID \d+.*(removed|detached)|Execution context was destroyed|The frame was removed|Cannot find context with specified id|Inspected target navigated or closed/i.test(_mNav)) {
        out = { ok: false, error: 'navigation_in_progress', code: 'frame_swapped', timeout_scope: 'navigation', retryable: true, tab_id: (a && a.tab_id) || null,
                message: '页面正在跳转或刷新（旧文档已销毁，属于正常导航过程而非卡死）。请先 browser_wait(ms=800, network_idle=false) 等约 0.8 秒，再 browser_snapshot 确认新页面 URL 后继续；不要重复点击同一按钮。' };
      } else {
        throw _eNav;
      }
    }
  }
  // v0.32.0 组件飞轮：卡点上报中心挖掘，命中已验证生效配方时自动自愈并重试原动作一次
  if ((op === "click" || op === "type" || op === "key") && out && typeof ComponentFlywheel !== "undefined" && !(a && (a.no_flywheel || a._flywheel_heal))) {
    try {
      const _fw = await ComponentFlywheel.maybeSelfHeal(op, a, out, {
        retryOp: async (rop, rargs) => await browserOp(rop, Object.assign({}, rargs, { no_flywheel: true, _flywheel_heal: true }))
      });
      if (_fw && _fw.r) out = _fw.r;
    } catch (_) {}
  }
  // v0.31.0 硬风控后效触发：一旦识别硬风控/冷却锁，立即设站点冷却并断开 CDP
  if (out && typeof out === "object" && (out.risk_level === "hard" || out.hard_risk || out.needs_human === "hard_risk" || out.error === "hard_risk_block" || (op === "snapshot" && out.capabilities && (out.capabilities.risk_level === "hard" || out.capabilities.hard_risk)))) {
    try {
      const tid = out.tab_id || a.tab_id || await activeTabId();
      const tab = tid ? await chrome.tabs.get(tid) : null;
      const host = out.host || _hostOf((tab && tab.url) || out.url || "");
      if (host) {
        const cd = await triggerCooldown(tid, host, out.risk_reason || "hard_risk");
        if (cd) {
          out.cooldown_until = cd.until;
          out.cooldown_sec = Math.max(1, Math.ceil((cd.until - Date.now()) / 1000));
          out.cooldown_min = Math.ceil(out.cooldown_sec / 60);
          out.host = host;
        }
      }
    } catch (_) {}
  }
  if (out && typeof out === "object") out.telemetry = { total_ms: Date.now() - t0, observe_ms: _tel.observe_ms, act_ms: _tel.act_ms, wait_ms: _tel.wait_ms };
  return out;
}

async function _browserOp(op, a) {
  a = a || {};
  switch (op) {
    case "open": {
      const action = String(a.action || "goto").toLowerCase();
      if (action === "back" || action === "forward" || action === "reload") {
        const tabId = a.tab_id || await activeTabId();
        await assertWebTab(tabId);
        await followTab(tabId, action === "back" ? "返回上一页" : (action === "forward" ? "前进" : "刷新页面"));
        delete _frameMap[tabId];
        try {
          if (action === "back") await chrome.tabs.goBack(tabId);
          else if (action === "forward") await chrome.tabs.goForward(tabId);
          else await chrome.tabs.reload(tabId);
        } catch (e) {
          const msg = String((e && e.message) || e || "");
          if (action === "back" || action === "forward") {
            const hl = await inject(tabId, "MAIN", function (act) {
              const before = location.href, len = history.length;
              if (len > 1) { if (act === "back") history.back(); else history.forward(); }
              return { len, before };
            }, [action]).catch(() => ({ len: 0 }));
            if (!(hl && hl.len > 1)) {
              await pageFx(tabId, "done", { label: "无法执行导航" });
              return { ok: false, action, error: /history|next page/i.test(msg) ? "no_history" : msg };
            }
            await sleep(250);
          } else {
            await pageFx(tabId, "done", { label: "无法执行导航" });
            return { ok: false, action, error: msg };
          }
        }
        await sleep(120);   // 等 Chrome 进入 loading 状态，避免 waitComplete 读到导航前的旧 complete 状态导致返回旧 URL
        const wc = await waitComplete(tabId, a.timeout_ms || 8000);
        const t2 = await chrome.tabs.get(tabId);
        const _stOpen1 = await settle(tabId, { quiet_ms: 80 }, 500);
        await pageFx(tabId, "done", { label: action === "back" ? "已返回上一页" : (action === "forward" ? "已前进到下一页" : "已刷新页面") });
        if (!wc && !(_stOpen1 && _stOpen1.ok)) {
          return { ok: false, error: "page_load_timeout", code: "page_load_timeout", timeout_scope: "navigation", retryable: true, action, wait_timed_out: true, tab: { id: t2.id, url: t2.url, title: t2.title, pendingUrl: t2.pendingUrl || "" }, message: '导航/刷新指令已下发，但页面在限时内仍未加载完成（原文档脚本可能仍在阻塞）。请先 browser_wait(ms=1200, network_idle=false) 等 1.2 秒，再 browser_snapshot 确认新页面 URL；若 URL 未变可再执行一次 browser_open(action=reload, tab_id 指定当前标签)，不要直接点击或输入。' };
        }
        return { ok: true, action, wait_timed_out: wc ? undefined : true, tab: { id: t2.id, url: t2.url, title: t2.title, pendingUrl: t2.pendingUrl || "" } };
      }
      if (a.tab_id) {
        const tabId = Number(a.tab_id);
        await assertWebTab(tabId);
        if (a.active !== false) await followTab(tabId, "打开页面");
        delete _frameMap[tabId];
        const tCur = await chrome.tabs.update(tabId, { url: a.url, active: a.active !== false && _mayBringToFront("ai") });
        if (a.active !== false && tCur && Number.isInteger(tCur.groupId) && tCur.groupId >= 0) {
          try { await chrome.tabGroups.update(tCur.groupId, { collapsed: false }); } catch (_) {}
        }
        const wc = await waitComplete(tabId, a.timeout_ms || 8000);
        const t2 = await chrome.tabs.get(tabId);
        const _stOpen2 = await settle(tabId, { quiet_ms: 80 }, 500);
        if (a.active !== false) await followTab(tabId, "页面已就绪");
        await pageFx(tabId, "start", { label: "已打开页面", thinking: true });
        await pageFx(tabId, "done", { label: "页面已就绪" });
        const _uOk2 = !a.url || (_normUrlNoHash(String(t2.url || "")) === _normUrlNoHash(String(a.url)));
        if (!_uOk2 || (!wc && !(_stOpen2 && _stOpen2.ok))) {
          return { ok: false, error: "page_load_timeout", code: "page_load_timeout", timeout_scope: "navigation", retryable: true, action: "goto", wait_timed_out: true, url_matches_target: _uOk2, tab: { id: t2.id, url: t2.url, title: t2.title, pendingUrl: t2.pendingUrl || "" }, message: '页面跳转指令已下发，但目标页面尚未完成跳转/就绪（当前 URL 仍是旧页或加载超时）。请先 browser_wait(ms=1200, network_idle=false) 等 1.2 秒，再 browser_snapshot 确认 URL 是否已变为目标地址，再决定点击或重新打开；不要直接连点。' };
        }
        return { ok: true, action: "goto", reused_tab: true, wait_timed_out: wc ? undefined : true, tab: { id: t2.id, url: t2.url, title: t2.title, pendingUrl: t2.pendingUrl || "" } };
      }
      let winId;
      try { const w = await chrome.windows.getLastFocused({ windowTypes: ["normal"] }); winId = w && w.id; } catch (_) {}
      // 0.29.0 智能标签页复用：同 URL 精确命中直接切过去；reuse=true 时优先复用同站点已有标签（避免重复开一堆窗口）
      if (a.active !== false && a.new_tab !== true) {
        try {
          const winTabs = await chrome.tabs.query(winId != null ? { windowId: winId } : { currentWindow: true });
          const wantNorm = _normUrlNoHash(a.url);
          const wantHost = hostOfUrl(a.url);
          const gids = await aiGroupIds();
          const exact = winTabs.find((x) => _normUrlNoHash(x.url) === wantNorm);
          if (exact) {
            await followTab(exact.id, "切换到已打开页面");
            try { await _bringToFront(exact.id, "ai"); } catch (_) {}
            await pageFx(exact.id, "start", { label: "已切换到目标页", thinking: true });
            await pageFx(exact.id, "done", { label: "页面已就绪" });
            return { ok: true, action: "goto", reused_tab: true, reused_exact: true, tab: { id: exact.id, url: exact.url, title: exact.title, pendingUrl: exact.pendingUrl || "", group_id: exact.groupId } };
          }
          if (a.reuse === true && wantHost) {
            let targetTab = winTabs.find((x) => gids.has(x.groupId) && hostOfUrl(x.url) === wantHost)
              || winTabs.find((x) => x.active && hostOfUrl(x.url) === wantHost)
              || winTabs.find((x) => hostOfUrl(x.url) === wantHost);
            if (!targetTab) {
              const aiTabs = winTabs.filter((x) => gids.has(x.groupId));
              if (aiTabs.length >= 3) targetTab = aiTabs.find((x) => x.active) || aiTabs[aiTabs.length - 1];
            }
            if (targetTab) {
              const tidR = targetTab.id;
              delete _frameMap[tidR];
              await followTab(tidR, "复用标签页跳转");
              const tCurR = await chrome.tabs.update(tidR, { url: a.url, active: _mayBringToFront("ai") });
              if (tCurR && Number.isInteger(tCurR.groupId) && tCurR.groupId >= 0) {
                try { await chrome.tabGroups.update(tCurR.groupId, { collapsed: false }); } catch (_) {}
              }
              const wcR = await waitComplete(tidR, a.timeout_ms || 8000);
              const t2R = await chrome.tabs.get(tidR);
              const _stOpen3 = await settle(tidR, { quiet_ms: 80 }, 500);
              await followTab(tidR, "页面已就绪");
              const _uOkR = !a.url || (_normUrlNoHash(String(t2R.url || "")) === _normUrlNoHash(String(a.url)));
              if (!_uOkR || (!wcR && !(_stOpen3 && _stOpen3.ok))) {
                return { ok: false, error: "page_load_timeout", code: "page_load_timeout", timeout_scope: "navigation", retryable: true, action: "goto", wait_timed_out: true, url_matches_target: _uOkR, tab: { id: t2R.id, url: t2R.url, title: t2R.title, pendingUrl: t2R.pendingUrl || "" }, message: '页面跳转指令已下发，但目标页面尚未完成跳转/就绪（当前 URL 仍是旧页或加载超时）。请先 browser_wait(ms=1200, network_idle=false) 等 1.2 秒，再 browser_snapshot 确认 URL 是否已变为目标地址，再决定点击或重新打开；不要直接连点。' };
              }
              await pageFx(tidR, "start", { label: "已打开页面", thinking: true });
              await pageFx(tidR, "done", { label: "页面已就绪" });
              return { ok: true, action: "goto", reused_tab: true, wait_timed_out: wcR ? undefined : true, tab: { id: t2R.id, url: t2R.url, title: t2R.title, pendingUrl: t2R.pendingUrl || "", group_id: t2R.groupId } };
            }
          }
        } catch (_) {}
      }
      const createOpts = { url: a.url, active: a.active !== false && _mayBringToFront("ai") };
      if (winId != null) createOpts.windowId = winId;
      const t = await chrome.tabs.create(createOpts);
      const gid = await aiGroupTab(t.id, t.windowId);   // 进 AI 标签组
      // 0.23.2：前台打开时主动展开可能已折叠的 AI 标签组并激活新标签，确保用户立刻看到浏览器变化
      if (a.active !== false) {
        if (Number.isInteger(gid) && gid >= 0) {
          try { await chrome.tabGroups.update(gid, { collapsed: false }); } catch (_) {}
        }
        try { if (_mayBringToFront("ai")) await chrome.tabs.update(t.id, { active: true }); } catch (_) {}
        await followTab(t.id, "打开新页面");
      }
      // 0.16.0 标签组管理：后台打开且组内超过 8 个标签时自动折叠标签组，避免挤占标签栏（折叠后该页不可见，截图会失败属正常）
      let tabsInGroup = 0, collapsed = false;
      try {
        const all = await chrome.tabs.query({});
        tabsInGroup = all.filter((x) => x.id === t.id || (Number.isInteger(gid) && x.groupId === gid)).length;
        if (a.active === false && Number.isInteger(gid) && gid >= 0 && tabsInGroup > 8) { await chrome.tabGroups.update(gid, { collapsed: true }); collapsed = true; }
      } catch (_) {}
      const wcN = await waitComplete(t.id, a.timeout_ms || 8000);
      const t2 = await chrome.tabs.get(t.id);
      const _stOpen4 = await settle(t.id, { quiet_ms: 80 }, 500);   // DOM 可交互且无新节点变动即报就绪，慢图片/统计像素不再拖满超时
      if (a.active !== false) await followTab(t.id, "页面已就绪");
      const _uOkN = !a.url || (_normUrlNoHash(String(t2.url || "")) === _normUrlNoHash(String(a.url)));
      if (!_uOkN || (!wcN && !(_stOpen4 && _stOpen4.ok))) {
        return { ok: false, error: "page_load_timeout", code: "page_load_timeout", timeout_scope: "navigation", retryable: true, wait_timed_out: true, url_matches_target: _uOkN, tab: { id: t2.id, url: t2.url, title: t2.title, pendingUrl: t2.pendingUrl || "" }, message: '新标签页已创建但目标页面尚未加载完成。请先 browser_wait(ms=1200, network_idle=false) 等 1.2 秒，再 browser_snapshot 确认页面内容后再操作。' };
      }
      await pageFx(t.id, "start", { label: "已打开页面", thinking: true });
      await pageFx(t.id, "done", { label: "页面已就绪" });
      return { ok: true, wait_timed_out: wcN ? undefined : true, tab: { id: t2.id, url: t2.url, title: t2.title, pendingUrl: t2.pendingUrl || "", group_id: gid }, tabs_in_group: tabsInGroup, group_collapsed: collapsed || undefined };
    }
    case "tabs": {
      const ts = await chrome.tabs.query({ currentWindow: true });
      const gids = await aiGroupIds();
      return { ok: true, tabs: ts.map((t) => ({ id: t.id, url: t.url, title: t.title, active: t.active, ai_opened: gids.has(t.groupId) })) };
    }
    case "snapshot": {
      const tabId = a.tab_id || await activeTabId();
      const t = await assertWebTab(tabId);
      await followTab(tabId, "读取页面");
      const maxChars = a.max_chars || 3500;
      await pageFx(tabId, "start", { label: "正在读取页面", thinking: true });
      // 快照默认 80 个可操作元素 + 3500 字可见文本（page_ops.js 已剔除隐藏/视口外文本），需要更多由模型显式放宽
      // 0.14.0：spec 增 query（过滤 items/正文行由 page_ops 做）、tier（1 全量 / 2 去坐标 / 3 只留序号文本）、delta（只回新增）
      const spec = { viewport: !!a.viewport, query: a.query || "", tier: a.tier || 1, delta: !!a.delta, main: a.main || "", auto_scroll: a.auto_scroll || 0 };
      const _netP = inject(tabId, "MAIN", function () { return (window.__yhNetLog || []).slice(-12).map(function (e) { return { m: e.method, u: String(e.url || "").slice(0, 120), s: e.status, ms: e.ms, b: e.bytes }; }); }, []).catch(() => []);
      let r = await _observe(inject(tabId, "ISOLATED", pageFn("snapshot"), [a.max_clickable || a.max || 80, maxChars, spec]));
      // 0.14.0 跨域 iframe：page_ops 的 deepRoots 进不了跨域文档；用 allFrames 注入只读 innerText 补进 text
      if (r && r.capabilities && r.capabilities.cross_origin_iframes > 0) {
        try {
          const frs = await _execScript({
            target: { tabId, allFrames: true }, world: "ISOLATED",
            func: function () { try { return (window === window.top) ? "" : ((document.body && document.body.innerText) || "").replace(/\s+/g, " ").trim().slice(0, 1200); } catch (_) { return ""; } }
          }, 10000, "inject_timeout");
          const extra = (frs || []).filter((x) => x && x.frameId !== 0 && x.result).map((x) => x.result);
          if (extra.length) {
            let txt = String(r.text || "");
            const cap = Math.max(200, Math.min(Number(maxChars) || 3500, 6000));
            for (const tx of extra) { if (txt.length >= cap) { r.text_more = true; break; } txt += "\n[iframe] " + tx; }
            r.text = txt.slice(0, cap);
            r.iframe_text = extra.length;
          }
        } catch (_) {}
      }
      // 0.15.0 跨域 iframe 可操作：各帧元素接着主帧全局编号，_frameMap 记录帧内 local 编号供 click/type 路由
      if (!a.delta) _frameMap[tabId] = {};
      if (r && r.capabilities && r.capabilities.cross_origin_iframes > 0) {   // 注意：page_ops 的 snapshot 结果本身不带 ok（ok 由 SW 在返回时补），不能拿 r.ok 当条件
        const frames = await _observe(frameItemsReady(tabId, 60, Number(r.capabilities.cross_origin_iframes) || 0, { query: a.query || "", tier: a.tier || 1, delta: !!a.delta }));
        const map = _frameMap[tabId] = _frameMap[tabId] || {};
        let gi = (r.items || []).length, added = 0, framesTotal = 0;
        for (const fr of frames) {
          for (const it of (fr.items || [])) {
            gi += 1; added += 1;
            map[gi] = { frameId: fr.frameId, local: it.i };
            r.items.push(Object.assign({}, it, { i: gi, frame: fr.frameId, frame_url: String(fr.url || "").slice(0, 120) }));
          }
          framesTotal += Number(fr.total || (fr.items || []).length);
        }
        // items_total = 主帧未过滤总数 + 各帧总数（query / delta 只影响 items 列表，不影响总数）
        if (added) { r.items_total = (Number(r.items_total) || (r.items || []).length - added) + framesTotal; r.frames = frames.filter((x) => (x.items || []).length).length; }
      }
      // 0.16.0 closed shadow root 穿透：pierce=true 时临时 attach debugger，用 CDP DOM.getDocument(pierce) 读出闭合影子树里的文本与控件
      if (a.pierce) r = await _shadowPierce(tabId, r, maxChars);
      // 网络环（MAIN 世界）：最近 12 条 XHR/fetch 摘要，让模型知道「点完发起了什么请求 / 哪些失败」
      let net = [];
      try { net = await _netP; } catch (_) {}
      if ((!net || !net.length) && typeof NetGuard !== "undefined") { try { net = NetGuard.recent(tabId, 12) || []; } catch (_) {} }
      // 0.17.0 登录页检测：仅附带已保存账号的脱敏元数据（不含密码）
      let acctExtra = {};
      try {
        const hasPw = !!(r && r.capabilities && r.capabilities.sensitive && r.capabilities.sensitive.password_inputs > 0);
        if (hasPw || /login|signin|passport/i.test(String(t.url || ""))) {
          const urls = await getAllFrameUrls(tabId, t.url);
          const store = await getAccountStore();
          acctExtra = {
            matched_accounts: await listAccountsMeta(urls, true),
            saved_accounts_count: store.siteAccounts.length
          };
        }
      } catch (_) {}
      if (!r || typeof r !== "object") return { ok: false, error: "snapshot_page_not_ready", timeout_scope: "inject", retryable: false, tab_id: tabId, url: t.url, title: t.title, message: "页面脚本未返回有效快照（页面正在跳转、忙碌或未响应），未伪造空快照；请稍后重试或用 browser_tabs 确认标签页。" };
      await pageFx(tabId, "done", { label: "已读取 " + ((r && r.items || []).length) + " 个可操作元素" });
      const _rl = (r && r.risk_level) || (r && r.capabilities && r.capabilities.risk_level) || "none";
      return Object.assign({ ok: true, tab_id: tabId, title: t.title, url: t.url, risk_level: _rl }, r || {}, acctExtra, { net: net || [], risk_level: _rl });
    }
    case "click": {
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      await followTab(tabId, "点击元素");
      const hasCoord = a.x != null && a.y != null && !a.index && !a.selector && !a.text && !a.near;
      const fm = a.index ? ((_frameMap[tabId] || {})[a.index]) : null;   // 0.15.0 跨域帧元素 → 路由到对应 frameId
      const _preP = _probe(tabId, fm ? fm.frameId : 0);
      const cx = hasCoord ? Number(a.x) : null, cy = hasCoord ? Number(a.y) : null;
      const dbl = !!a.double;
      const locRes = await _locateWithRetry(tabId, fm, hasCoord ? Object.assign({}, a, { x: cx, y: cy }) : a, a.text || "", hasCoord ? 0 : 1);
      const pre = await _preP;
      const loc = locRes.loc, locRetries = locRes.locRetries;
      if (!loc || !loc.ok) return await _notFound(tabId, a, loc);
      const off = fm ? await frameOffset(tabId, fm.frameId) : null;
      const lbl = hasCoord ? ("坐标 (" + Math.round(cx) + "," + Math.round(cy) + ")") : (loc.target.text || loc.target.tag);
      await pageFx(tabId, "start", { label: "已锁定操作目标" });
      await pageFx(tabId, "target", Object.assign({ label: (dbl ? "双击：" : "点击：") + lbl }, offsetTarget(loc.target, off)));
      await settle(tabId, { quiet_ms: 50 }, 150);
      let r = await _act(await dispatchClickAction(tabId, fm, a, cx, cy, dbl, off));
      if (!r) r = { ok: false, error: fm ? "frame_unavailable" : "page_unavailable" };
      // 0.21.1 瞬时遮挡安全重试（首点因被遮挡未派发任何事件，零重复点击风险）：仅对非弹窗/非风控的短暂遮挡重试 1 次
      if (r && !r.ok && r.covered && !r.needs_human && !r.dismiss_targets && !a.no_retry && !_stopped()) {
        await _wait(350);
        const rc = await _act(await dispatchClickAction(tabId, fm, a, cx, cy, dbl, off));
        if (rc) { r = rc; if (r.ok) r.cover_retried = true; }
      }
      if (locRetries) r.loc_retries = locRetries;
      if (r && r.ok) await pageFx(tabId, "click", offsetTarget(r.target, off));
      const _cw = Number(a.wait_ms) || 350; await settle(tabId, { quiet_ms: 70 }, Math.max(80, Math.min(_cw, 1500)));
      if (r && r.ok) {
        const fid = fm ? fm.frameId : 0;
        const wantEscalate = a.retry_if_unchanged === true && !_isSideEffectClick(a, r);
        if (!wantEscalate) {
          // 默认被动等待复核（1.2s），绝不对已收到 click 事件的普通按钮擅自连点，防止重复搜索/点赞/下单
          r = await _attachVerify(tabId, pre, r, !(Number(a.wait_ms) >= 3000), fid);
        } else {
          r = await _attachVerify(tabId, pre, r, false, fid);
          if (r.verify && !r.verify.changed && !_stopped()) {
            await _wait(350);
            let vNow = _cmpProbe(pre, await _probe(tabId, fid));
            if (!vNow.changed && !_stopped()) {
              const retryLog = [];
              const r2 = await _act(fm ? injectAt(tabId, "click_fallback", [fm.local, "", "", "", null, null, "native"], fm.frameId)
                                       : inject(tabId, "ISOLATED", pageFn("click_fallback"), [a.index || 0, a.selector || "", a.text || "", a.near || "", cx, cy, "native"]));
              if (r2 && r2.needs_human) {
                r = r2;
              } else {
                await settle(tabId, { quiet_ms: 100 }, 500);
                vNow = _cmpProbe(pre, await _probe(tabId, fid));
                retryLog.push({ strategy: "native", ok: !!(r2 && r2.ok), escalated: !!(r2 && r2.escalated_ancestor), changed: !!vNow.changed });
                if (!vNow.changed && !_stopped() && !fm && r.target && r.target.x != null && r.target.y != null) {
                  const r3 = await _act(inject(tabId, "ISOLATED", pageFn("click_fallback"), [0, "", "", "", Number(r.target.x), Number(r.target.y), "coord_native"]));
                  if (r3 && r3.needs_human) {
                    r = r3;
                  } else {
                    await settle(tabId, { quiet_ms: 100 }, 500);
                    vNow = _cmpProbe(pre, await _probe(tabId, fid));
                    retryLog.push({ strategy: "coord_native", ok: !!(r3 && r3.ok), changed: !!vNow.changed });
                  }
                }
                if (retryLog.length && !r.needs_human) r.click_retries = retryLog;
              }
            }
            if (r.ok) {
              vNow.retried = true;
              r.verify = vNow;
              if (vNow.changed) delete r.note;
              else r.note = r.note || "页面没有可见变化（已自动重试）；若操作未生效，请重新 browser_snapshot 确认目标后再试。";
            }
          }
        }
      }
      if (r && r.covered && !r.needs_human) r.error = "目标被 " + (r.by_text || r.by || "弹层") + " 遮挡，请先关闭弹层或滚动后再试";
      if (r.frame_id == null && fm) r.frame_id = fm.frameId;
      if (fm && r && r.target && !r.target.frame) r.target = Object.assign({}, r.target, { frame: fm.frameId });
      if (a.trace_dom && r && !r.ok && !r.needs_human) r = await _traceDom(tabId, r);
      if (r && ((!r.ok && !r.blocked && !r.needs_human) || (r.covered && !r.needs_human) || r.value_ok === false || r.text_ok === false)) r = await _failShot(tabId, r);   // 0.16.0 失败自动截图
      if (r && r.needs_human) await pageFx(tabId, "done", { label: "需手动完成验证" });
      else if (r && r.blocked) await pageFx(tabId, "done", { label: _blockedFxLabel(r) });
      else await pageFx(tabId, r && r.ok ? "done" : "error", { label: r && r.ok ? (dbl ? "已双击" : "已点击") : "点击未完成" });
      if (a.shot && r && r.ok) r = await _stepShot(tabId, r);
      return r;
    }
    case "key": {
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      await followTab(tabId, "按键操作");
      const keyName = String(a.key || "").trim();
      if (!keyName) return { ok: false, error: "key_required" };
      const pre = await _probe(tabId, 0);
      await pageFx(tabId, "start", { label: "按键：" + keyName });
      const r0 = await _act(await dispatchKeyAction(tabId, a, keyName));
      let r = r0 || { ok: false, error: "page_unavailable" };
      const _kw = Number(a.wait_ms) || 260; await settle(tabId, { quiet_ms: 70 }, Math.max(60, Math.min(_kw, 1200)));
      if (r && r.ok) r = await _attachVerify(tabId, pre, r, false, 0);
      await pageFx(tabId, r && r.ok ? "done" : "error", { label: r && r.ok ? ("已按键 " + keyName) : "按键未完成" });
      return r;
    }
    case "hover": {
      // 0.14.0 控件矩阵：悬停（展开下拉菜单/提示层）；悬停后 settle 让页面渲染浮层，再 snapshot 看新出现的项
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      await followTab(tabId, "悬停菜单");
      const fm = a.index ? ((_frameMap[tabId] || {})[a.index]) : null;   // 0.16.0 跨域帧元素也可悬停
      const locResH = await _locateWithRetry(tabId, fm, a, a.text || "", 2);
      const loc = locResH.loc;
      if (!loc || !loc.ok) return await _notFound(tabId, a, loc);
      const off = fm ? await frameOffset(tabId, fm.frameId) : null;
      await pageFx(tabId, "start", { label: "已锁定悬停目标" });
      await pageFx(tabId, "target", Object.assign({ label: "悬停：" + (loc.target.text || loc.target.tag) }, offsetTarget(loc.target, off)));
      await settle(tabId, { quiet_ms: 60 }, 300);
      const r = await _act(fm ? injectAt(tabId, "hover", [fm.local, "", "", ""], fm.frameId)
                            : inject(tabId, "ISOLATED", pageFn("hover"), [a.index || 0, a.selector || "", a.text || "", a.near || ""]));
      await settle(tabId, { quiet_ms: 80 }, (Number(a.wait_ms) > 0 ? Math.min(Number(a.wait_ms), 1500) : 450));
      await pageFx(tabId, r && r.ok ? "done" : "error", { label: r && r.ok ? "已悬停" : "悬停未完成" });
      return r;
    }
    case "drag": {
      // 0.14.0 控件矩阵：拖拽（from_index/from_selector/from_text → to_index/to_selector/to_text）
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      await followTab(tabId, "拖拽目标");
      await pageFx(tabId, "start", { label: "正在拖拽目标" });
      await settle(tabId, { quiet_ms: 60 }, 300);
      const dragSpec = { from_index: a.from_index || a.index || 0, from_selector: a.from_selector || a.selector || "", from_text: a.from_text || a.text || "", from_near: a.from_near || a.near || "",
        to_index: a.to_index || 0, to_selector: a.to_selector || "", to_text: a.to_text || "", to_near: a.to_near || "" };
      // 0.16.0 拖拽两端同在一个跨域帧内时路由到该帧；跨帧拖拽不支持
      const fm1 = dragSpec.from_index ? ((_frameMap[tabId] || {})[dragSpec.from_index]) : null, fm2 = dragSpec.to_index ? ((_frameMap[tabId] || {})[dragSpec.to_index]) : null;
      if ((fm1 || fm2) && !(fm1 && fm2 && fm1.frameId === fm2.frameId)) return { ok: false, error: "cross_frame_drag_unsupported", note: "拖拽两端需同在主文档或同一跨域 iframe 内" };
      if (fm1) { dragSpec.from_index = fm1.local; dragSpec.to_index = fm2.local; }
      const r = await _act(fm1 ? injectAt(tabId, "drag", [dragSpec], fm1.frameId) : inject(tabId, "ISOLATED", pageFn("drag"), [dragSpec]));
      await settle(tabId, { quiet_ms: 100 }, 600);
      await pageFx(tabId, r && r.ok ? "done" : "error", { label: r && r.ok ? "拖拽完成" : "拖拽未完成" });
      return r;
    }
    case "type": {
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      await followTab(tabId, "输入文本");
      const fm = a.index ? ((_frameMap[tabId] || {})[a.index]) : null;   // 0.15.0 跨域帧输入框路由
      const _prePT = _probe(tabId, fm ? fm.frameId : 0);
      const locResT = await _locateWithRetry(tabId, fm, a, a.locate_text || "", 1);
      const pre = await _prePT;
      const loc = locResT.loc;
      if (!loc || !loc.ok) return await _notFound(tabId, a, loc);
      const off = fm ? await frameOffset(tabId, fm.frameId) : null;
      await pageFx(tabId, "start", { label: "已锁定输入框" });
      await pageFx(tabId, "target", Object.assign({ label: "输入：" + (loc.target.text || loc.target.tag), typing: true }, offsetTarget(loc.target, off)));
      await settle(tabId, { quiet_ms: 50 }, 150);
      const allowPass = (a.allow_password !== undefined) ? !!a.allow_password : ((await getAccountStore()).allowPasswordAutoFill !== false);
      let r = await _act(await dispatchTypeAction(tabId, fm, a, allowPass, true));
      if (!r) r = { ok: false, error: fm ? "frame_unavailable" : "page_unavailable" };
      if (locResT.locRetries) r.loc_retries = locResT.locRetries;
      // BP_STUCK_GUARD_V1 BEGIN —— submit=true 时严禁因「输入框被清空导致 value_ok=false」误判重打原话；
      // 同时补做提交后输入框回读：仍残留文字则明确标 submitted:false + unsubmitted:true + 中文告警，绝不谎报「输入完成」。
      if (r && r.ok && !r.blocked && !a.submit && (r.value_ok === false || r.text_ok === false) && !_stopped() && !a.no_retry) {
        await _wait(250);
        const rRetry = await _act(await dispatchTypeAction(tabId, fm, Object.assign({}, a, { submit: false }), allowPass, false));
        if (rRetry && rRetry.ok) { r = Object.assign({}, rRetry, { type_retried: true }); if (locResT.locRetries) r.loc_retries = locResT.locRetries; }
      }
      if (r && r.ok && !r.blocked && a.submit) {
        await _wait(220);
        let _rb = null;
        try {
          _rb = await _callPageInFrame(tabId, fm, "read_type_value",
            [fm ? (fm.local || 0) : (a.index || 0), String(a.selector || ""), String(a.locate_text || ""), String(a.near || ""), String(a.text || "").slice(0, 40), false]);
        } catch (_) { _rb = null; }
        const _txtLen = String(a.text || "").trim().length;
        if (_rb && _rb.ok !== false && typeof _rb.len === "number") {
          const _left = _rb.len;
          if (_left === 0) {
            r.submitted = true;
            r.unsubmitted = false;
            r.note = "提交动作已执行且输入框已清空（发送成功的典型表现），请勿因 value_ok=false 再次输入或重发。";
          } else if (_rb.value_ok === true || _rb.text_ok === true || _left >= 2 || _txtLen <= 3) {
            r.submitted = false;
            r.unsubmitted = true;
            r.composer_left_len = _left;
            r.submitted_state_source = "post_submit_composer_readback";
            r.warning = "文字已填入输入框，但执行提交后输入框内仍有文字残留，消息可能还没发出去。请用只读快照确认发送按钮位置并点击发送，切勿直接向用户报告已完成。";
          } else {
            r.submitted = null;
            r.unsubmitted = false;
            r.composer_left_len = _left;
          }
        } else {
          r.submitted = null;
          r.unsubmitted = false;
          r.submit_unconfirmed = true;
        }
      }
      const _tw = Number(a.wait_ms) || 240; await settle(tabId, { quiet_ms: 60 }, Math.max(60, Math.min(_tw, 1000)));
      if (r && r.ok) r = await _attachVerify(tabId, pre, r, false, fm ? fm.frameId : 0);
      if (fm) { r.frame_id = fm.frameId; if (r.target && !r.target.frame) r.target = Object.assign({}, r.target, { frame: fm.frameId }); }
      if (a.trace_dom && r && !r.ok) r = await _traceDom(tabId, r);
      const _isUnsub = !!(r && (r.unsubmitted || (a.submit && r.submitted === false)));
      const _submitOkCleared = !!(r && a.submit && r.submitted === true);
      if (r && (!_isUnsub && _submitOkCleared ? ((!r.ok && !r.blocked) || r.covered) : ((!r.ok && !r.blocked) || r.covered || r.value_ok === false || r.text_ok === false || _isUnsub))) r = await _failShot(tabId, r);
      if (r && r.blocked) await pageFx(tabId, "done", { label: _blockedFxLabel(r) });
      else await pageFx(tabId, (r && r.ok && !_isUnsub) ? "done" : "error", { label: _isUnsub ? "已填入，未发出" : (r && r.ok ? "输入完成" : "输入未完成") });
      if (a.shot && r && r.ok) r = await _stepShot(tabId, r);
      return r;
    }
    case "save_accounts": {
      // 0.19.1 批量保存本机站点账号（密码仅存 chrome.storage.local，返回值严禁包含明文密码）
      const list = Array.isArray(a.accounts) ? a.accounts.slice(0, 20) : [];
      if (!list.length) return { ok: false, error: "accounts_empty" };
      let fallbackHost = "";
      try {
        const tid = a.tab_id || await activeTabId();
        const t = await chrome.tabs.get(tid);
        fallbackHost = hostOfUrl(t && t.url);
      } catch (_) {}
      let savedCount = 0, failedCount = 0;
      const errors = [];
      for (const item of list) {
        if (!item || typeof item !== "object") { failedCount++; errors.push("无效账号项"); continue; }
        const doms = item.domains && (Array.isArray(item.domains) ? item.domains.length : String(item.domains).trim())
          ? item.domains
          : (fallbackHost ? [fallbackHost] : []);
        const sr = await saveAccountItem({
          id: item.id,
          label: item.label || item.username,
          domains: doms,
          username: item.username,
          password: item.password,
          note: item.note || "",
          autoLogin: item.auto_login !== false && item.autoLogin !== false
        });
        if (sr && sr.ok) savedCount++;
        else { failedCount++; errors.push(String((sr && sr.error) || "保存失败")); }
      }
      const meta = await listAccountsMeta(fallbackHost ? ["https://" + fallbackHost] : [], false);
      return {
        ok: savedCount > 0,
        saved_count: savedCount,
        failed_count: failedCount,
        accounts: meta.map((x) => ({ id: x.id, label: x.label, domains: x.domains, username: x.username })),
        errors: errors.slice(0, 10)
      };
    }
    case "login": {
      // 0.17.0 自动登录：从本机 chrome.storage.local 匹配站点账号（或使用运营显式传入的账密），兼容跨域 iframe；遇验证码立即停手交人工
      const tabId = a.tab_id || await activeTabId();
      const t = await assertWebTab(tabId);
      await followTab(tabId, "自动登录");
      const urls = await getAllFrameUrls(tabId, t.url);
      const store = await getAccountStore();
      if (store.allowPasswordAutoFill === false && a.allow_password !== true) {
        await pageFx(tabId, "done", { label: "密码自动填写已关闭" });
        return { ok: false, blocked: true, reason: "password_field", note: "已在账号设置中关闭自动填写密码，请开启开关或手动输入" };
      }
      let acct = null, savedId = "";
      if (a.username && a.password) {
        acct = { label: String(a.save_label || "").trim() || hostOfUrl(t.url) || "临时账号", username: String(a.username), password: String(a.password) };
        if (a.save_label || a.save) {
          const sr = await saveAccountItem({ label: acct.label, domains: [hostOfUrl(t.url)].filter(Boolean), username: acct.username, password: acct.password, autoLogin: true });
          if (sr && sr.ok) savedId = sr.id || "";
        }
      } else {
        acct = pickAccount(store.siteAccounts, urls, a.account_id, a.query);
      }
      if (!acct) {
        const avail = await listAccountsMeta(urls, false);
        return {
          ok: false,
          error: "no_saved_account",
          available_accounts: avail,
          message: "未找到该站点已保存的账号，请在侧栏右上「账号」里添加，或在对话中提供账号密码并让我记住。"
        };
      }
      await pageFx(tabId, "start", { label: "正在自动登录：" + acct.label });
      const preStates = await probeLoginStatesAllFrames(tabId);
      const preHadCap = preStates.some((x) => x.has_captcha);
      const doSubmit = a.submit !== false;
      let fill = await _act(inject(tabId, "ISOLATED", pageFn("login_fill"), [acct.username, acct.password, doSubmit]));
      const submitAt = Date.now();
      let targetFrameId = 0;
      if (!fill || fill.no_password_input) {
        const states = await probeLoginStatesAllFrames(tabId);
        const hit = states.find((x) => x.has_password_input);
        if (hit && hit.frameId) {
          targetFrameId = hit.frameId;
          const off = await frameOffset(tabId, targetFrameId);
          fill = await _act(injectAt(tabId, "login_fill", [acct.username, acct.password, doSubmit], targetFrameId));
          if (fill && (fill.target_pass || fill.target_btn)) {
            await pageFx(tabId, "target", Object.assign({ label: "自动登录：" + acct.label, typing: true }, offsetTarget(fill.target_pass || fill.target_btn, off)));
          }
        }
      } else if (fill.target_pass || fill.target_btn) {
        await pageFx(tabId, "target", Object.assign({ label: "自动登录：" + acct.label, typing: true }, fill.target_pass || fill.target_btn));
      }
      if (!fill || fill.no_password_input) {
        if (!/login|signin|passport/i.test(String(t.url || ""))) {
          await pageFx(tabId, "done", { label: "页面已处于登录态" });
          return { ok: true, already_logged_in: true, url: t.url, title: t.title, note: "当前页面没有密码框，可能已登录，请直接 browser_snapshot 读取数据。" };
        }
        await pageFx(tabId, "done", { label: "未找到密码输入框" });
        return { ok: false, error: "no_password_input", url: t.url, title: t.title, message: "当前登录页未找到密码输入框（可能处于扫码登录页，请先切换到账号密码登录或直接扫码）。" };
      }
      const waitMs = Math.max(1000, Math.min(Number(a.wait_ms) || 4000, 12000));
      const deadline = Date.now() + waitMs;
      let lastTab = t, errHint = "";
      while (Date.now() < deadline) {
        await _wait(400);
        try { lastTab = await chrome.tabs.get(tabId); } catch (_) { break; }
        const curUrl = String(lastTab.url || "");
        const states = await probeLoginStatesAllFrames(tabId);
        const urlPunish = /_____tmd_____|punish/i.test(curUrl);
        const frameCap = states.some((x) => x.has_captcha);
        if (urlPunish || (frameCap && (!preHadCap || Date.now() - submitAt >= 1200))) {
          await pageFx(tabId, "done", { label: "需手动完成验证" });
          return {
            ok: false,
            logged_in: false,
            needs_human: "verification",
            account_label: acct.label,
            username: acct.username,
            url: curUrl,
            title: lastTab.title || "",
            message: "已自动填入账号密码并点击登录，页面弹出验证码/滑块/二次验证。请在当前页面手动完成验证，完成后告诉我继续。"
          };
        }
        errHint = (states.find((x) => x.error_hint) || {}).error_hint || errHint;
        const stillLoginUrl = /login|signin|passport/i.test(curUrl);
        const urlChangedAway = curUrl !== String(t.url || "") && !stillLoginUrl && lastTab.status !== "loading";
        const passGone = states.length > 0 && states.every((x) => !x.has_password_input) && lastTab.status !== "loading";
        if (urlChangedAway || (passGone && !errHint)) {
          delete _frameMap[tabId];
          await pageFx(tabId, "done", { label: "已自动登录" });
          return {
            ok: true,
            logged_in: true,
            saved: !!savedId,
            account_label: acct.label,
            username: acct.username,
            url: curUrl,
            title: lastTab.title || "",
            note: "自动登录成功，请继续 browser_snapshot 或执行后续数据抽取。"
          };
        }
      }
      await pageFx(tabId, "done", { label: "已提交登录，请查看页面" });
      return {
        ok: false,
        logged_in: false,
        still_on_login: true,
        page_error: errHint,
        account_label: acct.label,
        username: acct.username,
        url: String(lastTab.url || t.url || ""),
        title: lastTab.title || t.title || "",
        message: "已填入账号密码并点击登录，页面仍停留在登录页" + (errHint ? "（" + errHint + "）" : "") + "。请检查账号密码或页面是否需要人工验证。"
      };
    }
    case "scroll": {
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      await followTab(tabId, "滚动页面");
      const dir = String(a.direction || a.to || "down").toLowerCase();
      const to = (dir === "top" || dir === "bottom") ? dir : "";
      const px = Number(a.px || a.delta_y || 800);
      await pageFx(tabId, "start", { label: "正在滚动页面" });
      const dy = dir === "up" ? -px : px;
      await pageFx(tabId, "scroll", { dy, label: a.container ? "滚动容器 " + String(a.container).slice(0, 40) : (dir === "up" ? "向上滚动 " + px + "px" : (to ? "滚动到" + (to === "top" ? "顶部" : "底部") : "向下滚动 " + px + "px")) });
      await settle(tabId, { quiet_ms: 60 }, 300);
      // 0.14.0：第 5 参 container=可滚动容器选择器（内部列表/虚拟列表先滚容器再 snapshot）
      const frId = a.frame != null && Number.isInteger(Number(a.frame)) ? Number(a.frame) : null;   // 0.16.0 container 在跨域帧内时传 frame=frameId
      const r = await _act(frId != null ? injectAt(tabId, "scroll", [a.delta_x || 0, dy, to, a.selector || "", a.container || ""], frId)
                                       : inject(tabId, "ISOLATED", pageFn("scroll"), [a.delta_x || 0, dy, to, a.selector || "", a.container || ""]));
      await settle(tabId, { quiet_ms: 100 }, 600);
      await pageFx(tabId, "done", { label: "已滚动到目标位置" });
      return r;
    }
    case "wait": {
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      await followTab(tabId, "等待页面响应");
      const budget = Math.max(0, Math.min(Number(a.ms || a.timeout_ms || 2000), 15000));
      const deadline = Date.now() + budget;
      const wantUrl = String(a.url_contains || "").slice(0, 200), wantSel = String(a.selector || "").slice(0, 200);   // 0.16.0 等 URL 片段 / 等 CSS 选择器出现
      await pageFx(tabId, "start", { label: a.text ? "等待页面出现目标内容" : (wantUrl ? "等待页面跳转到目标地址" : (wantSel ? "等待目标元素出现" : "等待页面响应")), thinking: true });
      if (!a.text && !wantUrl && !wantSel) {
        if (a.network_idle !== false) {
          // v0.30.0 智能网络空闲等待：DOM + XHR/fetch 静默 net_idle_ms 后提前返回，不再死等满 ms
          const netMs = Math.max(100, Math.min(Number(a.net_idle_ms || 350) || 350, 3000));
          const wr = await settle(tabId, { quiet_ms: 80, net_idle_ms: netMs }, budget);
          await pageFx(tabId, "done", { label: wr && wr.ok ? "页面与网络已静默" : "等待结束" });
          return { ok: true, waited_ms: (wr && wr.ms) || budget, smart_wait: true, net_idle: !!(wr && wr.net_idle !== false) };
        }
        await _wait(budget); await pageFx(tabId, "done", { label: "等待结束" }); return { ok: true, waited_ms: budget };
      }
      const needPage = !!(wantSel || a.text);
      let poll = 200;
      while (Date.now() < deadline) {
        let urlOk = true, curUrl = "";
        if (wantUrl) {
          try { const t = await chrome.tabs.get(tabId); curUrl = String(t.url || ""); urlOk = curUrl.indexOf(wantUrl) >= 0 && t.status !== "loading"; } catch (_) { urlOk = false; }
        }
        let found = !needPage;
        if (needPage) { const r = await _observe(inject(tabId, "ISOLATED", pageFn("check"), [wantSel, a.text || ""])); found = !!(r && r.found); }
        if (urlOk && found) {
          if (a.network_idle !== false) {
            await settle(tabId, { quiet_ms: 60, net_idle_ms: Number(a.net_idle_ms || 300) || 300 }, Math.min(1200, Math.max(150, deadline - Date.now())));
          }
          await pageFx(tabId, "done", { label: wantUrl && !needPage ? "页面已跳转到目标地址" : "目标内容已出现" });
          return { ok: true, found: true, network_idle: a.network_idle !== false, url: curUrl || undefined, ms: budget - (deadline - Date.now()) };
        }
        await _wait(Math.min(poll, Math.max(0, deadline - Date.now())));
        poll = Math.min(Math.round(poll * 1.5), 600);   // 自适应轮询：短等快、长等省，最多 600ms 一次
      }
      await pageFx(tabId, "error", { label: "等待目标内容超时" });
      return { ok: false, error: "timeout", found: false, timeout_scope: "condition", message: "条件等待超时：设定时间内未等到指定的 URL/元素/文本（标签页本身正常响应，非卡死休眠）", url_contains: wantUrl || undefined, selector: wantSel || "", text: a.text || "" };
    }
    case "sentinel_probe": {
      // v0.30.0 Event Sentinel：非激活后台标签页静默读取页面/选择器文本，不抢用户前台焦点；新建临时标签读完自动关闭
      let tabId = a.tab_id || null;
      let createdTab = false;
      const targetUrl = String(a.url || "").trim();
      if (targetUrl) {
        let reuse = null;
        try {
          const wantU = new URL(targetUrl);
          const tabs = await chrome.tabs.query({});
          reuse = tabs.find((t) => { try { if (!t.id || !t.url) return false; const u = new URL(t.url); return u.origin === wantU.origin && (u.pathname === wantU.pathname || u.pathname.startsWith(wantU.pathname.replace(/\/$/, "") + "/")); } catch (_) { return false; } }) || null;
        } catch (_) {}
        if (reuse) tabId = reuse.id;
        else {
          const nt = await chrome.tabs.create({ url: targetUrl, active: false });
          tabId = nt.id; createdTab = true;
        }
      } else if (!tabId) {
        tabId = await activeTabId();
      }
      try {
        if (createdTab) { await waitComplete(tabId, a.timeout_ms || 15000); await settle(tabId, { quiet_ms: 80, net_idle_ms: 300 }, 5000); }
        const sel = String(a.selector || "");
        const out = await chrome.scripting.executeScript({
          target: { tabId },
          func: (selector) => {
            try {
              let txt = "";
              if (selector) {
                const els = document.querySelectorAll(selector);
                const parts = [];
                for (let i = 0; i < Math.min(els.length, 20); i++) parts.push(String(els[i].innerText || els[i].textContent || ""));
                txt = parts.join("\n").trim();
                if (!txt) return { ok: true, found_selector: false, text: "", url: location.href, title: document.title };
              } else {
                txt = String((document.body && document.body.innerText) || "").slice(0, 16000);
              }
              return { ok: true, found_selector: true, text: txt, url: location.href, title: document.title };
            } catch (e) { return { ok: false, error: String(e && e.message || e) }; }
          },
          args: [sel]
        });
        const r = (out && out[0] && out[0].result) || { ok: false, error: "empty probe result" };
        return Object.assign({ tab_id: tabId, background: true }, r);
      } finally {
        if (createdTab) { try { await chrome.tabs.remove(tabId); } catch (_) {} }
      }
    }
    case "sentinel_notify": {
      const title = String(a.title || "ReplayPilot 哨兵").slice(0, 60);
      try {
        await chrome.action.setBadgeBackgroundColor({ color: "#dc2626" });
        await chrome.action.setBadgeText({ text: "警" });
        setTimeout(() => { try { chrome.action.setBadgeText({ text: "" }); } catch (_) {} }, 30000);
      } catch (_) {}
      try {
        const prev = await chrome.storage.local.get({ sentinelNotices: [] });
        const arr = [{ ts: Date.now(), title, body: String(a.body || "").slice(0, 160) }].concat(prev.sentinelNotices || []).slice(0, 20);
        await chrome.storage.local.set({ sentinelNotices: arr });
      } catch (_) {}
      return { ok: true };
    }
    case "api": {
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      const action = String(a.action || (a.list ? "list" : "replay")).toLowerCase();
      const fnMain = async function (act, payload) {
        if (!window.__yhApiSenseApi) return { ok: false, error: "api_sense_not_ready", message: "API Sense 尚未在该页面初始化（刷新页面后再试）" };
        if (act === "list") return { ok: true, templates: await window.__yhApiSenseApi.listTemplates(payload.url_contains || payload.query || "") };
        return await window.__yhApiSenseApi.replay(payload || {});
      };
      let r = null;
      const isStealth = await isStealthTab(tabId).catch(() => false);
      if (!isStealth) {
        try {
          const res = await chrome.scripting.executeScript({ target: { tabId }, world: "MAIN", func: fnMain, args: [action, a || {}] });
          r = res && res[0] ? res[0].result : null;
        } catch (_) {}
      } else {
        r = { ok: false, error: "api_sense_not_ready" };
      }
      if ((action === "list" && (!r || !r.ok)) || (action === "replay" && (!r || r.error === "api_sense_not_ready" || r.error === "template_not_found"))) {
        if (typeof NetGuard !== "undefined") {
          if (action === "list") {
            r = { ok: true, templates: NetGuard.list(tabId, a.url_contains || a.query || ""), source: "webRequest" };
          } else {
            const pol = await getExecPolicy();
            const rpm = NetGuard.ratePerMin(tabId);
            if (rpm >= Number(pol.quotaPerMin || 180)) {
              r = { ok: false, error: "quota_guard", message: "过去 60 秒该页面已发出 " + rpm + " 次请求（配额护栏 " + (pol.quotaPerMin || 180) + "/min），已自动暂停重放以防触发风控；请调大间隔 interval_ms 或稍后再试。" };
            } else {
              const tpl = NetGuard.getTemplateForRun(tabId, a || {});
              if (!tpl) {
                const qLower = String(a.url_contains || a.query || "").toLowerCase();
                const recentBad = qLower && NetGuard.recent(tabId, 30).some((x) => String(x.u || "").toLowerCase().includes(qLower) && !NetGuard.isReadOnlyTemplate(x.method, "http://local" + String(x.u || "").replace(/^https?:\/\/[^/]+/i, "")));
                if (recentBad) {
                  r = { ok: false, error: "not_readonly_template", message: "匹配到的请求属于非只读/写操作接口（URL 含写入动作或非查询请求），已拒绝重放。" };
                } else {
                  r = r && r.error !== "api_sense_not_ready" ? r : { ok: false, error: "template_not_found", message: "未捕获到匹配的分页请求模板；请先在该页手动翻一页。" };
                }
              } else if (!NetGuard.isReadOnlyTemplate(tpl.method, tpl.url)) {
                r = { ok: false, error: "not_readonly_template", message: "该模板非只读查询接口，已拒绝重放" };
              } else if (tpl.method === "POST" && a.allow_post !== true) {
                r = { ok: false, error: "post_requires_allow", message: "POST 模板重放需显式传 allow_post=true（且必须为只读查询接口）" };
              } else {
                try {
                  const pagesOut = await inject(tabId, "ISOLATED", NetGuard.replayInPageFn, [tpl, Object.assign({}, a || {})]);
                  r = Object.assign({}, pagesOut || { ok: false, error: "replay_no_result" }, { transport: "webRequest+isolated" });
                } catch (e) { r = { ok: false, error: "replay_inject_error", message: String((e && e.message) || e) }; }
              }
            }
          }
        }
      }
      return r && typeof r === "object" ? Object.assign({ tab_id: tabId }, r) : { ok: false, error: "api_replay_no_result" };
    }
    case "replay_step": {
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      const r = await injectAt(tabId, "replay_step", [a || {}], a.frame != null ? a.frame : null);
      return Object.assign({ tab_id: tabId }, r || { ok: false, error: "replay_step_no_result" });
    }
    case "eval": {
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      await followTab(tabId, "读取页面数据");
      await pageFx(tabId, "start", { label: "正在读取页面数据", thinking: true });
      const r = await _act(inject(tabId, "MAIN", pageEval, [String(a.js || a.code || "")], { timeoutMs: 33000, noBadMark: true }));
      await pageFx(tabId, r && r.ok ? "done" : "error", { label: r && r.ok ? "页面数据已读取" : "读取未完成" });
      return r;
    }
    case "close": {
      const tabId = a.tab_id || await activeTabId();
      delete _frameMap[tabId];
      await chrome.tabs.remove(tabId);
      return { ok: true, closed: tabId };
    }
    case "vision": {
      // 0.9.0 Set-of-Mark：给可点击元素画编号框（编号与 browser_click 的 index 相同，模型可照着 marks 点）→ 截当前页 → 撤掉编号层
      const tabId = a.tab_id || await activeTabId();
      const t = await assertWebTab(tabId);
      await followTab(tabId, "截图识别");
      try { if (_mayBringToFront("ai")) { await chrome.tabs.update(tabId, { active: true }); await sleep(120); } } catch (_) {}
      const _stealthV = await isStealthTab(tabId);
      if (!_stealthV) await pageFx(tabId, "start", { label: "正在截图并标注可点击元素", thinking: true });
      // 0.15.0 跨域帧接着主帧画编号：全局编号连续，_frameMap 记录帧内 local 编号供 click/type 路由；
      // 总 marks 不超过 max_marks：有跨域帧可点元素时主帧最多拿 75%，余下留给各帧（dense 页也能在截图上看到帧内按钮）
      const maxAll = Math.max(1, Math.min(Number(a.max_marks || 24) || 24, 60));
      let m = { ok: true, marks: [], count: 0, total: 0, unmarked: 0, stealth_no_marks: true }, frameCount = 0;
      if (!_stealthV) {
      let frames = [];
      try { frames = await _observe(frameItemsReady(tabId, 60, _knownFrames(tabId))); } catch (_) {}
      const framesWithItems = (frames || []).filter((fr) => (fr.items || []).length);
      const mainMax = framesWithItems.length ? Math.max(1, Math.ceil(maxAll * 0.75)) : maxAll;
      m = await _observe(inject(tabId, "ISOLATED", pageFn("marks"), [mainMax]));
      let frameMarks = [];
      if (m && m.ok) {
        let base = ((m && m.marks) || []).length;
        const map = _frameMap[tabId] = {};
        for (const fr of framesWithItems) {
          const budget = maxAll - base;
          if (budget < 1) break;
          const fmk = await _observe(injectAt(tabId, "marks", [budget, base], fr.frameId));
          if (!fmk || !fmk.ok) continue;
          frameCount += 1;
          for (const mk of (fmk.marks || [])) { map[mk.i] = { frameId: fr.frameId, local: mk.i - base }; frameMarks.push(Object.assign({ frame: fr.frameId, frame_url: String(fr.url || "").slice(0, 120) }, mk)); }
          m.total = (m.total || 0) + (fmk.total || 0); m.unmarked = (m.unmarked || 0) + (fmk.unmarked || 0);
          base += (fmk.marks || []).length;
        }
      }
      if (frameMarks.length) { m.marks = ((m && m.marks) || []).concat(frameMarks); m.count = m.marks.length; }
      m.frames = frameCount;
      }
      await sleep(60);
      let dataUrl = "";
      try { dataUrl = await chrome.tabs.captureVisibleTab(t.windowId, { format: "jpeg", quality: 58 }); } catch (_) {}
      if (!_stealthV) await marksClearAll(tabId);
      if (!_stealthV) await pageFx(tabId, dataUrl ? "done" : "error", { label: dataUrl ? "已截图并标注 " + (((m && m.marks) || []).length) + " 个元素" : "截图失败" });
      if (!dataUrl) return { ok: false, error: "截图失败（页面不可见或受限）", tab_id: tabId };
      return { ok: true, tab_id: tabId, title: t.title, url: t.url, image: dataUrl, marks: (m && m.marks) || [], total: (m && m.total) || 0, unmarked: (m && m.unmarked) || 0, frames: (m && m.frames) || 0, vw: (m && m.vw) || undefined, vh: (m && m.vh) || undefined };
    }
    case "extract": {
      // 0.20.0 通用结构化抽取（表格 + 指标卡 + 只读网络请求元数据）
      const tabId = a.tab_id || await activeTabId();
      const t = await assertWebTab(tabId);
      await followTab(tabId, "结构化抽取数据");
      await pageFx(tabId, "start", { label: "正在结构化抽取页面数据", thinking: true });
      const r = await _observe(inject(tabId, "ISOLATED", pageFn("extract"), [a || {}]));
      let net = [];
      let apiData = [];
      const wantApi = a.include_api !== false;
      const apiQ = String(a.api_query || "").trim().toLowerCase();
      try {
        const resMain = await inject(tabId, "MAIN", function (wantApiArg, qArg) {
          const out = [], seen = new Set();
          for (const e of (window.__yhNetLog || []).slice(-15)) {
            const u = String(e.url || "").slice(0, 140);
            if (!u || seen.has(u)) continue; seen.add(u);
            out.push({ m: e.method || "GET", u, s: e.status || 0, ms: Math.round(e.ms || 0) });
          }
          try {
            const pe = (performance.getEntriesByType("resource") || []).filter((x) => x.initiatorType === "xmlhttprequest" || x.initiatorType === "fetch").slice(-15);
            for (const x of pe) {
              const u = String(x.name || "").slice(0, 140);
              if (!u || seen.has(u)) continue; seen.add(u);
              out.push({ m: "XHR/FETCH", u, s: x.responseStatus || 0, ms: Math.round(x.duration || 0) });
            }
          } catch (_) {}
          const apis = [];
          if (wantApiArg && Array.isArray(window.__yhApiCache)) {
            let budget = 12000;
            for (let i = window.__yhApiCache.length - 1; i >= 0 && apis.length < 6; i--) {
              const c = window.__yhApiCache[i];
              if (!c || !c.url) continue;
              let ds = "";
              try { ds = typeof c.data === "string" ? c.data : JSON.stringify(c.data); } catch (_) { continue; }
              if (qArg && (c.url + " " + ds).toLowerCase().indexOf(qArg) < 0) continue;
              if (budget <= 200) break;
              const trimmed = ds.length > Math.min(4000, budget) ? ds.slice(0, Math.min(4000, budget)) + "…" : c.data;
              budget -= Math.min(ds.length, 4000);
              apis.push({ url: c.url, status: c.status, ms: c.ms, data: trimmed });
            }
          }
          return { net: out.slice(-20), api_data: apis };
        }, [wantApi, apiQ]);
        if (resMain && typeof resMain === "object") {
          net = Array.isArray(resMain.net) ? resMain.net : [];
          apiData = Array.isArray(resMain.api_data) ? resMain.api_data : [];
        }
      } catch (_) {}
      const tblN = (r && Array.isArray(r.tables)) ? r.tables.length : 0;
      const kvN = (r && Array.isArray(r.kv_metrics)) ? r.kv_metrics.length : 0;
      const optN = (r && Array.isArray(r.option_groups)) ? r.option_groups.length : 0;
      const apiN = apiData.length;
      await pageFx(tabId, "done", { label: "已抽取 " + tblN + " 张表 / " + kvN + " 项指标" + (optN ? " / " + optN + " 组规格" : "") + (apiN ? " / " + apiN + " 个接口" : "") });
      return Object.assign({ ok: true, tab_id: tabId, title: t.title, url: t.url }, r || {}, { net: net || [], api_data: apiData });
    }
    case "patch": {
      // 0.8.0 UiPatchDSL：hide 选择器 + badges 纯文本标注；clear=true 先撤销旧补丁再应用
      const tabId = a.tab_id || await activeTabId();
      await assertWebTab(tabId);
      await followTab(tabId, "应用页面补丁");
      await pageFx(tabId, "start", { label: "正在应用页面补丁" });
      const r = await _act(inject(tabId, "ISOLATED", pageFn("patch"), [a]));
      await settle(tabId, { quiet_ms: 80 }, 400);
      await pageFx(tabId, r && r.ok ? "done" : "error", { label: r && r.ok ? "页面补丁已应用" : "页面补丁未完成" });
      return r;
    }
    case "mine_components": {
      if (typeof ComponentFlywheel === "undefined") return { ok: false, error: "flywheel_unavailable" };
      return await ComponentFlywheel.mineNow(a.tab_id, { maxItems: a.max_items || 80, report: a.report !== false, forceLocal: a.force_local === true });
    }
    case "flywheel_status": {
      if (typeof ComponentFlywheel === "undefined") return { ok: false, error: "flywheel_unavailable" };
      return await ComponentFlywheel.status();
    }
    case "flywheel_pull": {
      if (typeof ComponentFlywheel === "undefined") return { ok: false, error: "flywheel_unavailable" };
      return await ComponentFlywheel.pullBundle(true);
    }
    // v0.36.0 SPEC-003 只读 IM 原语（M3）：im_map/im_list/im_open/im_read 走页面引擎；im_sync 走 SW 直连对账；im_send 一律拒绝（M4）
    case "im_map": case "im_list": case "im_open": case "im_read": {
      return await _imBrowserOp(op, a);
    }
    case "im_sync": {
      return await _imSyncOp(a);
    }
    case "im_send": {
      return await _imSendBrowserOp(a);
    }
    default:
      return { ok: false, error: "unknown op: " + op };
  }
}

// ---------------------------------------------------------------- 只读 IM（v0.36.0，SPEC-003 M3）
// 原语 im_map / im_list / im_open / im_read 在页面 ISOLATED 世界由 im_engine.js 按规格执行（规格驱动，不硬编码平台选择器）；
// im_sync 由 SW 直连中心按 cursor 对账；im_send 在 M4（v0.37.0）前一律拒绝（E_IM_SEND_DISABLED）。
// 事件通道：内容脚本写 chrome.storage.local.imEventOutbox（event_id 去重的对象表）→ _imFlushEvents 批量 POST /api/ext/im/events → 中心 ack → 只删已确认。
// 订阅通道：中心 jobs/next 的 watch_set[{op,spec,peers,kinds}] → _applyWatchSet 写 storage.imWatch（含完整 spec）并保证内容脚本已注入。
let _imSpecCache = null, _imSpecsAt = 0, _imSpecsP = null;
let _imFlushP = null, _imNextAt = 0, _imBackMs = 5000, _imDebounceT = null, _imStats = { batches_ok: 0, batches_fail: 0, acked: 0 };
function _imSha256(s) { try { return (typeof IMShared !== "undefined" && IMShared.sha256Hex) ? IMShared.sha256Hex(String(s)) : ""; } catch (_) { return ""; } }
async function _refreshImSpecVersions(specs) {
  const v = {};
  for (const s of (specs || [])) v[s.id] = Number(s.version) || 1;
  try {
    const cur = (await chrome.storage.local.get({ imSpecVersions: {} })).imSpecVersions || {};
    if (JSON.stringify(cur) !== JSON.stringify(v)) await chrome.storage.local.set({ imSpecVersions: v });   // runtime_agent 监听该键 → 自动重注册带上新 spec_versions
  } catch (_) {}
  return v;
}
async function _imSpecs(force) {
  if (!force && _imSpecCache && Date.now() - _imSpecsAt < 60000) return _imSpecCache;
  if (_imSpecsP) return _imSpecsP;
  _imSpecsP = (async () => {
    const out = [], seen = {};
    // 远端规格优先（中心规格表是版本权威，DB 覆盖同 id 内置）；只收 sha256 自校验通过的（_imPullRemoteSpecs 已过滤）
    try {
      const st = await chrome.storage.local.get({ imSpecsRemote: [] });
      for (const s of (Array.isArray(st.imSpecsRemote) ? st.imSpecsRemote : [])) if (s && s.id && s.kind === "im" && !seen[s.id]) { out.push(s); seen[s.id] = 1; }
    } catch (_) {}
    // 内置规格（随包发布，离线可用）
    try {
      const r = await fetch(chrome.runtime.getURL("page_specs/im_demo.json"));
      if (r.ok) { const s = await r.json(); if (s && s.id && s.kind === "im" && !seen[s.id]) { out.push(s); seen[s.id] = 1; } }
    } catch (_) {}
    _imSpecCache = out; _imSpecsAt = Date.now();
    await _refreshImSpecVersions(out);
    return out;
  })().finally(() => { _imSpecsP = null; });
  return _imSpecsP;
}
async function _imPullRemoteSpecs() {
  const r = await dashFetch("/api/ext/im/specs");
  if (r.status !== 200 || !r.data || !r.data.ok || !Array.isArray(r.data.specs)) return { ok: false, status: r.status, error: (r.data && r.data.error) || r.error || ("http_" + r.status) };
  const keep = [];
  for (const rec of r.data.specs) {
    if (!rec || !rec.id || typeof rec.spec_json !== "string") continue;
    let ok256 = false;
    try { const h = _imSha256(rec.spec_json); ok256 = !!h && h === String(rec.sha256 || ""); } catch (_) {}
    if (!ok256) continue;   // 校验失败：不收，不覆盖内置
    try { const sp = JSON.parse(rec.spec_json); if (sp && sp.id === rec.id && sp.kind === "im") keep.push(sp); } catch (_) {}
  }
  try { await chrome.storage.local.set({ imSpecsRemote: keep }); } catch (_) {}
  _imSpecCache = null; _imSpecsAt = 0;
  await _imSpecs(true);
  return { ok: true, count: keep.length };
}
async function _resolveImSpec(specId, inlineSpec) {
  let sp = (inlineSpec && inlineSpec.kind === "im" && String(inlineSpec.id || "") === String(specId || "")) ? inlineSpec : null;
  if (!sp) {
    let specs = await _imSpecs();
    sp = specs.find((s) => s.id === String(specId || "")) || null;
    if (!sp) { try { await _imPullRemoteSpecs(); } catch (_) {} specs = await _imSpecs(true); sp = specs.find((s) => s.id === String(specId || "")) || null; }
  }
  if (!sp) return { ok: false, error: "E_NO_SPEC", code: "E_NO_SPEC", spec_id: String(specId || ""), available: (await _imSpecs()).map((s) => s.id) };
  const have = String(chrome.runtime.getManifest().version || "0"), need = String(sp.min_extension || "0");
  let stale = false; try { stale = !!need && verCmp(need, have) > 0; } catch (_) {}
  if (stale) return { ok: false, error: "E_SPEC_STALE", code: "E_SPEC_STALE", spec_id: sp.id, have, need, message: "规格 " + sp.id + " 需要扩展 ≥ " + need + "，当前 " + have };
  return { ok: true, spec: sp };
}
function _imPageRun(op, p) {
  try {
    if (!window.__yhIM || typeof window.__yhIM.run !== "function") return { ok: false, error: "E_IM_ENGINE_MISSING", code: "E_IM_ENGINE_MISSING" };
    return window.__yhIM.run(op, p);
  } catch (e) { return { ok: false, error: String((e && e.message) || e), code: "im_page_error" }; }
}
async function _imBrowserOp(op, a) {
  a = a || {};
  const sid = String(a.spec_id || (a.spec && a.spec.id) || "");
  const rs = await _resolveImSpec(sid, a.spec);
  if (!rs.ok) return rs;
  const spec = rs.spec;
  let tabId = Number(a.tab_id || 0) || 0;
  if (!tabId) {
    try {
      const _allT = await chrome.tabs.query({});
      for (const _t of _allT) {
        const _u = String((_t && _t.url) || "");
        if (!_u || !/^https?:/i.test(_u)) continue;
        if (typeof specMatches === "function" && spec && specMatches(spec, _u)) { tabId = _t.id; break; }
      }
    } catch (_) {}
  }
  if (!tabId) tabId = await activeTabId();
  if (!tabId) return { ok: false, error: "no_tab", code: "no_tab" };
  let tab = null; try { tab = await chrome.tabs.get(tabId); } catch (_) {}
  if (!tab) return { ok: false, error: "tab_gone", code: "tab_gone" };
  if (!specMatches(spec, tab.url || "")) return { ok: false, error: "E_FRAME", code: "E_FRAME", message: "当前标签 URL 不匹配规格 " + spec.id, url: String(tab.url || "").slice(0, 200), spec_id: spec.id };
  const st = await chrome.storage.local.get({ envId: "" });
  const frameId = Number(a.frame_id || 0) || 0;
  const payload = { spec, spec_id: spec.id, spec_version: spec.version, env_id: String(a.env_id || st.envId || ""), peer_key: String(a.peer_key || ""),
    search: a.search == null ? "" : String(a.search), limit: Number(a.limit) || 0, before_ts: a.before_ts == null ? null : Number(a.before_ts),
    tab_id: tabId, frame_id: frameId, timeout_ms: Number(a.timeout_ms) || 0, find_timeout_ms: Number(a.find_timeout_ms) || 0 };
  const toMs = op === "im_list" ? 34000 : (op === "im_open" ? 16000 : 12000);
  const target = frameId ? { tabId, frameIds: [frameId] } : { tabId };
  // 不 followTab、不 pageFx、不派发可信输入、不读输入框值：IM 原语只读（SPEC-003 §4 V4）
  try { await _execScript({ target, world: "ISOLATED", files: ["im_engine.js", "page_ops.js"] }, Math.max(_INJECT_TIMEOUT_MS, 6000), "inject_timeout", true); }
  catch (e) { return { ok: false, error: (e && e.code) || "inject_failed", code: (e && e.code) || "inject_failed", retryable: true }; }
  let r = null;
  try {
    const res = await _withTimeout(chrome.scripting.executeScript({ target, world: "ISOLATED", func: _imPageRun, args: [op, payload] }), toMs, "im_op_timeout");
    r = res && res[0] ? res[0].result : null;
  } catch (e) {
    const c = String((e && e.code) || "im_op_failed");
    return { ok: false, error: c, code: c, timeout_scope: "op", retryable: c === "im_op_timeout", spec_id: spec.id };
  }
  if (!r) return { ok: false, error: "E_IM_ENGINE_MISSING", code: "E_IM_ENGINE_MISSING" };
  if (r && r.ok && Array.isArray(r.messages)) { try { r.messages = r.messages.map((m) => { const o = Object.assign({}, m); delete o.raw_hint; return o; }); } catch (_) {} }
  if (r && typeof r === "object") { r.readonly = true; r.spec_id = spec.id; r.spec_version = spec.version; }
  return r;
}

// BP_STUCK_GUARD_V1 BEGIN —— 可信发送动作代理 + 「填字未发送 / 待处理消息」常驻角标与缓存
async function _imTrustedAct(msg) {
  try {
    const tabId = Number(msg.tab_id || 0) || (await activeTabId());
    if (!tabId) return { ok: false, error: "no_tab_id" };
    const t = await chrome.tabs.get(tabId).catch(() => null);
    if (!t || !/^https?:\/\//i.test(String(t.url || ""))) return { ok: false, error: "non_http_tab" };
    await _ensureCdpAttached(tabId);
    if (msg.action === "key") {
      const keyName = String(msg.key || "Enter");
      const r = await CdpInput.key(tabId, keyName, Array.isArray(msg.modifiers) ? msg.modifiers : []);
      return { ok: !!(r && r.ok), trusted: true, key: keyName };
    }
    // click：优先用传入的页内绝对坐标（imSend 已算 iframe 偏移）；否则按 selector 取实时中心坐标
    let x = Number(msg.x), y = Number(msg.y);
    if (msg.selector || !isFinite(x) || !isFinite(y)) {
      const meas = await inject(tabId, "ISOLATED", (sel) => {
        try {
          const el = document.querySelector(sel || "");
          if (!el) return { ok: false, error: "not_found" };
          el.scrollIntoView({ block: "center", inline: "center" });
          const r = el.getBoundingClientRect();
          if (!r || (r.width <= 0 && r.height <= 0)) return { ok: false, error: "invisible" };
          return { ok: true, x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
        } catch (e) { return { ok: false, error: String((e && e.message) || e) }; }
      }, [String(msg.selector || "")], { timeoutMs: 2000, noBadMark: true });
      if (!meas || !meas.ok) return { ok: false, error: "measure_failed" };
      x = meas.x; y = meas.y;
    }
    if (!isFinite(x) || !isFinite(y)) return { ok: false, error: "bad_coords" };
    const r = await CdpInput.click(tabId, Math.round(x), Math.round(y), {});
    return { ok: !!(r && r.ok), trusted: true, x, y };
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e) };
  }
}

let _imAttnPollRunning = false;
async function _imAttentionPoll(force) {
  if (_imAttnPollRunning && !force) return null;
  _imAttnPollRunning = true;
  try {
    const r = await dashFetch("/api/ext/im/attention?limit=50", { timeoutMs: 10000 });
    if (!r || !r.ok || !r.data) return null;
    const d = r.data;
    const cnt = Number(d.badge_count != null ? d.badge_count : (d.count || 0)) || 0;
    const copied = Number(d.copied_count || 0) || 0;
    const cache = { ts: Date.now(), count: cnt, copied_count: copied, typed_count: Number(d.typed_count || 0) || 0,
                    unknown_count: Number(d.unknown_count || 0) || 0, failed_count: Number(d.failed_count || 0) || 0,
                    items: Array.isArray(d.items) ? d.items.slice(0, 20) : [],
                    copied_items: Array.isArray(d.copied_items) ? d.copied_items.slice(0, 10) : [] };
    try {
      const prevSt = await chrome.storage.local.get({ imAttentionCache: null, imAttnBadgeOn: false });
      const prevCount = Number((prevSt.imAttentionCache || {}).count || 0);
      await chrome.storage.local.set({ imAttentionCache: cache });
      if (cnt > 0 || copied > 0) {
        const showCnt = cnt > 0 ? cnt : ("C" + (copied > 9 ? 9 : copied));
        let curTxtBefore = "";
        try { curTxtBefore = await chrome.action.getBadgeText({}); } catch (_) {}
        await chrome.action.setBadgeBackgroundColor({ color: "#ea580c" });
        if (curTxtBefore !== "警") {
          await chrome.action.setBadgeText({ text: String(showCnt) });
          await chrome.action.setTitle({ title: "运营助手：有 " + cnt + " 条消息未确认发出/卡在输入框（" + Number(d.typed_count || 0) + " 条字在输入框未发）" + (copied ? "，另有 " + copied + " 条复制待发" : "") });
        }
        await chrome.storage.local.set({ imAttnBadgeOn: true });
        if (cnt !== prevCount || force) {
          try { chrome.runtime.sendMessage({ type: "imAttentionChanged", payload: cache }).catch(() => {}); } catch (_) {}
        }
      } else {
        if (prevSt.imAttnBadgeOn) {
          let curTxt = "";
          try { curTxt = await chrome.action.getBadgeText({}); } catch (_) {}
          if (curTxt !== "警") {
            await chrome.action.setBadgeText({ text: "" });
          }
        }
        await chrome.storage.local.set({ imAttnBadgeOn: false });
        try { chrome.action.setTitle({ title: "" }); } catch (_) {}
        if (prevCount !== 0 || force) {
          try { chrome.runtime.sendMessage({ type: "imAttentionChanged", payload: cache }).catch(() => {}); } catch (_) {}
        }
      }
    } catch (_) {}
    return cache;
  } catch (_) {
    return null;
  } finally {
    _imAttnPollRunning = false;
  }
}
try { chrome.alarms.create("bp-im-attention", { periodInMinutes: 0.5 }); } catch (_) {}
try {
  chrome.alarms.onAlarm.addListener((a) => { if (a && a.name === "bp-im-attention") _imAttentionPoll(false).catch(() => {}); });
} catch (_) {}
try { setTimeout(() => { _imAttentionPoll(false).catch(() => {}); }, 4000); } catch (_) {}
// BP_STUCK_GUARD_V1 END

async function _imSendBrowserOp(a) {
  a = a || {};
  const sid = String(a.spec_id || (a.spec && a.spec.id) || "");
  const rs = await _resolveImSpec(sid, a.spec);
  if (!rs.ok) return rs;
  const spec = rs.spec;
  if (!spec.input || !spec.input.selector) return { ok: false, error: "E_NO_INPUT", code: "E_NO_INPUT", retryable: false };
  // 目标标签选择（写操作关键安全边界）：显式 tab_id 优先；未指定时（典型场景为 Hub 审批卡点击「批准发送」，此刻前台标签是 Hub 本身）
  // 必须优先路由到当前已打开、URL 匹配本规格（且命中可选 input.urlAllow）的 IM 会话标签，绝不能盲目取 activeTabId 把 Hub 当发送目标报 E_FRAME 或误注入其他前台页。
  const urlAllowed = (u) => !(Array.isArray(spec.input.urlAllow) && spec.input.urlAllow.length) ||
    spec.input.urlAllow.some((p) => { try { return new RegExp(p).test(u || ""); } catch (_) { return false; } });
  let tabId = Number(a.tab_id || 0) || 0;
  if (!tabId) {
    try {
      const all = await chrome.tabs.query({});
      const matched = (all || []).filter((x) => x && /^https?:/i.test(x.url || "") && specMatches(spec, x.url || "") && urlAllowed(x.url || ""));
      if (matched.length) {
        matched.sort((x, y) => ((y.active ? 1 : 0) - (x.active ? 1 : 0)) || (Number(y.lastAccessed || 0) - Number(x.lastAccessed || 0)) || (Number(y.id || 0) - Number(x.id || 0)));
        tabId = matched[0].id;
      }
    } catch (_) {}
  }
  if (!tabId) tabId = await activeTabId();
  if (!tabId) return { ok: false, error: "no_tab", code: "no_tab" };
  let tab = null; try { tab = await chrome.tabs.get(tabId); } catch (_) {}
  if (!tab) return { ok: false, error: "tab_gone", code: "tab_gone" };
  if (!specMatches(spec, tab.url || "")) return { ok: false, error: "E_FRAME", code: "E_FRAME", message: "未找到匹配规格 " + spec.id + " 的 IM 标签页（当前标签 URL 不匹配）", spec_id: spec.id };
  // 写操作 URL 二次白名单校验：urlAllow 存在时当前 URL 必须命中（防在不预期页面发送）
  if (Array.isArray(spec.input.urlAllow) && spec.input.urlAllow.length) {
    const okU = spec.input.urlAllow.some((u) => { try { return new RegExp(u).test(tab.url || ""); } catch (_) { return false; } });
    if (!okU) return { ok: false, error: "E_URL_NOT_ALLOWED", code: "E_URL_NOT_ALLOWED", url: String(tab.url || "").slice(0, 120) };
  }
  const st = await chrome.storage.local.get({ envId: "" });
  const frameId = Number(a.frame_id || 0) || 0;
  const payload = Object.assign({}, a, {
    spec, spec_id: spec.id, spec_version: spec.version,
    env_id: String(a.env_id || st.envId || ""), peer_key: String(a.peer_key || ""),
    text: String(a.text == null ? "" : a.text), tab_id: tabId, frame_id: frameId
  });
  const toMs = 26000;   // 预算阶梯：页面 open<=12s + confirm<=12s (<25s) < SW toMs 26s < runJob budgetMs 28s < 中心 wait_s 32s
  const target = frameId ? { tabId, frameIds: [frameId] } : { tabId };
  try { await _execScript({ target, world: "ISOLATED", files: ["im_engine.js", "page_ops.js"] }, Math.max(_INJECT_TIMEOUT_MS, 6000), "inject_timeout", true); }
  catch (e) { return { ok: false, error: (e && e.code) || "inject_failed", code: (e && e.code) || "inject_failed", retryable: true }; }
  let r = null;
  try {
    const res = await _withTimeout(chrome.scripting.executeScript({ target, world: "ISOLATED", func: _imPageRun, args: ["im_send", payload] }), toMs, "im_send_timeout");
    r = res && res[0] ? res[0].result : null;
  } catch (e) {
    // executeScript 超时/异常：若页面已经写过锚点（发过动作），绝不能返回 retryable 普通错误，统一标 unknown 防重发
    let act = null;
    try { const s2 = await chrome.storage.local.get({ imSendAct: {} }); act = (s2.imSendAct || {})[String(payload._job_id || "")]; } catch (_) {}
    if (act && act.ts > 0 && act.state !== "not_sent") {
      return act.result || { ok: false, error: "E_UNKNOWN", code: "E_UNKNOWN", unknown: true, retryable: false,
        receipt: { state: "unknown", text_hash: act.text_hash || "", chars: act.chars || 0, at: Math.floor(Date.now() / 1000), evidence: "sw_script_timeout_after_anchor" } };
    }
    const c = String((e && e.code) || "im_send_failed");
    return { ok: false, error: c, code: c, timeout_scope: "op", retryable: c === "im_send_timeout", spec_id: spec.id };
  }
  if (!r || typeof r !== "object") {
    return { ok: false, error: "E_UNKNOWN", code: "E_UNKNOWN", unknown: true, retryable: false,
      receipt: { state: "unknown", evidence: "empty_page_result_after_im_send" } };
  }
  r.spec_id = spec.id; r.spec_version = spec.version;
  return r;
}

async function _imSyncOp(a) {
  a = a || {};
  const st = await chrome.storage.local.get({ envId: "", imSyncCursor: 0 });
  const envId = String(a.env_id || st.envId || "");
  if (!envId) return { ok: false, error: "env_unregistered", code: "env_unregistered" };
  const since = (a.since != null && Number.isFinite(Number(a.since))) ? Number(a.since) : Number(st.imSyncCursor || 0);
  const qs = "?env_id=" + encodeURIComponent(envId) + "&since=" + encodeURIComponent(since) + "&limit=" + encodeURIComponent(Math.min(500, Math.max(1, Number(a.limit) || 200))) + (a.peer_key ? "&peer_key=" + encodeURIComponent(a.peer_key) : "");
  const r = await dashFetch("/api/ext/im/events" + qs);
  if (r.status !== 200 || !r.data || !r.data.ok) return { ok: false, error: (r.data && r.data.error) || r.error || ("http_" + r.status), code: (r.data && r.data.error) || ("http_" + r.status), status: r.status };
  const cur = Number(r.data.cursor || since);
  try { await chrome.storage.local.set({ imSyncCursor: cur }); } catch (_) {}
  const events = Array.isArray(r.data.events) ? r.data.events : [];
  // 本地 outbox 对账：中心已有的 event_id 不再留在 outbox（防重复回放）
  try {
    if (events.length) {
      const ob = Object.assign({}, (await chrome.storage.local.get({ imEventOutbox: {} })).imEventOutbox || {});
      let ch = false;
      for (const ev of events) if (ev && ev.event_id && ob[ev.event_id]) { delete ob[ev.event_id]; ch = true; }
      if (ch) await chrome.storage.local.set({ imEventOutbox: ob });
    }
  } catch (_) {}
  return { ok: true, readonly: true, env_id: envId, since, cursor: cur, has_more: !!r.data.has_more, count: events.length,
    env_total: r.data.env_total, env_distinct: r.data.env_distinct,
    events: events.map((e) => ({ event_id: e.event_id, spec_id: e.spec_id || "", peer_key: e.peer_key, kind: e.kind, message_id: e.message_id || "", ts: e.ts, summary: e.summary || "" })) };
}
async function _imEnsureWatchScripts(specs) {
  // 动态注册内容脚本（全 http(s) 页注入 im_engine.js，引擎按 imWatch 订阅 + urlPattern 决定是否激活，未命中即惰性返回）；
  // 并对已打开且 URL 命中的标签立即补注入（__yhIM_STATE 守卫保证幂等，不重建 observer）。
  const out = { ok: true, registered: false, injected: 0 };
  const pats = [];
  for (const s of (specs || [])) { try { pats.push(new RegExp(String(s.urlPattern || ""), "i")); } catch (_) {} }
  try {
    if (typeof chrome.scripting.registerContentScripts === "function") {
      const spec = { id: "bp-im-watch", matches: ["http://*/*", "https://*/*"], js: ["im_engine.js"], runAt: "document_idle", allFrames: false, persistAcrossSessions: true };
      const ex = await chrome.scripting.getRegisteredContentScripts({ ids: ["bp-im-watch"] });
      if (ex && ex.length) await chrome.scripting.updateContentScripts([spec]); else await chrome.scripting.registerContentScripts([spec]);
      out.registered = true;
    }
  } catch (e) { out.ok = false; out.error = String((e && e.message) || e); }
  try {
    const tabs = await chrome.tabs.query({});
    for (const t of tabs) {
      if (!t || !t.id || !/^https?:/i.test(String(t.url || ""))) continue;
      if (!pats.some((re) => re.test(String(t.url)))) continue;
      try { await chrome.scripting.executeScript({ target: { tabId: t.id }, files: ["im_engine.js"] }); out.injected++; } catch (_) {}
    }
  } catch (_) {}
  return out;
}
async function _applyWatchSet(list) {
  if (!Array.isArray(list) || !list.length) return { ok: true, applied: 0 };
  const specs = await _imSpecs();
  let cur = Object.assign({}, (await chrome.storage.local.get({ imWatch: {} })).imWatch || {});
  let n = 0;
  for (const w of list) {
    if (!w || typeof w !== "object") continue;
    const sid = String(w.spec || w.spec_id || "");
    const op = String(w.op || "set");
    if (op === "clear") { if (sid) delete cur[sid]; else cur = {}; n++; continue; }
    if (op !== "set") continue;
    const spec = specs.find((s) => s.id === sid) || (w.spec && typeof w.spec === "object" && w.spec.kind === "im" ? w.spec : null) || (cur[sid] && cur[sid].spec) || null;
    if (!spec) continue;
    cur[sid] = { spec_id: sid, spec, peers: (Array.isArray(w.peers) ? w.peers : (w.peers === "*" ? "*" : [])), kinds: (Array.isArray(w.kinds) && w.kinds.length ? w.kinds : ["msg_in", "msg_out", "unread", "system"]), updated: Math.floor(Date.now() / 1000) };
    n++;
  }
  await chrome.storage.local.set({ imWatch: cur });
  await _imEnsureWatchScripts(specs);
  return { ok: true, applied: n, watching: Object.keys(cur) };
}
async function _restoreImWatchOnBoot() {
  // SW 任意唤醒：按 storage.imWatch 的订阅重建内容脚本注册（注册表可能随浏览器重启丢失），并对已开命中标签补注入
  try {
    const st = await chrome.storage.local.get({ imWatch: {} });
    const w = st.imWatch || {};
    const ids = Object.keys(w);
    if (!ids.length) return { ok: true, restored: 0 };
    const specs = await _imSpecs();
    await _imEnsureWatchScripts(specs.filter((s) => ids.indexOf(s.id) >= 0));
    return { ok: true, restored: ids.length };
  } catch (e) { return { ok: false, error: String((e && e.message) || e) }; }
}
async function _imSpecInit() { try { await _imSpecs(true); } catch (_) {} try { await _imPullRemoteSpecs(); } catch (_) {} return { ok: true }; }
function _imScheduleFlush(delayMs) {
  if (_imDebounceT) return;
  _imDebounceT = setTimeout(async () => { _imDebounceT = null; try { await _imFlushEvents(); } catch (_) {} }, Math.max(0, Number(delayMs) || 200));
}
async function _imFlushEvents(force) {
  if (!force && Date.now() < _imNextAt) return { ok: true, skipped: "backoff", next_in_ms: _imNextAt - Date.now() };
  if (_imFlushP) return _imFlushP;
  _imFlushP = (async () => {
    let rounds = 0, acked = 0;
    while (rounds < 10) {
      rounds++;
      const st = await chrome.storage.local.get({ imEventOutbox: {}, envId: "", envGen: 0 });
      const ob = st.imEventOutbox && typeof st.imEventOutbox === "object" ? st.imEventOutbox : {};
      const keys = Object.keys(ob);
      const envId = String(st.envId || "");
      if (!keys.length || !envId) return { ok: true, empty: true, acked };
      keys.sort((x, y) => (Number((ob[x] || {}).observed_at) || 0) - (Number((ob[y] || {}).observed_at) || 0));
      const batchKeys = keys.slice(0, 50);
      const batch = batchKeys.map((k) => ob[k]);
      const r = await dashFetch("/api/ext/im/events", { method: "POST", body: JSON.stringify({ env_id: envId, gen: Number(st.envGen) || 0, events: batch }), timeoutMs: 12000 });
      // 成功判定只看 HTTP 200 + body.ok + ack 数组（绝不看 dashFetch 的 r.ok）
      if (r.status === 200 && r.data && r.data.ok && Array.isArray(r.data.ack)) {
        // 重读 storage 再删：避免上传期间内容脚本新写入的事件被旧快照覆盖（竞态）；中心 200 即表示已看过本批全部事件，未 ack 的为校验拒绝项，同样移出 outbox
        const st2 = await chrome.storage.local.get({ imEventOutbox: {} });
        const ob2 = Object.assign({}, (st2.imEventOutbox && typeof st2.imEventOutbox === "object") ? st2.imEventOutbox : {});
        for (const k of batchKeys) delete ob2[k];
        for (const id of r.data.ack) delete ob2[id];
        await chrome.storage.local.set({ imEventOutbox: ob2 });
        acked += r.data.ack.length;
        _imStats.batches_ok++; _imStats.acked += r.data.ack.length;
        _imBackMs = 5000; _imNextAt = 0;
        if (!Object.keys(ob2).length) return { ok: true, acked, cursor: r.data.cursor, env_total: r.data.env_total, env_distinct: r.data.env_distinct };
        continue;
      }
      // 失败/超时：outbox 原样保留，指数退避 5s→10s→20s→40s→60s；409 代际过期不偷 generation（等 relayLoop 重新注册）
      _imStats.batches_fail++;
      const err = String((r.data && r.data.error) || r.error || ("http_" + r.status));
      _imNextAt = Date.now() + (err === "E_STALE_GENERATION" ? Math.max(30000, _imBackMs) : _imBackMs);
      _imBackMs = Math.min(60000, _imBackMs * 2);
      try { relayLog("im events flush fail " + r.status + " " + err.slice(0, 60) + " retry_in " + Math.round((_imNextAt - Date.now()) / 1000) + "s pending " + keys.length); } catch (_) {}
      return { ok: false, error: err, status: r.status, pending: keys.length, retry_in_ms: _imNextAt - Date.now() };
    }
    return { ok: true, acked, partial: true };
  })().finally(() => { _imFlushP = null; });
  return _imFlushP;
}
try {
  chrome.storage.onChanged.addListener((ch, area) => {
    if (area !== "local" || !ch || !ch.imEventOutbox) return;
    const nv = ch.imEventOutbox.newValue;
    if (nv && typeof nv === "object" && Object.keys(nv).length) _imScheduleFlush(200);   // V2：新事件 ≤2s 到中心
  });
} catch (_) {}

// ---------------------------------------------------------------- 任务执行
// v0.33.0：中心取消 → 下一原子步前停手（SPEC-002 §3）。取消指令由 jobs/next 的 cancels 字段送达。
// 取消信号同时走两条路：① 当前任务执行期间并行跑一次 jobs/next?wait=0 快速轮询（下方 relayLoop 的 _watchCancelWhile），
// ② runJob 内部每 150ms 检查一次取消集合并与任务 Promise 竞速，所以长动作（wait/批量/网络等待）也能被中途打断。
const _jobCancelled = new Set();
function _jobCancelSet(id) {
  try {
    const k = String(id);
    _jobCancelled.add(k);
    if (k && k !== "undefined") {
      chrome.storage.local.get({ imSendCancel: {} }).then((r) => {
        const m = Object.assign({}, r.imSendCancel || {});
        m[k] = Date.now();
        const ks = Object.keys(m);
        if (ks.length > 200) { ks.sort((a, b) => (m[a] || 0) - (m[b] || 0)); for (const old of ks.slice(0, ks.length - 200)) delete m[old]; }
        chrome.storage.local.set({ imSendCancel: m }).catch(() => {});
      }).catch(() => {});
    }
  } catch (_) {}
}
function _jobCancelledTake(id) { const k = String(id); if (_jobCancelled.has(k)) { _jobCancelled.delete(k); return true; } return false; }
// 任务执行期间的取消观察者：并行于 runJob 跑，发现本任务的取消标记后立即触发 _onJobCancelled
function _watchCancelWhile(jobId, pollParams, trigger) {
  let stop = false;
  const loop = (async () => {
    try {
      // v0.38.0：观察者覆盖整个任务预算（原 40×400ms=16s 上限：超过 16s 的批次此后收不到取消；runJob 预算最大 45s）
      const _t0 = Date.now();
      for (let i = 0; !stop && Date.now() - _t0 < 75000; i++) {
        await sleep(400);
        if (stop) break;
        const qs = "client_id=" + encodeURIComponent(pollParams.client_id) + "&wait=0&ctrl_only=1" + (pollParams.conn ? "&conn=" + encodeURIComponent(pollParams.conn) + "&gen=" + encodeURIComponent(pollParams.gen) : "");
        const r = await dashFetch("/api/ext/jobs/next?" + qs, { signal: AbortSignal.timeout(8000) });
        // 注意：控制轮询成功时 body 是 {"ok":false,"empty":true,...}（与空心跳同形），dashFetch 的 r.ok 跟随 body.ok，
        // 所以这里只看 HTTP 是否拿到 data，不看 r.ok。
        if (r.status && r.status !== 200) relayLog("cancel-watch poll fail " + r.status + " " + String(r.error || "").slice(0, 60));
        if (r.data && Array.isArray(r.data.cancels) && r.data.cancels.length) {
          for (const x of r.data.cancels) {
            const xid = String((x && x.id) || x);
            _jobCancelSet(xid);
            relayLog("cancel-watch seen " + xid);
            if (xid === String(jobId)) { try { trigger(); } catch (_) {} }
          }
        }
        if (r.data && Array.isArray(r.data.watch_set) && r.data.watch_set.length) { try { await _applyWatchSet(r.data.watch_set); } catch (_) {} }   // v0.36.0：任务执行期间的订阅下发同样落地
      }
    } catch (_) {}
  })();
  return () => { stop = true; };
}
async function runJob(job) {
  const t0 = Date.now();
  let out;
  if (_jobCancelledTake(job.id)) {
    return { ok: false, error: "cancelled", cancelled: true, client_id: String(job.client_id || "") || await clientId(), ms: Date.now() - t0 };
  }
  // v0.32.1 客户端硬超时兜底：即使单个 browserOp 内部 Promise 挂死，relayLoop 也绝不永久阻塞后续任务
  const _req = Object.assign({}, (job && job.request) || {}, { _job_id: String((job && job.id) || (job && job.request && job.request._job_id) || '') });
  const _isBatchJob = job.kind === "browser" && (_req.op === "do" || _req.op === "batch");
  const _nSteps = Array.isArray(_req.steps) ? _req.steps.length : 1;
  const _opB = String(_req.op || "");
  // v0.34.1 runJob 预算与 _run_relay 服务端 cap 严格对齐（扩展预算恒小于服务端 cap 至少 4~6s，且大于各动作自身内部超时预算）
  const budgetMs = (function () {
    if (job.kind !== "browser") return 30000;
    if (_isBatchJob) return Math.min(44000, Math.max(18000, _nSteps * 5000));
    if (_opB === "open") return Math.min(23000, Math.max(15000, (Number(_req.timeout_ms) || 12000) + 5000));
    if (_opB === "wait") { const _wIn = Math.min(15000, Math.max(0, Number(_req.ms || _req.timeout_ms || 2000) || 2000)); return Math.max(12000, _wIn + 6000); }
    if (_opB === "eval") return 36000;
    if (_opB === "im_list") return 38000;
    if (_opB === "im_send") return 28000;   // v0.36.0：im_list 虚拟列表最多 80 页滚动 + 稳定等待，服务端 invoke 等待 35s
    if (_opB.indexOf("im_") === 0) return 20000;
    return 16000;
  })();
  // v0.33.0：取消竞速——任务执行期间每 150ms 看一眼取消集合，命中即以 cancelled 结束（不打断已发生的 DOM 副作用，只是不再等结果）；_cancelDone 保证竞速结束后轮询循环退出，不泄漏
  let _cancelHit = false, _cancelDone = false;
  const cancelWatch = (async () => { while (!_cancelDone) { await sleep(150); if (_cancelDone) break; if (_jobCancelledTake(job.id)) { _cancelHit = true; return await _cancelResultFor(_req, t0); } } })();
  try {
      const opP = (async () => {
        if (job.kind === "browser") {
          // v0.35.0 F8：写操作第二道闸——中心下发的幂等哈希命中且已执行过 → 直接回放首次结果，不再执行（I2）
          const gate = await _idemCheck(job.request);
          if (gate) return gate;
          const r = await browserOp(job.request.op, _opB === "im_send" ? _req : job.request);
          await _idemRecord(job.request, r);
          return r;
        }
        return { ok: false, error: "unknown job kind: " + job.kind };
      })();
      const res = await Promise.race([opP, cancelWatch, new Promise((res) => setTimeout(() => res({ ok: false, error: "job_hard_timeout", code: "job_hard_timeout", timeout_scope: "job", timeout_ms: budgetMs, retryable: false }), budgetMs))]);
      _cancelDone = true;
      out = res;
      if (_cancelHit) out = await _cancelResultFor(_req, t0);
  } catch (e) {
    const ec = String((e && e.code) || "");
    out = { ok: false, error: (e && e.message) || String(e), code: ec, retryable: false };
    if (ec === "job_exec_timeout") out.timeout_scope = "job";
    else if (ec === "inject_timeout") { out.timeout_scope = "inject"; out.error = "inject_timeout"; }
  }
  if (out && typeof out === "object" && out.ok === false && out.code === "inject_timeout") { out.timeout_scope = out.timeout_scope || "inject"; out.error = "inject_timeout"; }
  if (out && typeof out === "object" && out.timeout_scope === "job" && !out.message) {
    out.message = "浏览器任务执行超过 " + Math.round(budgetMs / 1000) + " 秒未结束（目标页脚本可能正在跳转或未响应）；队列已释放，请先查询 browser_tabs 或轻量 snapshot 确认状态，不要直接重发刚超时的点击/输入。";
  }
  if (!out || typeof out !== "object") out = { ok: false, error: "empty_job_result" };
  try {
    const _btj = Number(_req.tab_id || 0);
    const _opBj = String(_req.op || ""); if (_btj && _opBj !== "wait" && out && out.ok === false && (out.error === "job_hard_timeout" || out.code === "job_exec_timeout")) _markTabBad(_btj, 12000);
  } catch (_) {}
  out.ms = Date.now() - t0;
  out.client_id = String(job.client_id || "") || await clientId();
  return out;
}

// v0.35.0 SPEC-002 §3.3/§4：写操作执行中被取消时，用页面真实副作用时间戳区分「点击前」与「点击后、回读前」
async function _writeActTs(req) {
  // 由 SW 侧 _act() 在实际派发动作（click/type/key/eval/login/drag 等）完成时打点，不依赖页面 world 注入（避开 CSP 与跨 world 隔离）
  try {
    const tid = Number(req && req.tab_id) || Number(_curOpTabId || 0) || await activeTabId();
    if (!tid) return 0;
    const ts = Number(_actTsMap[tid] || 0) || 0;
    return ts;
  } catch (_) { return 0; }
}
async function _cancelResultFor(req, jobStartTs) {
  if (String((req && req.op) || "") === "im_send") {
    let entry = null;
    try {
      const r = await chrome.storage.local.get({ imSendAct: {} });
      entry = (r.imSendAct || {})[String((req && req._job_id) || "")] || null;
    } catch (_) {}
    // 明确「尚未派发发送动作」的状态（writing 锚点尚未落/not_sent 已恢复）：一律 before_act，不抹 composer 原值语义
    if (!entry || !(entry.ts > 0) || entry.state === "not_sent") {
      return { ok: false, error: "cancelled", cancelled: true, phase: "before_act" };
    }
    if (entry.result && typeof entry.result === "object") return entry.result;
    return {
      ok: false, error: "cancelled_after_send", code: "E_UNKNOWN", error_code: "E_UNKNOWN",
      cancelled: true, cancelled_after_send: true, unknown: true, phase: "after_act",
      act_ts: entry.ts,
      receipt: { state: "unknown", text_hash: entry.text_hash || "", chars: Number(entry.chars) || 0,
                 at: Math.floor(Date.now() / 1000), message_id: null, evidence: "send_dispatched_cancel_before_receipt" }
    };
  }
  const isWrite = ["click", "type", "key", "do", "batch", "patch", "drag", "login", "eval"].indexOf(String((req && req.op) || "")) >= 0;
  if (!isWrite) return { ok: false, error: "cancelled", cancelled: true };
  const ts = await _writeActTs(req);
  if (ts === 0 || (ts > 0 && ts < (jobStartTs || 0) - 50)) {
    return { ok: false, error: "cancelled", cancelled: true, act_ts: ts, phase: "before_act" };
  }
  return { ok: false, error: "cancelled_after_send", receipt: "unknown", phase: "after_act", act_ts: ts,
           evidence: ts < 0 ? "act_check_unavailable" : "side_effect_dispatched" };
}

// v0.35.0（SPEC-002 §2 第二道闸 / F8）：chrome.storage.local.idem = { [idem-<sha256>]: {status, result, ts} }
// 写操作 7 天、读操作 LRU 500；中心去重失效时扩展仍保证同一幂等键只产生一次副作用。
const _IDEM_TTL_MS = 7 * 24 * 3600 * 1000;
async function _idemCheck(req) {
  try {
    const k = req && req.idem && req.idem.key;
    if (!k || !req.idem.write) return null;
    const o = await chrome.storage.local.get({ idem: {} });
    const e = o.idem && o.idem[k];
    if (e && (e.status === "confirmed" || e.status === "sent")) {
      return Object.assign({}, (e.result && typeof e.result === "object") ? e.result : { ok: true }, { ok: !!(e.result && e.result.ok), replayed: true, idem_key: k });
    }
  } catch (_) {}
  return null;
}
async function _idemRecord(req, r) {
  try {
    const k = req && req.idem && req.idem.key;
    if (!k || !req.idem.write || !r || r.ok !== true) return;
    const o = await chrome.storage.local.get({ idem: {} });
    const m = o.idem || {};
    m[k] = { status: "confirmed", result: _idemTrim(r), ts: Date.now() };
    const keys = Object.keys(m);
    for (const kk of keys) { if (Date.now() - (m[kk].ts || 0) > _IDEM_TTL_MS) delete m[kk]; }
    const keep = Object.keys(m).sort((a, b) => (m[b].ts || 0) - (m[a].ts || 0)).slice(0, 500);
    const next = {};
    for (const kk of keep) next[kk] = m[kk];
    await chrome.storage.local.set({ idem: next });
  } catch (_) {}
}
function _idemTrim(r) {
  const o = {};
  for (const k of Object.keys(r || {})) {
    if (k === "shot" || k === "image" || k === "html" || k === "telemetry" || k === "client_id" || k === "ms") continue;
    const v = r[k];
    o[k] = (typeof v === "string" && v.length > 2000) ? v.slice(0, 2000) : v;
  }
  return o;
}
// v0.35.0 F1：结果先落 outbox 再上传；SW 在回传前被杀，重启后按序回放（中心按迟到结果落账 → confirmed）
const _OUTBOX_MAX = 50;
async function _outboxPush(jobId, body) {
  try {
    const o = await chrome.storage.local.get({ resultOutbox: [] });
    const q = (o.resultOutbox || []).filter((x) => x && x.job_id !== jobId);
    q.push({ job_id: jobId, body: body, ts: Date.now(), tries: 0 });
    await chrome.storage.local.set({ resultOutbox: q.slice(-_OUTBOX_MAX) });
  } catch (_) {}
}
async function _outboxRemove(jobId) {
  try {
    const o = await chrome.storage.local.get({ resultOutbox: [] });
    const q = (o.resultOutbox || []).filter((x) => x && x.job_id !== jobId);
    await chrome.storage.local.set({ resultOutbox: q });
  } catch (_) {}
}
async function _outboxFlush() {
  let o;
  try { o = await chrome.storage.local.get({ resultOutbox: [] }); } catch (_) { return 0; }
  const q = o.resultOutbox || [];
  if (!q.length) return 0;
  let sent = 0;
  for (const item of q) {
    const url = "/api/ext/jobs/" + encodeURIComponent(item.job_id) + "/result";
    try {
      const r = await dashFetch(url, { method: "POST", body: JSON.stringify(item.body || {}), signal: AbortSignal.timeout(15000) });
      // 2xx 已落账（含 late）→ 移除；409/400/404/410/422 是中心明确拒收（旧连接/已终结）→ 账本为准，移除；
      // 仅网络层失败（status 0）、429 限流、5xx 服务端临时错误保留重试（绝不因 500 丢结果）。
      if (!r || r.status === 0 || r.status === 429 || r.status >= 500) { item.tries = (item.tries || 0) + 1; }
      else { sent++; await _outboxRemove(item.job_id); relayLog("outbox flushed " + item.job_id + " status=" + r.status); }
    } catch (_) { item.tries = (item.tries || 0) + 1; }
    if ((item.tries || 0) > 200 || Date.now() - (item.ts || 0) > _IDEM_TTL_MS) await _outboxRemove(item.job_id);
  }
  if (sent) relayLog("outbox replayed " + sent);
  return sent;
}

// 中继日志（最近 60 条，options 页可看；SW 控制台在浏览器里不易观察）
async function relayLog(msg) {
  try {
    const o = await chrome.storage.local.get({ relayLog: [] });
    o.relayLog.push(new Date().toTimeString().slice(0, 8) + " " + msg);
    o.relayLog = o.relayLog.slice(-60);
    await chrome.storage.local.set({ relayLog: o.relayLog });
  } catch (_) {}
}
let relayOn = false;
// v0.35.0: dash/token/clientId change aborts in-flight long poll and reconnects with new config immediately
let _relayEpoch = 0;
let _relayAbort = null;
try {
  chrome.storage.onChanged.addListener((ch, area) => {
    if (area === "local" && ((ch.dash && ch.dash.newValue !== ch.dash.oldValue) || (ch.token && ch.token.newValue !== ch.token.oldValue) || (ch.clientId && ch.clientId.oldValue && ch.clientId.newValue && ch.clientId.oldValue !== ch.clientId.newValue))) {
      _relayEpoch++;
      if (_relayAbort) { try { _relayAbort.abort(); } catch (_) {} }
    }
  });
} catch (_) {}
function startRelayLoop() {
  if (relayOn) return;
  try { _outboxFlush().catch(() => {}); } catch (_) {}
  let p;
  try { p = relayLoop(); } catch (_) { relayOn = false; p = null; }
  if (p && typeof p.catch === "function") {
    p.catch((e) => {
      relayOn = false;
      try { relayLog("relay crashed -> restart in 2s: " + String((e && e.message) || e).slice(0, 120)); } catch (_) {}
      setTimeout(() => { try { startRelayLoop(); } catch (_) {} }, 2000);
    });
  }
}
async function relayLoop() {
  if (relayOn) return;
  relayOn = true;
  try {
  let cid = await clientId();
  while (relayOn) {
    // outbox 补偿：每次长轮询前补投未确认的回执（3s 节流；网络恢复后无需重启 SW 即可落账）
    if (Date.now() - (startRelayLoop._lastOb || 0) > 3000) {
      startRelayLoop._lastOb = Date.now();
      try { await _outboxFlush(); } catch (_) {}
      try { _imFlushEvents().catch(() => {}); } catch (_) {}   // v0.36.0：IM 事件 outbox 节流补投（内部按退避窗口自我节流）
    }
    try { cid = await clientId(); } catch (_) { await sleep(1500); continue; }
    let wait = 3000;
    try {
      try { await _envLoadMode(); } catch (_) {}
      let _pp = { client_id: cid, gen: 0, conn: "" };
      try { if (typeof RuntimeAgent !== "undefined") { await RuntimeAgent.ensure(); _pp = await RuntimeAgent.pollParams(); } } catch (_) {}
      const _qs = "client_id=" + encodeURIComponent(cid) + "&wait=20" + (_pp.conn ? "&conn=" + encodeURIComponent(_pp.conn) + "&gen=" + encodeURIComponent(_pp.gen) : "");
      const _ep = _relayEpoch;
      const _ac = new AbortController();
      _relayAbort = _ac;
      const _to = setTimeout(() => { try { _ac.abort(); } catch (_) {} }, 30000);
      let r;
      try {
        r = await dashFetch("/api/ext/jobs/next?" + _qs, { signal: _ac.signal });
      } finally {
        clearTimeout(_to);
        if (_relayAbort === _ac) _relayAbort = null;
      }
      if (_ep !== _relayEpoch) { relayFails = 0; await sleep(50); continue; }
      if (r.data && r.data.revoked) {
        relayLog("env revoked: " + String(r.data.reason || ""));
        try { await RuntimeAgent.onRevoked(r.data); } catch (_) {}
        wait = 2000; continue;
      }
      // v0.36.0：控制轮询成功时 body 是 {"ok":false,"empty":true,...}（dashFetch 的 r.ok 跟随 body.ok），所以只看 HTTP 是否拿到 data，不看 r.ok（否则冷却/心跳期取消被吞）
      if (r.data && Array.isArray(r.data.cancels) && r.data.cancels.length) {
        r.data.cancels.forEach((x) => _jobCancelSet(String((x && x.id) || x)));
        relayLog("cancel " + r.data.cancels.map((x) => String((x && x.id) || x)).join(","));
      }
      if (r.data && Array.isArray(r.data.watch_set) && r.data.watch_set.length) { try { await _applyWatchSet(r.data.watch_set); } catch (_) {} }   // v0.36.0 SPEC-003 im_watch 订阅下发
      if (r.data && r.data.job) {
        const job = r.data.job;
        wait = 0;
        relayLog("job " + job.id + " " + job.kind + " " + (job.request && job.request.op) + " poll_ms=" + (r.ms || 0));
        if (_stopped()) {
          // 运营点了「停止」：不发新动作，立即把拒绝结果回传（模型会收到「运营已停止操作」）
          relayLog("stopped " + job.id + " " + job.kind);
          await dashFetch("/api/ext/jobs/" + encodeURIComponent(job.id) + "/result", { method: "POST", body: JSON.stringify({ ok: false, error: "运营已停止操作", stopped: true }) });
        } else try {
          // 顺序执行：await 期间 SW 不会被判空闲；任务结束立刻回传再继续长轮询
          // v0.33.0：任务执行期间并行观察中心取消（长轮询此刻被占用，取消指令只能走快速轮询送达）
          const _stopWatch = _watchCancelWhile(job.id, _pp, () => _jobCancelSet(job.id));
          let out;
          try { out = await runJob(job); } finally { try { _stopWatch(); } catch (_) {} }
          relayFails = 0;
          relayLog("done " + job.id + " ok=" + (out && out.ok) + " ms=" + (out && out.ms));
          // v0.35.0：回执带 conn/gen（中心 F6 校验：旧连接的结果拒收）；先写 outbox 再上传（F1：SW 被杀后重启回放）
          if (_pp && _pp.conn) { out.conn = _pp.conn; out.gen = _pp.gen; }
          const _postUrl = "/api/ext/jobs/" + encodeURIComponent(job.id) + "/result";
          const _postBody = JSON.stringify(out);
          await _outboxPush(job.id, out);
          const _pr = await dashFetch(_postUrl, { method: "POST", body: _postBody, signal: AbortSignal.timeout(15000) });
          if (_pr && _pr.status >= 200 && _pr.status < 300) { await _outboxRemove(job.id); }
          else if (_pr && (_pr.status === 0 || _pr.status === 429 || _pr.status >= 500)) {
            relayLog("result post retry (deferred) " + job.id + " status=" + _pr.status);
          } else if (_pr && _pr.status >= 400) {
            await _outboxRemove(job.id);   // 中心明确拒收（旧连接/已终结/参数错误）：账本为准，不重放
          }
        } catch (e) {
          await dashFetch("/api/ext/jobs/" + encodeURIComponent(job.id) + "/result", { method: "POST", body: JSON.stringify({ ok: false, error: String(e) }) });
        }
      } else if (r.ok || r.status === 200) { wait = 80; relayFails = 0; }   // 长轮询空返回 {"ok":false,"empty":true} 是正常心跳，不算失败
      else {
        relayFails += 1;
        wait = relayFails >= 3 ? 10000 : 5000;   // 连续失败指数退一档：3 次后 5s→10s，避免猛打看板
        console.log("[relay] poll failed", r.status, (r.text || "").slice(0, 200));
      }
    } catch (_) { relayFails += 1; wait = relayFails >= 3 ? 10000 : 5000; }
    await sleep(wait);
  }
  } finally {
    relayOn = false;
  }
}

// ---------------------------------------------------------------- 消息入口
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    if (!msg || !msg.type) return { ok: false, error: "bad message" };
    switch (msg.type) {
      case "ping": return { ok: true, t: Date.now(), relay: relayOn };
      // BP_STUCK_GUARD_V1：IM 可信点击/回车（供 im_engine.js 在点击发送按钮/回车时升级 isTrusted=true）与未发送提醒轮询
      case "imTrustedAct": return await _imTrustedAct(msg);
      case "imAttentionNow": {
        const fresh = await _imAttentionPoll(true);
        if (fresh) return { ok: true, attention: fresh };
        const st = await chrome.storage.local.get({ imAttentionCache: null });
        return { ok: !!(st.imAttentionCache), attention: st.imAttentionCache || { count: 0, items: [], copied_items: [] } };
      }
      case "imAttentionOpenHub": {
        try {
          const c = await cfg();
          const url = c.dash.replace(/\/$/, "") + "/api/ext/hub#focus=im-attn";
          const tabs = await chrome.tabs.query({ url: c.dash.replace(/\/$/, "") + "/api/ext/hub*" }).catch(() => []);
          if (tabs && tabs.length) {
            await chrome.tabs.update(tabs[0].id, { active: true, url });
            try { await chrome.windows.update(tabs[0].windowId, { focused: true }); } catch (_) {}
            return { ok: true, tabId: tabs[0].id };
          }
          const nt = await chrome.tabs.create({ url, active: true });
          return { ok: true, tabId: nt && nt.id };
        } catch (e) { return { ok: false, error: String((e && e.message) || e) }; }
      }
      case "ensureClientId": return { ok: true, clientId: await clientId() };
      case "getCooldowns": return { ok: true, cooldowns: await listCooldowns() };
      case "syncApiSense": return await syncApiSenseScript();
      case "envStatus": return await RuntimeAgent.status();
      case "envRegister": return { ok: await RuntimeAgent.register("message") };
      case "envSetMode": { await RuntimeAgent.setMode(String(msg.mode || "focus")); _envBackground = String(msg.mode || "focus") === "background"; return { ok: true, mode: msg.mode }; }
      case "flywheelMineNow": return await ComponentFlywheel.mineNow(msg.tab_id, { maxItems: msg.max_items || 80, report: msg.report !== false, forceLocal: msg.force_local === true });
      case "flywheelPullNow": return await ComponentFlywheel.pullBundle(true);
      case "flywheelStatus": return await ComponentFlywheel.status();
      case "flywheelRunProbes": return await ComponentFlywheel.runProbes(msg.probes || [], null);
      case "clearCooldown": await clearCooldown(String(msg.host || "")); return { ok: true, host: String(msg.host || "") };
      case "cdpStatus": return typeof CdpInput !== "undefined" ? CdpInput.status(msg.tab_id) : { sessions: [] };
      case "stealthCheck": return { ok: true, stealth: await isStealthUrl(String(msg.url || "")) };
      case "openSidePanel": {
        // 用户手势（页面上的点击）只随这条消息传到 onMessage 的同步栈内：
        // sidePanel.open() 必须是本分支的第一件事，之前任何 await（storage.set / sendMessage /
        // tabs.query）都会让 Chrome 报 "sidePanel.open() may only be called in response to a user gesture"。
        const mode = ["chat", "browser", "image", "jst"].includes(msg.mode) ? msg.mode : "chat";
        const tabId = msg.tabId || (sender.tab && sender.tab.id);
        if (!tabId) return { ok: false, error: "找不到当前标签页，请从网页面板重新打开。" };
        const opening = chrome.sidePanel.open({ tabId });
        // 模式先落 storage（不 await，不抢手势）：侧栏若是新开的，启动时会从 storage 读到目标模块
        chrome.storage.local.set({ sidePanelMode: mode, sidePanelModeAt: Date.now() });
        let opened = true;
        try { await opening; } catch (e) { opened = false; console.warn("[sw] sidePanel.open failed", e && e.message); }
        // 侧栏已经开着时它监听 sidePanelMode 立即切模块；刚打开的则由上面的 storage 接住
        try { await chrome.runtime.sendMessage({ type: "sidePanelMode", mode }); } catch (_) {}
        // 工作台打开 → 当前页顶部挂起灵动岛（侧栏随后会按模块刷新文案）
        fxIdleSet(true).catch(() => {});
        return opened ? { ok: true, mode } : { ok: false, error: "浏览器拒绝了打开右侧栏，请再点一次模块按钮，或点浏览器工具栏的扩展图标。" };
      }
      case "fxIdle": return await fxIdleSet(!!msg.on, msg.label);
      case "fxSession": return await fxSessionSet(msg);
      case "followGet": return { ok: true, followAi, focus: aiFocusTab };
      case "followSet": {
        followAi = !!msg.on;
        await chrome.storage.local.set({ followAi });
        return { ok: true, followAi };
      }
      case "focusTab": {
        const tid = Number(msg.tabId) || aiFocusTab.tabId;
        if (!tid) return { ok: false, error: "no_tab" };
        await focusTabNow(tid, true);
        return { ok: true, tabId: tid };
      }
      case "fxStop": {
        _panicUntil = Date.now() + 60000;
        fxActive = false; fxActiveTabId = 0;
        relayLog("fxStop on");
        fxIdleSet(true, "已停止 · 待命中").catch(() => {});
        try { chrome.runtime.sendMessage({ type: "sidePanelStop" }).catch(() => {}); } catch (_) {}
        return { ok: true, stopped: true };
      }
      case "pageSpec": return await pageSpecFor(msg.url || (sender.tab && sender.tab.url) || "");
      case "dash": return await dashFetch(msg.path, msg);
      case "studioOpen": return await studioOpenPage(msg, sender);
      case "studioOpenLab": {
        if (!msg.artifactId) return { ok: false, error: "缺少 artifactId" };
        const labUrl = chrome.runtime.getURL("studio_lab.html") + "?id=" + encodeURIComponent(String(msg.artifactId));
        const t = await chrome.tabs.create({ url: labUrl, active: true });
        return { ok: true, tabId: (t && t.id) || 0, url: labUrl };
      }
      case "studioInject": return await studioInjectTab(Number(msg.tabId) || 0, !!msg.allFrames);
      case "studioRunOnTab": {
        const aid = String(msg.artifactId || (msg.payload && msg.payload.artifactId) || "").trim().toLowerCase();
        if (!/^[a-f0-9]{16}$/.test(aid)) return { ok: false, error: "artifactId 无效" };
        let tabId = 0;
        try {
          const tabs = await chrome.tabs.query({ url: ["http://*/api/ext/artifact*", "https://*/api/ext/artifact*"] });
          for (const t of tabs) {
            const s = String(t.url || "");
            if (s.includes("id=" + aid) && !/[?&]download=1/.test(s) && !/[?&]branch=[123]/.test(s)) { tabId = t.id; break; }
          }
        } catch (_) {}
        if (!tabId) {
          const op = await studioOpenPage({ artifactId: aid, branch: "", focus: msg.focus !== false }, sender);
          if (op && op.tabId) tabId = op.tabId;
        }
        if (!tabId) return { ok: false, error: "无法打开工作室标签页" };
        try { await studioInjectTab(tabId, false); } catch (_) {}
        const t0 = Date.now();
        let ready = false;
        while (Date.now() - t0 < 15000) {
          try {
            const pr = await chrome.tabs.sendMessage(tabId, { type: "studioCommand", targetId: aid, cmd: "ping" });
            if (pr && pr.ready) { ready = true; break; }
          } catch (_) {}
          await new Promise((r) => setTimeout(r, 300));
        }
        if (!ready) return { ok: false, error: "studio_tab_not_ready", tabId };
        const pl = Object.assign({}, msg.payload || {});
        pl.type = "studioCommand";
        pl.targetId = aid;
        pl.targetBranch = "main";
        if (!pl.cmd) pl.cmd = "run";
        if (String(pl.cmd).toLowerCase() === "run" && pl.wait == null) pl.wait = true;
        const res = await chrome.tabs.sendMessage(tabId, pl);
        if (res && typeof res === "object") { if (!res.tabId) res.tabId = tabId; return res; }
        return { ok: false, error: "empty_tab_response", tabId };
      }
      case "studioMainEval": {
        const senderFrameUrl = (sender && (sender.url || (sender.tab && sender.tab.url))) || "";
        let tid = 0;
        if (sender && sender.tab && sender.tab.id && _isArtifactStudioUrl(senderFrameUrl)) tid = sender.tab.id;
        if (!tid) return { ok: false, error: "studioMainEval 仅允许在网页工作室页面中调用", code: "forbidden_origin", cdp_fallback: false };
        if (typeof CdpInput === "undefined") return { ok: false, error: "cdp_input 未加载", cdp_fallback: true };
        const js = String(msg.js || "");
        if (js.length > 200000) return { ok: false, error: "脚本过长", cdp_fallback: false };
        try {
          const wasAttached = CdpInput.isAttached(tid);
          await CdpInput.attach(tid);
          try {
            const expr = "(async function(){try{var __v=await (async function(){\n" + js + "\n}).apply(window);var __s=null;if(typeof __v!=='undefined'){try{__s=JSON.parse(JSON.stringify(__v));}catch(_e){try{__s=String(__v);}catch(__e){__s='[obj]';}}}return JSON.stringify({ok:true,value:__s});}catch(e){return JSON.stringify({ok:false,error:String(e&&e.stack||e)});}})()";
            let contextId = null;
            try {
              const ctxs = [];
              const onEv = (src, method, params) => {
                if (src && src.tabId === tid && method === "Runtime.executionContextCreated" && params && params.context) ctxs.push(params.context);
              };
              chrome.debugger.onEvent.addListener(onEv);
              try {
                await chrome.debugger.sendCommand({ tabId: tid }, "Runtime.enable", {});
                await new Promise((r) => setTimeout(r, 100));
              } finally { try { chrome.debugger.onEvent.removeListener(onEv); } catch (_) {} }
              const wantFid = sender && typeof sender.frameId === "number" ? sender.frameId : null;
              if (wantFid != null && wantFid > 0) {
                const hit = ctxs.find((c) => c.auxData && c.auxData.frameId === wantFid);
                if (hit) contextId = hit.id;
              }
            } catch (_) { contextId = null; }
            if (sender && typeof sender.frameId === "number" && sender.frameId > 0 && contextId == null) {
              return { ok: false, error: "subframe_context_not_found", cdp_fallback: false };
            }
            const evalParams = { expression: expr, awaitPromise: true, returnByValue: true, userGesture: true };
            if (contextId != null) evalParams.contextId = contextId;
            const r = await chrome.debugger.sendCommand({ tabId: tid }, "Runtime.evaluate", evalParams);
            const val = r && r.result && r.result.value;
            if (typeof val === "string") {
              try { const o = JSON.parse(val); return { ok: !!o.ok, value: o.value != null ? o.value : null, error: o.error || null, via: "cdp" }; } catch (_) {}
            }
            const desc = r && r.exceptionDetails && ((r.exceptionDetails.exception && r.exceptionDetails.exception.description) || r.exceptionDetails.text);
            return { ok: false, error: String(desc || "main_eval_empty"), via: "cdp" };
          } finally {
            if (!wasAttached) { try { await CdpInput.detach(tid, "studio_eval_done"); } catch (_) {} }
          }
        } catch (e) {
          return { ok: false, error: String((e && e.message) || e), cdp_fallback: true };
        }
      }
      case "studioCdp": {
        const op = String(msg.op || "");
        let tid = 0;
        if (sender && sender.tab && sender.tab.id && _isArtifactStudioUrl(sender.tab.url)) tid = sender.tab.id;
        if (!tid) return { ok: false, error: "studioCdp 仅允许在网页工作室标签中调用", code: "forbidden_origin", cdp_unavailable: false };
        if (typeof CdpInput === "undefined") return { ok: false, error: "cdp_input 未加载", code: "no_cdp_input", cdp_unavailable: true };
        try {
          if (op === "click") {
            return await CdpInput.click(tid, Number(msg.x), Number(msg.y), { double: !!msg.double });
          }
          if (op === "type") {
            return await CdpInput.typeText(tid, Number(msg.x) || 0, Number(msg.y) || 0, String(msg.text != null ? msg.text : ""), { clear: msg.clear !== false, submit: !!msg.submit });
          }
          if (op === "key") {
            return await CdpInput.key(tid, String(msg.key || "Enter"), Array.isArray(msg.modifiers) ? msg.modifiers : []);
          }
          return { ok: false, error: "不支持的 studioCdp op: " + op };
        } catch (e) {
          const code = String((e && (e.code || e.name)) || "cdp_error");
          const unavail = !!(e && e.cdp_unavailable) || /cdp_unavailable|debugger|attach|target_closed/i.test(code);
          return { ok: false, error: String((e && e.message) || e), code, cdp_unavailable: unavail };
        }
      }
      case "studioEvent": {
        try {
          chrome.runtime.sendMessage({ type: "studioEventBroadcast", event: msg.event || null }, () => { void (chrome.runtime && chrome.runtime.lastError); });
        } catch (_) {}
        return { ok: true };
      }
      case "panic": {
        _panicUntil = msg.on ? Date.now() + (Number(msg.ms) || 60000) : 0;
        if (msg.on) { fxActive = false; fxActiveTabId = 0; fxIdleSet(true, "已停止 · 待命中").catch(() => {}); }
        relayLog("panic " + (msg.on ? "on" : "off"));
        return { ok: true, stopped: _stopped() };
      }
      case "browserOp": return await browserOp(msg.op, msg.args);
      case "regionPick": return await regionPick(msg.tabId);
      case "recordStart": return await recordStart(msg.tabId);
      case "recordEvent": return recordEvent(msg.step);
      case "recordStop": return await recordStop();
      case "recordStatus": return { ok: true, active: recState.active, count: recState.steps.length, tabId: recState.tabId };
      case "ghost": return await ghostPreview(msg);
      case "pageContext": return await pageContext();
      case "accountsList": {
        const store = await getAccountStore();
        return { ok: true, accounts: store.siteAccounts, allowPasswordAutoFill: store.allowPasswordAutoFill !== false };
      }
      case "accountsSave": return await saveAccountItem(msg.account);
      case "accountsDelete": return await deleteAccountItem(msg.id);
      case "accountsSetPolicy": {
        const allow = !!msg.allowPasswordAutoFill;
        await chrome.storage.local.set({ allowPasswordAutoFill: allow });
        return { ok: true, allowPasswordAutoFill: allow };
      }
      case "accountsTestLogin": return await browserOp("login", { tab_id: msg.tabId, account_id: msg.accountId });
      case "openOptions": chrome.runtime.openOptionsPage(); return { ok: true };
      case "updateCheck": return await updateCheck(true);
      case "updateApply": return await updateApply();
      case "updateStatus": return await updateStatus();
      default: return { ok: false, error: "unknown type: " + msg.type };
    }
  })().then(sendResponse, (e) => sendResponse({ ok: false, error: String((e && e.message) || e) }));
  return true;
});

async function pageContext() {
  const _tid = await activeTabId();
  const t = _tid != null ? await chrome.tabs.get(_tid).catch(() => null) : null;
  if (!t) return {};
  const url = t.url || "";
  const ctx = { url, title: t.title || "", tab_id: t.id };   // tab_id 给侧栏定位幽灵预览用；服务端不读
  const m = url.match(/[?&/](?:itemId|item_id|id)[=/](\d{6,})/i);   // ?itemId= 与 /itemId/ 两种形式
  if (m) ctx.item_id = m[1];
  try {
    const urls = /^https?:\/\//.test(url) ? await getAllFrameUrls(t.id, url) : [url];
    ctx.accounts = (await listAccountsMeta(urls, false)).slice(0, 20);
  } catch (_) {}
  if (/^https?:\/\//.test(url)) {
    try {
      const sel = await inject(t.id, "ISOLATED", () => String(window.getSelection && window.getSelection() || "").slice(0, 2000), []);
      if (sel && sel.trim()) ctx.selection = sel.trim();
    } catch (_) { /* restricted page */ }
  }
  return ctx;
}

// 0.9.0 Offscreen 常驻保活：offscreen 文档连端口后每 20s 发一次 ping，让 SW 不被空闲回收（后台定时/中继更稳）
async function ensureOffscreen() {
  try {
    if (!chrome.offscreen) return false;
    const has = await chrome.offscreen.hasDocument();
    if (!has) await chrome.offscreen.createDocument({ url: "offscreen.html", reasons: ["WORKERS"], justification: "Keep relay polling and scheduled browser operations alive" });
    return true;
  } catch (e) { try { await relayLog("ensureOffscreen: " + String((e && e.message) || e).slice(0, 120)); } catch (_) {} return false; }
}

// 0.9.0 空间圈选：注入全屏遮罩让运营拖框，返回矩形 + 当前视口截图（用于「针对这块区域提问」）
async function regionPick(tabId) {
  tabId = tabId || await activeTabId();
  if (!tabId) return { ok: false, error: "没有可圈选的网页" };
  const t = await assertWebTab(tabId);
  try { if (_mayBringToFront("operator")) { await chrome.tabs.update(tabId, { active: true }); await sleep(120); } } catch (_) {}
  const r = await inject(tabId, "ISOLATED", function () {
    return new Promise(function (resolve) {
      var old = document.getElementById("__yhPick"); if (old) old.remove();
      var box = document.createElement("div"); box.id = "__yhPick";
      box.style.cssText = "position:fixed;inset:0;z-index:2147483647;cursor:crosshair;background:rgba(15,23,42,.12)";
      var rect = document.createElement("div");
      rect.style.cssText = "position:fixed;border:2px solid #2563eb;background:rgba(37,99,235,.12);display:none;pointer-events:none";
      var tip = document.createElement("div");
      tip.textContent = "拖动圈选要问 AI 的区域 · Esc 取消";
      tip.style.cssText = "position:fixed;left:50%;top:12px;transform:translateX(-50%);background:#0f172a;color:#fff;font:13px/1.4 system-ui;padding:6px 12px;border-radius:8px;pointer-events:none;z-index:1";
      box.appendChild(rect); box.appendChild(tip); (document.body || document.documentElement).appendChild(box);
      var sx = 0, sy = 0, drawing = false, done = false;
      function fin(out) { if (done) return; done = true; box.remove(); document.removeEventListener("keydown", onKey, true); resolve(out); }
      function onKey(e) { if (e.key === "Escape") { e.preventDefault(); fin({ ok: false, error: "cancelled" }); } }
      document.addEventListener("keydown", onKey, true);
      box.addEventListener("mousedown", function (e) { e.preventDefault(); drawing = true; sx = e.clientX; sy = e.clientY; rect.style.display = "block"; rect.style.left = sx + "px"; rect.style.top = sy + "px"; rect.style.width = "0px"; rect.style.height = "0px"; });
      box.addEventListener("mousemove", function (e) { if (!drawing) return; var x = Math.min(sx, e.clientX), y = Math.min(sy, e.clientY); rect.style.left = x + "px"; rect.style.top = y + "px"; rect.style.width = Math.abs(e.clientX - sx) + "px"; rect.style.height = Math.abs(e.clientY - sy) + "px"; });
      box.addEventListener("mouseup", function (e) { if (!drawing) return; drawing = false; var x = Math.min(sx, e.clientX), y = Math.min(sy, e.clientY), w = Math.abs(e.clientX - sx), h = Math.abs(e.clientY - sy); if (w < 8 || h < 8) { rect.style.display = "none"; return; } fin({ ok: true, rect: { x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) }, vw: window.innerWidth, vh: window.innerHeight, title: document.title, url: location.href }); });
    });
  }, []);
  if (!r || !r.ok) return r || { ok: false, error: "cancelled" };
  let dataUrl = "";
  try { await sleep(100); dataUrl = await chrome.tabs.captureVisibleTab(t.windowId, { format: "jpeg", quality: 60 }); } catch (_) {}
  return { ok: true, tab_id: tabId, rect: r.rect, vw: r.vw, vh: r.vh, title: r.title || t.title, url: r.url || t.url, image: dataUrl };
}

// ---------------------------------------------------------------- 0.26.0 演示录制模式（严格脱敏密码）
let recState = { active: false, tabId: 0, startedAt: 0, startUrl: "", steps: [] };
async function injectRecorder(tabId, stepCount) {
  if (!tabId) return { ok: false };
  try {
    await assertWebTab(tabId);
    return await inject(tabId, "ISOLATED", function (initCount) {
      if (typeof window.__yhRecCleanup === "function") {
        try { window.__yhRecCleanup(); } catch (_) {}
      }
      var bar = document.getElementById("__yhRecBar");
      if (!bar) {
        bar = document.createElement("div");
        bar.id = "__yhRecBar";
        bar.style.cssText = "position:fixed;top:14px;left:50%;transform:translateX(-50%);z-index:2147483647;display:flex;align-items:center;gap:10px;padding:7px 10px 7px 13px;border-radius:999px;background:rgba(18,18,22,.9);color:#f5f5f7;font:500 12.5px/1 system-ui,-apple-system,sans-serif;box-shadow:0 8px 28px rgba(0,0,0,.32),inset 0 0 0 1px rgba(255,255,255,.14);backdrop-filter:blur(16px);pointer-events:auto";
        var dot = document.createElement("span");
        dot.style.cssText = "width:8px;height:8px;border-radius:50%;background:#ff453a;box-shadow:0 0 0 3px rgba(255,69,58,.28);flex:none";
        var cnt = document.createElement("span");
        cnt.id = "__yhRecCnt";
        var btn = document.createElement("button");
        btn.id = "__yhRecDone";
        btn.type = "button";
        btn.textContent = "完成录制";
        btn.style.cssText = "height:24px;padding:0 11px;border-radius:999px;border:0;background:#fff;color:#111;font:600 11.5px/1 system-ui,sans-serif;cursor:pointer";
        btn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          ev.preventDefault();
          try { chrome.runtime.sendMessage({ type: "recordStop" }); } catch (_) {}
        });
        bar.appendChild(dot); bar.appendChild(cnt); bar.appendChild(btn);
        (document.body || document.documentElement).appendChild(bar);
      }
      var count = Number(initCount) || 1;
      var cntEl = document.getElementById("__yhRecCnt");
      if (cntEl) cntEl.textContent = "录制中 · " + count + " 步";
      function buildSel(el) {
        if (!el || !el.tagName) return "";
        if (el.id) return "#" + el.id.replace(/([^\w-])/g, "\\$1");
        var dt = el.getAttribute && el.getAttribute("data-testid");
        if (dt) return '[data-testid="' + String(dt).replace(/"/g, '\\"') + '"]';
        var nm = el.getAttribute && el.getAttribute("name");
        if (nm) return el.tagName.toLowerCase() + '[name="' + String(nm).replace(/"/g, '\\"') + '"]';
        var tag = el.tagName.toLowerCase();
        var cls = (typeof el.className === "string" ? el.className.trim().split(/\s+/).filter(function (c) { return c && c.length < 24 && !/\d{4,}/.test(c); }).slice(0, 2).join(".") : "");
        var base = tag + (cls ? "." + cls : "");
        var p = el.parentElement;
        if (p) {
          var sibs = Array.prototype.filter.call(p.children, function (c) { return c.tagName === el.tagName; });
          if (sibs.length > 1) base += ":nth-of-type(" + (sibs.indexOf(el) + 1) + ")";
        }
        return base.slice(0, 100);
      }
      function sendStep(step) {
        count += 1;
        var ce = document.getElementById("__yhRecCnt");
        if (ce) ce.textContent = "录制中 · " + count + " 步";
        try { chrome.runtime.sendMessage({ type: "recordEvent", step: step }); } catch (_) {}
      }
      function onClick(e) {
        var t = e.target;
        if (!t || (bar && bar.contains(t))) return;
        var target = t.closest ? (t.closest("button,a,[role='button'],[role='tab'],[role='menuitem'],input[type='submit'],input[type='button'],label") || t) : t;
        var txt = String((target.innerText || target.getAttribute && target.getAttribute("aria-label") || target.value || target.title || "")).replace(/\s+/g, " ").trim().slice(0, 48);
        if (!txt && target.tagName === "INPUT" && target.type === "password") txt = "密码输入框";
        sendStep({ op: "click", text: txt, tag: String(target.tagName || "").toLowerCase(), sel: buildSel(target), url: location.href, at: Date.now() });
      }
      function onChange(e) {
        var el = e.target;
        if (!el || !el.tagName || (bar && bar.contains(el))) return;
        var tag = el.tagName.toUpperCase();
        if (tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") return;
        var rawType = String(el.type || "").toLowerCase();
        var meta = String((el.name || "") + " " + (el.id || "") + " " + (el.autocomplete || "") + " " + (el.placeholder || ""));
        var isSecret = rawType === "password" || /pass|pwd|secret|token/i.test(meta);
        var field = String(el.placeholder || el.getAttribute && el.getAttribute("aria-label") || el.name || el.id || tag.toLowerCase()).slice(0, 32);
        if (isSecret) {
          sendStep({ op: "type", masked: true, value: "{{密码}}", field: field, sel: buildSel(el), url: location.href, at: Date.now() });
        } else {
          sendStep({ op: "type", value: String(el.value || "").slice(0, 80), field: field, sel: buildSel(el), url: location.href, at: Date.now() });
        }
      }
      document.addEventListener("click", onClick, true);
      document.addEventListener("change", onChange, true);
      window.__yhRecCleanup = function () {
        document.removeEventListener("click", onClick, true);
        document.removeEventListener("change", onChange, true);
        var b = document.getElementById("__yhRecBar");
        if (b) b.remove();
        window.__yhRecCleanup = null;
      };
      return { ok: true };
    }, [stepCount || 1]);
  } catch (e) {
    return { ok: false, error: String((e && e.message) || e) };
  }
}
async function removeRecorder(tabId) {
  if (!tabId) return;
  try {
    await inject(tabId, "ISOLATED", function () {
      if (typeof window.__yhRecCleanup === "function") window.__yhRecCleanup();
      var b = document.getElementById("__yhRecBar");
      if (b) b.remove();
      return { ok: true };
    }, []);
  } catch (_) {}
}
async function recordStart(tabId) {
  tabId = tabId || await activeTabId();
  if (!tabId) return { ok: false, error: "没有可录制的网页" };
  const t = await assertWebTab(tabId);
  try { if (_mayBringToFront("operator")) await chrome.tabs.update(tabId, { active: true }); } catch (_) {}
  recState = {
    active: true,
    tabId,
    startedAt: Date.now(),
    startUrl: t.url || "",
    steps: [{ op: "open", url: t.url || "", title: String(t.title || "").slice(0, 60), at: Date.now() }]
  };
  await injectRecorder(tabId, recState.steps.length);
  return { ok: true, tabId, startUrl: recState.startUrl, count: recState.steps.length };
}
function recordEvent(step) {
  if (!recState.active || !step || typeof step !== "object") return { ok: false };
  const last = recState.steps[recState.steps.length - 1];
  const at = Number(step.at) || Date.now();
  if (last && last.op === step.op && last.sel && last.sel === step.sel && Math.abs(at - (last.at || 0)) < 150) {
    return { ok: true, count: recState.steps.length, dedup: true };
  }
  const clean = {
    op: String(step.op || "click"),
    url: String(step.url || "").slice(0, 260),
    sel: String(step.sel || "").slice(0, 120),
    at
  };
  if (step.text != null) clean.text = String(step.text).slice(0, 60);
  if (step.tag != null) clean.tag = String(step.tag).slice(0, 24);
  if (step.field != null) clean.field = String(step.field).slice(0, 40);
  if (step.masked) {
    clean.masked = true;
    clean.value = "{{密码}}";
  } else if (step.value != null) {
    clean.value = String(step.value).slice(0, 80);
  }
  if (recState.steps.length < 80) recState.steps.push(clean);
  try { chrome.runtime.sendMessage({ type: "recordTick", count: recState.steps.length, latest: clean }).catch(() => {}); } catch (_) {}
  return { ok: true, count: recState.steps.length };
}
async function recordStop() {
  const tabId = recState.tabId;
  const steps = recState.steps.slice();
  const startUrl = recState.startUrl;
  recState.active = false;
  recState.tabId = 0;
  recState.steps = [];
  if (tabId) await removeRecorder(tabId);
  try { chrome.runtime.sendMessage({ type: "recordDone", steps, startUrl }).catch(() => {}); } catch (_) {}
  return { ok: true, steps, startUrl };
}

chrome.runtime.onConnect.addListener((port) => {
  // 侧栏/内容脚本的 keepalive 端口：收到任何消息即视为活动
  if (port.name && port.name.startsWith("keepalive")) port.onMessage.addListener(() => {});
  if (port.name && port.name.startsWith("keepalive-offscreen")) port.onDisconnect.addListener(() => { setTimeout(() => { ensureOffscreen().catch(() => {}); }, 1000); });
});

// ---------------------------------------------------------------- 生命周期
// 自动更新：安装/启动时检查一次 + 每 6 小时；侧栏打开时也会让 SW 检查（updateCheck 消息）
chrome.runtime.onInstalled.addListener(async () => {
  try { await chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }); } catch (_) {}
  ensureOffscreen().catch(() => {});
  chrome.alarms.create("keepalive", { periodInMinutes: 0.5 });
  chrome.alarms.create("updateCheck", { periodInMinutes: 360 });
  startRelayLoop(); updateCheck();
});
chrome.runtime.onStartup.addListener(() => { ensureOffscreen().catch(() => {}); startRelayLoop(); updateCheck(); });
// 启动自检：若上次 updateApply 写入的版本比当前 runtime 还新，说明 reload 没生效（或写的目录≠加载目录），提示手动重载
(async () => {
  ensureOffscreen().catch(() => {});
  try {
    const st = await updState();
    if (st && st.applied && verCmp(st.applied, chrome.runtime.getManifest().version) > 0) {
      await updSet({ needsManualReload: true, error: "已写入 v" + st.applied + " 但扩展仍运行 v" + chrome.runtime.getManifest().version + "，请到 chrome://extensions 点「重新加载」" });
      try { chrome.runtime.sendMessage({ type: "updateInfo", state: await updState() }).catch(() => {}); } catch (_) {}
    }
  } catch (_) {}
})();
chrome.alarms.onAlarm.addListener((a) => { if (a.name === "keepalive") { ensureOffscreen().catch(() => {}); startRelayLoop(); } else if (a.name === "updateCheck") updateCheck(); else if (a.name === "im-event-flush") { _imFlushEvents().catch(() => {}); } });
try { chrome.alarms.onAlarm.addListener((a) => { if (a && a.name === "bp-flywheel-hub-pull") ComponentFlywheel.pullBundle(false).catch(() => {}); }); } catch (_) {}
_envLoadMode().catch(() => {});
// v0.36.0 SPEC-003：IM 规格初始化 + 订阅恢复 + 事件 outbox 补投（SW 任何唤醒点都重入安全：单例 flush / 幂等注册 / __yhIM_STATE 守卫）
try { chrome.alarms.create("im-event-flush", { periodInMinutes: 0.5 }); } catch (_) {}
_imSpecInit().catch(() => {});
_restoreImWatchOnBoot().catch(() => {});
_imFlushEvents().catch(() => {});
startRelayLoop();

// ---------------------------------------------------------------- 自动更新
// 未上架商店的「加载已解压」扩展无法被浏览器静默更新，这里做「提示 + 一键」：
// SW 定期 GET /api/ext/release 比对版本 → 侧栏顶部黄条「发现新版本」→ 点一下下载 zip → 解压覆盖安装目录 → 重载扩展。
// 需要运营在侧栏点一次「选择安装目录」（File System Access API，目录句柄存 IndexedDB），之后下载、校验、覆盖、重载全自动；不额外申请权限。
const UPD_KEY = "updState";
function verCmp(a, b) {
  const pa = String(a || "0").split(".").map(Number), pb = String(b || "0").split(".").map(Number);
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) { const x = pa[i] || 0, y = pb[i] || 0; if (x !== y) return x > y ? 1 : -1; }
  return 0;
}
async function updState() { return (await chrome.storage.local.get({ [UPD_KEY]: {} }))[UPD_KEY] || {}; }
async function updSet(patch) {
  const s = await updState();
  const n = Object.assign({}, s, patch);
  await chrome.storage.local.set({ [UPD_KEY]: n });
  return n;
}
async function updateCheck(force) {
  const mine = chrome.runtime.getManifest().version;
  const r = await dashFetch("/api/ext/release");
  if (!r.ok || !r.data || !r.data.latest) return { ok: false, error: r.error || ("HTTP " + r.status), checkedAt: Date.now() };
  const latest = r.data.latest;
  const cmp = verCmp(latest.version, mine);
  const avail = cmp > 0;
  const prev = await updState();
  const st = await updSet({ latest: { version: latest.version, url: latest.url, sha256: latest.sha256, size: latest.size },
                            mine, available: avail, checkedAt: Date.now(), error: "" });
  // 把版本信息广播给侧栏 / options，界面立刻刷新（没开面板时没有接收端，吞掉 lastError）
  try { chrome.runtime.sendMessage({ type: "updateInfo", state: st }).catch(() => {}); } catch (_) {}
  try { await relayLog("update check: latest=" + latest.version + " mine=" + mine + " avail=" + avail); } catch (_) {}
  return { ok: true, state: st, prevCheckedAt: prev && prev.checkedAt };
}
async function updateStatus() { return { ok: true, state: await updState() }; }
// 解压：用浏览器内置 DecompressionStream('deflate-raw') 逐 entry 解 ZIP（仅支持 store/deflate，无 zip64）
async function unzipAll(bytes) {
  const u8 = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  const n = u8.length;
  const sig = (o) => dv.getUint32(o, true);
  let eocd = -1;
  for (let i = n - 22; i >= 0 && i >= n - 65557; i--) { if (sig(i) === 0x06054b50) { eocd = i; break; } }
  if (eocd < 0) throw new Error("不是有效的 zip（找不到中央目录结束记录）");
  const cnt = dv.getUint16(eocd + 10, true);
  let off = dv.getUint32(eocd + 16, true);
  const files = {};
  const dec = (method, data) => new Promise((res, rej) => {
    if (method === 0) return res(data);
    if (method === 8) {
      try {
        const ds = new DecompressionStream("deflate-raw");
        const bp = ds.writable.getWriter(); const out = [];
        ds.readable.pipeTo(new WritableStream({ write(c) { out.push(c); }, close() { res(concat(out)); } })).catch(rej);
        bp.write(data).then(() => bp.close()).catch(rej);
        return;
      } catch (e) { return rej(new Error("浏览器不支持 DecompressionStream：" + (e && e.message))); }
    }
    rej(new Error("不支持的压缩方式 " + method));
  });
  const concat = (parts) => { let t = 0; for (const p of parts) t += p.byteLength; const o = new Uint8Array(t); let k = 0; for (const p of parts) { o.set(p, k); k += p.byteLength; } return o; };
  // 读中央目录（文件名用 UTF-8；目录条目跳过）
  for (let k = 0; k < cnt; k++) {
    if (sig(off) !== 0x02014b50) throw new Error("zip 中央目录损坏（entry " + k + "）");
    const method = dv.getUint16(off + 10, true);
    const csize = dv.getUint32(off + 20, true);
    const usize = dv.getUint32(off + 24, true);
    const nlen = dv.getUint16(off + 28, true), xlen = dv.getUint16(off + 30, true), clen = dv.getUint16(off + 32, true);
    const lho = dv.getUint32(off + 42, true);
    const name = new TextDecoder().decode(u8.subarray(off + 46, off + 46 + nlen));
    off += 46 + nlen + xlen + clen;
    if (name.endsWith("/")) continue;
    const nm = new DataView(u8.buffer, u8.byteOffset + lho, 30);
    if (nm.getUint32(0, true) !== 0x04034b50) throw new Error("zip 本地头损坏：" + name);
    const lnlen = nm.getUint16(26, true), lxlen = nm.getUint16(28, true);
    const dataStart = lho + 30 + lnlen + lxlen;
    const data = u8.slice(dataStart, dataStart + csize);
    const out = await dec(method, data);
    if (out.byteLength !== usize) throw new Error("解压后长度不符：" + name + " " + out.byteLength + "≠" + usize);
    // 拒绝路径穿越
    if (name.startsWith("/") || name.split("/").some((s) => s === "..")) throw new Error("zip 内含非法路径：" + name);
    files[name] = out;
  }
  return files;
}
async function updateApply() {
  const st = await updState();
  if (!st || !st.latest) return { ok: false, error: "还没检查过更新" };
  const cur = chrome.runtime.getManifest().version;
  if (verCmp(st.latest.version, cur) <= 0) return { ok: false, error: "已经是最新版本" };
  if (updBusy) return { ok: false, error: "更新正在进行中" };
  updBusy = true;
  await updSet({ busy: true, error: "" });
  try {
    const r = /^https?:\/\//i.test(String(st.latest.url || "")) ? await (async () => { const res = await fetch(st.latest.url, { headers: { Accept: "application/zip" } }); const buf = await res.arrayBuffer(); return { ok: res.ok, status: res.status, buf }; })() : await dashFetch(st.latest.url, { raw: true });
    const buf = r && r.buf;
    if (!r.ok || !buf) throw new Error(r.error || ("下载失败 HTTP " + r.status));
    const digest = await crypto.subtle.digest("SHA-256", buf);
    const hex = Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, "0")).join("");
    if (st.latest.sha256 && hex !== st.latest.sha256) throw new Error("安装包校验失败（SHA-256 不一致）");
    const files = await unzipAll(buf);
    if (!files["manifest.json"]) throw new Error("安装包里没有 manifest.json");
    // 与发布信息比对包内版本，防止接口被篡改后装错包
    const mv = JSON.parse(new TextDecoder().decode(files["manifest.json"])).version;
    if (mv !== st.latest.version) throw new Error("安装包版本 " + mv + " 与发布信息 " + st.latest.version + " 不符");
    // 安装目录：运营在侧栏点一次「选择安装目录」后，目录句柄存 IndexedDB；之后全自动
    const dir = await idbGet("installDir");
    if (!dir) throw new Error("NO_DIR");
    if ((await dir.queryPermission({ mode: "readwrite" })) !== "granted") {
      if ((await dir.requestPermission({ mode: "readwrite" })) !== "granted") throw new Error("没有安装目录的写权限，请重新选择安装目录");
    }
    // 先全部写到 <安装目录>/.update-tmp/，再逐个覆盖；manifest.json 最后写；失败时旧版仍在
    const tmp = await dir.getDirectoryHandle(".update-tmp", { create: true });
    const names = Object.keys(files).filter((n) => n !== "manifest.json");
    for (const name of names) {
      const parts = name.split("/");
      let d = tmp;
      for (let i = 0; i < parts.length - 1; i++) d = await d.getDirectoryHandle(parts[i], { create: true });
      const fh = await d.getFileHandle(parts[parts.length - 1], { create: true });
      const ws = await fh.createWritable(); await ws.write(files[name]); await ws.close();
    }
    for (const name of names) {
      const parts = name.split("/");
      let src = tmp, dst = dir;
      for (let i = 0; i < parts.length - 1; i++) { src = await src.getDirectoryHandle(parts[i]); dst = await dst.getDirectoryHandle(parts[i], { create: true }); }
      const sf = await src.getFileHandle(parts[parts.length - 1]);
      const dfh = await dst.getFileHandle(parts[parts.length - 1], { create: true });
      const ws = await dfh.createWritable(); await ws.write(await sf.getFile()); await ws.close();
    }
    {
      const fh = await dir.getFileHandle("manifest.json", { create: true });
      const ws = await fh.createWritable(); await ws.write(files["manifest.json"]); await ws.close();
    }
    await rmDir(tmp);
    try { await dir.removeEntry(".update-tmp", { recursive: true }); } catch (_) {}
    // busy 必须在 reload 之前落盘：reload 会立刻拆掉 SW，finally 里的 updSet 不保证执行
    await updSet({ applied: st.latest.version, appliedAt: Date.now(), available: false, busy: false });
    try { await relayLog("update applied " + st.latest.version + ", reloading"); } catch (_) {}
    // 重载自身（runtime.reload 对开发模式扩展可用；失败就提示手动点「重新加载」）
    let reloaded = false;
    try { chrome.runtime.reload(); reloaded = true; } catch (_) {}
    return { ok: true, version: st.latest.version, reloaded };
  } catch (e) {
    const msg = (e && e.message) || String(e);
    if (msg === "NO_DIR") return await updFail("还没有选择安装目录：请点侧栏顶部的「选择安装目录」");
    return await updFail(msg);
  } finally { updBusy = false; await updSet({ busy: false }); }
}
async function rmDir(dh) {
  try {
    for await (const [name, h] of dh.entries()) {
      if (h.kind === "file") await dh.removeEntry(name); else { await rmDir(h); await dh.removeEntry(name); }
    }
  } catch (_) {}
}
// 「选择安装目录」只能在侧栏/options 页的用户手势里弹（showDirectoryPicker），实现在 sidepanel.js / options.js；SW 只读句柄
let updBusy = false;
async function updFail(msg) {
  await updSet({ error: msg, failedAt: Date.now() });
  try { await relayLog("update apply FAILED: " + msg); } catch (_) {}
  return { ok: false, error: msg };
}
async function idbGet(k) { try { const db = await idbOpen(); const tx = db.transaction("kv", "readonly"); const s = tx.objectStore("kv"); return await new Promise((res) => { const q = s.get(k); q.onsuccess = () => res(q.result); q.onerror = () => res(null); }); } catch (_) { return null; } }
async function idbSet(k, v) { try { const db = await idbOpen(); const tx = db.transaction("kv", "readwrite"); tx.objectStore("kv").put(v, k); await new Promise((res) => { tx.oncomplete = res; tx.onerror = res; }); return true; } catch (e) { return false; } }
async function idbOpen() {
  if (!idbOpen.db) {
    idbOpen.db = await new Promise((res, rej) => {
      const q = indexedDB.open("browserpilot-updater", 1);
      q.onupgradeneeded = () => q.result.createObjectStore("kv");
      q.onsuccess = () => res(q.result); q.onerror = () => rej(q.error);
    });
  }
  return idbOpen.db;
}

// 网页工作室：预览页刷新/导航完成后自动恢复工作室控制器（v0.39.0）
chrome.tabs.onUpdated.addListener((tabId, info, tab) => {
  try {
    if (!tabId || !info || info.status !== "complete") return;
    const url = (tab && tab.url) || "";
    if (!_isArtifactStudioUrl(url)) return;
    setTimeout(() => { studioInjectTab(tabId, false).catch(() => {}); }, 250);
  } catch (_) {}
});

// 网页工作室：扩展页（studio_lab.html 等）内的跨域预览子帧导航完成后按 frameId 精准注入（v0.39.0）
if (chrome.webNavigation && chrome.webNavigation.onCompleted) {
  chrome.webNavigation.onCompleted.addListener((details) => {
    try {
      if (!details || !details.tabId || details.frameId === 0) return;
      if (!_isArtifactStudioUrl(details.url)) return;
      setTimeout(() => {
        chrome.scripting.executeScript({
          target: { tabId: details.tabId, frameIds: [details.frameId] },
          world: "ISOLATED",
          files: ["artifact_studio_page.js"]
        }).catch(() => {});
      }, 200);
    } catch (_) {}
  });
}
