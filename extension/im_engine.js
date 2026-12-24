/* BrowserPilot IMEngine (SPEC-003) — platform-agnostic read-only IM primitives + reliable event watcher.
 * Shared by Service Worker (importScripts -> self.IMShared) and ISOLATED content script (window.__yhIM).
 * Platform differences live ONLY in JSON specs and optional locally bundled adapters (never remote JS).
 * Read-only contract (V4): never types, never writes input, never focuses input, never alters activeElement
 * after im_open (restores prior focus if the page moved it), never injects overlay DOM, never fires network writes.
 */
(function () {
  "use strict";
  const root = typeof window !== "undefined" ? window : (typeof self !== "undefined" ? self : globalThis);

  // ---- Pure helpers (work in both SW and content script) ----------------------------------------
  function _utf8Bytes(str) {
    const s = String(str == null ? "" : str);
    const out = [];
    for (let i = 0; i < s.length; i++) {
      let c = s.charCodeAt(i);
      if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length) {
        const c2 = s.charCodeAt(i + 1);
        if (c2 >= 0xdc00 && c2 <= 0xdfff) { c = 0x10000 + ((c - 0xd800) << 10) + (c2 - 0xdc00); i++; }
      }
      if (c < 0x80) out.push(c);
      else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
      else if (c < 0x10000) out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
      else out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    }
    return out;
  }

  function sha256Hex(msg) {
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
    let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a,
        h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
    const bytes = _utf8Bytes(msg);
    const bitLen = bytes.length * 8;
    bytes.push(0x80);
    while ((bytes.length % 64) !== 56) bytes.push(0);
    const hi = Math.floor(bitLen / 4294967296), lo = bitLen >>> 0;
    bytes.push((hi >>> 24) & 255, (hi >>> 16) & 255, (hi >>> 8) & 255, hi & 255,
               (lo >>> 24) & 255, (lo >>> 16) & 255, (lo >>> 8) & 255, lo & 255);
    const rotr = (x, n) => (x >>> n) | (x << (32 - n));
    const w = new Array(64);
    for (let off = 0; off < bytes.length; off += 64) {
      for (let t = 0; t < 16; t++) {
        const p = off + t * 4;
        w[t] = ((bytes[p] << 24) | (bytes[p + 1] << 16) | (bytes[p + 2] << 8) | bytes[p + 3]) >>> 0;
      }
      for (let t = 16; t < 64; t++) {
        const s0 = (rotr(w[t - 15], 7) ^ rotr(w[t - 15], 18) ^ (w[t - 15] >>> 3)) >>> 0;
        const s1 = (rotr(w[t - 2], 17) ^ rotr(w[t - 2], 19) ^ (w[t - 2] >>> 10)) >>> 0;
        w[t] = (w[t - 16] + s0 + w[t - 7] + s1) >>> 0;
      }
      let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
      for (let t = 0; t < 64; t++) {
        const S1 = (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) >>> 0;
        const ch = ((e & f) ^ (~e & g)) >>> 0;
        const t1 = (h + S1 + ch + K[t] + w[t]) >>> 0;
        const S0 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) >>> 0;
        const maj = ((a & b) ^ (a & c) ^ (b & c)) >>> 0;
        const t2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
      h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
    }
    return [h0, h1, h2, h3, h4, h5, h6, h7].map(x => ("00000000" + x.toString(16)).slice(-8)).join("");
  }

  function fnv1a64(str) {
    const bytes = _utf8Bytes(str);
    let h1 = 0x811c9dc5, h2 = 0x01000193;
    for (let i = 0; i < bytes.length; i++) {
      h1 = Math.imul(h1 ^ bytes[i], 0x01000193) >>> 0;
      h2 = Math.imul(h2 ^ ((bytes[i] + i) & 255), 0x85ebca6b) >>> 0;
    }
    return ("00000000" + h1.toString(16)).slice(-8) + ("00000000" + h2.toString(16)).slice(-8);
  }

  function redactText(text, rules) {
    let s = String(text == null ? "" : text);
    const list = Array.isArray(rules) && rules.length ? rules : ["phone", "email"];
    if (list.indexOf("idcard") >= 0) s = s.replace(/(?<![0-9])[1-9][0-9]{16}[0-9Xx](?![0-9A-Za-z])/g, "[IDCARD]");
    if (list.indexOf("phone") >= 0) s = s.replace(/(?<![0-9])(?:\+?86[-\s]?)?1[3-9][0-9]{9}(?![0-9])/g, "[PHONE]");
    if (list.indexOf("email") >= 0) s = s.replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, "[EMAIL]");
    return s;
  }

  function summaryText(text, maxLen) {
    const s = redactText(text, ["phone", "email", "idcard"]).replace(/\s+/g, " ").trim();
    const cap = Number(maxLen) > 0 ? Number(maxLen) : 60;
    return s.length > cap ? s.slice(0, cap - 1) + "…" : s;
  }

  function eventIdFor(envId, peerKey, messageId, kind) {
    return sha256Hex([String(envId || ""), String(peerKey || ""), String(messageId == null ? "" : messageId), String(kind || "")].join("\u001f"));
  }

  const IMShared = { sha256Hex, fnv1a64, redactText, summaryText, eventIdFor };
  root.IMShared = IMShared;

  if (typeof document === "undefined" || typeof window === "undefined") return; // SW importScripts stops here.

  // Optional locally bundled adapters: window.__yhIMAdapters = { "<name>": {resolvePeerKey, resolveMessageId, ...} }
  // Only functions bundled inside the extension package are ever looked up here — never remote code.
  function getAdapter(spec, scopeName) {
    const name = spec && spec[scopeName] && spec[scopeName].adapter;
    const reg = root.__yhIMAdapters || {};
    return name && reg[name] ? reg[name] : null;
  }

  function qs(rootEl, sel) {
    if (!sel || !rootEl) return null;
    try { return rootEl.querySelector(sel); } catch (_) { return null; }
  }
  function qsa(rootEl, sel) {
    if (!sel || !rootEl) return [];
    try { return Array.prototype.slice.call(rootEl.querySelectorAll(sel)); } catch (_) { return []; }
  }

  function resolveDoc(spec, payload) {
    const fsel = spec && spec.frame && spec.frame.selector;
    if (!fsel) return { doc: document, frame: { selector: null, found: true, cross_origin: false, count: 0 } };
    const frames = qsa(document, fsel);
    const ifr = frames[0] || null;
    if (!ifr) return { doc: null, frame: { selector: fsel, found: false, cross_origin: false, count: 0 } };
    let d = null;
    try { d = ifr.contentDocument || null; } catch (_) { d = null; }
    if (!d) {
      return { doc: payload && payload.frame_id ? document : null, cross_origin: true, frame: { selector: fsel, found: true, cross_origin: true, count: frames.length } };
    }
    return { doc: d, frame: { selector: fsel, found: true, cross_origin: false, count: frames.length } };
  }

  function textAt(el, sel) {
    const t = sel ? qs(el, sel) : el;
    if (!t) return "";
    const v = (t.innerText !== undefined ? t.innerText : t.textContent) || "";
    return String(v).replace(/\s+/g, " ").trim();
  }

  function redactRules(spec) {
    return (spec && spec.privacy && Array.isArray(spec.privacy.redact) && spec.privacy.redact.length)
      ? spec.privacy.redact : ["phone", "email"];
  }

  function peerKeyOf(el, spec) {
    const pk = (spec.list && spec.list.peerKey) || {};
    const adapter = getAdapter(spec, "list");
    if (pk.adapter && adapter && typeof adapter.resolvePeerKey === "function") {
      try { const v = adapter.resolvePeerKey(el, spec); if (v) return String(v).trim(); } catch (_) {}
    }
    let v = "";
    const strat = pk.strategy || "attr";
    if (strat === "attr") {
      const attr = pk.attr || "data-peer";
      v = el.getAttribute(attr) || (qs(el, "[" + attr + "]") ? qs(el, "[" + attr + "]").getAttribute(attr) : "") || "";
    } else if (strat === "href" || strat === "query") {
      const a = el.tagName === "A" ? el : qs(el, "a[href]");
      const href = a ? (a.getAttribute("href") || "") : "";
      const param = pk.param || pk.attr || "id";
      const m = href.match(new RegExp("[?&]" + param.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "=([^&#]+)"));
      v = m ? decodeURIComponent(m[1]) : (pk.attrFromHref ? (el.getAttribute(attrName(pk)) || "") : href);
    } else if (strat === "text") {
      v = textAt(el, spec.list.name || pk.selector || "");
    }
    if (!v) v = el.getAttribute("data-peer") || el.getAttribute("data-id") || el.getAttribute("data-key") || "";
    return String(v || "").trim();
  }
  function attrName(pk) { return pk.attr || "data-peer"; }

  function forbidHit(el, spec) {
    const list = (spec.privacy && Array.isArray(spec.privacy.forbidSelectors)) ? spec.privacy.forbidSelectors : [];
    for (const f of list) {
      try { if (el.matches(f) || el.querySelector(f)) return true; } catch (_) {}
    }
    return false;
  }

  function peerFromEl(el, spec) {
    const pk = peerKeyOf(el, spec);
    if (!pk || forbidHit(el, spec)) return null;
    const rules = redactRules(spec);
    const name = redactText(textAt(el, spec.list.name || ""), rules).slice(0, 120);
    let unread = 0;
    if (spec.list.unread) {
      const u = qs(el, spec.list.unread);
      if (u && !u.hidden && u.getAttribute("aria-hidden") !== "true") {
        const m = String(u.textContent || "").match(/\d+/);
        if (m) unread = parseInt(m[0], 10) || 0;
      }
    }
    const last = textAt(el, spec.list.last || "");
    let lastTs = 0;
    const tsSel = (spec.list.ts && spec.list.ts.selector) || spec.list.last || "";
    const tsEl = (tsSel && qs(el, tsSel)) || el;
    const rawTs = tsEl.getAttribute("data-ts") || tsEl.getAttribute("data-time") || "";
    if (rawTs) lastTs = normTs(Number(rawTs));
    let pinned = false;
    if (spec.list.pinned) pinned = !!qs(el, spec.list.pinned);
    return {
      peer_key: pk, name, unread,
      last_text: last.length > 2000 ? last.slice(0, 1999) + "…" : last,
      last_ts: lastTs, pinned
    };
  }

  // SPEC-003 §3 unified Unix seconds (accepts epoch s or ms in DOM attributes).
  function normTs(n) {
    if (!isFinite(n) || n <= 0) return 0;
    if (n > 1e11) return Math.floor(n / 1000);
    return Math.floor(n);
  }

  function isFromMe(b, spec) {
    const fm = spec.thread && spec.thread.fromMe;
    if (!fm) return false;
    if (typeof fm === "string") {
      if (fm.indexOf("self:") === 0) {
        const body = fm.slice(5);
        if (body.indexOf("has(") === 0) { try { return b.matches(":scope " + body); } catch (_) { return false; } }
        try { return b.matches(body) || !!b.querySelector(body); } catch (_) { return false; }
      }
      try { return b.matches(fm); } catch (_) { return !!qs(b, fm); }
    }
    if (typeof fm === "object") {
      if (fm.selector) { try { return !!(b.querySelector(fm.selector) || b.matches(fm.selector)); } catch (_) {} }
      if (fm.attr) return b.getAttribute(fm.attr) === (fm.value || "1");
    }
    return false;
  }

  function msgTextOf(b, spec) {
    const rules = redactRules(spec);
    let kind = "text";
    if (spec.thread && spec.thread.orderCard && qs(b, spec.thread.orderCard)) kind = "order_card";
    else if (spec.thread && spec.thread.file && qs(b, spec.thread.file)) kind = "file";
    else if (spec.thread && spec.thread.image && qs(b, spec.thread.image)) kind = "image";
    else if (spec.thread && spec.thread.system && qs(b, spec.thread.system)) kind = "system";
    let raw = "";
    if (kind === "image") {
      raw = "[图片]";
    } else if (kind === "file") {
      const fn = textAt(b, spec.thread.file);
      raw = "[文件] " + fn.slice(0, 80);
    } else {
      raw = textAt(b, spec.thread.text || "");
      if (!raw && !spec.thread.text) raw = textAt(b, "");
    }
    const t = redactText(raw, rules);
    if (t.length > 2000) return { text: t.slice(0, 1999) + "…", kind, truncated: true };
    return { text: t, kind, truncated: false };
  }

  function msgFromBubble(b, spec, peerKey, idx, envId) {
    const tx = msgTextOf(b, spec);
    let ts = 0;
    const tsCfg = (spec.thread && spec.thread.ts) || {};
    if (tsCfg.attr) ts = normTs(Number(b.getAttribute(tsCfg.attr) || 0));
    if (!ts && tsCfg.selector) {
      const te = qs(b, tsCfg.selector);
      if (te) ts = normTs(Number(te.getAttribute(tsCfg.attr || "data-ts") || 0));
    }
    if (!ts && b.getAttribute("data-ts")) ts = normTs(Number(b.getAttribute("data-ts")));
    const midCfg = (spec.thread && spec.thread.messageId) || {};
    let mid = "";
    if ((midCfg.strategy || "attr") === "attr") {
      const attr = midCfg.attr || "data-id";
      mid = b.getAttribute(attr) || (attr !== "id" ? (b.id || "") : "") || "";
    } else if (midCfg.strategy === "hash" && midCfg.adapter) {
      const ad = getAdapter(spec, "thread");
      if (ad && typeof ad.resolveMessageId === "function") { try { mid = ad.resolveMessageId(b, spec, { idx, ts }) || ""; } catch (_) {} }
    }
    const adapter = getAdapter(spec, "thread");
    if (!mid && adapter && typeof adapter.resolveMessageId === "function") {
      try { mid = adapter.resolveMessageId(b, spec, { idx, ts, env_id: envId }) || ""; } catch (_) {}
    }
    if (!mid) {
      // Stable fallback that never collides on consecutive identical texts (ordinal + timestamp tiebreak).
      mid = "mh-" + fnv1a64([envId || "", peerKey || "", idx, ts || 0, tx.kind, tx.text].join("\u001f")).slice(0, 32);
    }
    const out = {
      message_id: String(mid),
      peer_key: peerKey || "",
      from_me: isFromMe(b, spec),
      text: tx.text,
      ts: ts || 0,
      kind: tx.kind
    };
    if (tx.truncated) out.truncated = true;
    return out;
  }

  // Macrotask yield via MessageChannel — NOT throttled by Chrome hidden-tab timer clamping (unlike setTimeout).
  function yieldMacro() {
    return new Promise(resolve => {
      try {
        const mc = new MessageChannel();
        mc.port1.onmessage = () => { try { mc.port1.close(); mc.port2.close(); } catch (_) {} resolve(); };
        mc.port2.postMessage(0);
      } catch (_) { setTimeout(resolve, 16); }
    });
  }

  async function spinUntil(durationMs, checkFn) {
    const end = Date.now() + Math.max(0, durationMs);
    if (!checkFn) {
      // Plain delay path must actually wait durationMs (previously exited after one MessageChannel microtask tick).
      const remain = end - Date.now();
      if (remain > 0) await new Promise(r => setTimeout(r, remain));
      await yieldMacro();
      return true;
    }
    let lastSig = null, lastChange = Date.now();
    while (Date.now() <= end) {
      const sig = checkFn();
      if (sig !== lastSig) { lastSig = sig; lastChange = Date.now(); }
      await yieldMacro();
      if (Date.now() - lastChange >= durationMs) return true;
    }
    return false;
  }

  function threadSig(bubbles, spec) {
    let s = bubbles.length + ":";
    const start = Math.max(0, bubbles.length - 40);
    for (let i = start; i < bubbles.length; i++) {
      const b = bubbles[i];
      s += (b.getAttribute("data-id") || b.getAttribute("data-key") || "") + ":" + (b.innerText || b.textContent || "").length + ":" +
           String(b.textContent || "").slice(-40) + "|";
    }
    return s;
  }

  function scrollContainerOf(doc, spec) {
    const sc = spec.list && spec.list.scroll;
    if (sc && sc.container) {
      const c = qs(doc, sc.container);
      if (c) return c;
    }
    const first = qs(doc, spec.list.item);
    let el = first && first.parentElement;
    while (el && el !== doc.body && el !== doc.documentElement) {
      try {
        const oy = (doc.defaultView && doc.defaultView.getComputedStyle(el).overflowY) || "";
        if ((oy === "auto" || oy === "scroll") && el.scrollHeight > el.clientHeight) return el;
      } catch (_) {}
      el = el.parentElement;
    }
    return doc.scrollingElement || doc.documentElement || doc.body;
  }

  function currentPeerKey(doc, spec) {
    const tp = spec.thread && spec.thread.peer;
    if (tp) {
      if (typeof tp === "string") {
        const el = qs(doc, tp);
        if (el) { const v = String(el.getAttribute("data-peer") || el.textContent || "").trim(); if (v) return v; }
      } else if (tp.selector) {
        const el = qs(doc, tp.selector);
        if (el) {
          const v = String((tp.attr && el.getAttribute(tp.attr)) || el.getAttribute("data-peer") || el.textContent || "").trim();
          if (v) return v;
        }
      }
    }
    const items = qsa(doc, spec.list.item);
    for (const el of items) {
      const cls = el.className || "";
      const acCfg = spec.list && spec.list.activeClass;
      const acTokens = Array.isArray(acCfg) ? acCfg.filter(Boolean).map(String) : (acCfg ? String(acCfg).split(/\s+/).filter(Boolean) : []);
      let activeMatch = (typeof cls === "string" && /(?:^|\s)(?:active|selected|is-active|is-selected)(?:\s|$)/.test(cls));
      for (const tk of acTokens) { if (typeof cls === "string" && cls.split(/\s+/).indexOf(tk) >= 0) { activeMatch = true; break; } }
      if (activeMatch || el.getAttribute("aria-selected") === "true") {
        const pk = peerKeyOf(el, spec);
        if (pk) return pk;
      }
    }
    const st = root.__yhIM_STATE;
    return (st && st.opened && st.opened[spec.id]) || null;
  }

  function restoreFocus(doc, prevActive) {
    try {
      const cur = doc.activeElement;
      if (cur === prevActive) return true;
      if (prevActive && typeof prevActive.focus === "function" && prevActive !== doc.body) {
        try { prevActive.focus({ preventScroll: true }); } catch (_) { prevActive.focus(); }
      } else if (cur && typeof cur.blur === "function" && cur !== doc.body) {
        try { cur.blur(); } catch (_) {}
      }
    } catch (_) {}
    return doc.activeElement === prevActive;
  }

  // ---- Primitives --------------------------------------------------------------------------
  async function imMap(payload) {
    const spec = payload.spec;
    if (!spec || spec.kind !== "im") return { ok: false, error: "E_NO_SPEC", code: "E_NO_SPEC" };
    const rd = resolveDoc(spec, payload);
    const fr = rd.frame;
    const inputSel = (spec.input && spec.input.selector) || "";
    const rootDoc = rd.doc || document;
    const inputCount = inputSel ? qsa(rootDoc, inputSel).length : 0;
    const inEl = inputSel ? qs(rootDoc, inputSel) : null;
    const base = {
      spec_id: spec.id, spec_version: Number(spec.version || 1), url: location.href, frame: fr,
      virtualized: !!(spec.list && spec.list.virtualized), input: {
        selector: inputSel, found: inputCount > 0, count: inputCount,
        tag: inEl ? String(inEl.tagName || "").toLowerCase() : "",
        input_type: inEl ? String(inEl.getAttribute("type") || "") : "",
        contenteditable: inEl ? (inEl.getAttribute("contenteditable") === "true" || inEl.isContentEditable) : false
      }
    };
    if (!spec.list || !spec.list.item || !spec.thread || !spec.thread.bubble) {
      return Object.assign(base, { ok: false, error: "E_NO_SPEC", code: "E_NO_SPEC", message: "spec missing list.item or thread.bubble" });
    }
    if (!fr.found) return Object.assign(base, { ok: false, error: "E_FRAME", code: "E_FRAME", message: "frame not found: " + fr.selector });
    if (fr.cross_origin && !rd.doc) {
      return Object.assign(base, {
        ok: true, cross_origin: true,
        selector_hits: { list_item: 0, bubble: 0, name: 0, unread: 0, input: 0, watch_target: 0 },
        list: { item_count: 0, scroll_height: 0, client_height: 0, virtualized_hint: false },
        thread: { bubble_count: 0, stable_ms: Number(spec.thread.stableMs || 600) },
        watch_target_count: 0
      });
    }
    const box = scrollContainerOf(rd.doc, spec);
    const itemCount = qsa(rd.doc, spec.list.item).length;
    const bubbleCount = qsa(rd.doc, spec.thread.bubble).length;
    let watchTargetCount = 0;
    if (spec.watch && spec.watch.target) {
      for (const sel of String(spec.watch.target).split(/[,|]/)) { const s = sel.trim(); if (s) watchTargetCount += qsa(rd.doc, s).length; }
    }
    const sh = box ? box.scrollHeight : 0, ch = box ? box.clientHeight : 0;
    return Object.assign(base, {
      ok: true, cross_origin: false,
      selector_hits: {
        list_item: itemCount, bubble: bubbleCount,
        name: spec.list.name ? qsa(rd.doc, spec.list.name).length : 0,
        unread: spec.list.unread ? qsa(rd.doc, spec.list.unread).length : 0,
        last: spec.list.last ? qsa(rd.doc, spec.list.last).length : 0,
        input: inputCount
      },
      list: {
        item_count: itemCount, scroll_height: sh, client_height: ch,
        virtualized_hint: !!(sh > ch * 1.5 && itemCount > 0 && itemCount < sh / 20)
      },
      thread: { bubble_count: bubbleCount, stable_ms: Number(spec.thread.stableMs || 600), current_peer_key: currentPeerKey(rd.doc, spec) },
      watch_target_count: watchTargetCount
    });
  }

  async function scrollStepAndSettle(box, spec) {
    const sc = (spec.list && spec.list.scroll) || {};
    const stepPx = Number(sc.step) > 0 ? Number(sc.step) : 600;
    const stableMs = Math.min(300, Math.max(60, Number(sc.stableMs) || 80));
    const prevTop = box ? box.scrollTop : 0;
    if (box) {
      const maxTop = Math.max(0, box.scrollHeight - box.clientHeight);
      box.scrollTop = Math.min(maxTop, prevTop + stepPx);
    }
    const afterTop = box ? box.scrollTop : 0;
    if (box && Math.abs(afterTop - prevTop) < 1 && box.scrollHeight > box.clientHeight + 2) {
      // Fallback for scroll containers listening to wheel instead of scrollTop mutation.
      try {
        const win = box.ownerDocument.defaultView || window;
        box.dispatchEvent(new win.WheelEvent("wheel", { deltaY: stepPx, bubbles: true, cancelable: true }));
      } catch (_) {}
    }
    await spinUntil(stableMs, () => {
      const items = qsa(box && box.ownerDocument, spec.list.item);
      let s = items.length + ":" + (box ? Math.round(box.scrollTop) : 0) + ":";
      for (let i = 0; i < items.length; i++) s += (items[i].getAttribute("data-peer") || items[i].getAttribute("data-key") || items[i].id || "") + ",";
      return s;
    });
    return { moved: Math.abs((box ? box.scrollTop : 0) - prevTop) > 1, scrollTop: box ? box.scrollTop : 0, prevTop };
  }

  async function imList(payload) {
    const spec = payload.spec;
    if (!spec || !spec.list || !spec.list.item) return { ok: false, error: "E_NO_SPEC", code: "E_NO_SPEC" };
    const rd = resolveDoc(spec, payload);
    if (rd.frame && !rd.frame.found) return { ok: false, error: "E_FRAME", code: "E_FRAME" };
    if (!rd.doc) return { ok: false, error: "E_FRAME", code: "E_FRAME", cross_origin: true };
    const doc = rd.doc;
    const limit = Number(payload.limit) > 0 ? Math.min(1000, Number(payload.limit)) : 50;
    const search = String(payload.search || "").trim();
    const scList = (spec.list && spec.list.search) || {};
    let listSearchInput = null, listOrigQ = null;
    const sLower = search.toLowerCase();
    const box = scrollContainerOf(doc, spec);
    const origTop = box ? box.scrollTop : 0;
    if (search && scList.selector) {
      listSearchInput = qs(doc, scList.selector);
      if (listSearchInput) {
        listOrigQ = String(listSearchInput.value == null ? "" : listSearchInput.value);
        setSearchInputValue(listSearchInput, search);
        const lWait = Number(scList.settleMs) > 0 ? Math.min(800, Number(scList.settleMs)) : 240;
        await spinUntil(lWait, null);
      }
    }
    const maxPages = Math.min(200, Math.max(1, (listSearchInput ? 1 : Number((spec.list.scroll && spec.list.scroll.maxPages) || 20))));
    const order = [], byKey = new Map();
    let pages = 0, noNewStreak = 0, stuck = false, stoppedBy = "bottom";

    const harvest = () => {
      let added = 0;
      const els = qsa(doc, spec.list.item);
      for (const el of els) {
        const p = peerFromEl(el, spec);
        if (!p) continue;
        if (!byKey.has(p.peer_key)) { byKey.set(p.peer_key, p); order.push(p.peer_key); added++; }
        else byKey.set(p.peer_key, p);
      }
      return added;
    };
    const matches = () => {
      if (!search) return order.map(k => byKey.get(k));
      const exact = [], partial = [];
      for (const k of order) {
        const p = byKey.get(k);
        const pkL = String(p.peer_key).toLowerCase(), nmL = String(p.name || "").toLowerCase();
        if (pkL === sLower || nmL === sLower) exact.push(p);
        else if (pkL.indexOf(sLower) >= 0 || nmL.indexOf(sLower) >= 0) partial.push(p);
      }
      return exact.length ? exact.concat(partial) : partial;
    };

    try {
      for (let p = 1; p <= maxPages; p++) {
        pages = p;
        const beforeCount = order.length;
        harvest();
        if (search) {
          const m = matches();
          if (m.length > 0) { stoppedBy = "search"; break; }
        } else if (order.length >= limit) { stoppedBy = "limit"; break; }
        if (p === maxPages) { stoppedBy = "max_pages"; break; }
        const st = await scrollStepAndSettle(box, spec);
        harvest();
        const grew = order.length > beforeCount;
        const atBottom = !box || (box.scrollTop + box.clientHeight >= box.scrollHeight - 4);
        if (!st.moved && !grew) noNewStreak++; else noNewStreak = 0;
        if (noNewStreak >= 3 || (atBottom && !grew)) {
          if (atBottom) { stoppedBy = "bottom"; break; }
          stuck = true; stoppedBy = "E_LIST_STUCK"; break;
        }
      }
      const listOut = matches().slice(0, limit).map(p => Object.assign({}, p));
      if (stuck) {
        return { ok: false, error: "E_LIST_STUCK", code: "E_LIST_STUCK", peers: listOut, count: listOut.length, pages, scanned: order.length, found: listOut.length > 0 };
      }
      const out = { ok: true, peers: listOut, count: listOut.length, pages, scanned: order.length, stopped_by: stoppedBy };
      if (search) out.found = listOut.length > 0;
      return out;
    } finally {
      try { if (box) box.scrollTop = origTop; } catch (_) {}
      if (listSearchInput && listOrigQ !== null) { try { setSearchInputValue(listSearchInput, listOrigQ); } catch (_) {} }
    }
  }

  // Optional spec.list.search: find peers via the page's own conversation search box when a huge live
  // virtualized list re-orders faster than blind pixel-step scrolling can scan it (default: disabled).
  // keySegment {separator, index} extracts a canonical query/id segment from peer_key for typing & matching.
  function peerSearchQueryOf(peerKey, spec) {
    const sc = (spec.list && spec.list.search) || {};
    const seg = sc.keySegment;
    if (seg && seg.separator !== undefined && seg.separator !== null && Number(seg.index) >= 0) {
      const parts = String(peerKey || "").split(String(seg.separator));
      const idx = Number(seg.index);
      if (idx < parts.length && parts[idx]) return parts[idx];
    }
    return String(peerKey || "");
  }
  function peerKeyEq(a, b, spec) {
    const sa = String(a || ""), sb = String(b || "");
    if (sa === sb) return true;
    const sc = (spec.list && spec.list.search) || {};
    const seg = sc.keySegment;
    if (sc.matchBySegment && seg && seg.separator !== undefined && seg.separator !== null && sa && sb) {
      return peerSearchQueryOf(sa, spec) === peerSearchQueryOf(sb, spec);
    }
    return false;
  }
  function setSearchInputValue(el, val) {
    if (!el) return false;
    try {
      const win = el.ownerDocument.defaultView || window;
      const proto = el.tagName === "TEXTAREA" ? win.HTMLTextAreaElement.prototype : win.HTMLInputElement.prototype;
      const d = proto && Object.getOwnPropertyDescriptor(proto, "value");
      if (d && d.set) d.set.call(el, val); else el.value = val;
      el.dispatchEvent(new win.Event("input", { bubbles: true }));
      el.dispatchEvent(new win.Event("change", { bubbles: true }));
      return true;
    } catch (_) { try { el.value = val; } catch (__) {} return false; }
  }

  async function findPeerEl(doc, spec, peerKey, timeoutMs) {
    const findNow = () => {
      const items = qsa(doc, spec.list.item);
      for (const el of items) {
        if (peerKeyOf(el, spec) === peerKey) return el;
      }
      const sc0 = (spec.list && spec.list.search) || {};
      if (sc0.matchBySegment && sc0.keySegment) {
        for (const el of items) {
          if (peerKeyEq(peerKeyOf(el, spec), peerKey, spec)) return el;
        }
      }
      return null;
    };
    let el = findNow();
    if (el) return el;
    const sc = (spec.list && spec.list.search) || {};
    let searchUsed = false;
    let origQ = null, inEl = null;
    if (sc.selector) {
      try { inEl = qs(doc, sc.selector); } catch (_) { inEl = null; }
      if (inEl) {
        origQ = String(inEl.value == null ? "" : inEl.value);
        if (setSearchInputValue(inEl, peerSearchQueryOf(peerKey, spec))) {
          searchUsed = true;
          const qTimeout = Math.min(Number(timeoutMs) > 0 ? Number(timeoutMs) : 5000, 8000);
          const qEnd = Date.now() + Math.max(300, qTimeout);
          const waitMs = Number(sc.settleMs) > 0 ? Math.min(500, Number(sc.settleMs)) : 200;
          while (Date.now() < qEnd) {
            await spinUntil(Math.min(waitMs, 120), null);
            el = findNow();
            if (el) break;
          }
        }
      }
    }
    if (el) {
      // Keep filter applied by default so the target row remains mounted in virtualized DOM
      // for currentPeerKey / imRead / imSend peer verification (spec.list.search.clearAfter=true overrides).
      if (sc.clearAfter === true && inEl && origQ !== null) {
        // Defer restoring filter text until AFTER imOpen finishes clicking the target row (avoid detaching el early).
        try { inEl.dataset.bpPendingRestore = origQ; } catch (_) {}
      }
      return el;
    }
    if (searchUsed && inEl && origQ !== null) {
      setSearchInputValue(inEl, origQ);
      await spinUntil(140, null);
    }
    const box = scrollContainerOf(doc, spec);
    const origTop = box ? box.scrollTop : 0;
    const maxPages = Math.min(200, Math.max(1, Number((spec.list.scroll && spec.list.scroll.maxPages) || 20)));
    const deadline = Date.now() + Math.min(Number(timeoutMs) > 0 ? Number(timeoutMs) : 12000, 15000);
    try {
      for (let p = 1; p <= maxPages && Date.now() < deadline; p++) {
        const st = await scrollStepAndSettle(box, spec);
        el = findNow();
        if (el) return el;
        const atBottom = !box || (box.scrollTop + box.clientHeight >= box.scrollHeight - 4);
        if (atBottom && !st.moved) break;
        if (!box) break;
      }
      return null;
    } finally {
      if (!el) { try { if (box) box.scrollTop = origTop; } catch (_) {} }
    }
  }

  async function imOpen(payload) {
    const spec = payload.spec;
    if (!spec || !spec.list || !spec.thread) return { ok: false, error: "E_NO_SPEC", code: "E_NO_SPEC" };
    const rd = resolveDoc(spec, payload);
    if (rd.frame && !rd.frame.found) return { ok: false, error: "E_FRAME", code: "E_FRAME" };
    if (!rd.doc) return { ok: false, error: "E_FRAME", code: "E_FRAME", cross_origin: true };
    const doc = rd.doc;
    const peerKey = String(payload.peer_key || "");
    if (!peerKey) return { ok: false, error: "E_PEER_NOT_FOUND", code: "E_PEER_NOT_FOUND" };
    const t0 = Date.now();
    const prevActive = doc.activeElement || document.activeElement;
    const origSig = threadSig(qsa(doc, spec.thread.bubble), spec);
    const myJobId = String(payload._job_id || payload.job_id || "");
    const el = await findPeerEl(doc, spec, peerKey, payload.find_timeout_ms);
    if (!el) return Object.assign({ ok: false, error: "E_PEER_NOT_FOUND", code: "E_PEER_NOT_FOUND", peer_key: peerKey, active_restored: restoreFocus(doc, prevActive) });
    try { el.scrollIntoView({ block: "nearest" }); } catch (_) {}
    await spinUntil(40, null);
    try {
      const win = doc.defaultView || window;
      for (const type of ["pointerover", "pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
        const Ev = type.indexOf("pointer") === 0 ? (win.PointerEvent || win.MouseEvent) : win.MouseEvent;
        el.dispatchEvent(new Ev(type, { bubbles: true, cancelable: true, composed: true, view: win }));
      }
    } catch (_) {
      try { el.click(); } catch (__) {}
    }
    const clickDoneAt = Date.now();
    const minSettleMs = Math.min(2500, Math.max(0, Number(spec.thread.minSettleMs) || 0));
    const stableMs = Math.min(5000, Math.max(80, Number(spec.thread.stableMs) || 600));
    const hardDeadline = Date.now() + Math.min(Number(payload.timeout_ms) > 0 ? Number(payload.timeout_ms) : 8000, 12000);
    let lastSig = null, lastChange = Date.now(), stableOk = false;
    while (Date.now() < hardDeadline) {
      if (myJobId && await isImCancelled(myJobId)) { restoreFocus(doc, prevActive); return { ok: false, error: "cancelled", code: "E_CANCELLED", cancelled: true }; }
      const bList = qsa(doc, spec.thread.bubble);
      const sig = threadSig(bList, spec);
      if (sig !== lastSig) { lastSig = sig; lastChange = Date.now(); }
      const curPeer = currentPeerKey(doc, spec);
      const curPeerOk = (!peerKey || peerKeyEq(curPeer, peerKey, spec));
      // 切会话后空列表常是「清空旧会话、尚未渲染新会话」的中间态：只有非空签名变化才用 stableMs 判稳，空/未变化须更长静默窗口
      const nonEmptyChanged = (bList.length > 0 && sig !== origSig);
      const needQuietMs = nonEmptyChanged ? stableMs : Math.max(stableMs * 4, 3000);
      // v0.37.4 opt-in thread.minSettleMs: keep listening for late async history fetch rendering (e.g. cached 1 bubble -> full history)
      if (curPeerOk && Date.now() - lastChange >= needQuietMs && Date.now() - clickDoneAt >= minSettleMs) { stableOk = true; break; }
      await yieldMacro();
    }
    const bubbles = qsa(doc, spec.thread.bubble);
    if (!stableOk) {
      // Allow genuinely empty thread once header points to peer and DOM quiet.
      const cur = currentPeerKey(doc, spec);
      if (!(bubbles.length === 0 && cur === peerKey && Date.now() - lastChange >= stableMs)) {
        restoreFocus(doc, prevActive);
        return { ok: false, error: "E_THREAD_UNSTABLE", code: "E_THREAD_UNSTABLE", peer_key: peerKey, thread_ready_ms: Date.now() - t0 };
      }
    }
    if (!root.__yhIM_STATE) root.__yhIM_STATE = { opened: {} };
    if (!root.__yhIM_STATE.opened) root.__yhIM_STATE.opened = {};
    root.__yhIM_STATE.opened[spec.id] = peerKey;
    const readyMs = Date.now() - t0;
    const activeRestored = restoreFocus(doc, prevActive);
    try {
      const scEnd = (spec.list && spec.list.search) || {};
      const pendingQ = scEnd.selector ? qs(doc, scEnd.selector) : null;
      if (pendingQ && pendingQ.dataset && pendingQ.dataset.bpPendingRestore !== undefined) {
        const origRestore = pendingQ.dataset.bpPendingRestore;
        delete pendingQ.dataset.bpPendingRestore;
        setSearchInputValue(pendingQ, origRestore);
      }
    } catch (_) {}
    return { ok: true, peer_key: peerKey, thread_ready_ms: readyMs, bubble_count: bubbles.length, active_restored: activeRestored };
  }

  async function imRead(payload) {
    const spec = payload.spec;
    if (!spec || !spec.thread) return { ok: false, error: "E_NO_SPEC", code: "E_NO_SPEC" };
    const peerKey = String(payload.peer_key || "");
    if (!peerKey) return { ok: false, error: "E_PEER_NOT_FOUND", code: "E_PEER_NOT_FOUND" };
    const limit = payload.limit === 0 ? 0 : (Number(payload.limit) > 0 ? Math.min(500, Number(payload.limit)) : 30);
    const beforeTs = payload.before_ts != null && Number(payload.before_ts) > 0 ? normTs(Number(payload.before_ts)) : null;
    const rd = resolveDoc(spec, payload);
    if (rd.doc) {
      const activePeer = currentPeerKey(rd.doc, spec);
      if (!peerKeyEq(activePeer, peerKey, spec) || (root.__yhIM_STATE && root.__yhIM_STATE.opened && !peerKeyEq(root.__yhIM_STATE.opened[spec.id], peerKey, spec))) {
        const o = await imOpen({ spec, peer_key: peerKey, frame_id: payload.frame_id, timeout_ms: payload.timeout_ms });
        if (!o.ok) return o;
      }
    }
    const doc = rd.doc || document;
    const bubbles = qsa(doc, spec.thread.bubble || ".msg");
    const envId = payload.env_id || "";
    const seen = new Set();
    const all = [];
    for (let i = 0; i < bubbles.length; i++) {
      if (forbidHit(bubbles[i], spec)) continue;
      const m = msgFromBubble(bubbles[i], spec, peerKey, i, envId);
      if (seen.has(m.message_id)) continue;  // 3rd dedupe layer: message_id inside model
      seen.add(m.message_id);
      if (beforeTs != null && m.ts > 0 && m.ts >= beforeTs) continue;
      all.push(m);
    }
    const total = all.length;
    const slice = limit > 0 ? all.slice(Math.max(0, all.length - limit)) : all;
    let t0 = 0, t1 = 0;
    for (const m of slice) if (m.ts) { if (!t0 || m.ts < t0) t0 = m.ts; if (m.ts > t1) t1 = m.ts; }
    const out = { ok: true, peer_key: peerKey, messages: slice, has_more: total > slice.length, loaded_span: [t0, t1], count: slice.length };
    if (limit > 0 && slice.length && limit > slice.length) out.has_more = false;
    return out;
  }


  // ---------------- SPEC-004 im_send（M4 受控发送；仅中心策略引擎派发） ----------------
  function normForHash(text, spec) {
    return String(redactText(String(text == null ? "" : text), redactRules(spec)) || "").replace(/\s+/g, " ").trim();
  }
  function normComposer(s) { return String(s == null ? "" : s).replace(/\s+/g, " ").trim(); }
  function composerVal(el) {
    if (!el) return "";
    if (el.tagName === "TEXTAREA" || el.tagName === "INPUT") return String(el.value || "");
    return String(el.textContent !== undefined ? el.textContent : (el.innerText || ""));
  }
  function setComposerValue(el, text, mode) {
    const m = mode || (el.tagName === "INPUT" ? "input" : el.tagName === "TEXTAREA" ? "textarea" : "contenteditable");
    try { el.focus(); } catch (_) {}
    if (m === "input" || m === "textarea" || el.tagName === "INPUT" || el.tagName === "TEXTAREA") {
      const proto = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
      const desc = proto && Object.getOwnPropertyDescriptor(proto, "value");
      if (desc && desc.set) desc.set.call(el, text); else el.value = text;
    } else {
      try { el.textContent = text; } catch (_) {}
    }
    let evIn;
    try { evIn = new InputEvent("input", { bubbles: true, cancelable: false, inputType: "insertText", data: String(text) }); }
    catch (_) { evIn = new Event("input", { bubbles: true }); }
    el.dispatchEvent(evIn);
    try { el.dispatchEvent(new Event("change", { bubbles: true })); } catch (_) {}
  }
  function firePointerClick(el) {
    const opts = { bubbles: true, cancelable: true, view: window, detail: 1, button: 0 };
    for (const t of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"]) {
      el.dispatchEvent(new MouseEvent(t, opts));
    }
  }
  function fireEnterKey(el) {
    for (const t of ["keydown", "keypress", "keyup"]) {
      el.dispatchEvent(new KeyboardEvent(t, { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true, cancelable: true, view: window }));
    }
  }
  async function isImCancelled(jobId) {
    if (!jobId) return false;
    try {
      const r = await chrome.storage.local.get({ imSendCancel: {} });
      const m = r.imSendCancel || {};
      return !!m[jobId];
    } catch (_) { return false; }
  }
  async function imActRead(jobId) {
    if (!jobId) return null;
    try { const r = await chrome.storage.local.get({ imSendAct: {} }); return (r.imSendAct || {})[jobId] || null; }
    catch (_) { return null; }
  }
  async function imActWrite(jobId, patch) {
    if (!jobId) return;
    try {
      const r = await chrome.storage.local.get({ imSendAct: {} });
      const m = Object.assign({}, r.imSendAct || {});
      const prev = m[jobId] || {};
      const next = Object.assign({}, prev, patch, { updated: Date.now() });
      m[jobId] = next;
      const ks = Object.keys(m);
      if (ks.length > 200) {
        ks.sort((a, b) => (m[a].updated || 0) - (m[b].updated || 0));
        for (const k of ks.slice(0, ks.length - 200)) delete m[k];
      }
      await chrome.storage.local.set({ imSendAct: m });
    } catch (_) {}
  }

  async function imSend(payload) {
    payload = payload || {};
    const spec = payload.spec;
    if (!spec || !spec.input || !spec.input.selector) return { ok: false, error: "E_NO_INPUT", code: "E_NO_INPUT", retryable: false };
    const peerKey = String(payload.peer_key || "");
    if (!peerKey) return { ok: false, error: "E_PEER_REQUIRED", code: "E_PEER_REQUIRED", retryable: false };
    const text = String(payload.text == null ? "" : payload.text);
    if (!text.trim()) return { ok: false, error: "E_TEXT_REQUIRED", code: "E_TEXT_REQUIRED", retryable: false };
    const dedupeKey = String(payload.dedupe_key || "");
    if (!dedupeKey) return { ok: false, error: "E_DEDUPE_REQUIRED", code: "E_DEDUPE_REQUIRED", retryable: false };
    const jobId = String(payload._job_id || payload.job_id || "");
    const limits = (payload.limits && typeof payload.limits === "object") ? payload.limits : {};
    const maxLen = Number(limits.maxMsgLen != null ? limits.maxMsgLen : 500);
    if (maxLen > 0 && text.trim().length > maxLen) return { ok: false, error: "E_LIMIT", code: "E_LIMIT", limit: "maxMsgLen", retryable: false };
    const lowText = text.toLowerCase();
    for (const w of (Array.isArray(payload.forbid_words) ? payload.forbid_words : [])) {
      if (w && lowText.indexOf(String(w).toLowerCase()) >= 0) return { ok: false, error: "E_FORBIDDEN_TEXT", code: "E_FORBIDDEN_TEXT", retryable: false };
    }
    for (const rx of (Array.isArray(payload.forbid_regex) ? payload.forbid_regex : [])) {
      try { if (rx && new RegExp(rx).test(text)) return { ok: false, error: "E_FORBIDDEN_TEXT", code: "E_FORBIDDEN_TEXT", retryable: false }; } catch (_) {}
    }

    const rd = resolveDoc(spec, payload);
    if (!rd.doc) return { ok: false, error: "E_FRAME", code: "E_FRAME", retryable: false };
    const doc = rd.doc;
    const prevActive = doc.activeElement || document.activeElement;
    const inputCfg = spec.input || {};
    const mode = inputCfg.mode || "auto";
    const targetNorm = normForHash(text, spec);          // 气泡哈希匹配用（双侧同样脱敏，不泄原文）
    const targetInputNorm = normComposer(text);          // 输入框回读比对必须用未脱敏原文归一化，否则含手机号/邮箱时永远误报 E_INPUT_REJECTED
    const th = "sha256:" + sha256Hex(targetNorm);
    const preview = summaryText(text, 40);

    const cancelBefore = () => ({ ok: false, error: "cancelled", cancelled: true, code: "E_CANCELLED", phase: "before_act", retryable: false });

    try {
      // 1) 取消检查（打开会话前）
      if (await isImCancelled(jobId)) return cancelBefore();

      // 2) 切会话并等稳定
      const o = await imOpen({ spec, peer_key: peerKey, env_id: payload.env_id || "", frame_id: payload.frame_id, _job_id: jobId,
        timeout_ms: Number(payload.open_timeout_ms) || 10000, find_timeout_ms: Number(payload.find_timeout_ms) || 12000 });
      if (await isImCancelled(jobId) || (o && o.cancelled)) {
        await imActWrite(jobId, { ts: 0, state: "not_sent", cancelled: true, updated: Date.now() });
        return cancelBefore();
      }
      if (!o || !o.ok) return { ok: false, error: (o && (o.code || o.error)) || "E_OPEN_FAILED", code: (o && (o.code || o.error)) || "E_OPEN_FAILED", retryable: true };

      const doc2 = resolveDoc(spec, payload).doc || doc;
      const activePeer = currentPeerKey(doc2, spec);
      if (activePeer && !peerKeyEq(activePeer, peerKey, spec)) {
        return { ok: false, error: "E_PEER_MISMATCH", code: "E_PEER_MISMATCH", retryable: false, active_peer: activePeer, peer_key: peerKey };
      }

      // 3) 发送前基线（已有匹配气泡数与 id 集合）
      const bubbleSel = (spec.thread && spec.thread.bubble) || ".msg";
      const envId = String(payload.env_id || "") || (await getEnvId());
      const preBubbles = qsa(doc2, bubbleSel);
      const preIds = new Set();
      let preMatchCount = 0;
      for (let i = 0; i < preBubbles.length; i++) {
        const b = preBubbles[i];
        if (forbidHit(b, spec)) continue;
        const m = msgFromBubble(b, spec, peerKey, i, envId);
        preIds.add(m.message_id);
        if (m.from_me && normForHash(m.text, spec) === targetNorm) preMatchCount++;
      }

      // 4) 写输入框并校验文本真的进去了
      const el = qs(doc2, inputCfg.selector);
      if (!el) return { ok: false, error: "E_NO_INPUT", code: "E_NO_INPUT", retryable: false };
      const composerMode = mode !== "auto" ? mode : (el.tagName === "INPUT" ? "input" : el.tagName === "TEXTAREA" ? "textarea" : "contenteditable");
      const prevComposer = composerVal(el);
      if (payload.commit_only) {
        if (preMatchCount > 0) {
          await imActWrite(jobId, { ts: 0, state: "not_sent", already_sent: true, updated: Date.now() });
          return { ok: true, already_confirmed: true, peer_key: peerKey, message_id: null, spec_id: spec.id, spec_version: spec.version || 1,
                   how: "commit_only_precheck_existing_bubble", receipt: { state: "sent", text_hash: th, chars: text.length, at: Math.floor(Date.now() / 1000), message_id: null, preview, evidence: "already_present_before_commit" } };
        }
        if (normComposer(prevComposer) !== targetInputNorm) {
          await imActWrite(jobId, { ts: 0, state: "not_sent", updated: Date.now() });
          return { ok: false, error: "E_COMPOSER_CHANGED", code: "E_COMPOSER_CHANGED", error_code: "E_COMPOSER_CHANGED",
                   message: "composer text changed since draft; commit_only refused to click", retryable: false, unknown: false, peer_key: peerKey,
                   receipt: { state: "not_sent", text_hash: th, chars: text.length, at: Math.floor(Date.now() / 1000), preview, evidence: "composer_text_changed_before_commit" } };
        }
      } else {
      setComposerValue(el, text, composerMode);
      await spinUntil(120, () => normComposer(composerVal(el)) === targetInputNorm || null);
      let okInput = normComposer(composerVal(el)) === targetInputNorm;
      if (!okInput) {
        try {
          el.focus();
          if (composerMode === "contenteditable") {
            const sel = window.getSelection && window.getSelection();
            const r = doc2.createRange(); r.selectNodeContents(el); sel.removeAllRanges(); sel.addRange(r);
          }
          if (typeof doc2.execCommand === "function") doc2.execCommand("insertText", false, text);
        } catch (_) {}
        okInput = normComposer(composerVal(el)) === targetInputNorm;
      }

      // 4b) 写入后、派发发送事件前取消：恢复输入框原值，不产生任何发送事件
      if (await isImCancelled(jobId)) {
        if (!payload.commit_only) setComposerValue(el, prevComposer, composerMode);
        await imActWrite(jobId, { ts: 0, state: "not_sent", cancelled: true, updated: Date.now() });
        return Object.assign(cancelBefore(), { draft_restored: true });
      }
      if (!okInput) {
        setComposerValue(el, prevComposer, composerMode);
        if (!payload.commit_only) setComposerValue(el, prevComposer, composerMode);
        return { ok: false, error: "E_INPUT_REJECTED", code: "E_INPUT_REJECTED", retryable: false };
      }
      }

      // 5) 写副作用锚点 + 5b) 派发发送动作（BP_STUCK_GUARD_V1：支持可信 CDP 点击/回车、禁用按钮识别、有限次安全重试与 manual_copy 模式）
      const sendBtnSel = inputCfg.sendButton || ((typeof inputCfg.send === "string" && inputCfg.send.indexOf("button:") === 0) ? inputCfg.send.slice(7) : "");
      const _imTabId = Number(payload.tab_id || 0) || 0;
      const useTrustedInput = inputCfg.trustedInput !== false;
      let clickCount = 0, lastActAt = 0, useTrustedUsed = false, lastActTrusted = false, lastBtnDisabled = false, how = "";

      function _imBtnDisabled(b) {
        if (!b) return true;
        try {
          if (b.disabled === true || b.getAttribute("disabled") != null) return true;
          const ad = String(b.getAttribute("aria-disabled") || "").toLowerCase();
          if (ad === "true") return true;
          const cls = String(b.className || "");
          if (/(^|\s)(disabled|is-disabled|ant-btn-disabled|el-button--disabled|btn-disabled)(\s|$)/.test(cls)) return true;
        } catch (_) {}
        return false;
      }
      async function imTrustedAct(msgObj) {
        if (!useTrustedInput || !_imTabId) return false;
        try {
          if (!chrome || !chrome.runtime || !chrome.runtime.sendMessage) return false;
          const r = await chrome.runtime.sendMessage(Object.assign({ type: "imTrustedAct", tab_id: _imTabId }, msgObj));
          return !!(r && r.ok && r.trusted);
        } catch (_) { return false; }
      }
      function _absPointInPage(targetEl) {
        try {
          const r = targetEl.getBoundingClientRect();
          if (!r || (r.width <= 0 && r.height <= 0)) return null;
          let x = r.left + r.width / 2, y = r.top + r.height / 2;
          let win = targetEl.ownerDocument && targetEl.ownerDocument.defaultView ? targetEl.ownerDocument.defaultView : window;
          let guard = 0;
          while (win && win !== win.top && guard < 10) {
            const fe = win.frameElement;
            if (!fe) break;
            const fr = fe.getBoundingClientRect();
            x += fr.left + (Number(fe.clientLeft) || 0);
            y += fr.top + (Number(fe.clientTop) || 0);
            win = win.parent; guard++;
          }
          return { x: Math.round(x), y: Math.round(y) };
        } catch (_) { return null; }
      }
      async function doClickTrusted(btnEl) {
        let okT = false;
        const pt = _absPointInPage(btnEl);
        if (pt && pt.x > 0 && pt.y > 0) {
          okT = await imTrustedAct({ action: "click", x: pt.x, y: pt.y });
        }
        if (!okT) {
          try { firePointerClick(btnEl); } catch (_) {}
        }
        return okT;
      }
      async function doEnterTrusted(inputEl) {
        try { inputEl.focus(); } catch (_) {}
        const okT = await imTrustedAct({ action: "key", key: "Enter" });
        if (!okT) {
          try { fireEnterKey(inputEl); } catch (_) {}
        }
        return okT;
      }

      // 5a) 人工复制模式（「复制草稿→粘贴到目标 IM 客户端」页面）：绝不把复制按钮当成发送按钮并谎报未发送/超时
      const btnSelFirst = sendBtnSel ? qs(doc2, sendBtnSel) : null;
      const btnTxtFirst = btnSelFirst ? String(btnSelFirst.innerText || btnSelFirst.textContent || "").trim() : "";
      const manualCopyMode = String(inputCfg.sendMode || "").toLowerCase() === "manual_copy" || inputCfg.copyOnly === true
        || (typeof inputCfg.send !== "string" && /复制/.test(btnTxtFirst) && !/发送/.test(btnTxtFirst))
        || (sendBtnSel && /复制/.test(btnTxtFirst) && !/发送/.test(btnTxtFirst));
      if (manualCopyMode) {
        await imActWrite(jobId, { ts: 0, state: "not_sent", manual_copy: true, updated: Date.now() });
        if (btnSelFirst && !_imBtnDisabled(btnSelFirst)) {
          if (await isImCancelled(jobId)) return cancelBefore();
          try { firePointerClick(btnSelFirst); } catch (_) {}
          return {
            ok: true, manual_copy: true, peer_key: peerKey, message_id: null, spec_id: spec.id, spec_version: spec.version || 1,
            how: "copy_button",
            receipt: { state: "copied", text_hash: th, chars: text.length, at: Math.floor(Date.now() / 1000), message_id: null, preview, evidence: "manual_copy_button_clicked" }
          };
        }
        return {
          ok: false, manual_copy: true, error: "E_COPY_BUTTON_UNAVAILABLE", code: "E_COPY_BUTTON_UNAVAILABLE", error_code: "E_COPY_BUTTON_UNAVAILABLE",
          message: "copy button unavailable; text remains in draft box", retryable: false, unknown: false, peer_key: peerKey,
          receipt: { state: "typed", text_hash: th, chars: text.length, at: Math.floor(Date.now() / 1000), message_id: null, preview,
                     evidence: btnSelFirst ? "copy_button_disabled" : "copy_button_not_found" }
        };
      }

      await imActWrite(jobId, { ts: Date.now(), state: "sending", peer_key: peerKey, text_hash: th, chars: text.length, env_id: envId });

      if (sendBtnSel) {
        const btn = qs(doc2, sendBtnSel);
        if (!btn) {
          // 尚未派发任何发送动作（尚未点击按钮），保留锚点供幂等/取消识别，返回明确未发送错误
          await imActWrite(jobId, { state: "not_sent" });
          return { ok: false, error: "E_SEND_BUTTON_NOT_FOUND", code: "E_SEND_BUTTON_NOT_FOUND", retryable: false };
        }
        how = "button";
        if (_imBtnDisabled(btn)) {
          // 按钮当前禁用（防抖/附件上传中等）：不点禁用按钮，交给确认窗口在按钮变可用时再点
          lastBtnDisabled = true;
        } else {
          lastActTrusted = await doClickTrusted(btn);
          clickCount = 1; lastActAt = Date.now(); useTrustedUsed = lastActTrusted;
        }
      } else {
        how = "enter";
        lastActTrusted = await doEnterTrusted(el);
        clickCount = 1; lastActAt = Date.now(); useTrustedUsed = lastActTrusted;
      }

      // 6) 确认窗口（不靠单一固定 sleep：检查新出现/多出来的我方气泡文本归一化一致，且稳定 stableMs）
      const confirmCfg = inputCfg.confirm || {};
      const strategy = confirmCfg.strategy || "last_outgoing_contains";
      const stableMs = Number(confirmCfg.stableMs != null ? confirmCfg.stableMs : 600);
      const timeoutMs = Math.max(500, Math.min(12000, Number(payload.confirm_timeout_ms) || Number(confirmCfg.timeoutMs) || 8000));
      const deadline = Date.now() + timeoutMs;
      let firstSeenAt = 0, firstSeenMid = "";
      const maxActs = payload.commit_only ? 2 : Math.max(1, Math.min(4, Number(inputCfg.maxActs != null ? inputCfg.maxActs : 3)));
      let stoppedComposerChange = false;

      const cancelledAfter = async (evidence) => {
        const resObj = {
          ok: false, error: "cancelled_after_send", code: "E_UNKNOWN", error_code: "E_UNKNOWN",
          cancelled: true, cancelled_after_send: true, unknown: true, phase: "after_act", retryable: false,
          peer_key: peerKey,
          receipt: { state: "unknown", text_hash: th, chars: text.length, at: Math.floor(Date.now() / 1000), message_id: null, preview, evidence: evidence || "send_dispatched_cancel_before_receipt" }
        };
        await imActWrite(jobId, { state: "done", ok: false, result: resObj });
        return resObj;
      };

      while (Date.now() < deadline) {
        if (await isImCancelled(jobId)) return await cancelledAfter("send_dispatched_cancel_before_receipt");
        const bubbles = qsa(doc2, bubbleSel);
        const matches = [];
        for (let i = 0; i < bubbles.length; i++) {
          const b = bubbles[i];
          if (forbidHit(b, spec)) continue;
          const m = msgFromBubble(b, spec, peerKey, i, envId);
          if (m.from_me && normForHash(m.text, spec) === targetNorm) matches.push(m);
        }
        const curVal = normComposer(composerVal(el));
        let hit = null;
        if (strategy === "composer_cleared") {
          if (curVal === "" && text.length > 0) hit = matches.length ? matches[matches.length - 1] : { message_id: "m" + dedupeKey.slice(0, 12), ts: Math.floor(Date.now() / 1000), text: text };
        } else {
          const newById = matches.filter((m) => !preIds.has(m.message_id));
          if (matches.length > preMatchCount) hit = matches[matches.length - 1];
          else if (newById.length) hit = newById[newById.length - 1];
        }
        if (hit) {
          const hm = String(hit.message_id || "");
          if (!firstSeenAt || hm !== firstSeenMid) { firstSeenAt = Date.now(); firstSeenMid = hm; }
          if (Date.now() - firstSeenAt >= stableMs) {
            const mTs = hit.ts || Math.floor(Date.now() / 1000);
            const mid = hit.message_id || null;
            await imActWrite(jobId, { state: "done", ok: true });
            // 幂等事件：与 watch 同一 event_id 公式（INSERT OR IGNORE 三层去重），不依赖 watch 是否订阅
            if (envId) {
              const idForHash = mid || sha256Hex(hit.text || text);
              const ev = {
                event_id: eventIdFor(envId, peerKey, idForHash, "msg_out"), env_id: envId, spec_id: spec.id,
                peer_key: peerKey, kind: "msg_out", message_id: mid, ts: mTs,
                observed_at: Date.now() / 1000, summary: summaryText(text)
              };
              try { await pushOutboxEvents(envId, spec, [ev]); } catch (_) {}
            }
            return {
              ok: true, peer_key: peerKey, message_id: mid, spec_id: spec.id, spec_version: spec.version || 1,
              how, strategy,
              receipt: { state: "sent", text_hash: th, chars: text.length, at: mTs, message_id: mid, preview, evidence: strategy === "composer_cleared" ? "composer_cleared" : "outgoing_bubble_confirmed" }
            };
          }
        } else {
          firstSeenAt = 0; firstSeenMid = "";
        }
        // BP_STUCK_GUARD_V1：确认窗口内受控重试（只在「文字仍原样留在输入框且没有新气泡」时重试点发送；文字变了立即停手）
        if (clickCount < maxActs && (Date.now() - lastActAt) >= 1400) {
          const curNow = normComposer(composerVal(el));
          if (curNow !== targetInputNorm) {
            stoppedComposerChange = true;
            break;
          }
          if (sendBtnSel) {
            const btnR = qs(doc2, sendBtnSel);
            if (btnR) {
              lastBtnDisabled = _imBtnDisabled(btnR);
              if (!lastBtnDisabled) {
                lastActTrusted = await doClickTrusted(btnR);
                clickCount++; lastActAt = Date.now(); useTrustedUsed = useTrustedUsed || lastActTrusted;
              } else {
                lastActAt = Date.now() - 600;
              }
            }
          } else if (inputCfg.retryEnter !== false && !payload.commit_only) {
            lastActTrusted = await doEnterTrusted(el);
            clickCount++; lastActAt = Date.now(); useTrustedUsed = useTrustedUsed || lastActTrusted;
          }
        }
        await spinUntil(180, null);
      }

      // 超时：区分「文字还在输入框（未发）」typed 与「找不到新气泡（可能已发）」unknown（BP_STUCK_GUARD_V1 补充按钮禁用/零点击证据）
      const curVal2 = normComposer(composerVal(el));
      const typedOnly = strategy !== "composer_cleared" && curVal2 !== "" && curVal2 === targetInputNorm;
      const btnFinalDisabled = sendBtnSel ? _imBtnDisabled(qs(doc2, sendBtnSel)) : false;
      const rcState = typedOnly ? "typed" : "unknown";
      const errCode = typedOnly ? "E_SEND_TYPED_NOT_SENT" : "E_UNKNOWN";
      const evBase = typedOnly
        ? (btnFinalDisabled || lastBtnDisabled ? "composer_still_contains_text_button_disabled" : (clickCount === 0 ? "composer_still_contains_text_not_clicked" : "composer_still_contains_text"))
        : (stoppedComposerChange ? "composer_cleared_but_no_outgoing_bubble" : "confirm_timeout_no_matching_outgoing");
      const resObj = {
        ok: false, error: errCode, code: errCode, error_code: errCode,
        message: typedOnly
          ? (btnFinalDisabled ? "send button still disabled; text left in composer" : "send confirm timeout: text still in composer")
          : "send confirm timeout",
        retryable: false, unknown: !typedOnly, peer_key: peerKey,
        click_count: clickCount, button_disabled: btnFinalDisabled, trusted_used: useTrustedUsed,
        receipt: { state: rcState, text_hash: th, chars: text.length, at: Math.floor(Date.now() / 1000), message_id: null, preview,
                   evidence: evBase }
      };
      await imActWrite(jobId, { state: "done", ok: false, result: resObj });
      return resObj;
    } catch (e) {
      // 异常兜底：先看是否写入了锚点，有锚点按 unknown（防重发），无锚点按普通失败
      const act = await imActRead(jobId);
      if (act && act.ts > 0 && act.state !== "not_sent") {
        return {
          ok: false, error: "E_UNKNOWN", code: "E_UNKNOWN", unknown: true, retryable: false, exception: String((e && e.message) || e),
          receipt: { state: "unknown", text_hash: th, chars: text.length, at: Math.floor(Date.now() / 1000), preview, evidence: "exception_after_anchor" }
        };
      }
      return { ok: false, error: "E_SEND_ERROR", code: "E_SEND_ERROR", message: String((e && e.message) || e), retryable: false };
    } finally {
      // 不破坏原焦点（imOpen 已恢复过一次，输入框 focus 后再恢复）
      try { if (prevActive && typeof prevActive.focus === "function") prevActive.focus(); } catch (_) {}
    }
  }

  async function run(op, payload) {
    payload = payload || {};
    switch (op) {
      case "im_map": return imMap(payload);
      case "im_list": return imList(payload);
      case "im_open": return imOpen(payload);
      case "im_read": return imRead(payload);
      case "im_send": return imSend(payload);
      default: return { ok: false, error: "unknown im op: " + op };
    }
  }

  // ---- Reliable IM event watcher (SPEC-003 §6) ---------------------------------------------
  function st() {
    if (!root.__yhIM_STATE) {
      root.__yhIM_STATE = {
        opened: {}, observers: [], pollTimer: null, scanTimer: null, writeChain: Promise.resolve(),
        watchSig: "", initialized: {}, listSnap: {}, knownByPeer: {}, threadSeeded: {}, envIdCache: ""
      };
    }
    return root.__yhIM_STATE;
  }

  async function getEnvId() {
    const S = st();
    if (S.envIdCache) return S.envIdCache;
    try {
      const v = await chrome.storage.local.get({ envId: "" });
      if (v.envId) { S.envIdCache = v.envId; return v.envId; }
    } catch (_) {}
    try {
      const r = await new Promise(res => { chrome.runtime.sendMessage({ type: "envStatus" }, x => res(x)); });
      if (r && (r.env_id || r.envId)) { S.envIdCache = r.env_id || r.envId; return S.envIdCache; }
    } catch (_) {}
    return "";
  }

  function peerAllowed(sub, peerKey) {
    const p = sub.peers;
    if (p === "*" || p == null) return true;
    if (Array.isArray(p)) return p.map(String).indexOf(String(peerKey)) >= 0;
    return String(p) === String(peerKey);
  }
  function kindAllowed(sub, kind) {
    const k = sub.kinds;
    if (!Array.isArray(k) || !k.length) return ["msg_in", "msg_out", "unread", "peer_added", "system"].indexOf(kind) >= 0;
    return k.indexOf(kind) >= 0;
  }

  function pushOutboxEvents(envId, spec, events) {
    if (!events.length || !envId) return Promise.resolve(0);
    const S = st();
    S.writeChain = S.writeChain.then(async () => {
      try {
        const cur = await chrome.storage.local.get({ imEventOutbox: {} });
        const map = cur.imEventOutbox && typeof cur.imEventOutbox === "object" ? Object.assign({}, cur.imEventOutbox) : {};
        let added = 0;
        for (const ev of events) {
          const prev = map[ev.event_id];
          if (!prev) added++;
          map[ev.event_id] = ev; // 同 id 覆盖不追加（layer-1 dedupe in persistent outbox）
        }
        // Bound storage safety: keep newest 5000 by observed_at if absurdly backlogged.
        const keys = Object.keys(map);
        let finalMap = map;
        if (keys.length > 5000) {
          keys.sort((a, b) => (map[a].observed_at || 0) - (map[b].observed_at || 0));
          finalMap = {};
          for (const k of keys.slice(-5000)) finalMap[k] = map[k];
        }
        await chrome.storage.local.set({ imEventOutbox: finalMap });
        return added;
      } catch (_) { return 0; }
    });
    return S.writeChain;
  }

  function activeSubsForUrl(imWatch, specResolver) {
    const out = [];
    const w = imWatch || {};
    for (const specId of Object.keys(w)) {
      const sub = w[specId];
      if (!sub || sub.op === "clear" || sub.disabled) continue;
      const spec = sub.spec || (specResolver ? specResolver(specId) : null);
      if (!spec || spec.kind !== "im" || !spec.list || !spec.thread) continue;
      if (spec.urlPattern) {
        try { if (!(new RegExp(spec.urlPattern).test(location.href))) continue; } catch (_) { continue; }
      }
      out.push({ spec, sub });
    }
    return out;
  }

  function listSnapshot(doc, spec) {
    const map = {};
    for (const el of qsa(doc, spec.list.item)) {
      const p = peerFromEl(el, spec);
      if (p) map[p.peer_key] = { unread: p.unread, name: p.name, last: p.last_text };
    }
    return map;
  }

  async function scanWatchOnce() {
    const S = st();
    let w;
    try { w = await chrome.storage.local.get({ imWatch: {} }); } catch (_) { return; }
    const active = activeSubsForUrl(w.imWatch, null);
    if (!active.length) return;
    const envId = await getEnvId();
    const doc = document;
    for (const { spec, sub } of active) {
      const sid = spec.id;
      const curList = listSnapshot(doc, spec);
      const prevList = S.listSnap[sid] || {};
      const firstRun = !S.initialized[sid];
      const events = [];

      if (!firstRun && envId) {
        for (const pk of Object.keys(curList)) {
          if (!peerAllowed(sub, pk)) continue;
          const cur = curList[pk], prev = prevList[pk];
          // 虚拟列表里「滚到可见」≠「新会话」：virtualized 时与 peer_removed 一样抑制 peer_added，避免滚动产生整屏假事件（SPEC-003 §6 修订）
          if (!prev && kindAllowed(sub, "peer_added") && !(spec.list.virtualized)) {
            events.push({
              event_id: eventIdFor(envId, pk, "", "peer_added"), env_id: envId, spec_id: sid, peer_key: pk,
              kind: "peer_added", message_id: null, ts: Math.floor(Date.now() / 1000),
              observed_at: Date.now() / 1000, summary: summaryText("新会话：" + (cur.name || pk))
            });
          } else if (prev && cur.unread > prev.unread && kindAllowed(sub, "unread")) {
            events.push({
              event_id: eventIdFor(envId, pk, "u:" + cur.unread + ":" + Date.now(), "unread"), env_id: envId, spec_id: sid, peer_key: pk,
              kind: "unread", message_id: null, ts: Math.floor(Date.now() / 1000),
              observed_at: Date.now() / 1000, summary: summaryText("未读 +" + (cur.unread - prev.unread) + "（共 " + cur.unread + "）")
            });
          }
        }
        if (!(spec.list.virtualized)) {
          for (const pk of Object.keys(prevList)) {
            if (!(pk in curList) && peerAllowed(sub, pk) && kindAllowed(sub, "peer_removed")) {
              events.push({
                event_id: eventIdFor(envId, pk, "removed:" + Math.floor(Date.now() / 1000), "peer_removed"), env_id: envId, spec_id: sid, peer_key: pk,
                kind: "peer_removed", message_id: null, ts: Math.floor(Date.now() / 1000),
                observed_at: Date.now() / 1000, summary: summaryText("会话离开列表")
              });
            }
          }
        }
      }
      S.listSnap[sid] = curList;
      S.initialized[sid] = true;

      const curPeer = currentPeerKey(doc, spec);
      if (curPeer && peerAllowed(sub, curPeer)) {
        const bubbles = qsa(doc, spec.thread.bubble || ".msg").slice(-120);
        const seenNow = new Set();
        const toEmit = [];
        for (let i = 0; i < bubbles.length; i++) {
          if (forbidHit(bubbles[i], spec)) continue;
          const m = msgFromBubble(bubbles[i], spec, curPeer, i, envId);
          seenNow.add(m.message_id);
          if (!S.knownByPeer[curPeer]) S.knownByPeer[curPeer] = new Set();
          const set = S.knownByPeer[curPeer];
          if (!set.has(m.message_id)) {
            set.add(m.message_id);
            toEmit.push(m);
          }
        }
        // Seed history without emitting on first sight of this thread (switching chats must not replay history as new).
        if (!S.threadSeeded[curPeer]) {
          S.threadSeeded[curPeer] = true;
        } else if (envId) {
          for (const m of toEmit) {
            let ek = m.kind === "system" ? "system" : (m.from_me ? "msg_out" : "msg_in");
            if (!kindAllowed(sub, ek)) continue;
            const idForHash = m.message_id || sha256Hex(m.text);
            events.push({
              event_id: eventIdFor(envId, curPeer, idForHash, ek), env_id: envId, spec_id: sid, peer_key: curPeer,
              kind: ek, message_id: m.message_id, ts: m.ts ? m.ts : Math.floor(Date.now() / 1000),
              observed_at: Date.now() / 1000, summary: summaryText(m.text)
            });
          }
        }
        // Keep message-id memory bounded.
        if (S.knownByPeer[curPeer] && S.knownByPeer[curPeer].size > 8000) {
          S.knownByPeer[curPeer] = new Set(Array.from(S.knownByPeer[curPeer]).slice(-4000));
        }
      }
      if (events.length) await pushOutboxEvents(envId, spec, events);
    }
  }

  function scheduleScan() {
    const S = st();
    if (S.scanTimer) return;
    S.scanTimer = setTimeout(() => { S.scanTimer = null; scanWatchOnce().catch(() => {}); }, 140);
  }

  function stopObservers() {
    const S = st();
    for (const o of S.observers) { try { o.disconnect(); } catch (_) {} }
    S.observers = [];
    if (S.pollTimer) { clearInterval(S.pollTimer); S.pollTimer = null; }
  }

  async function ensureWatch() {
    if (typeof chrome === "undefined" || !chrome.storage || !chrome.storage.local) return false;
    let w;
    try { w = await chrome.storage.local.get({ imWatch: {} }); } catch (_) { return false; }
    const active = activeSubsForUrl(w.imWatch, null);
    const sig = JSON.stringify(active.map(x => [x.spec.id, x.spec.version, x.sub.peers, x.sub.kinds, location.href]));
    const S = st();
    if (sig === S.watchSig && (active.length === 0 || S.observers.length > 0)) return true;
    S.watchSig = sig;
    stopObservers();
    if (!active.length) return true;
    const cfgObs = { childList: true, subtree: true, characterData: active.some(x => x.spec.watch && /characterData/.test(x.spec.watch.mutation || "")) };
    try {
      // Observing document.body (not a replaceable inner container) survives SPA list/thread container replacement.
      const obs = new MutationObserver(muts => {
        for (const m of muts) {
          const t = m.target;
          if (t && t.nodeType === 1 && typeof t.closest === "function") {
            try { if (t.closest("[data-bp-fx], #__yhFxOverlay, [data-yh-overlay]")) continue; } catch (_) {}
          }
          scheduleScan();
          break;
        }
      });
      obs.observe(document.body || document.documentElement, cfgObs);
      S.observers.push(obs);
    } catch (_) {}
    const pollMs = Math.max(700, Number((active[0].spec.watch && active[0].spec.watch.pollMs) || 1200));
    S.pollTimer = setInterval(() => { scanWatchOnce().catch(() => {}); }, pollMs);
    // Initial baseline on next tick (not emitting history).
    setTimeout(() => { scanWatchOnce().catch(() => {}); }, 60);
    return true;
  }

  if (!root.__yhIM || !root.__yhIM.__loaded) {
    root.__yhIM = {
      __loaded: true, version: "1.0.0", specKind: "im",
      run, imMap, imList, imOpen, imRead, imSend, ensureWatch, scanWatchOnce, stopObservers,
      _state: st(), shared: IMShared
    };
  }
  // Re-ensure watch config on (re-)injection — no-op when subscription signature unchanged.
  try { setTimeout(() => { ensureWatch().catch(() => {}); }, 0); } catch (_) {}
})();
