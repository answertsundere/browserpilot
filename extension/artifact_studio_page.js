/* 运营工作室 · 页面侧控制器（v0.39.0）
 * 由 sw.js 注入到 /api/ext/artifact?id=<16hex> 页面（ISOLATED world）。
 * 约束：不使用 eval / new Function（MV3）；JS 逻辑通过 MAIN world <script> 执行并回写 DOM JSON；
 * 动画/等待一律 setTimeout（后台标签页 rAF 冻结）；不改页面元素的高亮属性（覆层独立 Shadow DOM）。
 */
(() => {
  "use strict";
  let u = null;
  try { u = new URL(location.href); } catch (_) { u = new URL("http://local/"); }
  const isSrcdocHost = typeof window.name === "string" && window.name.indexOf("yh-studio-embed:") === 0;
  if (!isSrcdocHost && !/\/api\/ext\/artifact$/.test(u.pathname)) return;
  const AID = String(isSrcdocHost ? window.name.slice("yh-studio-embed:".length).split(/[?#&]/)[0] : (u.searchParams.get("id") || "")).toLowerCase();
  if (!/^[a-f0-9]{16}$/.test(AID)) return;
  if (u.searchParams.get("download") === "1") return;
  const fmt = u.searchParams.get("fmt");
  if (fmt && fmt !== "html") return;
  if (window.__yhStudioCtl) return;

  const IS_TOP = window === window.top;
  const BRANCH = String(u.searchParams.get("branch") || "main");
  const EMBED = isSrcdocHost || u.searchParams.get("studio_embed") === "1" || !IS_TOP;
  const SRCDOC_EMBED = isSrcdocHost || location.protocol === "about:";
  const HANDOFF_KEY = "yhStudioHandoff:" + AID + ":" + BRANCH;
  const ROLE_COLORS = ["#2563eb", "#e11d48", "#059669", "#9333ea", "#ea580c"];
  const POSITIONS = { inner: 1, outer: 1, before: 1, after: 1, innerHTML: 1, outerHTML: 1, beforebegin: 1, afterend: 1 };
  const ROLE_LIMIT_MS = 180000;

  const state = {
    id: AID,
    branch: BRANCH,
    title: document.title || "",
    version: 1,
    canonicalHtml: "",
    appliedPatches: [],
    manualEdits: [],
    selections: [],
    busy: false,
    busyLabel: "",
    saving: false,
    picking: false,
    editMode: false,
    multiCursor: true,
    trustedTests: false,
    lastPlan: null,
    lastReport: null,
    lastError: "",
    lastInstruction: "",
  };

  const sleep = (ms) => new Promise((res) => setTimeout(res, Math.max(0, Number(ms) || 0)));
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const cssEsc = (s) => {
    try { return CSS.escape(String(s)); } catch (_) {
      return String(s).replace(/[^a-zA-Z0-9_-]/g, (c) => "\\" + c);
    }
  };

  // ---------------------------------------------------------------- SW 通信（带超时与降级）
  const HAS_RT = typeof chrome !== "undefined" && !!chrome.runtime && !!chrome.runtime.sendMessage;
  function parentApiBridge(msg, timeoutMs) {
    return new Promise((resolve) => {
      const reqId = "pb" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
      let done = false;
      const finish = (obj) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        window.removeEventListener("message", onMsg);
        resolve(obj);
      };
      const onMsg = (ev) => {
        const d = ev.data;
        if (!d || d.ns !== "yh-studio" || d.type !== "apiResp" || d.reqId !== reqId) return;
        if (ev.source !== window.parent) return;
        const st = Number(d.status || 0);
        finish({ ok: st >= 200 && st < 300 && !(d.data && d.data.ok === false), status: st, text: String(d.text || ""), data: d.data, error: (d.data && d.data.error) || (st >= 400 ? "http_" + st : "") });
      };
      const timer = setTimeout(() => finish({ ok: false, status: 0, error: "parent_api_timeout" }), Math.max(5000, timeoutMs || 20000));
      window.addEventListener("message", onMsg);
      try {
        window.parent.postMessage({ ns: "yh-studio", type: "apiReq", reqId, path: msg.path, method: msg.method || "GET", body: msg.body }, "*");
      } catch (e) {
        finish({ ok: false, status: 0, error: String((e && e.message) || e) });
      }
    });
  }
  function swBridgeSend(msg, timeoutMs = 20000) {
    if (HAS_RT) return swSend(msg, timeoutMs);
    if (window.parent === window) return Promise.resolve({ ok: false, error: "no_parent_bridge" });
    return new Promise((resolve) => {
      const reqId = "sw" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
      let done = false;
      const timer = setTimeout(() => {
        if (done) return;
        done = true;
        window.removeEventListener("message", onMsg);
        resolve({ ok: false, error: "sw_bridge_timeout" });
      }, timeoutMs);
      const onMsg = (ev) => {
        const d = ev.data;
        if (!d || d.ns !== "yh-studio" || d.type !== "swResp" || d.reqId !== reqId || ev.source !== window.parent) return;
        if (done) return;
        done = true;
        clearTimeout(timer);
        window.removeEventListener("message", onMsg);
        resolve(d.data);
      };
      window.addEventListener("message", onMsg);
      try {
        window.parent.postMessage({ ns: "yh-studio", type: "swReq", reqId, msg }, "*");
      } catch (e) {
        if (!done) { done = true; clearTimeout(timer); window.removeEventListener("message", onMsg); resolve({ ok: false, error: String((e && e.message) || e) }); }
      }
    });
  }
  function swSend(msg, timeoutMs = 20000) {
    if (!HAS_RT) {
      if (msg && msg.type === "dash" && window.parent !== window) return parentApiBridge(msg, timeoutMs);
      return Promise.resolve({ ok: false, status: 0, error: "srcdoc_no_sw_runtime" });
    }
    return new Promise((resolve) => {
      let done = false;
      const timer = setTimeout(() => {
        if (done) return;
        done = true;
        resolve({ ok: false, status: 0, error: "sw_message_timeout" });
      }, timeoutMs);
      try {
        chrome.runtime.sendMessage(msg, (resp) => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          const err = chrome.runtime && chrome.runtime.lastError;
          if (err) resolve({ ok: false, status: 0, error: String(err.message || err) });
          else resolve(resp == null ? { ok: true } : resp);
        });
      } catch (e) {
        if (!done) {
          done = true;
          clearTimeout(timer);
          resolve({ ok: false, status: 0, error: String((e && e.message) || e) });
        }
      }
    });
  }
  async function apiGet(path, timeoutMs = 15000) {
    const r = await swSend({ type: "dash", path, method: "GET", timeoutMs }, timeoutMs + 3000);
    if (r && r.data && typeof r.data === "object") return Object.assign({ status: r.status }, r.data);
    return { ok: false, error: (r && r.error) || "http_" + (r && r.status), status: r && r.status };
  }
  async function apiPost(path, body, timeoutMs = 30000) {
    const r = await swSend({ type: "dash", path, method: "POST", body, timeoutMs }, timeoutMs + 4000);
    if (r && r.data && typeof r.data === "object") return Object.assign({ status: r.status }, r.data);
    return { ok: false, error: (r && r.error) || "http_" + (r && r.status), status: r && r.status };
  }
  async function fetchRawHtml() {
    const path = "/api/ext/artifact?id=" + AID + "&_=" + Date.now();
    const r = await swSend({ type: "dash", path, method: "GET", timeoutMs: 25000 }, 28000);
    if (r && r.status >= 200 && r.status < 300 && typeof r.text === "string" && r.text.length > 20) return r.text;
    // 兜底：同源 fetch（服务端页面无 script-src/connect-src 限制时可用）
    try {
      const resp = await fetch(u.pathname + "?id=" + AID + "&_=" + Date.now(), { credentials: "same-origin", cache: "no-store" });
      if (resp.ok) return await resp.text();
    } catch (_) {}
    throw new Error((r && r.error) || "读取原始 HTML 失败 HTTP " + (r && r.status));
  }

  // ---------------------------------------------------------------- 元素工具
  function visibleEl(el) {
    if (!el || el.nodeType !== 1) return false;
    try {
      const cs = window.getComputedStyle(el);
      if (!cs || cs.display === "none" || cs.visibility === "hidden" || Number(cs.opacity || 1) === 0) return false;
      const r = el.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    } catch (_) { return false; }
  }

  function shortSelector(el) {
    if (!el || el.nodeType !== 1) return "";
    try {
      if (el.id && !/\s/.test(el.id)) {
        const byId = "#" + cssEsc(el.id);
        if (document.querySelectorAll(byId).length === 1) return byId;
      }
      const parts = [];
      let cur = el;
      let depth = 0;
      while (cur && cur.nodeType === 1 && cur !== document.documentElement && depth < 7) {
        const tag = cur.tagName.toLowerCase();
        if (tag === "html" || tag === "body") break;
        let part = tag;
        const cls = typeof cur.className === "string"
          ? cur.className.split(/\s+/).filter((c) => c && !c.startsWith("yh-") && c.length < 32).slice(0, 2)
          : [];
        if (cls.length) part += "." + cls.map(cssEsc).join(".");
        const parent = cur.parentElement;
        if (parent) {
          const sibs = Array.from(parent.children).filter((c) => c.tagName === cur.tagName);
          if (sibs.length > 1) part += ":nth-of-type(" + (sibs.indexOf(cur) + 1) + ")";
        }
        parts.unshift(part);
        const cand = parts.join(" > ");
        try { if (document.querySelectorAll(cand).length === 1) return cand.slice(0, 220); } catch (_) {}
        if (tag === "main" || cur.getAttribute("role") === "main") break;
        cur = parent;
        depth++;
      }
      return parts.join(" > ").slice(0, 220) || el.tagName.toLowerCase();
    } catch (_) {
      return el.tagName ? el.tagName.toLowerCase() : "";
    }
  }

  function describeEl(el) {
    if (!el) return null;
    const sel = shortSelector(el);
    const r = el.getBoundingClientRect ? el.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 };
    const txt = String(el.innerText || el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 120);
    return {
      selector: sel,
      tag: el.tagName ? el.tagName.toLowerCase() : "",
      id: el.id || "",
      cls: (typeof el.className === "string" ? el.className : "").slice(0, 80),
      text: txt,
      rect: { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) },
      label: txt ? (txt.slice(0, 18) + (txt.length > 18 ? "…" : "")) : sel.slice(0, 20),
    };
  }

  function resolveTarget(sel, textHint) {
    const s = String(sel || "").trim();
    if (s) {
      try {
        const el = document.querySelector(s);
        if (el) return el;
      } catch (_) {}
      try {
        if (s.startsWith("#")) { const byId = document.getElementById(s.slice(1)); if (byId) return byId; }
      } catch (_) {}
    }
    const hint = String(textHint || (!/[#.[\s>:+~="']/.test(s) ? s : "") || "").trim();
    if (hint) {
      const cands = Array.from(document.querySelectorAll("button, a, input[type=button], input[type=submit], [role=button], h1, h2, h3, span, td, li, label, div"));
      const exact = cands.filter((el) => String(el.textContent || "").trim() === hint && el.tagName.toLowerCase() !== "div" || (String(el.textContent || "").trim() === hint && el.children.length === 0));
      if (exact.length) return exact.sort((a, b) => a.textContent.length - b.textContent.length)[0];
      const part = cands.filter((el) => el.children.length <= 2 && String(el.textContent || "").trim().includes(hint) && String(el.textContent || "").length < hint.length + 40);
      if (part.length) return part[0];
    }
    return null;
  }

  function collectDomMap() {
    const out = [];
    const seen = new Set();
    let nodes = [];
    try {
      nodes = Array.from(document.querySelectorAll("h1,h2,h3,h4,button,a,input,select,textarea,[role=button],[id],table,nav,section,header,footer,[class]"));
    } catch (_) {}
    for (const el of nodes) {
      if (out.length >= 210) break;
      if (!el || el.closest("#__yh-studio-dock-host, #__yh-studio-cursor-host") || el.closest("[data-yh-studio-node]")) continue;
      if (!visibleEl(el)) continue;
      const tag = el.tagName.toLowerCase();
      const id = el.id || "";
      const cls = (typeof el.className === "string" ? el.className : "").trim().split(/\s+/).slice(0, 3).join(" ");
      if (!id && !cls && !/^(h[1-4]|button|a|input|select|textarea|table|nav|section)$/.test(tag)) continue;
      const sel = shortSelector(el);
      if (!sel || seen.has(sel)) continue;
      seen.add(sel);
      const txt = String(el.innerText || el.textContent || el.value || el.getAttribute("placeholder") || "").replace(/\s+/g, " ").trim().slice(0, 48);
      out.push({ sel, selector: sel, tag, id: id.slice(0, 40), cls: cls.slice(0, 60), text: txt });
    }
    return out;
  }

  function collectCssInfo() {
    const vars = [];
    try {
      const cs = getComputedStyle(document.documentElement);
      for (const name of cs) {
        if (String(name).startsWith("--") && vars.length < 60) {
          vars.push(name + "=" + String(cs.getPropertyValue(name)).trim().slice(0, 40));
        }
      }
    } catch (_) {}
    return vars.join("; ").slice(0, 3800);
  }

  // ---------------------------------------------------------------- MAIN world 执行桥
  // 注意：MV3 ISOLATED world 插入的内联 <script> 会被扩展 CSP（script-src 'self'）静默拦截、永远不执行！
  // 因此优先级：srcdoc 同上下文直接执行 -> SW CDP Runtime.evaluate（最稳、绕 unsafe-eval CSP）-> 外部扩展脚本 <script src>。
  let __seq = 0;
  function runMainLocal(jsBody) {
    return new Promise((resolve) => {
      try {
        const raw = String(jsBody || "");
        let fn = null;
        try {
          fn = new Function("return (async function(){\n" + raw + "\n}).apply(window);");
        } catch (synErr) {
          const isSyn = synErr && (synErr.name === "SyntaxError" || /SyntaxError|Unexpected token/i.test(String(synErr)));
          const m = isSyn && raw.match(/^\s*return\s*\(\s*([\s\S]+?)\s*\)\s*;?\s*$/);
          if (!m || !m[1]) throw synErr;
          const inner = m[1];
          const body = /\breturn\b/.test(inner) ? inner : (inner + "\nreturn true;");
          fn = new Function("return (async function(){\n" + body + "\n}).apply(window);");
        }
        Promise.resolve(fn()).then((v) => {
          let s = null;
          if (typeof v !== "undefined") {
            try { s = JSON.parse(JSON.stringify(v)); } catch (_) { try { s = String(v); } catch (__) { s = "[obj]"; } }
          }
          resolve({ ok: true, value: s });
        }, (e) => resolve({ ok: false, error: String((e && e.stack) || e) }));
      } catch (err) {
        resolve({ ok: false, error: String((err && err.message) || err), syntax_or_eval: true });
      }
    });
  }

  function runInMainExternal(jsBody, timeoutMs) {
    return new Promise((resolve) => {
      let finished = false;
      const id = "yh-mb-" + Date.now().toString(36) + "-" + (++__seq).toString(36);
      const box = document.createElement("script");
      box.type = "application/json";
      box.setAttribute("data-yh-studio-node", "1");
      box.id = id;
      box.textContent = "";
      let script = null;
      const cleanup = () => {
        try { if (script) script.remove(); } catch (_) {}
        try { box.remove(); } catch (_) {}
      };
      document.documentElement.appendChild(box);
      script = document.createElement("script");
      script.setAttribute("data-yh-studio-node", "1");
      script.src = chrome.runtime.getURL("studio_main_eval.js");
      script.setAttribute("data-yh-cfg", JSON.stringify({ outId: id, js: String(jsBody || "") }));
      document.documentElement.appendChild(script);
      const t0 = Date.now();
      const iv = setInterval(() => {
        if (finished) { clearInterval(iv); return; }
        if (box.getAttribute("data-done") === "1") {
          finished = true;
          clearInterval(iv);
          let out = null;
          try { out = JSON.parse(box.textContent || "{}"); } catch (_) { out = { ok: false, error: "bad_result_json" }; }
          cleanup();
          resolve(Object.assign({ via: "external_script" }, out || { ok: false, error: "empty_result" }));
        } else if (Date.now() - t0 > timeoutMs) {
          finished = true;
          clearInterval(iv);
          cleanup();
          resolve({ ok: false, error: "main_exec_timeout(" + timeoutMs + "ms)", via: "external_script" });
        }
      }, 30);
    });
  }

  async function runInMain(jsBody, opts = {}) {
    const timeoutMs = Number(opts.timeoutMs || 10000);
    try { ensureMainRecorderLoaded(); } catch (_) {}
    if (location.protocol === "about:" || SRCDOC_EMBED) {
      const r = await runMainLocal(jsBody);
      return Object.assign({ via: "same_context" }, r);
    }
    try {
      const r = await swSend({ type: "studioMainEval", js: String(jsBody || ""), frameUrl: location.href, timeoutMs: timeoutMs + 2000 }, timeoutMs + 5000);
      if (r && r.via === "cdp") {
        return { ok: !!r.ok, value: r.value != null ? r.value : null, error: r.error || undefined, via: "cdp" };
      }
    } catch (_) {}
    return await runInMainExternal(jsBody, timeoutMs);
  }

  function getPageErrors() {
    try {
      const el = document.getElementById("__yh-studio-errlog");
      if (!el) return [];
      const arr = JSON.parse(el.textContent || "[]");
      return Array.isArray(arr) ? arr : [];
    } catch (_) { return []; }
  }

  function installMainRecorder() {
    ensureMainRecorderLoaded();
  }

  let __recLoader = null;
  function ensureMainRecorderLoaded() {
    if (document.getElementById("__yh-studio-errlog") && window.__yhStudioRecEnsured) return __recLoader;
    if (!document.getElementById("__yh-studio-errlog")) {
      const logEl = document.createElement("script");
      logEl.type = "application/json";
      logEl.id = "__yh-studio-errlog";
      logEl.setAttribute("data-yh-studio-node", "1");
      logEl.textContent = "[]";
      document.documentElement.appendChild(logEl);
    }
    if (!document.getElementById("__yh-studio-events")) {
      const evEl = document.createElement("script");
      evEl.type = "application/json";
      evEl.id = "__yh-studio-events";
      evEl.setAttribute("data-yh-studio-node", "1");
      evEl.textContent = "[]";
      document.documentElement.appendChild(evEl);
    }
    try { window.__yhStudioRecEnsured = true; } catch (_) {}
    if (!HAS_RT) {
      try {
        if (!window.__yhStudioLocalRec) {
          window.__yhStudioLocalRec = true;
          window.__yhPageErrors = window.__yhPageErrors || [];
          const wErr = () => { try { const el = document.getElementById("__yh-studio-errlog"); if (el) el.textContent = JSON.stringify((window.__yhPageErrors || []).slice(-25)); } catch (_) {} };
          window.addEventListener("error", (e) => { if (e && e.target && e.target !== window && e.target.tagName) return; window.__yhPageErrors.push(String((e && e.message) || "error")); window.__yhPageErrors = window.__yhPageErrors.slice(-40); wErr(); }, true);
          window.addEventListener("unhandledrejection", (e) => { const r = e && e.reason; window.__yhPageErrors.push("unhandledrejection: " + String(r && (r.stack || r.message) || r)); window.__yhPageErrors = window.__yhPageErrors.slice(-40); wErr(); });
          const pushEv = (kind, e) => {
            try {
              if (e.composedPath) { for (const n of e.composedPath()) { if (n && (n.id === "__yh-studio-dock-host" || n.id === "__yh-studio-cursor-host")) return; } }
              const el = document.getElementById("__yh-studio-events");
              if (!el) return;
              const arr = JSON.parse(el.textContent || "[]");
              const t = e.target || {};
              arr.push({ kind, isTrusted: !!e.isTrusted, tag: String(t.tagName || "").toLowerCase(), id: String(t.id || ""), text: String(t.innerText || t.value || t.textContent || "").replace(/\s+/g, " ").slice(0, 40), key: e.key || "", x: e.clientX || 0, y: e.clientY || 0, t: Date.now() });
              el.textContent = JSON.stringify(arr.slice(-30));
            } catch (_) {}
          };
          document.addEventListener("click", (e) => pushEv("click", e), true);
          document.addEventListener("keydown", (e) => pushEv("key", e), true);
        }
      } catch (_) {}
      return null;
    }
    try {
      const sc = document.createElement("script");
      sc.setAttribute("data-yh-studio-node", "1");
      sc.src = chrome.runtime.getURL("studio_main_eval.js");
      (document.documentElement || document.head || document.body).appendChild(sc);
    } catch (_) {}
    return null;
  }

  function readRecentEvents() {
    try {
      const el = document.getElementById("__yh-studio-events");
      return el ? JSON.parse(el.textContent || "[]") : [];
    } catch (_) { return []; }
  }

  // ---------------------------------------------------------------- 光标与覆层（Shadow DOM）
  const cur = { host: null, root: null, els: {}, boxes: {}, labels: {} };
  function ensureCursorLayer() {
    if (cur.host && cur.host.isConnected) return;
    cur.host = document.createElement("div");
    cur.host.id = "__yh-studio-cursor-host";
    cur.host.setAttribute("data-yh-studio-node", "1");
    cur.host.style.cssText = "position:fixed;left:0;top:0;width:0;height:0;z-index:2147483646;pointer-events:none;";
    cur.root = cur.host.attachShadow({ mode: "open" });
    const st = document.createElement("style");
    st.textContent =
      ":host{all:initial}" +
      ".cur{position:fixed;left:0;top:0;pointer-events:none;transition:transform .42s cubic-bezier(.22,.85,.25,1),opacity .3s ease;will-change:transform;z-index:3;}" +
      ".cur .arrow{width:22px;height:22px;filter:drop-shadow(0 2px 5px rgba(0,0,0,.28));display:block;}" +
      ".cur .tag{margin:2px 0 0 14px;padding:2px 7px;border-radius:999px;color:#fff;font:600 11px/1.5 system-ui,-apple-system,'Segoe UI',sans-serif;white-space:nowrap;box-shadow:0 2px 8px rgba(0,0,0,.22);max-width:210px;overflow:hidden;text-overflow:ellipsis;}" +
      ".box{position:fixed;pointer-events:none;border:2px solid #2563eb;border-radius:6px;box-shadow:0 0 0 4px rgba(37,99,235,.12);transition:all .25s ease,opacity .2s ease;}" +
      ".ripple{position:fixed;width:30px;height:30px;margin:-15px 0 0 -15px;border-radius:50%;pointer-events:none;opacity:.85;transform:scale(.3);transition:transform .5s ease-out,opacity .5s ease-out;}";
    cur.root.appendChild(st);
    (document.documentElement || document.body).appendChild(cur.host);
  }

  function colorForKey(key) {
    const s = String(key || "main");
    let h = 0;
    for (let i = 0; i < s.length; i++) h = ((h * 31) + s.charCodeAt(i)) >>> 0;
    return ROLE_COLORS[h % ROLE_COLORS.length];
  }

  function cursorMove(key, x, y, label, color) {
    ensureCursorLayer();
    key = String(key || "main");
    const col = color || colorForKey(key);
    let item = cur.els[key];
    if (!item) {
      const c = document.createElement("div");
      c.className = "cur";
      c.style.opacity = "1";
      c.innerHTML = '<svg class="arrow" viewBox="0 0 24 24"><path d="M3 2l18 8-8 2.5L9 20z" fill="' + col + '" stroke="#fff" stroke-width="1.6" stroke-linejoin="round"/></svg><div class="tag"></div>';
      cur.root.appendChild(c);
      const box = document.createElement("div");
      box.className = "box";
      box.style.opacity = "0";
      box.style.borderColor = col;
      cur.root.appendChild(box);
      cur.els[key] = c;
      cur.boxes[key] = box;
      item = c;
    }
    item.style.opacity = "1";
    const off = ((Array.from(key).reduce((a, ch) => a + ch.charCodeAt(0), 0) % 5) - 2) * 5;
    const tx = Math.round(x + off);
    const ty = Math.round(y + off);
    item.style.transform = "translate(" + tx + "px," + ty + "px)";
    const tag = item.querySelector(".tag");
    tag.style.background = col;
    tag.textContent = String(label || key).slice(0, 32);
    cur.boxes[key].style.borderColor = col;
    return { x: tx, y: ty };
  }

  function cursorBox(key, rect) {
    ensureCursorLayer();
    cursorMove(key, 0, 0);
    const box = cur.boxes[String(key || "main")];
    if (!box) return;
    if (!rect) { box.style.opacity = "0"; return; }
    box.style.left = (rect.left - 3) + "px";
    box.style.top = (rect.top - 3) + "px";
    box.style.width = (rect.width + 6) + "px";
    box.style.height = (rect.height + 6) + "px";
    box.style.opacity = "1";
  }

  function cursorRipple(key, color) {
    ensureCursorLayer();
    const el = cur.els[String(key || "main")];
    if (!el) return;
    const m = /translate\((-?\d+)px,\s*(-?\d+)px\)/.exec(el.style.transform || "");
    const x = m ? Number(m[1]) + 8 : 0, y = m ? Number(m[2]) + 8 : 0;
    const r = document.createElement("div");
    r.className = "ripple";
    r.style.left = x + "px";
    r.style.top = y + "px";
    r.style.background = color || colorForKey(key);
    r.style.zIndex = "2";
    cur.root.appendChild(r);
    setTimeout(() => { r.style.transform = "scale(1.6)"; r.style.opacity = "0"; }, 20);
    setTimeout(() => { try { r.remove(); } catch (_) {} }, 600);
  }

  function cursorFade(key, delayMs = 900) {
    const k = String(key || "main");
    setTimeout(() => {
      const el = cur.els[k];
      if (el) el.style.opacity = "0";
      const box = cur.boxes[k];
      if (box) box.style.opacity = "0";
    }, delayMs);
  }

  async function moveCursorToEl(roleId, el, label, color) {
    ensureCursorLayer();
    if (!el || !el.isConnected) return false;
    try {
      const r0 = el.getBoundingClientRect();
      if (r0.top < 80 || r0.bottom > window.innerHeight - 40) {
        el.scrollIntoView({ block: "center", behavior: "auto" });
      }
    } catch (_) {}
    await sleep(60);
    const r = el.getBoundingClientRect();
    cursorBox(roleId, r);
    cursorMove(roleId, r.left + Math.min(r.width / 2, 220), r.top + Math.min(r.height / 2, 28), label || roleId, color);
    await sleep(230);
    return true;
  }

  // ---------------------------------------------------------------- Patch 模型：实时应用 + 惰性重放序列化
  function taskOp(t) { return String((t && (t.action || t.type || t.op)) || "").toLowerCase(); }

  function applyDomPatchToDoc(doc, p) {
    const type = String(p.type || p.action || "").toLowerCase();
    if (type === "css") {
      const st = doc.createElement("style");
      st.setAttribute("data-yh-rev", "css");
      st.textContent = String(p.css || "").replace(/<\/style/gi, "<\\/style");
      (doc.head || doc.documentElement).appendChild(st);
      return { ok: true };
    }
    if (type === "js") {
      const sc = doc.createElement("script");
      sc.setAttribute("data-yh-rev", "js");
      const body = String(p.js || "").replace(/<\/script/gi, "<\\/script");
      sc.textContent = "(async function(){try{\n" + body + "\n}catch(e){try{(window.__yhPageErrors=window.__yhPageErrors||[]).push(String(e&&e.stack||e));var el=document.getElementById('__yh-studio-errlog');if(el)el.textContent=JSON.stringify(window.__yhPageErrors.slice(-25));}catch(_){}console.error('[studio-js]',e);}})();";
      (doc.body || doc.documentElement).appendChild(sc);
      return { ok: true };
    }
    if (type === "full_html") {
      const parsed = new DOMParser().parseFromString(cleanHtmlString(String(p.html || "")), "text/html");
      return { ok: true, replacedDoc: parsed };
    }
    const sel = String(p.selector || "");
    if (!sel) return { ok: false, error: "缺少 selector" };
    let els = [];
    try { els = Array.from(doc.querySelectorAll(sel)); } catch (e) { return { ok: false, error: "选择器语法错误: " + sel.slice(0, 80) }; }
    if (!els.length) return { ok: false, error: "未找到元素: " + sel.slice(0, 100) };
    if (type === "text") {
      for (const el of els) {
        if (p.html != null && p.html !== "") el.innerHTML = String(p.html);
        else el.textContent = String(p.text == null ? "" : p.text);
      }
      return { ok: true };
    }
    if (type === "attr") {
      const attrs = (p.attrs && typeof p.attrs === "object") ? p.attrs : {};
      for (const el of els) {
        for (const k of Object.keys(attrs)) {
          if (/^on/i.test(k) || k.toLowerCase() === "srcdoc") continue;
          const v = attrs[k];
          try {
            if (v === null || v === false) el.removeAttribute(k);
            else el.setAttribute(k, String(v));
          } catch (_) {}
        }
      }
      return { ok: true };
    }
    if (type === "html") {
      let pos = String(p.position || "inner").toLowerCase();
      if (!POSITIONS[pos]) pos = "inner";
      if (pos === "innerhtml") pos = "inner";
      if (pos === "outerhtml" || pos === "replace") pos = "outer";
      if (pos === "beforebegin") pos = "before";
      if (pos === "afterend") pos = "after";
      const html = String(p.html == null ? "" : p.html);
      for (const el of els.slice()) {
        try {
          if (pos === "inner") el.innerHTML = html;
          else if (pos === "outer") el.outerHTML = html;
          else if (pos === "before") el.insertAdjacentHTML("beforebegin", html);
          else if (pos === "after") el.insertAdjacentHTML("afterend", html);
        } catch (e) { return { ok: false, error: "HTML 写入失败: " + String(e && e.message || e) }; }
      }
      return { ok: true };
    }
    if (type === "remove") {
      for (const el of els) el.remove();
      return { ok: true };
    }
    return { ok: false, error: "未知 patch 类型 " + type };
  }

  function cleanHtmlString(htmlStr) {
    try {
      const doc = new DOMParser().parseFromString(String(htmlStr || ""), "text/html");
      cleanInertDoc(doc);
      return "<!DOCTYPE html>\n" + doc.documentElement.outerHTML;
    } catch (_) { return String(htmlStr || ""); }
  }

  function cleanInertDoc(doc) {
    try {
      Array.from(doc.querySelectorAll("[data-yh-studio-node], #__yh-studio-dock-host, #__yh-studio-cursor-host")).forEach((n) => n.remove());
      Array.from(doc.querySelectorAll("[data-yh-ce-added]")).forEach((n) => {
        n.removeAttribute("data-yh-ce-added");
        n.removeAttribute("contenteditable");
      });
    } catch (_) {}
  }

  function renderCanonical(patches) {
    let doc = new DOMParser().parseFromString(String(state.canonicalHtml || "<!DOCTYPE html><html><head></head><body></body></html>"), "text/html");
    cleanInertDoc(doc);
    const dropped = [];
    const list = patches || state.appliedPatches;
    list.forEach((p, idx) => {
      if (!p || typeof p !== "object") return;
      // cursor_to / wait 等纯视觉步骤不进入 patchLog
      if (p.type === "cursor_to" || p.type === "wait") return;
      const r = applyDomPatchToDoc(doc, p);
      if (r && r.replacedDoc) { doc = r.replacedDoc; cleanInertDoc(doc); return; }
      if (!r || !r.ok) dropped.push({ index: idx, type: p.type, selector: String(p.selector || "").slice(0, 100), reason: (r && r.error) || "失败" });
    });
    cleanInertDoc(doc);
    return { html: "<!DOCTYPE html>\n" + doc.documentElement.outerHTML, dropped };
  }

  function pushPatch(p) {
    state.appliedPatches.push(p);
    if (state.appliedPatches.length > 600) state.appliedPatches.splice(0, 100);
  }

  function snapshotFormState() {
    const vals = [];
    try {
      const inputs = Array.from(document.querySelectorAll("input, textarea, select")).slice(0, 120);
      inputs.forEach((el, i) => {
        const s = shortSelector(el);
        if (s) vals.push({ sel: s, value: el.value, checked: !!el.checked });
      });
    } catch (_) {}
    return { scrollX: window.scrollX || 0, scrollY: window.scrollY || 0, vals };
  }

  function restoreFormState(snap) {
    if (!snap) return;
    try {
      (snap.vals || []).forEach((it) => {
        const el = resolveTarget(it.sel);
        if (!el) return;
        try {
          if ("value" in el && typeof it.value === "string") el.value = it.value;
          if ("checked" in el && typeof it.checked === "boolean") el.checked = it.checked;
        } catch (_) {}
      });
      setTimeout(() => { try { window.scrollTo(snap.scrollX || 0, snap.scrollY || 0); } catch (_) {} }, 120);
    } catch (_) {}
  }

  async function handoffReload(reason) {
    try {
      await chrome.storage.local.set({
        [HANDOFF_KEY]: {
          ts: Date.now(),
          baseVersion: state.version,
          patches: state.appliedPatches.slice(),
          snap: snapshotFormState(),
          reason: String(reason || ""),
        },
      });
    } catch (_) {}
    setTimeout(() => {
      try { location.reload(); } catch (_) { try { location.href = location.href; } catch (__) {} }
    }, 60);
  }

  // ---------------------------------------------------------------- 任务执行（多光标并行 + 键锁）
  const lockMap = new Map();
  function acquireLock(key) {
    const k = String(key);
    const prev = lockMap.get(k) || Promise.resolve();
    let release;
    const curP = new Promise((r) => { release = r; });
    lockMap.set(k, prev.then(() => curP));
    return prev.then(() => release);
  }
  async function withLocks(keys, fn) {
    const ks = Array.from(new Set((keys || []).map(String).filter(Boolean))).sort();
    const rels = [];
    try {
      for (const k of ks) rels.push(await acquireLock(k));
      return await fn();
    } finally {
      for (let i = rels.length - 1; i >= 0; i--) { try { rels[i](); } catch (_) {} }
    }
  }

  function taskLockKeys(t) {
    const op = taskOp(t);
    const sel = String(t.selector || "");
    if (op === "css" || op === "wait") return [];
    if (op === "js") return ["__js_exec__"];
    if (sel) return ["sel:" + sel];
    return ["__misc__"];
  }

  function taskToPatch(t) {
    const op = taskOp(t);
    if (op === "css") return { type: "css", css: t.css };
    if (op === "text") return (t.html != null && t.html !== "") ? { type: "text", selector: t.selector, html: t.html } : { type: "text", selector: t.selector, text: t.text };
    if (op === "attr") return { type: "attr", selector: t.selector, attrs: t.attrs || {} };
    if (op === "html") return { type: "html", selector: t.selector, position: t.position || "inner", html: t.html || "" };
    if (op === "remove") return { type: "remove", selector: t.selector };
    if (op === "js") return { type: "js", js: t.js || "" };
    if (op === "full_html") return { type: "full_html", html: t.html || "" };
    return null;
  }

  function logLine(text, color, kind) {
    emitEvent({ kind: kind || "log", text: String(text || ""), color: color || "#2563eb" });
    appendUiLog(String(text || ""), color);
  }

  async function executeTask(role, t, idx) {
    const op = taskOp(t);
    const roleName = role.name || role.id || "AI";
    const color = role.color || colorForKey(role.id || roleName);
    const rkey = String(role.id || roleName) + ":" + state.id;
    const label = String(t.label || op).slice(0, 32);
    const out = { action: op, selector: t.selector || "", label, ok: true, reason: "", skipped: false };
    const tagPrefix = (role.id && role.id !== "main") ? ("[" + String(role.name || role.id).slice(0, 10) + "] ") : "";

    try {
      if (op === "wait") {
        const ms = Math.max(50, Math.min(Number(t.ms) || 400, 5000));
        cursorMove(rkey, window.innerWidth - 120, 90, roleName, color);
        await sleep(ms);
        logLine(tagPrefix + "等待 " + ms + "ms", color, "task");
        return out;
      }
      if (op === "css") {
        const r = applyDomPatchToDoc(document, { type: "css", css: t.css || "" });
        if (!r.ok) throw new Error(r.error || "css 写入失败");
        pushPatch({ type: "css", css: t.css || "" });
        cursorMove(rkey, window.innerWidth - 180, 96, label, color);
        logLine(tagPrefix + (label || "调整全局样式"), color, "task");
        await sleep(120);
        return out;
      }
      if (op === "full_html") {
        const raw = cleanHtmlString(String(t.html || ""));
        if (raw.length < 60) throw new Error("full_html 内容为空");
        if (state.branch !== "main") {
          // Mode B 分屏方案：只在内存中替换页面，不写服务端、不重载，保留光标与控制器环境
          applyFullHtmlInMemory(raw);
          state.canonicalHtml = cleanHtmlString(String(document.documentElement.outerHTML));
          state.appliedPatches = [];
          state.lastFullHtmlApplied = true;
          cursorMove(rkey, window.innerWidth - 160, 96, label || "整页方案重构", color);
          logLine(tagPrefix + "整页方案已载入本栏预览（未写服务端，采用后才发布）", color, "ok");
          return out;
        }
        // main 模式：full_html 通过补丁重放 + 持久化 + 页面重载保证脚本重新干净执行
        state.appliedPatches = [{ type: "full_html", html: raw }];
        // 先把其它已应用的补丁保存在服务端快照，再应用新 full_html
        logLine(tagPrefix + "整页重构并应用新版本…", color, "task");
        const sv = await saveNowInternal(label, null);
        if (!sv.ok) throw new Error(sv.error || "整页保存失败");
        out.reloadNeeded = true;
        logLine(tagPrefix + "整页重构已保存为 v" + state.version, color, "ok");
        return out;
      }
      if (op === "js") {
        const errBefore = getPageErrors().length;
        cursorMove(rkey, window.innerWidth - 160, 90, label, color);
        const r = await runInMain(String(t.js || ""), { timeoutMs: 15000 });
        await sleep(180);
        const errsNow = getPageErrors();
        if (!r.ok) {
          out.ok = false;
          out.reason = String(r.error || "js 执行失败").slice(0, 300);
          logLine(tagPrefix + "✗ JS 失败：" + out.reason.slice(0, 90), "#dc2626", "fail");
          return out;
        }
        if (errsNow.length > errBefore) {
          out.ok = false;
          out.reason = "JS 执行触发页面报错：" + String(errsNow[errsNow.length - 1]).slice(0, 200);
          logLine(tagPrefix + "✗ " + out.reason.slice(0, 90), "#dc2626", "fail");
          return out;
        }
        pushPatch({ type: "js", js: t.js || "" });
        logLine(tagPrefix + (label || "执行交互脚本"), color, "task");
        return out;
      }

      const sel = String(t.selector || "");
      const el = resolveTarget(sel);
      if (!el) {
        out.ok = false;
        out.skipped = true;
        out.reason = "未找到目标元素 selector=" + sel.slice(0, 100);
        logLine(tagPrefix + "✗ " + label + "：找不到 " + sel.slice(0, 50), "#dc2626", "fail");
        return out;
      }
      await moveCursorToEl(rkey, el, label, color);

      if (op === "cursor_to") {
        cursorRipple(rkey, color);
        logLine(tagPrefix + label, color, "task");
        return out;
      }
      const p = taskToPatch(t);
      if (!p) { out.ok = false; out.reason = "未知任务类型 " + op; return out; }
      if (op === "remove") {
        cursorRipple(rkey, "#dc2626");
        await sleep(160);
      }
      // outer/before/after 修改实时 DOM 时同时用 applyDomPatchToDoc 保持一致
      const applied = applyDomPatchToDoc(document, p);
      if (!applied.ok) {
        out.ok = false;
        out.reason = applied.error || "应用失败";
        logLine(tagPrefix + "✗ " + label + "：" + out.reason.slice(0, 90), "#dc2626", "fail");
        return out;
      }
      pushPatch(p);
      cursorRipple(rkey, color);
      logLine(tagPrefix + label, color, "ok");
      await sleep(140);
      return out;
    } catch (e) {
      out.ok = false;
      out.reason = String((e && e.message) || e).slice(0, 300);
      logLine(tagPrefix + "✗ " + label + "：" + out.reason.slice(0, 90), "#dc2626", "fail");
      return out;
    }
  }

  async function executeRoles(roles) {
    const list = (roles || []).filter((r) => r && Array.isArray(r.tasks) && r.tasks.length);
    if (!list.length) return [];
    const hasFull = list.some((r) => r.tasks.some((t) => taskOp(t) === "full_html"));
    const results = [];
    const execOneRole = async (role) => {
      const rkey = String(role.id || role.name || "role");
      const steps = [];
      for (let i = 0; i < role.tasks.length; i++) {
        const t = role.tasks[i];
        const st = await withLocks(taskLockKeys(t), () => executeTask(role, t, i));
        steps.push(st);
        if (st && st.reloadNeeded) break;
      }
      cursorFade(rkey, 2400);
      return { roleId: rkey, name: role.name || rkey, color: role.color || colorForKey(rkey), steps };
    };
    if (hasFull || list.length === 1) {
      for (const role of list) results.push(await execOneRole(role));
    } else {
      const settled = await Promise.all(list.map((role) => execOneRole(role)));
      results.push(...settled);
    }
    return results;
  }

  // ---------------------------------------------------------------- 测试执行器
  function fireMouseChain(el, cx, cy) {
    const base = { bubbles: true, cancelable: true, composed: true, view: window, clientX: cx, clientY: cy, button: 0 };
    const mkP = (type, buttons) => {
      try { return new PointerEvent(type, Object.assign({}, base, { buttons, pointerId: 1, pointerType: "mouse", isPrimary: true })); }
      catch (_) { return new MouseEvent(type, Object.assign({}, base, { buttons })); }
    };
    try { el.dispatchEvent(mkP("pointerover", 0)); } catch (_) {}
    try { el.dispatchEvent(new MouseEvent("mouseover", Object.assign({}, base, { buttons: 0 }))); } catch (_) {}
    try { el.dispatchEvent(mkP("pointerenter", 0)); } catch (_) {}
    try { el.dispatchEvent(new MouseEvent("mouseenter", Object.assign({}, base, { buttons: 0 }))); } catch (_) {}
    try { el.dispatchEvent(mkP("pointermove", 0)); } catch (_) {}
    try { el.dispatchEvent(new MouseEvent("mousemove", Object.assign({}, base, { buttons: 0 }))); } catch (_) {}
    try { el.dispatchEvent(mkP("pointerdown", 1)); } catch (_) {}
    try { el.dispatchEvent(new MouseEvent("mousedown", Object.assign({}, base, { buttons: 1 }))); } catch (_) {}
    try { if (el.focus) el.focus({ preventScroll: true }); } catch (_) { try { el.focus(); } catch (__) {} }
    try { el.dispatchEvent(mkP("pointerup", 0)); } catch (_) {}
    try { el.dispatchEvent(new MouseEvent("mouseup", Object.assign({}, base, { buttons: 0 }))); } catch (_) {}
    el.dispatchEvent(new MouseEvent("click", Object.assign({}, base, { buttons: 0, detail: 1 })));
  }

  function setInputValue(el, value) {
    const tag = el.tagName ? el.tagName.toUpperCase() : "";
    if (el.isContentEditable) {
      el.innerText = String(value);
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    if (tag === "SELECT") {
      try { el.value = String(value); } catch (_) {}
      el.dispatchEvent(new Event("input", { bubbles: true }));
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    let proto = HTMLInputElement.prototype;
    if (tag === "TEXTAREA") proto = HTMLTextAreaElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, "value");
    if (desc && desc.set) desc.set.call(el, String(value));
    else el.value = String(value);
    try { el.dispatchEvent(new InputEvent("input", { bubbles: true, data: String(value), inputType: "insertText" })); }
    catch (_) { el.dispatchEvent(new Event("input", { bubbles: true })); }
    el.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function checkExpect(exp) {
    if (!exp || typeof exp !== "object") return { ok: true };
    if (exp.visible_selector) {
      const el = resolveTarget(exp.visible_selector);
      if (!el || !visibleEl(el)) return { ok: false, reason: "expect.visible_selector 不可见: " + exp.visible_selector };
    }
    if (exp.hidden_selector) {
      const el = resolveTarget(exp.hidden_selector);
      if (el && visibleEl(el)) return { ok: false, reason: "expect.hidden_selector 仍可见: " + exp.hidden_selector };
    }
    if (exp.text_contains != null && String(exp.text_contains) !== "") {
      const bodyTxt = String((document.body && (document.body.innerText || document.body.textContent)) || "");
      if (!bodyTxt.includes(String(exp.text_contains))) return { ok: false, reason: "页面未包含期望文字「" + String(exp.text_contains).slice(0, 40) + "」" };
    }
    if (exp.value != null && String(exp.value) !== "") {
      const found = Array.from(document.querySelectorAll("input, textarea, select")).some((el) => String(el.value) === String(exp.value));
      if (!found) return { ok: false, reason: "没有输入框的值等于 " + exp.value };
    }
    return { ok: true };
  }

  async function runOneTest(t, idx, baseErrCount) {
    const kind = String(t.kind || t.type || "").toLowerCase();
    const t0 = Date.now();
    const useCdpPref = !!(t.trusted || state.trustedTests);
    const res = {
      id: String(t.id || "t" + (idx + 1)),
      name: String(t.name || kind),
      kind,
      pass: false,
      ms: 0,
      backend: "dom",
      is_trusted: false,
      degraded_to_dom: false,
      selector: String(t.selector || ""),
      reason: "",
    };
    const finish = (pass, reason, extra) => {
      res.pass = !!pass;
      res.reason = String(reason || "").slice(0, 320);
      res.ms = Date.now() - t0;
      if (extra) Object.assign(res, extra);
      return res;
    };
    try {
      if (kind === "wait") {
        await sleep(Math.max(50, Math.min(Number(t.ms) || 600, 8000)));
        const ex = checkExpect(t.expect);
        return finish(ex.ok, ex.reason || "");
      }
      if (kind === "assert_no_hscroll") {
        const de = document.documentElement, bd = document.body;
        const sw = Math.max(de ? de.scrollWidth : 0, bd ? bd.scrollWidth : 0);
        const vw = window.innerWidth || de.clientWidth || 1200;
        if (sw <= vw + 2) {
          const ex = checkExpect(t.expect);
          return finish(ex.ok, ex.reason || "");
        }
        const wide = [];
        const els = document.querySelectorAll("body *");
        for (let i = 0; i < els.length && wide.length < 4; i++) {
          const el = els[i];
          if (el.closest("[data-yh-studio-node],#__yh-studio-dock-host,#__yh-studio-cursor-host")) continue;
          const r = el.getBoundingClientRect();
          if (r.right > vw + 4 && r.width > 20) wide.push(shortSelector(el));
        }
        return finish(false, "横向溢出 scrollWidth=" + sw + " > 视口宽 " + vw + (wide.length ? "；超宽元素: " + wide.join(", ") : ""));
      }
      if (kind === "assert_no_errors") {
        const errs = getPageErrors();
        const fresh = errs.slice(baseErrCount);
        if (errs.length === 0) return finish(true, "");
        if (t.since_only !== false && baseErrCount > 0 && fresh.length === 0 && !t.strict) return finish(true, "存在页面原有历史报错但未新增");
        return finish(false, "页面脚本报错 " + errs.length + " 条：" + errs.slice(0, 3).map((s) => String(s).slice(0, 90)).join(" | "));
      }
      if (kind === "assert_text") {
        const txtNeedle = String(t.text == null ? "" : t.text);
        const readTxt = () => {
          if (t.selector) {
            const el = resolveTarget(t.selector);
            return el ? String(el.innerText || el.textContent || "") : "";
          }
          return String((document.body && (document.body.innerText || document.body.textContent)) || "");
        };
        let txt = readTxt();
        const dl = Date.now() + Math.min(Number(t.timeout_ms) || 2500, 6000);
        while (!txt.includes(txtNeedle) && Date.now() < dl) {
          await sleep(180);
          txt = readTxt();
        }
        const ok = txt.includes(txtNeedle);
        return finish(ok, ok ? "" : ("未找到期望文案「" + txtNeedle.slice(0, 60) + "」" + (t.selector ? ("（selector=" + t.selector.slice(0, 60) + " 当前文本=" + txt.replace(/\s+/g, " ").slice(0, 80) + "）") : "")));
      }
      if (kind === "eval") {
        const r = await runInMain(String(t.code || "return true;"), { timeoutMs: Math.max(1500, Number(t.timeout_ms) || 6000) });
        if (!r.ok) return finish(false, "eval 执行失败: " + String(r.error || "").slice(0, 240), { eval_result: null });
        const truthy = r.value === undefined ? true : Boolean(r.value);
        return finish(truthy, truthy ? "" : "eval 返回假值: " + JSON.stringify(r.value).slice(0, 120), { eval_result: r.value });
      }

      const sel = String(t.selector || "");
      const el = resolveTarget(sel, t.text_hint);
      if (!el) return finish(false, "未找到元素 selector=" + sel.slice(0, 100));
      if (kind === "assert_hidden") {
        const hid = !visibleEl(el);
        return finish(hid, hid ? "" : "元素仍可见: " + sel.slice(0, 80));
      }
      if (kind === "assert_visible") {
        const vis = visibleEl(el);
        return finish(vis, vis ? "" : "元素存在但不可见（display:none / hidden / 0尺寸）: " + sel.slice(0, 80));
      }

      // 交互类测试需要元素可见
      try {
        const r0 = el.getBoundingClientRect();
        if (r0.top < 60 || r0.bottom > window.innerHeight - 30) el.scrollIntoView({ block: "center", behavior: "auto" });
      } catch (_) {}
      await sleep(80);
      await moveCursorToEl("__test__", el, t.name || kind, "#7c3aed");
      const rect = el.getBoundingClientRect();
      const cx = Math.round(rect.left + Math.min(rect.width / 2, 200));
      const cy = Math.round(rect.top + Math.min(rect.height / 2, 30));

      if (kind === "click") {
        const topEl = document.elementFromPoint(cx, cy);
        const inStudio = topEl && topEl.closest && topEl.closest("#__yh-studio-dock-host, #__yh-studio-cursor-host");
        if (topEl && !inStudio && !(topEl === el || el.contains(topEl) || topEl.contains(el))) {
          // 二次滚动再查一次
          try { el.scrollIntoView({ block: "center", behavior: "auto" }); } catch (_) {}
          await sleep(80);
          const r2 = el.getBoundingClientRect();
          const cx2 = Math.round(r2.left + r2.width / 2), cy2 = Math.round(r2.top + r2.height / 2);
          const top2 = document.elementFromPoint(cx2, cy2);
          if (top2 && !(top2 === el || el.contains(top2) || top2.contains(el))) {
            const info = describeEl(top2);
            return finish(false, "点击被其它元素遮挡 occluded_by=" + (info ? info.selector : "?") + " text=" + (info ? info.text.slice(0, 30) : ""), { occluded_by: info ? info.selector : "" });
          }
        }
        // 防止测试点击把工作室页面导航走：非 hash 跳转且 expect 未要求 URL 变化时临时拦截默认跳转
        const preventNav = !(t.expect && (t.expect.url_contains || t.expect.allow_navigate));
        let navBlocked = false;
        const navGuard = (ev) => {
          let a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
          if (a) {
            const href = String(a.getAttribute("href") || "");
            if (href && href.charAt(0) !== "#" && !/^javascript:/i.test(href)) {
              ev.preventDefault();
              navBlocked = true;
            }
          }
        };
        const urlBefore = location.href;
        const evBefore = readRecentEvents().length;
        if (preventNav) document.addEventListener("click", navGuard, true);

        let cdpUsed = false;
        if (useCdpPref && IS_TOP) {
          const cr = await swSend({ type: "studioCdp", op: "click", x: cx, y: cy, double: !!t.double }, 15000);
          if (cr && cr.ok) { cdpUsed = true; res.backend = "cdp"; res.is_trusted = true; }
          else {
            res.degraded_to_dom = true;
            res.cdp_error = (cr && (cr.error || cr.code)) || "cdp_unavailable";
          }
        }
        if (!cdpUsed) {
          fireMouseChain(el, cx, cy);
          res.backend = "dom";
          res.is_trusted = false;
        }
        const waitMs = t.wait_ms != null ? Math.min(Number(t.wait_ms), 5000) : 380;
        await sleep(waitMs);
        if (preventNav) document.removeEventListener("click", navGuard, true);

        // 若仍发生了页面跳转（JS 主动 location 跳转），提示已导航
        const navAway = location.href !== urlBefore && location.pathname !== "/api/ext/artifact";
        const afterEvents = readRecentEvents();
        const clickEvs = afterEvents.filter((e) => e.kind === "click" && e.t >= t0);
        if (clickEvs.some((e) => e.isTrusted)) { res.is_trusted = true; res.backend = cdpUsed ? "cdp" : "trusted_dom"; }
        cursorRipple("__test__", "#7c3aed");
        const ex = checkExpect(t.expect);
        if (!ex.ok) return finish(false, ex.reason, { navigation_prevented: navBlocked, navigated_away: navAway });
        return finish(true, navBlocked ? "点击成功（已拦截外链跳转防离开工作室）" : "", { navigation_prevented: navBlocked });
      }

      if (kind === "fill") {
        const val = String(t.value == null ? "" : t.value);
        let cdpUsed = false;
        if (useCdpPref && IS_TOP) {
          const cr = await swSend({ type: "studioCdp", op: "type", x: cx, y: cy, text: val, clear: true, submit: !!t.submit }, 20000);
          if (cr && cr.ok) { cdpUsed = true; res.backend = "cdp"; res.is_trusted = true; }
          else { res.degraded_to_dom = true; res.cdp_error = (cr && (cr.error || cr.code)) || "cdp_unavailable"; }
        }
        if (!cdpUsed) {
          try { el.focus({ preventScroll: true }); } catch (_) {}
          setInputValue(el, val);
          if (t.submit) {
            el.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true, cancelable: true }));
            el.dispatchEvent(new KeyboardEvent("keyup", { key: "Enter", code: "Enter", keyCode: 13, bubbles: true, cancelable: true }));
          }
          res.backend = "dom";
        }
        await sleep(t.wait_ms != null ? Math.min(Number(t.wait_ms), 4000) : 300);
        let curVal = el.isContentEditable ? el.textContent : el.value;
        if (String(curVal) !== val && cdpUsed) {
          setInputValue(el, val);
          res.degraded_to_dom = true;
          curVal = el.isContentEditable ? el.textContent : el.value;
        }
        const valOk = String(curVal) === val || (t.partial_match && String(curVal).includes(val));
        const ex = checkExpect(t.expect);
        return finish(valOk && ex.ok, !valOk ? ("填入后值为「" + String(curVal).slice(0, 60) + "」，期望「" + val.slice(0, 60) + "」") : (ex.reason || ""));
      }

      if (kind === "press") {
        const key = String(t.key || "Enter");
        if (useCdpPref && IS_TOP) {
          const cr = await swSend({ type: "studioCdp", op: "key", key }, 10000);
          if (cr && cr.ok) { res.backend = "cdp"; res.is_trusted = true; }
          else {
            res.degraded_to_dom = true;
            el.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
            el.dispatchEvent(new KeyboardEvent("keyup", { key, bubbles: true, cancelable: true }));
          }
        } else {
          el.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
          el.dispatchEvent(new KeyboardEvent("keyup", { key, bubbles: true, cancelable: true }));
        }
        await sleep(t.wait_ms != null ? Math.min(Number(t.wait_ms), 4000) : 300);
        const ex = checkExpect(t.expect);
        return finish(ex.ok, ex.reason || "");
      }

      if (kind === "assert_value") {
        const v = (("value" in el) && el.value != null) ? String(el.value) : String(el.textContent || "").trim();
        const ok = v === String(t.value == null ? "" : t.value);
        return finish(ok, ok ? "" : "当前值「" + v.slice(0, 60) + "」 != 期望「" + String(t.value).slice(0, 60) + "」");
      }
      return finish(false, "不支持的测试类型 " + kind);
    } catch (e) {
      return finish(false, "测试异常: " + String((e && e.message) || e).slice(0, 200));
    }
  }

  function defaultClientSmokeTests() {
    const tests = [
      { id: "smoke_hscroll", name: "无横向溢出", kind: "assert_no_hscroll" },
      { id: "smoke_err", name: "页面无脚本报错", kind: "assert_no_errors" },
    ];
    const btn = Array.from(document.querySelectorAll("button, a.btn, .btn, [role=button]")).find((el) => visibleEl(el) && String(el.textContent || "").trim().length > 0);
    if (btn) tests.push({ id: "smoke_btn", name: "主按钮可见「" + String(btn.textContent).trim().slice(0, 12) + "」", kind: "assert_visible", selector: shortSelector(btn) });
    return tests;
  }

  async function runTests(tests, opts = {}) {
    const list = (Array.isArray(tests) && tests.length ? tests : defaultClientSmokeTests()).slice(0, 14);
    const t0 = Date.now();
    const baseErrCount = getPageErrors().length;
    const out = [];
    logLine("开始运行 " + list.length + " 条自动测试…", "#7c3aed", "test_start");
    for (let i = 0; i < list.length; i++) {
      const r = await runOneTest(list[i], i, baseErrCount);
      out.push(r);
      logLine((r.pass ? "✓ " : "✗ ") + r.name + (r.pass ? "" : " — " + r.reason.slice(0, 100)) + " [" + r.backend + (r.is_trusted ? "·trusted" : "") + " " + r.ms + "ms]", r.pass ? "#059669" : "#dc2626", r.pass ? "test_pass" : "test_fail");
      renderReportSummary({ tests: out, passed: out.filter((x) => x.pass).length, total: list.length, running: true });
    }
    cursorFade("__test__", 400);
    const passed = out.filter((x) => x.pass).length;
    const report = {
      tests: out,
      passed,
      total: out.length,
      all_pass: passed === out.length,
      duration_ms: Date.now() - t0,
      console_errors: getPageErrors().slice(0, 10),
      summary: (passed === out.length ? "全部通过 " : "通过 ") + passed + "/" + out.length + "（耗时 " + ((Date.now() - t0) / 1000).toFixed(1) + "s）",
    };
    renderReportSummary(report);
    emitEvent({ kind: "test_report", report, version: state.version });
    return report;
  }

  // ---------------------------------------------------------------- 保存与版本管理
  let saveQueue = Promise.resolve();
  async function saveNowInternal(note, studioReport, opts = {}) {
    if (!state.canonicalHtml) throw new Error("原始 HTML 尚未加载");
    const n0 = state.appliedPatches.length;
    const rendered = renderCanonical(state.appliedPatches.slice(0, n0));
    const html = rendered.html;
    const body = {
      id: state.id,
      html_content: html,
      note: String(note || "工作室修改").slice(0, 180),
      base_version: opts.noBase ? 0 : state.version,
      studio_report: studioReport || (state.lastReport ? {
        summary: state.lastReport.summary || "",
        mode: state.lastReport.mode || "",
        branch: state.branch,
        rounds: state.lastReport.rounds || 0,
        test_report: state.lastReport.test_report || null,
      } : null),
    };
    state.saving = true;
    updateUiBadges();
    try {
      let res = await apiPost("/api/ext/artifact/update", body, 45000);
      if (res && (res.status === 409 || res.error === "E_VERSION_CONFLICT") && !opts.noBase) {
        logLine("检测到其它端已更新版本，自动合并本地修改后重试…", "#d97706", "merge");
        const raw = await fetchRawHtml();
        const m = await apiGet("/api/ext/artifact/meta?id=" + state.id, 15000);
        state.canonicalHtml = cleanHtmlString(raw);
        state.version = Number(m.version || (res.version || state.version + 1));
        body.base_version = state.version;
        const r2 = renderCanonical(state.appliedPatches.slice(0, n0));
        body.html_content = r2.html;
        res = await apiPost("/api/ext/artifact/update", body, 45000);
      }
      if (res && res.ok) {
        state.appliedPatches.splice(0, n0);
        state.canonicalHtml = html;
        const prevV = state.version;
        state.version = Number(res.version || state.version);
        if (state.branch === "main") {
          // 通知同源其它标签刷新由它们的轮询处理；本地更新徽标
        }
        logLine("已保存为 v" + state.version + (rendered.dropped.length ? "（跳过 " + rendered.dropped.length + " 条未命中修改）" : ""), "#059669", "saved");
        emitEvent({ kind: "saved", version: state.version, prev_version: prevV, dropped: rendered.dropped, note });
        updateUiBadges();
        return { ok: true, version: state.version, bytes: html.length, dropped: rendered.dropped };
      }
      const errMsg = String((res && (res.error || res.detail)) || "保存失败");
      logLine("保存失败：" + errMsg, "#dc2626", "error");
      emitEvent({ kind: "save_error", error: errMsg, version: state.version });
      return { ok: false, error: errMsg, status: res && res.status };
    } finally {
      state.saving = false;
      updateUiBadges();
    }
  }

  function saveNow(note, studioReport, opts = {}) {
    const job = saveQueue.then(() => saveNowInternal(note, studioReport, opts));
    saveQueue = job.catch(() => {});
    return job;
  }

  function buildManualSummary() {
    const recent = state.manualEdits.slice(-40).map((e) => ({ selector: e.selector, type: e.type, summary: String(e.summary || "").slice(0, 80) }));
    for (const p of state.appliedPatches) {
      if (p.type === "text" && !recent.some((r) => r.selector === p.selector)) {
        recent.push({ selector: p.selector, type: "text", summary: String(p.text || "").slice(0, 80) });
      }
    }
    return recent;
  }

  // ---------------------------------------------------------------- 工作室主流程（plan → 编辑 → 测试 → ≤3 轮修复）
  function buildTestFeedback(editResults, testReport) {
    const lines = [];
    for (const r of editResults || []) {
      for (const s of r.steps || []) {
        if (!s.ok) lines.push("编辑失败[" + r.name + " " + s.action + " " + (s.selector || "") + "]: " + s.reason);
      }
    }
    if (testReport && testReport.tests) {
      for (const t of testReport.tests) {
        if (!t.pass) lines.push("测试失败[" + t.name + " kind=" + t.kind + " selector=" + (t.selector || "") + "] backend=" + t.backend + " reason=" + t.reason + (t.occluded_by ? " occluded_by=" + t.occluded_by : ""));
      }
      if (testReport.console_errors && testReport.console_errors.length) lines.push("console_errors: " + testReport.console_errors.slice(0, 5).join(" | "));
    }
    return lines.join("\n").slice(0, 6000);
  }

  async function runStudio(instruction, opts = {}) {
    if (state.busy) return { ok: false, error: "busy", message: "工作室正在执行上一次修改" };
    instruction = String(instruction || "").trim() || "检查页面视觉与交互问题并优化，保证按钮可用";
    state.lastInstruction = instruction;
    const maxRounds = Math.max(1, Math.min(Number(opts.maxRounds || 3), 3));
    const multi = opts.multiCursor != null ? !!opts.multiCursor : state.multiCursor;
    if (opts.trustedTests != null) state.trustedTests = !!opts.trustedTests;
    if (opts.multiCursor != null) state.multiCursor = multi;
    syncUiOptions();

    state.busy = true;
    state.lastError = "";
    updateUiBadges();
    emitEvent({ kind: "start", instruction, mode: multi ? "multi" : "solo", branch: state.branch });

    let feedback = opts.testFeedback || "";
    let lastTestReport = null;
    let allEditResults = [];
    let lastPlan = null;
    let savedInfo = null;

    try {
      for (let round = 1; round <= maxRounds; round++) {
        setBusyLabel("第 " + round + "/" + maxRounds + " 轮：AI 正在规划修改方案…");
        emitEvent({ kind: "phase", phase: "planning", round, maxRounds });
        logLine("━━ 第 " + round + " 轮规划（" + (multi ? "多光标" : "单光标") + "）━━", "#1d4ed8", "round");

        const planBody = {
          artifact_id: state.id,
          instruction,
          mode: multi ? "multi" : "solo",
          branch_hint: String(opts.branchHint || ""),
          selections: state.selections.slice(0, 8),
          manual_edits: buildManualSummary(),
          dom_map: collectDomMap(),
          css_info: collectCssInfo(),
          test_feedback: feedback,
          round,
          max_rounds: maxRounds,
        };
        const pRes = await apiPost("/api/ext/artifact/studio/plan", planBody, 205000);
        if (!pRes || !pRes.ok) {
          const err = String((pRes && (pRes.detail || pRes.error)) || "规划请求失败");
          feedback = "规划失败：" + err + "。请缩小修改范围，用 css/text/attr 小步任务完成。";
          logLine("规划未成功（第 " + round + " 轮）：" + err.slice(0, 120), "#dc2626", "error");
          emitEvent({ kind: "plan_retry", round, error: err });
          if (round === maxRounds) {
            state.lastError = err;
            const rep = { ok: false, error: err, rounds: round, test_report: lastTestReport };
            state.lastReport = rep;
            return rep;
          }
          continue;
        }
        const plan = pRes.plan && typeof pRes.plan === "object" ? pRes.plan : pRes;
        lastPlan = plan;
        state.lastPlan = plan;
        const roles = Array.isArray(plan.roles) && plan.roles.length ? plan.roles : (plan.tasks ? [{ id: "main", name: "AI", tasks: plan.tasks }] : []);
        const summary = plan.summary || instruction.slice(0, 60);
        logLine("方案：" + summary + "（" + roles.length + " 个角色 / " + (plan.edit_task_count || 0) + " 个动作 / " + (plan.tests || []).length + " 条测试）", "#1d4ed8", "plan");
        if (Array.isArray(plan.dropped) && plan.dropped.length) {
          logLine("已过滤不安全/无效片段：" + plan.dropped.slice(0, 3).join("；"), "#d97706", "dropped");
        }
        emitEvent({ kind: "plan", summary, roles: roles.map((r) => ({ id: r.id, name: r.name, color: r.color, taskCount: (r.tasks || []).length })), testCount: (plan.tests || []).length, round, dropped: plan.dropped || [] });

        setBusyLabel("第 " + round + "/" + maxRounds + " 轮：多光标正在编辑页面…");
        emitEvent({ kind: "phase", phase: "editing", round, maxRounds });
        const editResults = await executeRoles(roles);
        allEditResults = allEditResults.concat(editResults);

        if (editResults.some((r) => (r.steps || []).some((s) => s.reloadNeeded))) {
          // full_html 已保存为新版本，当前脚本环境已切换前需要重载进入新页面脚本环境
          const rep = { ok: true, mode: multi ? "multi" : "solo", rounds: round, reloaded: true, summary, test_report: null };
          state.lastReport = rep;
          emitEvent({ kind: "done", ok: true, version: state.version, reloaded: true, summary, rounds: round, report: rep });
          await handoffReload("full_html_applied");
          return rep;
        }

        setBusyLabel("第 " + round + "/" + maxRounds + " 轮：正在运行 " + ((plan.tests || []).length) + " 条自动测试…");
        emitEvent({ kind: "phase", phase: "testing", round, maxRounds });
        lastTestReport = await runTests(plan.tests || [], { trusted: state.trustedTests });

        const failedEditCount = editResults.reduce((acc, r) => acc + (r.steps || []).filter((s) => !s.ok).length, 0);
        const passNow = lastTestReport.all_pass && failedEditCount === 0;

        setBusyLabel("第 " + round + "/" + maxRounds + " 轮：正在保存版本…");
        const repForSave = {
          summary: (passNow ? "" : "（部分检查未过）") + summary,
          mode: multi ? "multi" : "solo",
          branch: state.branch,
          rounds: round,
          test_report: lastTestReport,
        };
        if (passNow || round === maxRounds || opts.saveOnFail) {
          savedInfo = await saveNowInternal(summary + "（测试 " + lastTestReport.passed + "/" + lastTestReport.total + "）", repForSave, { noBase: state.branch !== "main" && !!opts.saveOnBranchBase });
        }

        const finalRep = {
          ok: passNow || !!savedInfo,
          all_pass: passNow,
          summary,
          mode: multi ? "multi" : "solo",
          rounds: round,
          version: state.version,
          test_report: lastTestReport,
          edit_failed: failedEditCount,
          edit_total: editResults.reduce((a, r) => a + (r.steps || []).length, 0),
          saved: !!(savedInfo && savedInfo.ok),
        };
        state.lastReport = finalRep;
        renderReportSummary(lastTestReport, finalRep);

        if (passNow) {
          logLine("✅ 修改完成并通过全部测试（当前 v" + state.version + "）", "#059669", "done");
          emitEvent({ kind: "done", ok: true, all_pass: true, version: state.version, rounds: round, report: finalRep });
          setBusyLabel("");
          state.busy = false;
          updateUiBadges();
          return finalRep;
        }

        feedback = buildTestFeedback(editResults, lastTestReport) || "部分编辑未生效，请检查选择器是否正确、是否被页面动态脚本覆盖。";
        logLine("⚠ 第 " + round + " 轮有未通过项，将失败原因反馈给 AI 自动修复…", "#d97706", "repair");
        emitEvent({ kind: "repair", round, failed: lastTestReport.total - lastTestReport.passed, feedback: feedback.slice(0, 800) });
        // 下一轮规划基于当前已修改后的页面状态；若下一轮用 latest canonical 不一致，plan 由服务端取 canonical，
        // 因此未通过轮先保存一次草稿版本让下一轮 plan 看到当前 DOM 状态（note 标明自动修复草稿）。
        if (!savedInfo || !savedInfo.ok || round < maxRounds) {
          // 让下一轮 LLM 看到与页面一致的 HTML（关键：否则 LLM 基于旧 HTML 生成补丁会覆盖第一轮成果）
          const draftSave = await saveNowInternal("自动修复中间稿 R" + round + "（" + lastTestReport.passed + "/" + lastTestReport.total + "）", repForSave);
          if (draftSave.ok) logLine("已同步中间稿为 v" + state.version + " 供下一轮精确修复", "#64748b", "draft_save");
        }
      }
      const finalRep = state.lastReport || { ok: true, version: state.version, test_report: lastTestReport };
      emitEvent({ kind: "done", ok: !!finalRep.all_pass, all_pass: !!finalRep.all_pass, version: state.version, rounds: maxRounds, report: finalRep, partial: true });
      return finalRep;
    } catch (e) {
      const msg = String((e && e.stack) || (e && e.message) || e).slice(0, 300);
      state.lastError = msg;
      logLine("工作室异常：" + msg.slice(0, 120), "#dc2626", "error");
      const rep = { ok: false, error: msg, test_report: lastTestReport };
      state.lastReport = rep;
      emitEvent({ kind: "done", ok: false, error: msg, version: state.version, report: rep });
      return rep;
    } finally {
      state.busy = false;
      setBusyLabel("");
      updateUiBadges();
    }
  }

  // ---------------------------------------------------------------- 点选与手改
  const pick = { active: false, target: null, handlerClick: null, handlerMove: null, handlerKey: null };

  function setOutlineOn(el, color) {
    if (el && el.isConnected) {
      const r = el.getBoundingClientRect();
      cursorBox("__pick__", r);
    } else {
      cursorBox("__pick__", null);
    }
  }

  function stopPicker() {
    pick.active = false;
    state.picking = false;
    try { if (document.body) document.body.style.cursor = ""; } catch (_) {}
    if (pick.handlerClick) document.removeEventListener("click", pick.handlerClick, true);
    if (pick.handlerMove) document.removeEventListener("pointermove", pick.handlerMove, true);
    if (pick.handlerKey) document.removeEventListener("keydown", pick.handlerKey, true);
    document.removeEventListener("contextmenu", pick.handlerClick, true);
    pick.handlerClick = pick.handlerMove = pick.handlerKey = null;
    cursorBox("__pick__", null);
    cursorFade("__pick__", 50);
    updateUiBadges();
  }

  function addSelection(item) {
    if (!item || !item.selector) return;
    const exist = state.selections.findIndex((x) => x.selector === item.selector);
    if (exist >= 0) state.selections.splice(exist, 1);
    state.selections.push(item);
    if (state.selections.length > 8) state.selections.shift();
    renderChips();
    emitEvent({ kind: "selection", item, selections: state.selections });
  }

  function startPicker() {
    if (state.picking) return true;
    if (state.editMode) stopManualEdit();
    pick.active = true;
    state.picking = true;
    document.body && (document.body.style.cursor = "crosshair");
    const onMove = (ev) => {
      if (!pick.active) return;
      let el = document.elementFromPoint(ev.clientX, ev.clientY);
      if (!el || el.closest("#__yh-studio-dock-host, #__yh-studio-cursor-host")) { cursorBox("__pick__", null); return; }
      pick.target = el;
      const r = el.getBoundingClientRect();
      cursorBox("__pick__", r);
      cursorMove("__pick__", ev.clientX, ev.clientY, describeEl(el).tag + " · 点击选中", "#0ea5e9");
    };
    const onClick = (ev) => {
      if (!pick.active) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (ev.stopImmediatePropagation) ev.stopImmediatePropagation();
      let el = document.elementFromPoint(ev.clientX, ev.clientY) || pick.target;
      if (!el || el.closest("#__yh-studio-dock-host, #__yh-studio-cursor-host")) return;
      const item = describeEl(el);
      addSelection(item);
      cursorRipple("__pick__", "#0ea5e9");
      if (!ev.shiftKey) stopPicker();
    };
    const onKey = (ev) => {
      if (ev.key === "Escape") { ev.preventDefault(); stopPicker(); }
    };
    pick.handlerMove = onMove;
    pick.handlerClick = onClick;
    pick.handlerKey = onKey;
    document.addEventListener("pointermove", onMove, true);
    document.addEventListener("click", onClick, true);
    document.addEventListener("contextmenu", onClick, true);
    document.addEventListener("keydown", onKey, true);
    updateUiBadges();
    logLine("🎯 点选模式：点击页面任意元素选中（Shift+点击可连续多选，Esc 退出）", "#0ea5e9", "pick");
    return true;
  }

  const manual = { clickHandler: null, inputHandler: null, keyHandler: null, timer: null, activeEl: null, lastDesc: null };
  function stopManualEdit() {
    state.editMode = false;
    clearTimeout(manual.timer);
    if (manual.clickHandler) document.removeEventListener("click", manual.clickHandler, true);
    if (manual.keyHandler) document.removeEventListener("keydown", manual.keyHandler, true);
    if (manual.activeEl) {
      manual.activeEl.removeEventListener("input", manual.inputHandler);
      if (manual.activeEl.getAttribute("data-yh-ce-added") === "1") {
        manual.activeEl.removeAttribute("data-yh-ce-added");
        manual.activeEl.removeAttribute("contenteditable");
      }
    }
    manual.clickHandler = manual.keyHandler = manual.inputHandler = manual.activeEl = null;
    updateUiBadges();
  }

  function bindManualInput(el, sel) {
    if (manual.activeEl && manual.activeEl !== el) {
      manual.activeEl.removeEventListener("input", manual.inputHandler);
      if (manual.activeEl.getAttribute("data-yh-ce-added") === "1") {
        manual.activeEl.removeAttribute("data-yh-ce-added");
        manual.activeEl.removeAttribute("contenteditable");
      }
    }
    manual.activeEl = el;
    const isInput = /^(INPUT|TEXTAREA)$/.test(el.tagName);
    if (!isInput) {
      if (!el.hasAttribute("contenteditable")) el.setAttribute("data-yh-ce-added", "1");
      el.setAttribute("contenteditable", "true");
    }
    manual.lastDesc = describeEl(el);
    let origText = isInput ? el.value : el.textContent;
    manual.inputHandler = () => {
      clearTimeout(manual.timer);
      manual.timer = setTimeout(async () => {
        if (!el.isConnected) return;
        const newVal = isInput ? el.value : (el.innerText != null ? el.innerText : el.textContent);
        if (newVal === origText) return;
        const item = describeEl(el);
        const useHtml = !isInput && el.children.length > 0;
        const p = isInput ? { type: "attr", selector: item.selector, attrs: { value: newVal } }
          : (useHtml ? { type: "html", selector: item.selector, position: "inner", html: el.innerHTML } : { type: "text", selector: item.selector, text: newVal });
        pushPatch(p);
        state.manualEdits.push({ selector: item.selector, type: p.type, summary: String(newVal).slice(0, 60), at: Date.now() });
        origText = newVal;
        logLine("✏️ 手改已记录 " + (item.text || item.tag).slice(0, 20) + "，自动保存中…", "#0ea5e9", "manual");
        emitEvent({ kind: "manual_edit", selector: item.selector, text: String(newVal).slice(0, 80) });
        await saveNow("手动编辑「" + String(newVal).slice(0, 24) + "」");
      }, 1300);
    };
    el.addEventListener("input", manual.inputHandler);
    addSelection(manual.lastDesc);
    try { el.focus({ preventScroll: true }); } catch (_) {}
    if (el.select && isInput) try { el.select(); } catch (_) {}
  }

  function startManualEdit() {
    if (state.editMode) return true;
    stopPicker();
    state.editMode = true;
    manual.clickHandler = (ev) => {
      if (!state.editMode) return;
      let el = document.elementFromPoint(ev.clientX, ev.clientY) || ev.target;
      if (!el || el.closest("#__yh-studio-dock-host, #__yh-studio-cursor-host")) return;
      ev.preventDefault();
      ev.stopPropagation();
      if (ev.stopImmediatePropagation) ev.stopImmediatePropagation();
      bindManualInput(el, shortSelector(el));
    };
    manual.keyHandler = (ev) => { if (ev.key === "Escape") { ev.preventDefault(); stopManualEditFull(); } };
    document.addEventListener("click", manual.clickHandler, true);
    document.addEventListener("keydown", manual.keyHandler, true);
    updateUiBadges();
    logLine("✏️ 手改模式：点击文字或输入框直接修改，1.3s 自动保存；Esc 退出手改", "#0ea5e9", "manual_start");
    return true;
  }

  function stopManualEditFull() { stopManualEdit(); }

  // ---------------------------------------------------------------- UI（Shadow DOM 工具条）
  const ui = { host: null, root: null, els: {}, collapsed: false, hiddenToPill: false };

  const DOCK_CSS = `
:host{all:initial}
.wrap{position:fixed;top:12px;right:12px;width:368px;z-index:2147483647;font:12px/1.5 system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;color:#0f172a;}
.card{background:#ffffff;border:1px solid rgba(15,23,42,.12);border-radius:14px;box-shadow:0 14px 40px rgba(15,23,42,.18),0 2px 8px rgba(15,23,42,.08);overflow:hidden;}
.hd{display:flex;align-items:center;gap:8px;padding:9px 12px;background:linear-gradient(135deg,#1e3a8a,#2563eb);color:#fff;cursor:move;user-select:none;}
.hd .dot{width:8px;height:8px;border-radius:50%;background:#4ade80;box-shadow:0 0 0 3px rgba(74,222,128,.25);}
.hd .dot.busy{background:#fbbf24;animation:blink 1s infinite;}
@keyframes blink{50%{opacity:.35}}
.hd .ttl{font-weight:700;font-size:13px;letter-spacing:.2px;}
.hd .pill{padding:1px 7px;border-radius:999px;background:rgba(255,255,255,.18);font-size:11px;font-weight:600;}
.hd .sp{flex:1}
.hd button.ic{background:rgba(255,255,255,.14);border:0;color:#fff;width:24px;height:24px;border-radius:6px;cursor:pointer;font-size:14px;line-height:1;}
.hd button.ic:hover{background:rgba(255,255,255,.28)}
.bd{padding:10px 11px;display:flex;flex-direction:column;gap:8px;}
.st{font-size:11.5px;color:#475569;background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:5px 8px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.st.busy{color:#1d4ed8;background:#eff6ff;border-color:#bfdbfe;}
.row{display:flex;flex-wrap:wrap;gap:5px;align-items:center;}
button.b{border:1px solid #cbd5e1;background:#fff;color:#1e293b;padding:5px 8px;border-radius:7px;font:600 11.5px/1.2 system-ui,-apple-system,sans-serif;cursor:pointer;}
button.b:hover{background:#f1f5f9;border-color:#94a3b8}
button.b.on{background:#e0f2fe;border-color:#0284c7;color:#0369a1}
button.b.pri{background:#2563eb;border-color:#2563eb;color:#fff;padding:7px 12px;font-size:12px;}
button.b.pri:hover{background:#1d4ed8}
button.b.pri:disabled{opacity:.55;cursor:not-allowed}
label.ck{display:inline-flex;align-items:center;gap:4px;font-size:11px;color:#475569;cursor:pointer;user-select:none;padding:2px 3px;}
label.ck input{margin:0;accent-color:#2563eb}
.chips{display:flex;flex-wrap:wrap;gap:4px;}
.chips:empty{display:none}
.chip{display:inline-flex;align-items:center;gap:4px;max-width:100%;background:#ecfeff;border:1px solid #67e8f9;color:#155e75;border-radius:999px;padding:2px 7px;font-size:11px;cursor:default;}
.chip span.nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:200px;cursor:pointer;}
.chip button{border:0;background:transparent;color:#0e7490;cursor:pointer;font-size:12px;padding:0 2px;}
textarea.ta{width:100%;box-sizing:border-box;resize:vertical;min-height:54px;max-height:150px;border:1px solid #cbd5e1;border-radius:8px;padding:7px 8px;font:12px/1.45 system-ui,-apple-system,sans-serif;color:#0f172a;outline:none;}
textarea.ta:focus{border-color:#2563eb;box-shadow:0 0 0 3px rgba(37,99,235,.12)}
.qks{display:flex;flex-wrap:wrap;gap:4px;}
.qk{font-size:10.5px;color:#475569;background:#f1f5f9;border-radius:999px;padding:2px 7px;cursor:pointer;border:0;}
.qk:hover{background:#e2e8f0;color:#0f172a}
.log{max-height:150px;overflow:auto;background:#0f172a;color:#e2e8f0;border-radius:8px;padding:6px 8px;font:11px/1.5 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;display:none;flex-direction:column;gap:2px;}
.log.show{display:flex}
.log div{word-break:break-word;white-space:pre-wrap;}
.rep{border:1px solid #e2e8f0;border-radius:8px;padding:6px 8px;font-size:11px;display:none;flex-direction:column;gap:4px;max-height:200px;overflow:auto;}
.rep.show{display:flex}
.rep .sum{font-weight:700;font-size:11.5px}
.rep .ti{display:flex;flex-direction:column;gap:1px;padding:3px 0;border-top:1px dashed #e2e8f0;}
.rep .ti:first-of-type{border-top:0}
.rep .r{color:#b91c1c;font-size:10.5px;word-break:break-word}
.vers{position:absolute;top:44px;right:8px;width:348px;max-height:330px;overflow:auto;background:#fff;border:1px solid #cbd5e1;border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,.2);padding:8px;display:none;z-index:5;}
.vers.show{display:block}
.vi{display:flex;align-items:center;gap:6px;padding:5px 4px;border-bottom:1px solid #f1f5f9;font-size:11px;}
.vi:last-child{border-bottom:0}
.pillMini{position:fixed;right:14px;bottom:14px;z-index:2147483647;background:#2563eb;color:#fff;border:0;border-radius:999px;padding:8px 14px;font:600 12px/1 system-ui,-apple-system,sans-serif;box-shadow:0 6px 20px rgba(37,99,235,.4);cursor:pointer;display:none;}
.pillMini.show{display:block}
.wrap.compact{width:270px}
.wrap.embed{width:auto;top:auto;bottom:6px;left:6px;right:auto;}
.wrap.embed .bd{display:none}
.wrap.embed .card{border-radius:999px;box-shadow:0 4px 14px rgba(15,23,42,.2);opacity:.86}
.wrap.embed .hd{padding:4px 9px;background:#1e293b;border-radius:999px}
.wrap.embed:hover .card{opacity:1}
.wrap.embed.open .bd{display:flex;background:#fff}
`;

  function buildUi() {
    if (ui.host && ui.host.isConnected) return;
    ui.host = document.createElement("div");
    ui.host.id = "__yh-studio-dock-host";
    ui.host.setAttribute("data-yh-studio-node", "1");
    ui.root = ui.host.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = DOCK_CSS;
    ui.root.appendChild(style);

    const wrap = document.createElement("div");
    wrap.className = "wrap" + (EMBED ? " embed" : "");
    wrap.innerHTML = `
      <div class="card">
        <div class="hd" data-drag="1">
          <span class="dot"></span>
          <span class="ttl">运营工作室</span>
          <span class="pill v">v1</span>
          ${BRANCH !== "main" ? '<span class="pill br">方案 ' + BRANCH.replace(/[^0-9]/g, "") + '</span>' : ""}
          <span class="sp"></span>
          <button class="ic bCol" title="折叠/展开">—</button>
          <button class="ic bHide" title="最小化到右下角悬浮球">×</button>
        </div>
        <div class="bd">
          <div class="st">就绪</div>
          <div class="row r1">
            <button class="b bPick" title="点击页面元素加入修改上下文">🎯 点选</button>
            <button class="b bEdit" title="直接点击文字改字，1.3秒自动保存">✏️ 改字</button>
            <button class="b bSave" title="把当前未保存修改写入新版本">💾 保存</button>
            <button class="b bUndo" title="放弃未保存的修改并回到已保存版本">↩ 还原</button>
            <button class="b bVer" title="查看历史版本 / 回退">🕘 版本</button>
          </div>
          <div class="chips"></div>
          <div class="row r2">
            <label class="ck" title="开启后 AI 拆成多个角色，多个彩色光标并行修改"><input type="checkbox" class="ckMulti" checked>多光标</label>
            <label class="ck" title="测试使用 CDP 发送浏览器可信点击（isTrusted=true，顶部调试条可 Esc 关闭）"><input type="checkbox" class="ckTrusted">真实点击测试</label>
            <button class="b bRunTest" title="不修改页面，仅对当前页面运行自动测试">▶ 仅测试</button>
          </div>
          <textarea class="ta" placeholder="说一句话修改网页，例如：把主按钮改成橙色渐变并加 hover 放大，同时验证点击后数字+1"></textarea>
          <div class="row r4" style="justify-content:space-between">
            <div class="qks">
              <button class="qk">配色更高级</button>
              <button class="qk">首屏更紧凑</button>
              <button class="qk">检查所有按钮可点</button>
            </div>
            <button class="b pri bGo">✨ 修改并测试</button>
          </div>
          <div class="rep"></div>
          <div class="log"></div>
        </div>
        <div class="vers"></div>
      </div>
      <button class="pillMini">🛠 工作室 <span class="pv">v1</span></button>
    `;
    ui.root.appendChild(wrap);
    (document.documentElement || document.body).appendChild(ui.host);

    const q = (s) => wrap.querySelector(s);
    ui.els = {
      wrap, card: q(".card"), dot: q(".dot"), v: q(".v"), pv: q(".pv"), bd: q(".bd"), st: q(".st"),
      bPick: q(".bPick"), bEdit: q(".bEdit"), bSave: q(".bSave"), bUndo: q(".bUndo"), bVer: q(".bVer"),
      bRunTest: q(".bRunTest"), bGo: q(".bGo"), chips: q(".chips"), ta: q(".ta"), log: q(".log"), rep: q(".rep"),
      ckMulti: q(".ckMulti"), ckTrusted: q(".ckTrusted"), vers: q(".vers"), pill: q(".pillMini"), bCol: q(".bCol"), bHide: q(".bHide"),
    };

    ui.els.bPick.addEventListener("click", () => { if (state.picking) stopPicker(); else startPicker(); });
    ui.els.bEdit.addEventListener("click", () => { if (state.editMode) stopManualEditFull(); else startManualEdit(); });
    ui.els.bSave.addEventListener("click", () => { saveNow("工作室手动保存"); });
    ui.els.bUndo.addEventListener("click", async () => {
      state.appliedPatches = [];
      try { await chrome.storage.local.remove(HANDOFF_KEY); } catch (_) {}
      try { location.reload(); } catch (_) {}
    });
    ui.els.bVer.addEventListener("click", () => toggleVersionPanel());
    ui.els.bRunTest.addEventListener("click", async () => {
      if (state.busy) return;
      state.busy = true;
      setBusyLabel("正在运行页面测试…");
      try {
        const ts = state.lastPlan && state.lastPlan.tests && state.lastPlan.tests.length ? state.lastPlan.tests : defaultClientSmokeTests();
        const r = await runTests(ts);
        emitEvent({ kind: "test_report", report: r, version: state.version });
      } finally {
        state.busy = false;
        setBusyLabel("");
        updateUiBadges();
      }
    });
    ui.els.bGo.addEventListener("click", () => {
      const v = ui.els.ta.value.trim();
      if (!v) { ui.els.ta.focus(); return; }
      runStudio(v, { multiCursor: ui.els.ckMulti.checked, trustedTests: ui.els.ckTrusted.checked });
    });
    ui.els.ckMulti.addEventListener("change", () => { state.multiCursor = ui.els.ckMulti.checked; });
    ui.els.ckTrusted.addEventListener("change", () => { state.trustedTests = ui.els.ckTrusted.checked; });
    ui.root.querySelectorAll(".qk").forEach((b) => b.addEventListener("click", () => {
      ui.els.ta.value = b.textContent.trim() + "，改完用真实点击测试验证";
      ui.els.ta.focus();
    }));
    ui.els.bCol.addEventListener("click", (e) => {
      e.stopPropagation();
      if (EMBED) { ui.els.wrap.classList.toggle("open"); return; }
      ui.collapsed = !ui.collapsed;
      ui.els.bd.style.display = ui.collapsed ? "none" : "flex";
      ui.els.bCol.textContent = ui.collapsed ? "＋" : "—";
    });
    if (EMBED) {
      wrap.querySelector(".hd").addEventListener("click", () => { ui.els.wrap.classList.toggle("open"); });
    }
    ui.els.bHide.addEventListener("click", (e) => {
      e.stopPropagation();
      if (EMBED) { ui.els.wrap.style.display = "none"; return; }
      ui.els.wrap.style.display = "none";
      ui.els.pill.classList.add("show");
    });
    ui.els.pill.addEventListener("click", () => {
      ui.els.pill.classList.remove("show");
      ui.els.wrap.style.display = "block";
    });

    // 拖动（仅非嵌入态）
    if (!EMBED) {
      const hd = wrap.querySelector(".hd");
      hd.addEventListener("pointerdown", (ev) => {
        if (ev.target.tagName === "BUTTON") return;
        const rect = wrap.getBoundingClientRect();
        const sx = ev.clientX - rect.left, sy = ev.clientY - rect.top;
        wrap.style.left = rect.left + "px";
        wrap.style.top = rect.top + "px";
        wrap.style.right = "auto";
        const mv = (e2) => {
          const nx = Math.max(4, Math.min(window.innerWidth - 120, e2.clientX - sx));
          const ny = Math.max(4, Math.min(window.innerHeight - 60, e2.clientY - sy));
          wrap.style.left = nx + "px";
          wrap.style.top = ny + "px";
        };
        const up = () => {
          document.removeEventListener("pointermove", mv, true);
          document.removeEventListener("pointerup", up, true);
        };
        document.addEventListener("pointermove", mv, true);
        document.addEventListener("pointerup", up, true);
      });
    }
    syncUiOptions();
    updateUiBadges();
    renderChips();
  }

  function setBusyLabel(txt) {
    state.busyLabel = String(txt || "");
    updateUiBadges();
  }

  function syncUiOptions() {
    if (!ui.els.ckMulti) return;
    ui.els.ckMulti.checked = !!state.multiCursor;
    ui.els.ckTrusted.checked = !!state.trustedTests;
  }

  function updateUiBadges() {
    if (!ui.els.v) return;
    ui.els.v.textContent = "v" + state.version;
    ui.els.pv.textContent = "v" + state.version;
    ui.els.dot.classList.toggle("busy", !!(state.busy || state.saving));
    ui.els.st.classList.toggle("busy", !!state.busy);
    if (state.busy) ui.els.st.textContent = state.busyLabel || "工作室执行中…";
    else if (state.picking) ui.els.st.textContent = "🎯 点选模式：点击页面元素（Shift 多选，Esc 退出）";
    else if (state.editMode) ui.els.st.textContent = "✏️ 手改模式：点击文字直接编辑，自动保存";
    else if (state.lastReport && state.lastReport.test_report) ui.els.st.textContent = "v" + state.version + " · " + (state.lastReport.test_report.summary || "就绪") + (state.appliedPatches.length ? " · " + state.appliedPatches.length + " 处未保存" : "");
    else ui.els.st.textContent = "v" + state.version + " · 就绪（点选元素或直接输入修改要求）" + (state.appliedPatches.length ? " · " + state.appliedPatches.length + " 处未保存" : "");
    ui.els.bPick.classList.toggle("on", state.picking);
    ui.els.bEdit.classList.toggle("on", state.editMode);
    ui.els.bEdit.textContent = state.editMode ? "退出改字" : "✏️ 改字";
    ui.els.bGo.disabled = !!state.busy;
    ui.els.bRunTest.disabled = !!state.busy;
  }

  function renderChips() {
    if (!ui.els.chips) return;
    ui.els.chips.innerHTML = "";
    state.selections.forEach((it, idx) => {
      const c = document.createElement("div");
      c.className = "chip";
      const s = document.createElement("span");
      s.className = "nm";
      s.textContent = (it.tag || "") + ": " + (it.text || it.selector).slice(0, 16);
      s.title = it.selector;
      s.addEventListener("click", () => {
        const el = resolveTarget(it.selector);
        if (el) moveCursorToEl("__pick__", el, "选中目标", "#0ea5e9");
      });
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = "×";
      b.addEventListener("click", () => { state.selections.splice(idx, 1); renderChips(); });
      c.append(s, b);
      ui.els.chips.appendChild(c);
    });
  }

  function appendUiLog(text, color) {
    if (!ui.els.log) return;
    ui.els.log.classList.add("show");
    const d = document.createElement("div");
    d.style.color = color || "#e2e8f0";
    d.textContent = String(text || "").slice(0, 240);
    ui.els.log.appendChild(d);
    while (ui.els.log.children.length > 80) ui.els.log.removeChild(ui.els.log.firstChild);
    ui.els.log.scrollTop = ui.els.log.scrollHeight;
  }

  function renderReportSummary(rp, finalRep) {
    if (!ui.els.rep || !rp) return;
    ui.els.rep.classList.add("show");
    ui.els.rep.innerHTML = "";
    const sum = document.createElement("div");
    sum.className = "sum";
    sum.style.color = rp.all_pass ? "#059669" : (rp.running ? "#2563eb" : "#d97706");
    sum.textContent = (rp.running ? "测试中：" : "测试报告：") + (rp.summary || (rp.passed + "/" + rp.total)) + (finalRep && finalRep.version ? " · v" + finalRep.version : "");
    ui.els.rep.appendChild(sum);
    (rp.tests || []).forEach((t) => {
      const row = document.createElement("div");
      row.className = "ti";
      const l1 = document.createElement("div");
      l1.style.color = t.pass ? "#065f46" : "#b91c1c";
      l1.textContent = (t.pass ? "✓ " : "✗ ") + t.name + " [" + (t.backend || "dom") + (t.is_trusted ? "·可信" : "") + "]";
      row.appendChild(l1);
      if (!t.pass && t.reason) {
        const l2 = document.createElement("div");
        l2.className = "r";
        l2.textContent = t.reason;
        row.appendChild(l2);
      }
      ui.els.rep.appendChild(row);
    });
  }

  async function toggleVersionPanel(forceShow) {
    const v = ui.els.vers;
    if (!v) return;
    const show = forceShow != null ? forceShow : !v.classList.contains("show");
    v.classList.toggle("show", show);
    if (!show) return;
    v.innerHTML = "<div style='padding:8px;color:#64748b'>加载历史版本…</div>";
    const res = await apiGet("/api/ext/artifact/versions?id=" + state.id, 15000);
    if (!v.classList.contains("show")) return;
    v.innerHTML = "";
    if (!res || !res.ok || !Array.isArray(res.versions)) {
      v.textContent = "无法加载版本列表";
      return;
    }
    const head = document.createElement("div");
    head.style.cssText = "font-weight:700;padding:2px 4px 8px;color:#0f172a;";
    head.textContent = "版本历史（当前 v" + res.current + "，共 " + res.versions.length + " 个版本）";
    v.appendChild(head);
    const list = res.versions.slice().reverse();
    list.forEach((it) => {
      const row = document.createElement("div");
      row.className = "vi";
      const info = document.createElement("div");
      info.style.cssText = "flex:1;min-width:0";
      const t1 = document.createElement("div");
      t1.style.cssText = "font-weight:600;color:#1e293b";
      t1.textContent = "v" + it.version + (Number(it.version) === Number(res.current) ? "（当前）" : "") + " · " + (it.bytes ? (it.bytes / 1024).toFixed(1) + "KB" : "");
      const t2 = document.createElement("div");
      t2.style.cssText = "color:#64748b;white-space:nowrap;overflow:hidden;text-overflow:ellipsis";
      t2.textContent = String(it.note || "");
      t2.title = String(it.note || "");
      info.append(t1, t2);
      row.appendChild(info);
      if (Number(it.version) !== Number(res.current)) {
        const b = document.createElement("button");
        b.className = "b";
        b.textContent = "回退";
        b.addEventListener("click", async () => {
          b.disabled = true;
          b.textContent = "回退中…";
          const rr = await rollbackTo(it.version);
          if (rr && rr.ok) { try { location.reload(); } catch (_) {} }
          else { b.textContent = "失败"; setTimeout(() => { b.disabled = false; b.textContent = "回退"; }, 1500); }
        });
        row.appendChild(b);
      }
      v.appendChild(row);
    });
  }

  async function rollbackTo(targetVersion) {
    const res = await apiPost("/api/ext/artifact/rollback", {
      id: state.id,
      target_version: Number(targetVersion),
      base_version: state.version,
    }, 30000);
    if (res && res.ok) {
      logLine("已回退到 v" + targetVersion + "（生成新版本 v" + res.version + "）", "#059669", "rollback");
      emitEvent({ kind: "rollback", from_version: state.version, to_version: targetVersion, version: res.version });
      return { ok: true, version: res.version };
    }
    const err = (res && res.error) || "rollback_failed";
    logLine("回退失败：" + err, "#dc2626", "error");
    return { ok: false, error: err };
  }

  async function publishBranch() {
    // 分屏采用：将当前方案基于 canonical + patches 生成最终 HTML 并作为最新版本发布（不校验 base_version）
    if (state.saving) return { ok: false, error: "saving" };
    const rendered = renderCanonical(state.appliedPatches);
    const note = "采用分屏方案 " + BRANCH + ((state.lastPlan && state.lastPlan.summary) ? "：" + state.lastPlan.summary : "");
    const res = await apiPost("/api/ext/artifact/update", {
      id: state.id,
      html_content: rendered.html,
      note: note.slice(0, 180),
      studio_report: state.lastReport ? {
        summary: state.lastReport.summary || "",
        mode: "lab_branch_" + BRANCH,
        branch: BRANCH,
        rounds: state.lastReport.rounds || 1,
        test_report: state.lastReport.test_report || null,
      } : null,
    }, 45000);
    if (res && res.ok) {
      state.canonicalHtml = rendered.html;
      state.appliedPatches = [];
      state.version = Number(res.version || state.version);
      updateUiBadges();
      emitEvent({ kind: "published", branch: BRANCH, version: state.version, url: res.url || ("/api/ext/artifact?id=" + state.id) });
      return { ok: true, version: state.version, id: state.id, url: res.url || ("/api/ext/artifact?id=" + state.id), title: state.title };
    }
    return { ok: false, error: (res && res.error) || "publish_failed" };
  }

  // ---------------------------------------------------------------- 分屏预规划/按方案执行（Mode B）
  async function planOnly(instruction, opts = {}) {
    instruction = String(instruction || "").trim() || "优化页面视觉与交互并测试";
    const multi = opts.multiCursor != null ? !!opts.multiCursor : true;
    const planBody = {
      artifact_id: state.id,
      instruction,
      mode: multi ? "multi" : "solo",
      branch_hint: String(opts.branchHint || ""),
      selections: state.selections.slice(0, 8),
      manual_edits: buildManualSummary(),
      dom_map: collectDomMap(),
      css_info: collectCssInfo(),
      test_feedback: "",
      round: 1,
      max_rounds: 2,
    };
    const pRes = await apiPost("/api/ext/artifact/studio/plan", planBody, 205000);
    if (!pRes || !pRes.ok) return { ok: false, error: (pRes && pRes.error) || "plan_failed", detail: (pRes && pRes.detail) || "" };
    const plan = pRes.plan && typeof pRes.plan === "object" ? pRes.plan : pRes;
    return { ok: true, plan: { summary: plan.summary, roles: plan.roles, tests: plan.tests, dropped: plan.dropped || [] }, ms: plan.ms || 0 };
  }

  async function execPlan(instruction, plan, opts = {}) {
    if (state.busy) return { ok: false, error: "busy" };
    state.busy = true;
    updateUiBadges();
    let lastTestReport = null;
    let finalRep = null;
    try {
      state.lastPlan = plan;
      state.multiCursor = true;
      syncUiOptions();
      const roles = (plan && plan.roles && plan.roles.length) ? plan.roles : [{ id: "main", name: "方案" + BRANCH, tasks: (plan && plan.tasks) || [] }];
      logLine("🚀 开始开演：" + String(plan && plan.summary || instruction).slice(0, 60), "#1d4ed8", "plan");
      emitEvent({ kind: "plan", summary: plan && plan.summary, roles: roles.map((r) => ({ id: r.id, name: r.name, taskCount: (r.tasks || []).length })), round: 1 });
      const editResults = await executeRoles(roles);
      const failedEdits = editResults.reduce((a, r) => a + (r.steps || []).filter((s) => !s.ok).length, 0);
      emitEvent({ kind: "phase", phase: "testing", round: 1 });
      lastTestReport = await runTests((plan && plan.tests) || []);
      const passNow = lastTestReport.all_pass && failedEdits === 0;
      // Mode B 各方案只在各自分栏内存中完成预览与测试，不写服务端；点「采用此方案」时才通过 publishBranch 发布
      const repForSave = { summary: String((plan && plan.summary) || instruction).slice(0, 100), mode: "branch_" + BRANCH, branch: BRANCH, rounds: 1, test_report: lastTestReport };
      finalRep = {
        ok: passNow || lastTestReport.total === 0,
        all_pass: passNow,
        summary: repForSave.summary,
        rounds: 1,
        version: state.version,
        branch: BRANCH,
        saved: false,
        previewOnly: true,
        edit_failed: failedEdits,
        test_report: lastTestReport,
      };
      state.lastReport = finalRep;
      renderReportSummary(lastTestReport, finalRep);
      emitEvent({ kind: "done", ok: finalRep.ok, all_pass: finalRep.all_pass, version: state.version, rounds: 1, report: finalRep });
      return finalRep;
    } catch (e) {
      finalRep = { ok: false, error: String((e && e.message) || e).slice(0, 200), version: state.version };
      state.lastReport = finalRep;
      emitEvent({ kind: "done", ok: false, error: finalRep.error, version: state.version, report: finalRep });
      return finalRep;
    } finally {
      state.busy = false;
      setBusyLabel("");
      updateUiBadges();
    }
  }

  // ---------------------------------------------------------------- 命令分发（三路统一）
  async function handleCommand(c) {
    if (!c || typeof c !== "object") return { ok: false, error: "bad_command" };
    const cmd = String(c.cmd || c.action || "").toLowerCase();
    switch (cmd) {
      case "ping":
        return { ok: true, ready: true, id: state.id, branch: state.branch, version: state.version, canonicalReady: !!state.canonicalHtml, busy: state.busy, picking: state.picking, editMode: state.editMode, url: location.href, title: document.title, frame: IS_TOP ? "top" : "iframe" };
      case "pick": return { ok: startPicker() };
      case "cancelpick": stopPicker(); return { ok: true };
      case "clearselection": state.selections = []; renderChips(); return { ok: true };
      case "setselectionlist": state.selections = (Array.isArray(c.selections) ? c.selections : []).slice(0, 8); renderChips(); return { ok: true, selections: state.selections };
      case "removeselection":
        state.selections = state.selections.filter((s) => s.selector !== c.selector);
        renderChips();
        return { ok: true, selections: state.selections };
      case "manualedit": return { ok: c.on === false ? (stopManualEditFull(), true) : startManualEdit() };
      case "togglemanualedit": return { ok: state.editMode ? (stopManualEditFull(), true) : startManualEdit() };
      case "setoptions":
        if (c.multiCursor != null) state.multiCursor = !!c.multiCursor;
        if (c.trustedTests != null) state.trustedTests = !!c.trustedTests;
        syncUiOptions();
        return { ok: true, multiCursor: state.multiCursor, trustedTests: state.trustedTests };
      case "run":
      case "edit": {
        const ins = String(c.instruction || c.prompt || c.text || "").trim();
        if (!ins) return { ok: false, error: "instruction 为空" };
        if (SRCDOC_EMBED && c._delegated !== true && BRANCH === "main") {
          const pl = { cmd: "run", instruction: ins, multiCursor: c.multiCursor, trustedTests: c.trustedTests, branchHint: c.branchHint, maxRounds: c.maxRounds, saveOnFail: c.saveOnFail, testFeedback: c.testFeedback, wait: c.wait !== false, _delegated: true };
          const r = await swBridgeSend({ type: "studioRunOnTab", artifactId: state.id, payload: pl }, 465000);
          return (r && typeof r === "object") ? r : { ok: false, error: "delegate_failed" };
        }
        const pOpts = { multiCursor: c.multiCursor, trustedTests: c.trustedTests, branchHint: c.branchHint, maxRounds: c.maxRounds, saveOnFail: c.saveOnFail, testFeedback: c.testFeedback };
        if (c.wait === true) return await runStudio(ins, pOpts);
        if (state.busy) return { ok: false, error: "busy" };
        runStudio(ins, pOpts).catch(() => {});
        return { ok: true, started: true };
      }
      case "runtests": {
        if (SRCDOC_EMBED && c._delegated !== true && BRANCH === "main" && c.tests === undefined) {
          const r = await swBridgeSend({ type: "studioRunOnTab", artifactId: state.id, payload: { cmd: "runTests", wait: true, _delegated: true } }, 120000);
          return (r && typeof r === "object") ? r : { ok: false, error: "delegate_failed" };
        }
        if (c.wait === false) { runTests(c.tests).catch(() => {}); return { ok: true, started: true }; }
        if (state.busy && c.allowWhenBusy !== true) return { ok: false, error: "busy" };
        return { ok: true, report: await runTests(c.tests) };
      }
      case "save": return await saveNow(c.note || "工作室保存");
      case "publishbranch": return await publishBranch();
      case "studioplanonly": return await planOnly(c.instruction || c.prompt, { multiCursor: c.multiCursor !== false, branchHint: c.branchHint });
      case "execplan": return await execPlan(c.instruction || c.prompt, c.plan || {}, { branchHint: c.branchHint });
      case "versions": return await apiGet("/api/ext/artifact/versions?id=" + state.id, 15000);
      case "rollback": return await rollbackTo(c.version || c.target_version);
      case "reload":
        if (state.appliedPatches.length) { await handoffReload("manual_reload"); return { ok: true, reloading: "handoff" }; }
        try { await chrome.storage.local.remove(HANDOFF_KEY); } catch (_) {}
        setTimeout(() => { try { location.reload(); } catch (_) {} }, 50);
        return { ok: true, reloading: true };
      case "showversions": toggleVersionPanel(true); return { ok: true };
      case "getstate":
        return {
          ok: true, id: state.id, branch: state.branch, version: state.version,
          canonicalLen: state.canonicalHtml.length, appliedCount: state.appliedPatches.length,
          selections: state.selections, manualEdits: state.manualEdits.slice(-20),
          lastReport: state.lastReport ? { ok: state.lastReport.ok, all_pass: state.lastReport.all_pass, summary: state.lastReport.summary, version: state.lastReport.version, test_summary: state.lastReport.test_report && state.lastReport.test_report.summary } : null,
          picking: state.picking, editMode: state.editMode, busy: state.busy, domMapCount: 0,
        };
      default:
        return { ok: false, error: "unknown cmd: " + cmd };
    }
  }

  function emitEvent(ev) {
    const full = Object.assign({ id: state.id, branch: state.branch, version: state.version, ts: Date.now() }, ev || {});
    try {
      if (window.parent && window.parent !== window) window.parent.postMessage({ ns: "yh-studio", type: "event", event: full }, "*");
    } catch (_) {}
    try {
      if (HAS_RT) chrome.runtime.sendMessage({ type: "studioEvent", event: full }, () => { void (chrome.runtime && chrome.runtime.lastError); });
    } catch (_) {}
  }

  if (HAS_RT && chrome.runtime.onMessage) chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (!msg || msg.type !== "studioCommand") return false;
    if (msg.targetId && String(msg.targetId) !== state.id) return false;
    if (msg.targetBranch != null && msg.targetBranch !== "" && String(msg.targetBranch) !== "*" && String(msg.targetBranch) !== String(state.branch)) return false;
    handleCommand(msg).then((r) => sendResponse(r), (e) => sendResponse({ ok: false, error: String((e && e.message) || e) }));
    return true;
  });

  window.addEventListener("message", (ev) => {
    const d = ev.data;
    if (!d || typeof d !== "object" || d.ns !== "yh-studio" || d.type !== "cmd") return;
    if (ev.source !== window.parent && ev.source !== window) return;
    handleCommand(d).then((res) => {
      try {
        (ev.source || window).postMessage({ ns: "yh-studio", type: "resp", reqId: d.reqId, id: state.id, branch: state.branch, result: res }, "*");
      } catch (_) {}
    }, (e) => {
      try { (ev.source || window).postMessage({ ns: "yh-studio", type: "resp", reqId: d.reqId, result: { ok: false, error: String((e && e.message) || e) } }, "*"); } catch (_) {}
    });
  });

  // ---------------------------------------------------------------- 外部版本自动刷新（模型 create_artifact(artifact_id) 更新时）
  let lastSeenRemoteV = 0;
  let reloadTimer = null;
  function applyFullHtmlInMemory(rawHtml) {
    const doc = new DOMParser().parseFromString(String(rawHtml || ""), "text/html");
    const baseEl = doc.querySelector("base");
    if (!baseEl) {
      const b = doc.createElement("base");
      b.href = location.origin + "/";
      doc.head.insertBefore(b, doc.head.firstChild);
    }
    const inlineScripts = [];
    const extScripts = [];
    Array.from(doc.querySelectorAll("script")).forEach((s) => {
      if ((s.getAttribute("src") || "").includes("artifact_studio_page.js")) { s.remove(); return; }
      if (s.type && !/^(text\/javascript|application\/javascript|module)?$/i.test(s.type)) return;
      const src = s.getAttribute("src");
      if (src) extScripts.push({ src, type: s.type || "" });
      else if (s.textContent && s.textContent.trim()) inlineScripts.push(s.textContent);
      s.remove();
    });
    document.title = doc.title || document.title;
    document.head.replaceChildren(...Array.from(doc.head.childNodes).map((n) => document.importNode(n, true)));
    document.body.replaceChildren(...Array.from(doc.body.childNodes).map((n) => document.importNode(n, true)));
    for (const sc of extScripts) {
      try {
        const elS = document.createElement("script");
        elS.setAttribute("data-yh-ext-script", "1");
        if (sc.type) elS.type = sc.type;
        elS.src = sc.src;
        document.body.appendChild(elS);
      } catch (_) {}
    }
    for (const code of inlineScripts) {
      runInMain("try {\n" + code + "\n} catch (e) { console.error(e); }", { timeoutMs: 10000 });
    }
    installMainRecorder();
  }

  async function pollRemoteVersion() {
    if (BRANCH !== "main" || state.busy || state.saving || state.picking || state.editMode) return;
    if (Date.now() - lastPollAt < 2200) return;
    lastPollAt = Date.now();
    try {
      const m = await apiGet("/api/ext/artifact/meta?id=" + state.id, 10000);
      if (!m || !m.ok || !m.version) return;
      const rv = Number(m.version);
      if (rv > state.version) {
        // 防抖 900ms 合并连续升级
        clearTimeout(reloadTimer);
        reloadTimer = setTimeout(async () => {
          if (state.busy || state.picking || state.editMode || state.saving) return;
          emitEvent({ kind: "external_update", from_version: state.version, to_version: rv });
          if (SRCDOC_EMBED) { state.version = rv; updateUiBadges(); return; }
          state.appliedPatches = [];
          try { await chrome.storage.local.remove(HANDOFF_KEY); } catch (_) {}
          // 保存滚动位置以便重载后恢复
          try {
            await chrome.storage.local.set({ [HANDOFF_KEY + ":pos"]: { ts: Date.now(), snap: snapshotFormState() } });
          } catch (_) {}
          setTimeout(() => { try { location.reload(); } catch (_) {} }, 120);
        }, 900);
      } else if (rv < state.version) {
        // 别人或自己刚保存但本地轮询先看到旧值时忽略
      }
    } catch (_) {}
  }
  let lastPollAt = 0;

  // ---------------------------------------------------------------- 初始化
  async function init() {
    buildUi();
    ensureCursorLayer();
    installMainRecorder();
    setBusyLabel("正在加载网页源码…");

    // 先恢复可能的滚动/输入快照
    let posSnap = null;
    try {
      const pr = await chrome.storage.local.get(HANDOFF_KEY + ":pos");
      const item = pr && pr[HANDOFF_KEY + ":pos"];
      if (item && Date.now() - item.ts < 60000) {
        posSnap = item.snap;
        await chrome.storage.local.remove(HANDOFF_KEY + ":pos");
      }
    } catch (_) {}

    const m = await apiGet("/api/ext/artifact/meta?id=" + state.id, 15000);
    if (m && m.ok) {
      state.version = Number(m.version || 1);
      state.title = m.title || document.title;
    }
    state.canonicalHtml = await fetchRawHtml();

    // 恢复未完成的 handoff patches（例如 full_html 前的未保存改动或重载前暂存）
    try {
      const hr = await chrome.storage.local.get(HANDOFF_KEY);
      const h = hr && hr[HANDOFF_KEY];
      if (h && Date.now() - h.ts < 90000) {
        await chrome.storage.local.remove(HANDOFF_KEY);
        if (Array.isArray(h.patches) && h.patches.length && h.baseVersion === state.version) {
          for (const p of h.patches) {
            if (p && p.type && p.type !== "full_html") applyDomPatchToDoc(document, p);
          }
          state.appliedPatches = h.patches.filter((p) => p && p.type !== "full_html");
          if (state.appliedPatches.length) logLine("已恢复重载前的 " + state.appliedPatches.length + " 处未保存修改", "#d97706", "restore");
        }
        if (h.snap) restoreFormState(h.snap);
      } else if (h) {
        await chrome.storage.local.remove(HANDOFF_KEY);
      }
    } catch (_) {}
    if (posSnap) restoreFormState(posSnap);

    if (!state.busy) setBusyLabel("");
    updateUiBadges();
    lastSeenRemoteV = state.version;
    setInterval(pollRemoteVersion, 2500);

    window.__yhStudioCtl = { handleCommand, state, saveNow, runTests, runStudio };
    window.__yhStudioReady = true;
    emitEvent({ kind: "ready", version: state.version, branch: state.branch, frame: IS_TOP ? "top" : "iframe" });
  }

  init().catch((e) => {
    state.busy = false;
    setBusyLabel("工作室初始化失败：" + String((e && e.message) || e).slice(0, 80));
    try { logLine("初始化失败：" + String((e && e.message) || e), "#dc2626", "error"); } catch (_) {}
  });
})();
