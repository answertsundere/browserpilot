// Component Flywheel (client side, MV3 Service Worker global ComponentFlywheel)
// - Mines UI component structural fingerprints & stuck symptoms (never input values/cookies/HTML)
// - Uploads sanitized reports to the center component hub, pulls signed versioned recipes
// - Runs cross-machine dry-run verification probes so recipes are proven on distinct computers
// - Applies verified active recipes to heal a stuck action, with strict budgets & domain gates.
"use strict";

var ComponentFlywheel = (function () {
  const _inFlightProbes = new Set();
  const _reportDedup = new Map(); // sig_kind -> ts
  let _pullPromise = null;
  let _lastPullInfo = { ts: 0, recipes: 0, probes: 0, error: "" };

  // ---- Pure JS SHA-256 (sync, hex) so client sha256 matches Python hashlib on dsl_json ----
  function sha256Hex(str) {
    const bytes = new TextEncoder().encode(String(str));
    const K = [
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
      0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
      0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
      0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
      0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
      0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
    ];
    const H0 = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
    const l = bytes.length;
    const totalLen = ((l + 9 + 63) >> 6) << 6;
    const msg = new Uint8Array(totalLen);
    msg.set(bytes);
    msg[l] = 0x80;
    const dv = new DataView(msg.buffer);
    dv.setUint32(totalLen - 8, Math.floor((l * 8) / 4294967296), false);
    dv.setUint32(totalLen - 4, (l * 8) >>> 0, false);
    const w = new Uint32Array(64);
    let h0 = H0[0], h1 = H0[1], h2 = H0[2], h3 = H0[3], h4 = H0[4], h5 = H0[5], h6 = H0[6], h7 = H0[7];
    const rr = (x, n) => (x >>> n) | (x << (32 - n));
    for (let off = 0; off < totalLen; off += 64) {
      for (let i = 0; i < 16; i++) w[i] = dv.getUint32(off + i * 4, false);
      for (let i = 16; i < 64; i++) {
        const s0 = rr(w[i - 15], 7) ^ rr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
        const s1 = rr(w[i - 2], 17) ^ rr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
      }
      let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
      for (let i = 0; i < 64; i++) {
        const S1 = rr(e, 6) ^ rr(e, 11) ^ rr(e, 25);
        const ch = (e & f) ^ (~e & g);
        const t1 = (h + S1 + ch + K[i] + w[i]) >>> 0;
        const S0 = rr(a, 2) ^ rr(a, 13) ^ rr(a, 22);
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const t2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
      h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
    }
    return [h0, h1, h2, h3, h4, h5, h6, h7].map(x => x.toString(16).padStart(8, "0")).join("");
  }

  function _rc() { return (typeof self !== "undefined" && self.__RUNTIME_CFG) || {}; }

  async function getPolicy() {
    const rc = _rc();
    const defEnabled = rc.flywheelEnabled !== undefined ? !!rc.flywheelEnabled : false;
    const defProbe = rc.flywheelAutoProbe !== undefined ? !!rc.flywheelAutoProbe : false;
    const s = await chrome.storage.local.get({
      flywheelEnabled: defEnabled,
      flywheelAutoProbe: defProbe,
      flywheelDomains: "",
      flywheelNodeLabel: "",
      flywheelSecret: ""
    });
    let doms = s.flywheelDomains || "";
    if (typeof doms === "string") doms = doms.split(/[,\n\s]+/).map(x => x.trim()).filter(Boolean);
    if (!Array.isArray(doms)) doms = [];
    doms = doms.map(d => d.toLowerCase().replace(/^https?:\/\//, "").split("/")[0].replace(/^\*\./, ""));
    return {
      enabled: !!s.flywheelEnabled,
      autoProbe: !!s.flywheelAutoProbe,
      domains: doms,
      nodeLabel: String(s.flywheelNodeLabel || "").slice(0, 40),
      secret: String(s.flywheelSecret || "")
    };
  }

  let _nodeIdPromise = null;
  async function getNodeId() {
    const s = await chrome.storage.local.get({ flywheelNodeId: "" });
    if (s.flywheelNodeId) return String(s.flywheelNodeId);
    if (!_nodeIdPromise) {
      _nodeIdPromise = (async () => {
        const id = "node-" + Math.random().toString(16).slice(2, 10);
        await chrome.storage.local.set({ flywheelNodeId: id });
        return id;
      })().finally(() => { _nodeIdPromise = null; });
    }
    return _nodeIdPromise;
  }

  function _hostOf(u) {
    try { return new URL(u).hostname.toLowerCase(); } catch (_) { return ""; }
  }

  function _sitePatternOf(host) {
    const h = String(host || "").toLowerCase();
    if (/^\d+\.\d+\.\d+\.\d+$/.test(h) || h === "localhost" || h.indexOf(":") >= 0) return h;
    const parts = h.split(".");
    if (parts.length >= 2) return "*." + parts.slice(-2).join(".");
    return h;
  }

  async function _isStealth(u) {
    try {
      if (typeof isStealthUrl === "function" && await isStealthUrl(u)) return true;
    } catch (_) {}
    const h = _hostOf(u);
    const rcDoms = (_rc().stealthDomains || []);
    for (const d of rcDoms) {
      const dd = String(d || "").toLowerCase().replace(/^\*\./, "");
      if (dd && (h === dd || h.endsWith("." + dd))) return true;
    }
    return false;
  }

  async function _domainAllowed(u) {
    if (!u || !/^https?:\/\//i.test(u)) return false;
    if (await _isStealth(u)) return false;
    const pol = await getPolicy();
    if (!pol.enabled) return false;
    if (!pol.domains.length) return true;
    const h = _hostOf(u);
    return pol.domains.some(d => h === d || h.endsWith("." + d));
  }

  // =========================================================================
  // Injected page functions (self-contained, NO external closure references!)
  // =========================================================================
  async function _inPageMine(maxItems) {
    const LIMIT = Math.max(10, Math.min(150, Number(maxItems) || 80));
    function isVis(el) {
      if (!el || !el.getBoundingClientRect) return false;
      const r = el.getBoundingClientRect();
      if (r.width < 4 || r.height < 4) return false;
      try {
        const s = getComputedStyle(el);
        return s.display !== "none" && s.visibility !== "hidden" && s.opacity !== "0";
      } catch (_) { return true; }
    }
    function ownFx(el) {
      try {
        const id = el.id || "";
        if (id.indexOf("__yh") === 0) return true;
        if (el.closest && el.closest("#__yhMarks,#__yhPick,[id^='__yh-'],#__yh-agent-takeover__")) return true;
      } catch (_) {}
      return false;
    }
    function safeClasses(el) {
      const out = [];
      try {
        for (const c of Array.from(el.classList || [])) {
          if (!c || c.length < 2 || c.length > 34) continue;
          if (/^\d/.test(c)) continue;
          if (/^[a-z]+-[0-9a-f]{6,}$/i.test(c)) continue; // css-module hashes
          if (/^css-[a-z0-9]+$/i.test(c)) continue;
          if (!/^[A-Za-z][A-Za-z0-9_-]*$/.test(c)) continue;
          out.push(c);
          if (out.length >= 4) break;
        }
      } catch (_) {}
      return out;
    }
    function shortSel(el) {
      const tag = el.tagName.toLowerCase();
      const id = el.id || "";
      if (/^[A-Za-z][A-Za-z0-9_-]{1,40}$/.test(id) && !/^[a-z]{1,3}[0-9a-z]{8,}$/i.test(id)) {
        return tag + "#" + id;
      }
      const cls = safeClasses(el);
      if (cls.length) return tag + "." + cls[0];
      return tag;
    }
    function shortCover(el) {
      const tag = el.tagName ? el.tagName.toLowerCase() : "div";
      const cls = safeClasses(el).slice(0, 2).map(c => "." + c).join("");
      return (tag + cls).slice(0, 60);
    }
    function roleOf(el) {
      const r = el.getAttribute("role");
      if (r) return r;
      const tag = el.tagName.toLowerCase();
      if (tag === "button") return "button";
      if (tag === "select") return "combobox";
      if (tag === "input" || tag === "textarea") {
        const t = (el.getAttribute("type") || "text").toLowerCase();
        if (t === "checkbox" || t === "radio") return t;
        if (el.getAttribute("aria-haspopup")) return "combobox";
        return "textbox";
      }
      if (tag === "a") return "link";
      return "";
    }
    function familyOf(el, role) {
      const cls = (typeof el.className === "string" ? el.className : "").toLowerCase();
      const ah = (el.getAttribute("aria-haspopup") || "").toLowerCase();
      if (/cascader/.test(cls) || ah === "tree") return "cascader";
      if (/\bant-select\b|\bel-select\b|\bsemi-select\b|\barco-select\b/.test(cls)) return "select-dropdown";
      if (role === "combobox") return "combobox";
      if (ah === "listbox" || ah === "menu") return "select-dropdown";
      if (role === "dialog" || /\bmodal\b|\bdialog\b/.test(cls)) return "modal-dialog";
      if (role === "tablist" || role === "tab") return "tab-bar";
      if (el.tagName.toLowerCase() === "select") return "select-native";
      if (el.tagName.toLowerCase() === "input" || el.tagName.toLowerCase() === "textarea") {
        const t = (el.getAttribute("type") || "text").toLowerCase();
        const ph = (el.getAttribute("placeholder") || "").toLowerCase();
        if (t === "search" || /search|搜索|关键字|keyword/.test(ph) || /search/.test(cls)) return "search-input";
        return "text-input";
      }
      if (role === "button") return "button";
      return "other";
    }
    function labelSafe(el) {
      const s = el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.getAttribute("title") || el.innerText || "";
      return String(s || "").replace(/\s+/g, " ").replace(/\d{4,}/g, "#").trim().slice(0, 28);
    }
    function coverAt(el) {
      try {
        const r = el.getBoundingClientRect();
        const vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
        const cx = Math.max(0, Math.min(vw - 1, r.left + r.width / 2));
        const cy = Math.max(0, Math.min(vh - 1, r.top + r.height / 2));
        const top = document.elementFromPoint(cx, cy);
        if (!top || el === top || el.contains(top)) return null;
        if (el.contains(top) || (top.contains && top.contains(el) && top === document.body)) return null;
        // Ignore tooltip ghost wrappers if they are just pointer-events:none (already excluded by elementFromPoint)
        let cur = top;
        for (let i = 0; i < 4 && cur && cur !== document.body; i++) {
          const cl = typeof cur.className === "string" ? cur.className.toLowerCase() : "";
          const rl = cur.getAttribute && cur.getAttribute("role");
          if (rl === "dialog" || /modal|overlay|mask|dialog|drawer|popover|popup|guide|intro|tour|backdrop/.test(cl)) {
            return cur;
          }
          cur = cur.parentElement;
        }
        return top;
      } catch (_) { return null; }
    }
    function hasVisiblePopup() {
      const sels = [
        "[role='listbox']", "[role='menu']", ".ant-select-dropdown", ".el-select-dropdown",
        ".el-cascader__dropdown", ".ant-cascader-dropdown", ".ant-picker-dropdown"
      ];
      for (const s of sels) {
        try {
          for (const el of Array.from(document.querySelectorAll(s)).slice(0, 12)) {
            if (!isVis(el)) continue;
            const cs = getComputedStyle(el);
            if (cs.visibility === "hidden" || /display:\s*none/.test(el.getAttribute("style") || "")) continue;
            if (el.getBoundingClientRect().width > 30) return true;
          }
        } catch (_) {}
      }
      return false;
    }

    const SEL = [
      ".ant-select", ".el-select", ".el-cascader", ".semi-select", ".arco-select",
      "[role='combobox']", "[role='listbox']", "[aria-haspopup='listbox']", "[aria-haspopup='combobox']",
      "input[type='search']", "input[placeholder]", "textarea[placeholder]",
      "[role='tablist']", "[role='dialog']", "button"
    ].join(",");
    let nodes = [];
    try { nodes = Array.from(document.querySelectorAll(SEL)).slice(0, 1200); } catch (_) {}

    const out = [], seen = new Set();
    for (const el of nodes) {
      if (out.length >= LIMIT) break;
      if (seen.has(el) || ownFx(el)) continue;
      seen.add(el);
      const tag = el.tagName.toLowerCase();
      const itype = (el.getAttribute("type") || "").toLowerCase();
      if (itype === "password" || itype === "file" || itype === "hidden") continue;
      if (!isVis(el)) continue;
      // Avoid picking tiny inner spans/buttons inside already captured dropdown roots
      let dupParent = false;
      for (const prev of out) {
        if (prev._el && prev._el.contains(el) && prev.family !== "button") { dupParent = true; break; }
      }
      if (dupParent) continue;

      const role = roleOf(el);
      const family = familyOf(el, role);
      const dis = !!(el.disabled || el.getAttribute("aria-disabled") === "true" || /disabled/.test(typeof el.className === "string" ? el.className : ""));
      const ah = (el.getAttribute("aria-haspopup") || "").toLowerCase();
      const hasPopup = !!(ah && ah !== "false") || family === "select-dropdown" || family === "combobox" || family === "cascader";
      const expanded = el.getAttribute("aria-expanded");
      let status = "ready", coveredBy = "";
      if (dis) status = "disabled";
      else {
        const cov = coverAt(el);
        if (cov) { status = "covered"; coveredBy = shortCover(cov); }
        else if (hasPopup && expanded === "true" && !hasVisiblePopup()) status = "popup_not_open";
      }
      out.push({
        _el: el, family, tag, role, itype,
        normClasses: safeClasses(el).map(x => x.toLowerCase()),
        selectorHint: shortSel(el),
        label: labelSafe(el),
        hasPopup, probeStatus: status, coveredBy
      });
    }
    for (const x of out) delete x._el;

    // Summarize blocking overlays & safe close buttons count
    let blockingOverlays = 0, closeButtons = 0;
    try {
      const ovSels = "[role='dialog'], .ant-modal-wrap, .el-overlay, .el-dialog__wrapper, [class*='modal-mask'], [class*='modal-backdrop']";
      for (const o of Array.from(document.querySelectorAll(ovSels)).slice(0, 20)) {
        if (isVis(o)) blockingOverlays++;
      }
      const closeSels = [".ant-modal-close", ".el-dialog__close", ".el-drawer__close-btn", "button[aria-label='Close']", "[role='dialog'] button[class*='close' i]"];
      const cset = new Set();
      for (const s of closeSels) {
        for (const b of Array.from(document.querySelectorAll(s)).slice(0, 10)) if (isVis(b)) cset.add(b);
      }
      closeButtons = cset.size;
    } catch (_) {}

    return { ok: true, components: out, stats: { scanned: nodes.length, reported: out.length, blockingOverlays, closeButtons, popupOpen: hasVisiblePopup() } };
  }

  async function _inPageInspectTarget(params) {
    const p = params || {};
    function isVis(el) {
      try {
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return false;
        const s = getComputedStyle(el);
        return s.display !== "none" && s.visibility !== "hidden";
      } catch (_) { return false; }
    }
    function safeClasses(el) {
      const out = [];
      try {
        for (const c of Array.from(el.classList || [])) {
          if (!c || c.length < 2 || c.length > 34 || /^\d/.test(c)) continue;
          if (/^css-[a-z0-9]+$/i.test(c) || !/^[A-Za-z][A-Za-z0-9_-]*$/.test(c)) continue;
          out.push(c.toLowerCase());
          if (out.length >= 4) break;
        }
      } catch (_) {}
      return out;
    }
    function familyOf(el) {
      const cls = (typeof el.className === "string" ? el.className : "").toLowerCase();
      const ah = (el.getAttribute("aria-haspopup") || "").toLowerCase();
      const role = el.getAttribute("role") || "";
      if (/cascader/.test(cls)) return "cascader";
      if (/\bant-select\b|\bel-select\b|\bsemi-select\b|\barco-select\b/.test(cls) || ah === "listbox") return "select-dropdown";
      if (role === "combobox") return "combobox";
      if (el.tagName.toLowerCase() === "input" || el.tagName.toLowerCase() === "textarea") {
        const t = (el.getAttribute("type") || "").toLowerCase();
        const ph = (el.getAttribute("placeholder") || "").toLowerCase();
        if (t === "search" || /search|搜索|keyword/.test(ph) || /search/.test(cls)) return "search-input";
        return "text-input";
      }
      if (el.tagName.toLowerCase() === "button" || role === "button") return "button";
      return "other";
    }
    let el = null;
    try {
      if (p.selector) el = document.querySelector(p.selector);
    } catch (_) {}
    if (!el && typeof p.x === "number" && typeof p.y === "number") {
      try { el = document.elementFromPoint(p.x, p.y); } catch (_) {}
      // If elementFromPoint lands on an overlay, also try finding underlying target via selector text
    }
    if (!el && p.text) {
      const want = String(p.text).trim().slice(0, 30).toLowerCase();
      for (const b of Array.from(document.querySelectorAll("button, a, [role='button'], [role='combobox'], .ant-select")).slice(0, 600)) {
        if (isVis(b) && String(b.innerText || "").trim().toLowerCase().includes(want)) { el = b; break; }
      }
    }
    if (!el) return { ok: false };
    const tag = el.tagName.toLowerCase();
    const itype = (el.getAttribute("type") || "").toLowerCase();
    if (itype === "password" || itype === "file") return { ok: false, sensitive: true };
    const cls = safeClasses(el);
    let hint = tag;
    if (el.id && /^[A-Za-z][A-Za-z0-9_-]{1,40}$/.test(el.id)) hint = tag + "#" + el.id;
    else if (cls.length) hint = tag + "." + cls[0];
    let covered = false, coveredBy = "";
    try {
      const r = el.getBoundingClientRect();
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      if (top && !el.contains(top)) {
        covered = true;
        const ccl = safeClasses(top).slice(0, 2).map(c => "." + c).join("");
        coveredBy = top.tagName.toLowerCase() + ccl;
      }
    } catch (_) {}
    return {
      ok: true,
      fp: {
        family: familyOf(el), tag, role: el.getAttribute("role") || (tag === "input" ? "textbox" : tag),
        normClasses: cls, selectorHint: hint,
        hasPopup: !!(el.getAttribute("aria-haspopup") && el.getAttribute("aria-haspopup") !== "false") || familyOf(el) === "select-dropdown",
        label: String(el.getAttribute("aria-label") || el.getAttribute("placeholder") || el.innerText || "").replace(/\s+/g, " ").replace(/\d{4,}/g, "#").slice(0, 28)
      },
      covered, coveredBy
    };
  }

  // Executes ONE DSL step on page. mode = "dry_run" (zero clicks/typing/scroll/focus/close side effects)
  // or "live" (executes real actions via L1 humanized page_ops primitives with strict safety gates).
  async function _inPageDslStep(step, mode, valueText) {
    const t0 = Date.now();
    const dry = mode !== "live";
    const sleep = (ms) => new Promise(r => setTimeout(r, ms));
    const op = String(step.op || "");
    const stepSel = typeof step.selector === "string" ? step.selector : "";

    function isVis(el) {
      if (!el || !el.getBoundingClientRect) return false;
      try {
        const r = el.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) return false;
        const s = getComputedStyle(el);
        return s.display !== "none" && s.visibility !== "hidden" && s.opacity !== "0";
      } catch (_) { return true; }
    }
    function isDisabled(el) {
      return !!(el.disabled || el.getAttribute("aria-disabled") === "true" || /\bdisabled\b/.test(typeof el.className === "string" ? el.className : ""));
    }
    function findFirst(sel) {
      if (!sel) return null;
      let list = [];
      try { list = Array.from(document.querySelectorAll(sel)); } catch (_) { return null; }
      for (const el of list) if (isVis(el)) return el;
      return list[0] || null;
    }
    function findForStep() {
      if (stepSel) return findFirst(stepSel);
      if (op === "type_human") return findFirst("input[type='search'], input[type='text'], input:not([type]), textarea");
      return null;
    }
    function isCovered(el) {
      if (!el) return false;
      try {
        const r = el.getBoundingClientRect();
        const cx = Math.max(0, Math.min(window.innerWidth - 1, r.left + r.width / 2));
        const cy = Math.max(0, Math.min(window.innerHeight - 1, r.top + r.height / 2));
        const top = document.elementFromPoint(cx, cy);
        return !!(top && !el.contains(top));
      } catch (_) { return false; }
    }
    function isRiskyText(s) {
      return /删除|确定删除|提交订单|确认支付|去支付|立即付款|付款|清空数据|注销账号|delete|remove all|place order|pay now|confirm payment/i.test(String(s || ""));
    }
    const DEFAULT_CLOSE = [
      ".ant-modal-close", ".ant-drawer-close", ".el-dialog__close", ".el-drawer__close-btn",
      "button[aria-label='Close']", "[role='dialog'] button[class*='close' i]",
      ".ant-message-notice-close", ".el-notification__closeBtn"
    ];
    function closeCandidates() {
      const list = Array.isArray(step.allowSelectors) && step.allowSelectors.length ? step.allowSelectors.concat(DEFAULT_CLOSE) : DEFAULT_CLOSE;
      const found = [], seen = new Set();
      for (const s of list) {
        let els = [];
        try { els = Array.from(document.querySelectorAll(s)); } catch (_) { continue; }
        for (const el of els) {
          if (seen.has(el) || !isVis(el)) continue;
          seen.add(el);
          if (isRiskyText(el.innerText || el.textContent || "")) continue;
          found.push(el);
        }
      }
      return found;
    }
    function hasBlockingOverlay() {
      const sels = "[role='dialog'], .ant-modal-wrap, .el-overlay, .el-dialog__wrapper, .ant-drawer-mask, .el-message-box__wrapper, [class*='modal-backdrop']";
      let els = [];
      try { els = Array.from(document.querySelectorAll(sels)); } catch (_) { return false; }
      for (const el of els) {
        if (!isVis(el)) continue;
        if (el.classList.contains("ant-modal-wrap") || el.classList.contains("el-overlay") || el.getAttribute("role") === "dialog" || el.classList.contains("el-message-box__wrapper")) {
          // Must have real content or backdrop width covering viewport
          const r = el.getBoundingClientRect();
          if (r.width >= 200 && r.height >= 100) return true;
        }
      }
      return false;
    }
    function hasVisiblePopup() {
      const sels = ["[role='listbox']", ".ant-select-dropdown", ".el-select-dropdown", ".el-cascader__dropdown", ".ant-cascader-dropdown"];
      for (const s of sels) {
        try {
          for (const el of Array.from(document.querySelectorAll(s)).slice(0, 15)) {
            if (!isVis(el)) continue;
            if (/display:\s*none/.test(el.getAttribute("style") || "")) continue;
            if (el.getBoundingClientRect().width > 30) return true;
          }
        } catch (_) {}
      }
      return false;
    }

    try {
      if (op === "wait_ms") {
        const ms = Math.max(20, Math.min(1500, Number(step.ms) || 200));
        if (!dry) await sleep(ms);
        return { ok: true, op, dryRun: dry, ms: Date.now() - t0 };
      }
      if (op === "wait_settle") {
        const q = Math.max(100, Math.min(800, Number(step.quietMs) || 300));
        await sleep(dry ? Math.min(40, q) : q);
        return { ok: true, op, dryRun: dry, ms: Date.now() - t0 };
      }
      if (op === "dismiss_overlays") {
        const closers = closeCandidates();
        const ov = hasBlockingOverlay();
        if (dry) {
          return { ok: closers.length > 0 || !ov, op, dryRun: true, closeCandidates: closers.length, overlayPresent: ov, ms: Date.now() - t0 };
        }
        let closed = 0;
        const maxC = Math.max(1, Math.min(3, Number(step.maxClicks) || 2));
        for (let i = 0; i < closers.length && closed < maxC; i++) {
          const b = closers[i];
          if (!b.isConnected || !isVis(b)) continue;
          const r = b.getBoundingClientRect();
          try {
            await window.__yhOpsPageApi2026("click", 0, "", "", "", r.left + r.width / 2, r.top + r.height / 2, false);
            closed++;
            await sleep(220);
          } catch (_) {}
        }
        if (!closed && ov) {
          try { await window.__yhOpsPageApi2026("key", "Escape", "", 0, ""); } catch (_) {}
          await sleep(200);
        }
        return { ok: true, op, dryRun: false, closed, overlayStillPresent: hasBlockingOverlay(), ms: Date.now() - t0 };
      }

      const el = findForStep();

      if (op === "assert") {
        const chk = String(step.check || "selector_visible");
        let ok = false, info = {};
        if (chk === "selector_visible") ok = !!(el && isVis(el));
        else if (chk === "no_overlay") ok = !hasBlockingOverlay();
        else if (chk === "no_overlay_or_dismissible") ok = dry ? (!hasBlockingOverlay() || closeCandidates().length > 0) : !hasBlockingOverlay();
        else if (chk === "popup_open") ok = hasVisiblePopup();
        else if (chk === "popup_open_or_trigger") {
          ok = dry ? (hasVisiblePopup() || !!(el && isVis(el) && !isDisabled(el))) : hasVisiblePopup();
          info.popupOpen = hasVisiblePopup();
        }
        else if (chk === "value_non_empty") {
          if (dry) ok = !!(el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable) && el.type !== "password");
          else {
            const v = el ? (el.isContentEditable ? (el.innerText || "") : (el.value || "")) : "";
            ok = String(v).length > 0;
          }
        }
        return Object.assign({ ok, op: "assert", check: chk, dryRun: dry, ms: Date.now() - t0 }, info);
      }

      // Element-targeted ops
      if (!el) {
        return { ok: false, op, dryRun: dry, reason: "element_not_found", ms: Date.now() - t0 };
      }
      const vis = isVis(el);
      const dis = isDisabled(el);

      if (op === "scroll_into_view") {
        if (!dry) { try { el.scrollIntoView({ block: "center", inline: "center" }); } catch (_) {} }
        return { ok: vis, op, dryRun: dry, visible: vis, ms: Date.now() - t0 };
      }
      if (op === "hover") {
        if (!dry && vis) {
          try { el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true })); el.dispatchEvent(new MouseEvent("mouseenter", { bubbles: false })); } catch (_) {}
        }
        return { ok: vis, op, dryRun: dry, ms: Date.now() - t0 };
      }
      if (op === "focus") {
        if (!dry && vis) { try { el.focus({ preventScroll: true }); } catch (_) {} }
        return { ok: vis && !dis, op, dryRun: dry, ms: Date.now() - t0 };
      }
      if (op === "type_human") {
        const tag = el.tagName.toLowerCase();
        const itype = (el.getAttribute("type") || "text").toLowerCase();
        const editable = vis && !dis && itype !== "password" && itype !== "file" && (tag === "input" || tag === "textarea" || el.isContentEditable) && !el.readOnly;
        if (!editable) return { ok: false, op, dryRun: dry, reason: "not_editable", ms: Date.now() - t0 };
        if (dry) return { ok: true, op, dryRun: true, covered: isCovered(el), ms: Date.now() - t0 };
        const txt = step.text === "${value}" ? String(valueText || "") : String(step.text || valueText || "");
        if (!txt) return { ok: true, skipped: true, op, dryRun: false, reason: "empty_value", ms: Date.now() - t0 };
        const r = await window.__yhOpsPageApi2026("type", 0, stepSel || "", "", txt, false, step.clear !== false, "", false);
        const vok = r && (r.value_ok !== false && r.text_ok !== false);
        return { ok: !!(r && r.ok && vok), op, dryRun: false, value_ok: r && r.value_ok, ms: Date.now() - t0 };
      }
      if (op === "press_key") {
        const key = String(step.key || "Enter");
        if (dry) return { ok: true, op, dryRun: true, ms: Date.now() - t0 };
        if (step.selector) { try { el.focus({ preventScroll: true }); } catch (_) {} }
        const r = await window.__yhOpsPageApi2026("key", key, "", 0, "");
        return { ok: !!(r && r.ok !== false), op, dryRun: false, ms: Date.now() - t0 };
      }
      if (op === "click_once" || op === "click_if_covered") {
        if (!vis || dis) return { ok: false, op, dryRun: dry, reason: !vis ? "not_visible" : "disabled", ms: Date.now() - t0 };
        const cov = isCovered(el);
        if (op === "click_if_covered" && !cov) {
          return { ok: true, skipped: true, op, dryRun: dry, ms: Date.now() - t0 };
        }
        if (dry) {
          const closers = closeCandidates();
          return { ok: cov ? (op === "click_if_covered" || closers.length > 0) : true, op, dryRun: true, covered: cov, closers: closers.length, ms: Date.now() - t0 };
        }
        const r = stepSel
          ? await window.__yhOpsPageApi2026("click", 0, stepSel, "", "", null, null, false)
          : await window.__yhOpsPageApi2026("click", 0, "", "", "", el.getBoundingClientRect().left + el.getBoundingClientRect().width / 2, el.getBoundingClientRect().top + el.getBoundingClientRect().height / 2, false);
        if (r && r.needs_human) return { ok: false, needsHuman: true, op, dryRun: false, ms: Date.now() - t0 };
        return { ok: !!(r && r.ok), op, dryRun: false, covered: !!(r && r.covered), ms: Date.now() - t0 };
      }
      if (op === "select_option") {
        if (dry) return { ok: vis, op, dryRun: true, ms: Date.now() - t0 };
        const want = step.optionText === "${value}" ? String(valueText || "") : String(step.optionText || "");
        const opts = Array.from(document.querySelectorAll("[role='option'], .ant-select-item-option, .el-select-dropdown__item, li[role='menuitem']")).filter(isVis);
        const hit = opts.find(o => (o.innerText || "").trim() === want) || opts.find(o => want && (o.innerText || "").includes(want));
        if (!hit) return { ok: false, op, dryRun: false, reason: "option_not_found", ms: Date.now() - t0 };
        const r = await window.__yhOpsPageApi2026("click", 0, "", "", "", hit.getBoundingClientRect().left + hit.getBoundingClientRect().width / 2, hit.getBoundingClientRect().top + hit.getBoundingClientRect().height / 2, false);
        return { ok: !!(r && r.ok), op, dryRun: false, ms: Date.now() - t0 };
      }
      return { ok: true, op, unknownOpSkipped: true, dryRun: dry };
    } catch (e) {
      return { ok: false, op, dryRun: dry, error: String((e && e.message) || e).slice(0, 120), ms: Date.now() - t0 };
    }
  }

  // =========================================================================
  // Signature & stuck classification
  // =========================================================================
  function computeSigIdLocal(sitePattern, fp) {
    fp = fp || {};
    const sp = String(sitePattern || "").toLowerCase().replace(/^\*\./, "");
    const cls = (fp.normClasses || []).map(c => String(c).toLowerCase()).filter(c => /^[a-z][a-z0-9_-]{0,39}$/.test(c));
    const uniqCls = Array.from(new Set(cls)).sort().slice(0, 6);
    const key = [
      sp, String(fp.family || "unknown"), String(fp.tag || "div").toLowerCase(), String(fp.role || ""),
      uniqCls.join(","), fp.hasPopup ? "popup1" : "popup0"
    ].join("|");
    // Server computes authoritative sig_id and returns it; local hash is only for dedup/cache hints.
    return sha256Hex(key).slice(0, 16);
  }

  function classifyStuck(op, a, r) {
    if (!r || typeof r !== "object") return null;
    if (r.risk_level === "hard" || r.hard_risk || r.needs_human === "hard_risk" || r.error === "hard_risk_block" || r.error === "cooldown_active" || r.cooldown) return null;
    if (r.blocked || r.reason === "password_field" || r.error === "file_input") return null;
    if (r.needs_human === "verification" || r.error === "verification_overlay") return { kind: "covered", label: "风控/验证弹层遮挡（仅记录特征）" };
    if (r.covered || r.error === "covered") return { kind: "covered" };
    if (op === "type" && (r.value_ok === false || r.text_ok === false)) return { kind: "type_value_mismatch" };
    if (r.error === "not_editable") return { kind: "input_blocked" };
    if (r.verify && r.verify.changed === false && (r.click_retries || r.retried || r.fallback_used || r.error === "unchanged" || a.retry_if_unchanged)) {
      return { kind: "verify_unchanged" };
    }
    if (r.error === "unchanged" || r.unchanged === true) return { kind: "verify_unchanged" };
    return null;
  }

  async function _inspectTargetFp(tabId, a, r) {
    const t = (r && r.target) || {};
    // If r.target.sel already looks specific and we don't want extra round trip, still enrich with normClasses via quick inspect
    try {
      const res = await Promise.race([
        inject(tabId, "ISOLATED", _inPageInspectTarget, [{
          selector: (a && a.selector) || (t && t.sel) || "",
          text: (a && (a.locate_text || a.text)) || (t && t.text) || "",
          x: t && typeof t.x === "number" ? t.x : (a && a.x != null ? Number(a.x) : null),
          y: t && typeof t.y === "number" ? t.y : (a && a.y != null ? Number(a.y) : null)
        }]),
        new Promise(rj => setTimeout(() => rj(null), 1800))
      ]);
      if (res && res.ok) return res;
    } catch (_) {}
    // Fallback from r.target.sel (e.g. "button#kw" or "div.ant-select")
    const sel = (t && t.sel) || (a && a.selector) || "";
    const m = /^([a-z0-9]+)(?:#([\w-]+))?((?:\.[\w-]+)*)$/i.exec(sel);
    const classes = [];
    if (m && m[3]) m[3].split(".").filter(Boolean).forEach(c => classes.push(c.toLowerCase()));
    const tag = (m && m[1]) || t.tag || "div";
    const fp = {
      family: (tag === "input" || tag === "textarea") ? "text-input" : (tag === "button" ? "button" : "other"),
      tag, role: (t && t.role) || (tag === "input" ? "textbox" : tag),
      normClasses: classes.slice(0, 4),
      selectorHint: sel || tag, hasPopup: false, label: ""
    };
    return { ok: true, fp };
  }

  function _baseInfo() {
    return chrome.runtime.getManifest ? (chrome.runtime.getManifest().version || "0.32.0") : "0.32.0";
  }

  async function _postHub(path, body, timeoutMs) {
    const opt = { method: "POST", body };
    if (timeoutMs) opt.signal = AbortSignal.timeout(timeoutMs);
    return await dashFetch(path, opt);
  }

  // Public: report a stuck event asynchronously & cache any immediately returned active recipes
  async function reportStuck(op, a, r, tabId) {
    try {
      if (["click", "type", "key"].indexOf(op) < 0) return;
      const st = classifyStuck(op, a, r);
      if (!st) return;
      if (!tabId) tabId = r.tab_id || a.tab_id || (await activeTabId());
      if (!tabId) return;
      let tab = null;
      try { tab = await chrome.tabs.get(tabId); } catch (_) {}
      const url = (tab && tab.url) || r.url || "";
      if (!url || !(await _domainAllowed(url))) return;

      const insp = await _inspectTargetFp(tabId, a, r);
      if (!insp || !insp.ok || (insp.fp && !insp.fp.tag)) return;
      const fp = insp.fp;
      if (!fp.selectorHint && !(fp.normClasses || []).length) return;

      const host = _hostOf(url);
      const sitePattern = _sitePatternOf(host);
      const dedupKey = sitePattern + "|" + (fp.selectorHint || fp.normClasses.join(".")) + "|" + st.kind;
      const now = Date.now();
      const last = _reportDedup.get(dedupKey) || 0;
      if (now - last < 20000) return;
      _reportDedup.set(dedupKey, now);

      const nodeId = await getNodeId();
      const pol = await getPolicy();
      const cid = (typeof clientId === "function") ? await clientId() : "";
      const pathOnly = (() => { try { return new URL(url).pathname; } catch (_) { return "/"; } })();

      const symptom = {
        error: String(r.error || (r.needs_human || "unknown")).slice(0, 60),
        kind: st.kind,
        coveredBy: String(r.by || insp.coveredBy || "").slice(0, 50),
        hasCoverByText: !!r.by_text,
        valueMismatch: op === "type" ? (r.value_ok === false || r.text_ok === false) : undefined,
        verifyChanged: r.verify ? !!r.verify.changed : undefined,
        clickRetried: !!(r.click_retries || r.type_retried),
        fallbackTried: !!(r.click_retries && r.click_retries.length),
        coveredInPage: !!insp.covered
      };
      const body = {
        node_id: nodeId, node_label: pol.nodeLabel, client_id: cid, version: _baseInfo(),
        host, site_pattern: sitePattern, path_tmpl: pathOnly,
        kind: st.kind, label: fp.label || "", fp, symptom
      };
      // Queue in storage first so transient hub offline never loses report
      const q = (await chrome.storage.local.get({ flywheelQueue: [] })).flywheelQueue || [];
      q.push(Object.assign({ _ts: now }, body));
      const trimmed = q.slice(-40);
      await chrome.storage.local.set({ flywheelQueue: trimmed });

      const res = await _flushQueue(pol);
      // Pull bundle soon so any freshly forged/activated recipe becomes usable on this PC
      setTimeout(() => { pullBundle(true).catch(() => {}); }, 1200);
      return res;
    } catch (_) {}
  }

  async function _flushQueue(pol) {
    if (!pol) pol = await getPolicy();
    if (!pol.enabled) return { ok: false };
    const st = await chrome.storage.local.get({ flywheelQueue: [] });
    const items = st.flywheelQueue || [];
    if (!items.length) return { ok: true, flushed: 0 };
    let left = items.slice();
    let totalFlushed = 0;
    let lastRecipes = [];
    const openHosts = await _openHostsNow();
    for (let round = 0; round < 4 && left.length; round++) {
      const batch = left.slice(0, 8).map(x => {
        const y = Object.assign({}, x);
        delete y._ts;
        return y;
      });
      // Envelope carries node identity, current open hosts and real opt-in flag (never inherit probe_opt_in from a report item)
      const b0 = batch[0] || {};
      const env = {
        node_id: b0.node_id || (await getNodeId()),
        node_label: b0.node_label || pol.nodeLabel || "",
        client_id: b0.client_id || ((typeof clientId === "function") ? await clientId() : ""),
        version: b0.version || _baseInfo(),
        open_hosts: openHosts,
        probe_opt_in: !!pol.autoProbe,
        reports: batch
      };
      const r = await _postHub("/api/ext/components/report", env, 8000);
      if (r && r.ok && r.data && r.data.ok) {
        left = left.slice(batch.length);
        totalFlushed += batch.length;
        lastRecipes = r.data.recipes || lastRecipes;
        await chrome.storage.local.set({ flywheelQueue: left });
        if (Array.isArray(r.data.recipes) && r.data.recipes.length) {
          await _mergeIncomingRecipes(r.data.recipes);
        }
      } else {
        return { ok: totalFlushed > 0, flushed: totalFlushed, error: (r && r.error) || "hub_report_failed", recipes: lastRecipes };
      }
    }
    return { ok: true, flushed: totalFlushed, recipes: lastRecipes };
  }

  async function _mergeIncomingRecipes(list) {
    if (!Array.isArray(list) || !list.length) return 0;
    const cur = (await chrome.storage.local.get({ flywheelRecipes: [] })).flywheelRecipes || [];
    const map = new Map();
    for (const x of cur) map.set(x.id, x);
    let added = 0;
    for (const r of list) {
      if (!r || !r.dsl_json || !r.sha256) continue;
      if (sha256Hex(r.dsl_json) !== r.sha256) continue; // integrity check
      if (!map.has(r.id)) added++;
      map.set(r.id, { id: r.id, sig_id: r.sig_id, version: r.version, name: r.name, dsl_json: r.dsl_json, sha256: r.sha256, status: r.status || "active" });
    }
    const all = Array.from(map.values()).sort((a, b) => (b.version || 0) - (a.version || 0)).slice(0, 200);
    await chrome.storage.local.set({ flywheelRecipes: all });
    return added;
  }

  // Public: run one DSL recipe on a tab (dry_run or live)
  async function executeRecipe(tabId, dsl, opts) {
    opts = opts || {};
    const mode = opts.mode === "live" ? "live" : "dry_run";
    const dry = mode !== "live";
    const budget = (dsl && dsl.budget) || {};
    const maxMs = Math.max(300, Math.min(8000, Number(budget.maxMs) || 4500));
    const maxClicks = Math.max(0, Math.min(5, budget.maxClicks != null ? Number(budget.maxClicks) : 3));
    const minDelay = Math.max(60, Math.min(2000, Number(budget.minStepDelayMs) || 120));
    const steps = Array.isArray(dsl && dsl.steps) ? dsl.steps.slice(0, 12) : [];
    const t0 = Date.now();

    if (!dry && typeof chrome !== "undefined" && chrome.scripting) {
      try { await chrome.scripting.executeScript({ target: { tabId }, world: "ISOLATED", files: ["page_ops.js"] }); } catch (_) {}
    }

    const results = [];
    let clicksUsed = 0, passed = 0, requiredFailed = 0, needsHuman = false;

    for (let i = 0; i < steps.length; i++) {
      if (Date.now() - t0 > maxMs) break;
      const st = steps[i];
      if (st.op === "click_once" || st.op === "click_if_covered") {
        if (clicksUsed >= maxClicks) {
          results.push({ op: st.op, ok: false, skipped: true, reason: "maxClicks_budget" });
          if (!st.optional) requiredFailed++;
          continue;
        }
        clicksUsed++;
      }
      let r = null;
      try {
        r = await Promise.race([
          inject(tabId, "ISOLATED", _inPageDslStep, [st, mode, String(opts.value || "")]),
          new Promise(rj => setTimeout(() => rj({ ok: false, error: "step_timeout" }), Math.max(400, Math.min(3000, Number(st.timeoutMs) || 2200))))
        ]);
      } catch (e) {
        r = { ok: false, error: String((e && e.message) || e).slice(0, 80) };
      }
      r = r || { ok: false, error: "empty_step_result" };
      // Sanitize any value from result before recording/returning upward
      delete r.value;
      results.push(Object.assign({ i }, r));
      if (r.ok) passed++;
      else if (!st.optional) requiredFailed++;
      if (r.needsHuman) { needsHuman = true; break; }
      if (!st.optional && !r.ok && st.op !== "assert") {
        // Fail fast on non-optional step failure (assert still recorded if present later? break to avoid cascading wrong clicks)
        break;
      }
      if (!dry && i < steps.length - 1) {
        await new Promise(res => setTimeout(res, minDelay));
      }
    }
    const allNonOptionalOk = requiredFailed === 0;
    const lastAssert = results.filter(x => x.op === "assert").pop();
    const overallOk = allNonOptionalOk && (!lastAssert || lastAssert.ok) && !needsHuman && passed > 0;
    return {
      ok: overallOk, mode, dryRun: dry, passed_steps: passed, total_steps: steps.length,
      stepsRun: results.length, requiredFailed, ms: Date.now() - t0, steps: results.slice(0, 12)
    };
  }

  // Find best matching active recipe for stuck report (match by sigIds or family+urlPattern)
  function _selectorCompatibleWithTarget(fpHint, steps) {
    const hint = String(fpHint || "").trim();
    if (!hint) return false;
    const ids = Array.from(hint.matchAll(/#([A-Za-z][A-Za-z0-9_-]{1,40})/g)).map(m => m[1].toLowerCase());
    const genericCls = new Set(["btn", "button", "ant-btn", "el-button", "primary", "default", "search", "input", "item", "active", "disabled"]);
    const cls = (hint.match(/\.([A-Za-z][A-Za-z0-9_-]{1,30})/g) || []).map(s => s.slice(1).toLowerCase()).filter(c => c.length >= 4 && !genericCls.has(c));
    for (const st of (steps || [])) {
      const s = String(st.selector || "").toLowerCase();
      if (!s) continue;
      if (s === hint.toLowerCase()) return true;
      if (ids.length && ids.some(id => s.indexOf("#" + id) >= 0)) return true;
      if (cls.length && cls.some(c => s.indexOf("." + c) >= 0)) return true;
    }
    return false;
  }

  function _pickRecipe(fp, sitePattern, recipes) {
    if (!Array.isArray(recipes)) return null;
    const spShort = String(sitePattern || "").replace(/^\*\./, "").toLowerCase();
    const spSig = computeSigIdLocal(sitePattern, fp);
    // Exact sig_id match from server: check candidate's stored sig_id field (hub assigns) or match.sigIds
    const cands = [];
    for (const r of recipes) {
      const dsl = r.dsl || (() => { try { return JSON.parse(r.dsl_json); } catch (_) { return null; } })();
      if (!dsl || !Array.isArray(dsl.steps)) continue;
      const m = dsl.match || {};
      const urlPat = String(m.urlPattern || spShort).toLowerCase();
      if (urlPat && !domainSuffixMatch(urlPat, spShort) && spShort.indexOf(urlPat) < 0) continue;
      const sigMatch = r.sig_id === spSig || r.server_sig_id === spSig || (m.sigIds || []).indexOf(spSig) >= 0;
      const famMatch = (m.families || []).indexOf(fp.family) >= 0;
      if (sigMatch) { cands.push({ r, score: 100, dsl }); continue; }
      if (famMatch && urlPat && _selectorCompatibleWithTarget(fp.selectorHint || "", dsl.steps)) {
        cands.push({ r, score: 50, dsl });
      }
    }
    cands.sort((a, b) => b.score - a.score || (b.r.version || 0) - (a.r.version || 0));
    return cands.length ? cands[0] : null;
  }

  function domainSuffixMatch(pattern, host) {
    const p = String(pattern || "").toLowerCase().replace(/^\*\./, "");
    const h = String(host || "").toLowerCase();
    return h === p || h.endsWith("." + p);
  }

  // Public: stuck self-heal hook called by sw.js browserOp outer wrapper.
  // Returns {reported, healResult (null or patched r)}.
  async function maybeSelfHeal(op, a, r, deps) {
    if (!r || typeof r !== "object") return { r, acted: false };
    const st = classifyStuck(op, a, r);
    if (!st) return { r, acted: false };
    if (a && (a.no_flywheel || a._flywheel_heal)) return { r, acted: false };
    if (r.risk_level === "hard" || r.cooldown) return { r, acted: false };

    // Fire-and-forget reporting (never block operator action on hub latency!)
    try { reportStuck(op, a, r).catch(() => {}); } catch (_) {}

    const tabId = r.tab_id || a.tab_id || (await activeTabId().catch(() => 0));
    if (!tabId) return { r, acted: false };
    if (!(await _domainAllowed((await chrome.tabs.get(tabId).catch(() => null))?.url || r.url || ""))) return { r, acted: false };

    // Only auto-heal when we have a locally cached ACTIVE recipe that matches (fast path, < 2ms if none)
    const cached = (await chrome.storage.local.get({ flywheelRecipes: [] })).flywheelRecipes || [];
    if (!cached.length) return { r, acted: false };
    const insp = await _inspectTargetFp(tabId, a, r).catch(() => null);
    if (!insp || !insp.ok || !insp.fp) return { r, acted: false };
    const host = _hostOf((await chrome.tabs.get(tabId).catch(() => null))?.url || r.url || "");
    const sp = _sitePatternOf(host);
    const pick = _pickRecipe(insp.fp, sp, cached);
    if (!pick) return { r, acted: false };

    const nodeId = await getNodeId();
    // Compute recipe-local sig id check via server sig id stored in r._serverSig if available
    const healT0 = Date.now();
    const dsl = pick.dsl;
    const value = op === "type" && a.text != null ? String(a.text) : "";
    let runRes = null;
    try {
      runRes = await executeRecipe(tabId, dsl, { mode: "live", value });
    } catch (e) {
      runRes = { ok: false, error: String(e && e.message || e) };
    }

    let finalR = r;
    let applied = false;
    if (runRes && runRes.ok && !runRes.needsHuman) {
      // Recipe executed cleanly; retry the original action ONCE through deps.retryOp (bypasses wrapper recursion)
      try {
        const retryArgs = Object.assign({}, a, { no_flywheel: true, no_retry: a.no_retry, retry_if_unchanged: false });
        const r2 = await deps.retryOp(op, retryArgs);
        if (r2 && typeof r2 === "object") {
          const stillStuck = classifyStuck(op, retryArgs, r2);
          if (!stillStuck && (r2.ok || r2.value_ok || r2.text_ok || op === "key")) {
            finalR = Object.assign({}, r2, {
              flywheel_recipe: { id: pick.r.id, version: pick.r.version, healed: true, ms: Date.now() - healT0 },
              healed_by_flywheel: true,
              first_stuck: { kind: st.kind, error: r.error || (r.covered ? "covered" : "unchanged") }
            });
            applied = true;
          } else {
            finalR = Object.assign({}, r, { flywheel_tried: pick.r.id, flywheel_heal_ok: false });
          }
        }
      } catch (_) {}
    } else {
      finalR = Object.assign({}, r, { flywheel_tried: pick.r.id, flywheel_heal_ok: false });
    }

    // Feedback to hub (async, fire-and-forget)
    try {
      _postHub("/api/ext/components/recipe/feedback", { recipe_id: pick.r.id, node_id: nodeId, ok: applied }, 6000).catch(() => {});
    } catch (_) {}

    return { r: finalR, acted: true, ok: applied };
  }

  // =========================================================================
  // Public operations: mine now, pull bundle, run assigned cross-machine probes
  // =========================================================================
  async function mineNow(tabId, opts) {
    opts = opts || {};
    if (!tabId) tabId = await activeTabId();
    if (!tabId) return { ok: false, error: "no_tab" };
    const tab = await chrome.tabs.get(tabId).catch(() => null);
    if (!tab || !/^https?:/i.test(tab.url || "")) return { ok: false, error: "not_web_tab" };
    const pol = await getPolicy();
    if (!opts.forceLocal) {
      if (!pol.enabled) return { ok: false, error: "flywheel_disabled" };
      if (await _isStealth(tab.url)) return { ok: false, error: "stealth_domain_excluded" };
    }
    if (!opts.forceLocal && !(await _domainAllowed(tab.url))) return { ok: false, error: "domain_not_in_flywheel_whitelist" };
    const res = await inject(tabId, "ISOLATED", _inPageMine, [Number(opts.maxItems) || 80]);
    if (!res || !res.ok) return { ok: false, error: "mine_inject_failed" };

    // Always collect to LOCAL pool first (local-only persistence, never requires hub connectivity)
    const _hostM = _hostOf(tab.url), _spM = _sitePatternOf(_hostM);
    const _localItems = (res.components || []).map(c => ({
      host: _hostM, site_pattern: _spM, family: c.family, tag: c.tag, role: c.role || "",
      selectorHint: c.selectorHint, normClasses: c.normClasses || [], hasPopup: !!c.hasPopup,
      probeStatus: c.probeStatus || "ready", coveredBy: c.coveredBy || "", label: c.label || "",
      seen_at: Date.now()
    }));
    try {
      const prev = await chrome.storage.local.get({ flywheelLocalPool: [] });
      const mapL = new Map();
      for (const x of (prev.flywheelLocalPool || [])) mapL.set(x.site_pattern + "|" + x.selectorHint + "|" + x.probeStatus, x);
      for (const x of _localItems) mapL.set(x.site_pattern + "|" + x.selectorHint + "|" + x.probeStatus, x);
      const arrL = Array.from(mapL.values()).sort((a, b) => b.seen_at - a.seen_at).slice(0, 300);
      await chrome.storage.local.set({ flywheelLocalPool: arrL, flywheelLocalPoolUpdatedAt: Date.now() });
    } catch (_) {}

    let reported = 0;
    if (pol.enabled && opts.report !== false) {
      const nodeId = await getNodeId();
      const host = _hostOf(tab.url);
      const sp = _sitePatternOf(host);
      // Report non-ready components automatically, plus sample up to 12 component fingerprints for mining pool
      const toSend = [];
      const seenFam = new Set();
      for (const cp of res.components) {
        const isStuck = cp.probeStatus && cp.probeStatus !== "ready";
        if (isStuck || (!seenFam.has(cp.family + "|" + cp.selectorHint) && toSend.length < 14)) {
          seenFam.add(cp.family + "|" + cp.selectorHint);
          const kind = cp.probeStatus === "covered" ? "covered"
            : cp.probeStatus === "popup_not_open" ? "popup_not_open"
            : cp.probeStatus === "disabled" ? "miner_block" : "manual";
          if (kind === "miner_block" && !isStuck) continue; // avoid noisy miner_block for healthy buttons
          toSend.push({
            node_id: nodeId, client_id: (typeof clientId === "function" ? await clientId() : ""), version: _baseInfo(),
            host, site_pattern: sp, path_tmpl: (() => { try { return new URL(tab.url).pathname; } catch (_) { return "/"; } })(),
            kind: isStuck ? kind : "manual", label: cp.label || "", fp: Object.assign({}, cp, { probeStatus: cp.probeStatus || (isStuck ? kind : "ready") }),
            symptom: { probeStatus: cp.probeStatus, coveredBy: cp.coveredBy || "", family: cp.family }
          });
          if (toSend.length >= 16) break;
        }
      }
      if (toSend.length) {
        const st = await chrome.storage.local.get({ flywheelQueue: [] });
        await chrome.storage.local.set({ flywheelQueue: (st.flywheelQueue || []).concat(toSend).slice(-40) });
        const fl = await _flushQueue(pol).catch(() => null);
        reported = (fl && fl.flushed) || 0;
      }
    }

    const summary = res.components.map(c => ({
      family: c.family, selector: c.selectorHint, status: c.probeStatus, label: c.label, coveredBy: c.coveredBy || ""
    }));
    return {
      ok: true, tab_id: tabId, count: summary.length, components: summary,
      stats: res.stats, reported
    };
  }

  async function _openHostsNow() {
    try {
      const ts = await chrome.tabs.query({ url: ["http://*/*", "https://*/*"] });
      const hosts = [];
      for (const t of ts) {
        if (await _isStealth(t.url || "")) continue;
        const h = _hostOf(t.url);
        if (h && hosts.indexOf(h) < 0) hosts.push(h);
      }
      return hosts.slice(0, 30);
    } catch (_) { return []; }
  }

  async function pullBundleNoRecurseRecipesOnly(list) {
    const clean = [];
    for (const rec of (list || [])) {
      if (!rec || !rec.dsl_json || sha256Hex(rec.dsl_json) !== rec.sha256) continue;
      try { const dsl = JSON.parse(rec.dsl_json); clean.push({ id: rec.id, sig_id: rec.sig_id, server_sig_id: rec.sig_id, version: rec.version, name: rec.name, dsl, dsl_json: rec.dsl_json, sha256: rec.sha256, status: "active" }); } catch (_) {}
    }
    await chrome.storage.local.set({ flywheelRecipes: clean.slice(0, 200) });
    return clean.length;
  }

  async function getLocalPool() {
    return await chrome.storage.local.get({ flywheelLocalPool: [], flywheelLocalPoolUpdatedAt: 0 });
  }

  async function pullBundle(force, opts) {
    opts = opts || {};
    const pol = await getPolicy();
    if (!pol.enabled) return { ok: false, skipped: true, error: "flywheel_disabled" };
    if (_pullPromise && !force) return _pullPromise;
    _pullPromise = (async () => {
      try {
        const nodeId = await getNodeId();
        const hosts = await _openHostsNow();
        const cid = (typeof clientId === "function") ? await clientId() : "";
        const qs = "node_id=" + encodeURIComponent(nodeId)
          + "&client_id=" + encodeURIComponent(cid)
          + "&version=" + encodeURIComponent(_baseInfo())
          + "&hosts=" + encodeURIComponent(hosts.join(","))
          + "&probe_opt_in=" + ((opts.probeAuto !== undefined ? !!opts.probeAuto : pol.autoProbe) ? "1" : "0");
        const r = await dashFetch("/api/ext/components/bundle?" + qs, { signal: AbortSignal.timeout(12000) });
        if (!r || !r.ok || !r.data || !r.data.ok) {
          _lastPullInfo = { ts: Date.now(), recipes: 0, probes: 0, error: (r && r.error) || "bundle_fetch_failed" };
          // Still try flushing queued reports so reports don't pile up
          await _flushQueue(pol);
          return { ok: false, error: _lastPullInfo.error };
        }
        const list = r.data.recipes || [];
        const cleanSaved = [];
        for (const rec of list) {
          if (!rec || !rec.dsl_json || !rec.sha256) continue;
          if (sha256Hex(rec.dsl_json) !== rec.sha256) continue; // reject tampered/corrupt recipe
          try {
            const dsl = JSON.parse(rec.dsl_json);
            if (!dsl || !Array.isArray(dsl.steps)) continue;
            cleanSaved.push({ id: rec.id, sig_id: rec.sig_id, server_sig_id: rec.sig_id, version: rec.version, name: rec.name, dsl, dsl_json: rec.dsl_json, sha256: rec.sha256, status: "active" });
          } catch (_) {}
        }
        // Prune cache to active recipes from hub (rolled-back recipes removed automatically!)
        await chrome.storage.local.set({ flywheelRecipes: cleanSaved.slice(0, 200) });
        await _flushQueue(pol);
        _lastPullInfo = { ts: Date.now(), recipes: cleanSaved.length, probes: (r.data.probes || []).length, error: "" };

        if (Array.isArray(r.data.probes) && r.data.probes.length) {
          const effProbe = opts.probeAuto !== undefined ? !!opts.probeAuto : pol.autoProbe;
          const polRun = effProbe === pol.autoProbe ? pol : Object.assign({}, pol, { autoProbe: effProbe });
          const runnable = r.data.probes.filter(p => p && (effProbe || p.target_node)).slice(0, 3);
          if (opts.waitProbes && runnable.length) {
            const pr = await runProbes(runnable, polRun);
            const after = (await pullBundleNoRecurseRecipesOnly(r.data.recipes || []));
            return { ok: true, recipes: after, probes: (r.data.probes || []).length, probeResults: (pr && pr.results) || [], version_tag: r.data.version_tag };
          }
          if (runnable.length) setTimeout(() => { runProbes(runnable, polRun).catch(() => {}); }, 300);
        }
        return { ok: true, recipes: cleanSaved.length, probes: (r.data.probes || []).length, version_tag: r.data.version_tag };
      } catch (e) {
        _lastPullInfo = { ts: Date.now(), recipes: 0, probes: 0, error: String(e && e.message || e) };
        return { ok: false, error: _lastPullInfo.error };
      } finally {
        _pullPromise = null;
      }
    })();
    return _pullPromise;
  }

  function _matchTabForPattern(tabs, pattern, pol) {
    const p = String(pattern || "").toLowerCase().replace(/^\*\./, "");
    if (!p) return null;
    // Prefer active visible tab on that domain
    const sorted = tabs.slice().sort((a, b) => (b.active ? 1 : 0) - (a.active ? 1 : 0));
    for (const t of sorted) {
      if (!t.url || !/^https?:\/\//i.test(t.url)) continue;
      const h = _hostOf(t.url);
      if (!h || h.indexOf(p) < 0) continue;
      if (pol.domains.length && !pol.domains.some(d => h === d || h.endsWith("." + d))) continue;
      return t;
    }
    return null;
  }

  async function runProbes(probes, pol) {
    pol = pol || (await getPolicy());
    if (!pol.enabled) return { ok: false, skipped: true, reason: 'flywheel_disabled' };
    const runnable = (probes || []).filter(p => p && (pol.autoProbe || p.target_node)).slice(0, 3);
    const results = [];
    for (const p of runnable) {
      if (!p || !p.id || _inFlightProbes.has(p.id)) continue;
      _inFlightProbes.add(p.id);
      try {
        const nodeId = await getNodeId();
        // Claim lease from hub (server rejects if already voted ok by this node or claimed by others)
        const cl = await _postHub("/api/ext/components/probe/claim", { task_id: p.id, node_id: nodeId }, 8000);
        if (!cl || !cl.ok || !cl.data || !cl.data.ok) continue;
        const task = cl.data.task;
        if (!task || (!pol.autoProbe && task.target_node && task.target_node !== (await getNodeId()))) continue;

        const tabs = await chrome.tabs.query({ url: ["http://*/*", "https://*/*"] });
        let candidateTabs = [];
        for (const t of tabs) {
          if (await _isStealth(t.url || "")) continue;
          candidateTabs.push(t);
        }
        const tab = _matchTabForPattern(candidateTabs, task.site_pattern, pol);
        if (!tab) {
          await _postHub("/api/ext/components/probe/result", { task_id: task.id, node_id: nodeId, result: { skipped: true, reason: "domain_not_open_on_this_pc" } }, 6000).catch(() => {});
          continue;
        }

        let result = null;
        if (task.kind === "discover_components") {
          const m = await inject(tab.id, "ISOLATED", _inPageMine, [80]).catch(() => null);
          result = m ? { ok: true, components: m.components, stats: m.stats, mode: "discover" } : { ok: false };
        } else {
          const dsl = task.dsl || (() => { try { return JSON.parse(p.dsl_json || "{}"); } catch (_) { return {}; } })();
          const run = await executeRecipe(tab.id, dsl, { mode: task.mode || "dry_run" });
          result = {
            ok: run.ok, score: run.total_steps ? (run.passed_steps / run.total_steps) : 0,
            passed_steps: run.passed_steps, total_steps: run.total_steps, mode: run.mode,
            steps: (run.steps || []).map(s => ({ op: s.op, ok: !!s.ok, skipped: !!s.skipped, check: s.check, reason: s.reason || "" }))
          };
        }
        const rr = await _postHub("/api/ext/components/probe/result", { task_id: task.id, node_id: nodeId, result }, 10000);
        results.push({ task_id: task.id, ok: !!(result && result.ok), hubOk: !!(rr && rr.ok && rr.data && rr.data.ok) });

        // After a probe task completes, immediately pull fresh bundle so newly promoted active recipes arrive NOW
        setTimeout(() => { pullBundle(true).catch(() => {}); }, 800);
      } catch (_) {
      } finally {
        _inFlightProbes.delete(p.id);
      }
    }
    return { ok: true, results };
  }

  async function status() {
    const pol = await getPolicy();
    const nodeId = await getNodeId();
    const s = await chrome.storage.local.get({ flywheelRecipes: [], flywheelQueue: [] });
    return {
      ok: true, enabled: pol.enabled, autoProbe: pol.autoProbe, domains: pol.domains,
      nodeId, nodeLabel: pol.nodeLabel,
      cachedRecipes: (s.flywheelRecipes || []).length,
      cachedRecipeIds: (s.flywheelRecipes || []).map(r => r.id).slice(0, 20),
      queuedReports: (s.flywheelQueue || []).length,
      lastPull: _lastPullInfo
    };
  }

  // Public: apply recipe directly by id (used by tests or manual verification)
  async function applyRecipeNow(tabId, recipeId, value) {
    const s = await chrome.storage.local.get({ flywheelRecipes: [] });
    const rec = (s.flywheelRecipes || []).find(x => x.id === recipeId);
    if (!rec) return { ok: false, error: "recipe_not_in_cache" };
    const dsl = rec.dsl || JSON.parse(rec.dsl_json);
    return await executeRecipe(tabId, dsl, { mode: "live", value: value || "" });
  }

  return {
    sha256Hex, getPolicy, getNodeId, classifyStuck, reportStuck, maybeSelfHeal,
    mineNow, pullBundle, runProbes, executeRecipe, applyRecipeNow, status, getLocalPool, _inPageMine, _inPageInspectTarget, computeSigIdLocal
  };
})();

// Auto background pull timer + storage trigger (guarded so importScripts in tests stays safe)
try {
  if (typeof chrome !== "undefined" && chrome.alarms) {
    chrome.runtime.onInstalled.addListener(() => {
      try { chrome.alarms.create("bp-flywheel-pull", { delayInMinutes: 3, periodInMinutes: 3 }); } catch (_) {}
    });
    chrome.runtime.onStartup.addListener(() => {
      try { chrome.alarms.create("bp-flywheel-pull", { delayInMinutes: 3, periodInMinutes: 3 }); } catch (_) {}
    });
    chrome.alarms.onAlarm.addListener((al) => {
      if (al && al.name === "bp-flywheel-pull") {
        ComponentFlywheel.pullBundle(false).catch(() => {});
      }
    });
  }
  if (typeof chrome !== "undefined" && chrome.storage && chrome.storage.onChanged) {
    chrome.storage.onChanged.addListener((ch, area) => {
      if (area !== "local") return;
      if (ch.flywheelEnabled || ch.flywheelDomains || ch.flywheelAutoProbe || ch.dash) {
        setTimeout(() => { ComponentFlywheel.pullBundle(true).catch(() => {}); }, 400);
      }
    });
  }
  // Ensure periodic alarm exists even on unpacked dev reloads, and do one warm-up pull
  setTimeout(() => {
    try { chrome.alarms.create("bp-flywheel-pull", { delayInMinutes: 3, periodInMinutes: 3 }); } catch (_) {}
    ComponentFlywheel.pullBundle(false).catch(() => {});
  }, 3500);
} catch (_) {}
