/* 通用只读网络响应感知 API Sense（0.25.0，MAIN world，document_start，全站生效）
 * 仅旁路缓存页面自身已经收到的 JSON/JSONP XHR/Fetch 响应摘要（零额外请求、不改请求、不碰敏感页）：
 * - 自动跳过静态资源 / 埋点 / 登录与支付接口
 * - 递归脱敏敏感键（password/token/cookie/session/card/phone 等）
 * - 写入 window.__yhApiCache（最多 25 条），供 browser_extract(include_api=true) 零点击直接读取完整 SKU/表格 JSON
 */
(() => {
  if (window.__yhApiSense) return;
  window.__yhApiSense = true;

  const SKIP_EXT_RE = /\.(png|jpe?g|gif|webp|svg|ico|css|woff2?|ttf|eot|mp4|mp3|webm|js|map)(\?|$)/i;
  const SKIP_NOISE_RE = /(beacon|telemetry|analytics|metrics|heartbeat|ping|track|report|sentry|stat\.)/i;
  const SKIP_SENS_RE = /(?:^|[/?&._-])(login|logon|signin|passport|oauth|token|auth|password|passwd|pwd|pay|cashier|checkout|alipay|wxpay|bankcard|verify|captcha)(?:$|[/?&._-])/i;
  const SECRET_KEY_RE = /(password|passwd|pwd|secret|token|cookie|session|auth|card|cvv|phone|mobile|idcard|access_?key|set-cookie)/i;

  const API_MAX = 25;
  const NET_MAX = 200;
  const apiCache = Array.isArray(window.__yhApiCache) ? window.__yhApiCache : [];
  window.__yhApiCache = apiCache;
  if (!Array.isArray(window.__yhNetLog)) window.__yhNetLog = [];

  function shouldSkip(url) {
    const u = String(url || "");
    if (!u || /^data:|^blob:|^chrome/i.test(u)) return true;
    if (SKIP_EXT_RE.test(u) || SKIP_NOISE_RE.test(u) || SKIP_SENS_RE.test(u)) return true;
    return false;
  }

  function compactJson(val, depth) {
    if (val == null || typeof val === "number" || typeof val === "boolean") return val;
    if (typeof val === "string") return val.length > 160 ? val.slice(0, 160) + "…" : val;
    if (depth >= 5) return Array.isArray(val) ? `[Array:${val.length}]` : "[Object]";
    if (Array.isArray(val)) {
      const sliced = val.slice(0, 25).map((x) => compactJson(x, depth + 1));
      if (val.length > 25) sliced.push(`…(+${val.length - 25})`);
      return sliced;
    }
    if (typeof val === "object") {
      const out = {};
      const keys = Object.keys(val);
      for (let i = 0; i < Math.min(keys.length, 32); i++) {
        const k = keys[i];
        out[k] = SECRET_KEY_RE.test(k) ? "[REDACTED]" : compactJson(val[k], depth + 1);
      }
      if (keys.length > 32) out._more_keys = keys.length - 32;
      return out;
    }
    return String(val).slice(0, 160);
  }

  function parseMaybeJson(text) {
    const t = String(text || "").trim();
    if (!t || t.length < 12 || t.length > 1500000) return null;
    if (t[0] === "{" || t[0] === "[") {
      try { return JSON.parse(t); } catch (_) { return null; }
    }
    // 兼容常见 JSONP: callback({...})
    const m = t.match(/^[A-Za-z_$][\w$.]*\s*\(([\s\S]*)\)\s*;?$/);
    if (m && (m[1].trim()[0] === "{" || m[1].trim()[0] === "[")) {
      try { return JSON.parse(m[1]); } catch (_) { return null; }
    }
    return null;
  }

  function cacheResponse(url, status, ms, text) {
    try {
      if (status < 200 || status >= 400 || shouldSkip(url)) return;
      const parsed = parseMaybeJson(text);
      if (!parsed || (typeof parsed !== "object")) return;
      const data = compactJson(parsed, 0);
      let s = "";
      try { s = JSON.stringify(data); } catch (_) { return; }
      if (!s || s.length < 10) return;
      const rec = {
        t: Date.now(),
        url: String(url || "").slice(0, 220),
        status,
        ms: Math.round(ms || 0),
        bytes: s.length,
        data: s.length > 6000 ? s.slice(0, 6000) + "…" : data,
      };
      // 同一 URL 更新到最新
      const idx = apiCache.findIndex((x) => x && x.url === rec.url);
      if (idx >= 0) apiCache.splice(idx, 1);
      apiCache.push(rec);
      if (apiCache.length > API_MAX) apiCache.splice(0, apiCache.length - API_MAX);
    } catch (_) {}
  }

  function pushNet(entry) {
    try {
      if (window.__yhOpsRankHook) return; // page_hook.js 已记录，避免重复
      window.__yhNetLog.push(entry);
      if (window.__yhNetLog.length > NET_MAX) window.__yhNetLog.splice(0, window.__yhNetLog.length - NET_MAX);
    } catch (_) {}
  }

  // ---- 被动监听 XHR
  const XO = XMLHttpRequest.prototype.open;
  const XS = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    try { this.__yhApiUrl = String(url || ""); this.__yhApiMethod = String(method || "GET").toUpperCase(); } catch (_) {}
    return XO.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function () {
    try {
      const url = this.__yhApiUrl || "";
      const method = this.__yhApiMethod || "GET";
      const t0 = Date.now();
      this.addEventListener("loadend", () => {
        try {
          const ms = Date.now() - t0;
          const rt = this.responseType;
          let text = "";
          if (rt === "json" && this.response != null) {
            try { text = JSON.stringify(this.response); } catch (_) {}
          } else if (rt === "" || rt === "text") {
            text = this.responseText || "";
          }
          pushNet({ t: t0, kind: "xhr", method, url: url.slice(0, 260), status: this.status, ms, bytes: text.length });
          if (text) cacheResponse(url, this.status, ms, text);
        } catch (_) {}
      });
    } catch (_) {}
    return XS.apply(this, arguments);
  };

  // ---- 被动监听 fetch
  const OF = window.fetch;
  if (typeof OF === "function") {
    window.fetch = function (input, init) {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      const method = String((init && init.method) || (input && input.method) || "GET").toUpperCase();
      const t0 = Date.now();
      const p = OF.apply(this, arguments);
      try {
        p.then((resp) => {
          try {
            const ms = Date.now() - t0;
            const ct = (resp.headers && resp.headers.get && resp.headers.get("content-type")) || "";
            const entry = { t: t0, kind: "fetch", method, url: String(url).slice(0, 260), status: resp.status, ms, bytes: 0 };
            if (!shouldSkip(url) && (!ct || /json|javascript|text\/plain/i.test(ct))) {
              resp.clone().text().then((tx) => {
                entry.bytes = tx ? tx.length : 0;
                pushNet(entry);
                if (tx) cacheResponse(url, resp.status, ms, tx);
              }).catch(() => pushNet(entry));
            } else {
              pushNet(entry);
            }
          } catch (_) {}
        }).catch(() => {});
      } catch (_) {}
      return p;
    };
  }

  // ---- 保持原生函数文本
  try {
    const OTS = Function.prototype.toString;
    const fake = new WeakMap();
    fake.set(XMLHttpRequest.prototype.open, "function open() { [native code] }");
    fake.set(XMLHttpRequest.prototype.send, "function send() { [native code] }");
    if (typeof window.fetch === "function") fake.set(window.fetch, "function fetch() { [native code] }");
    const patched = function toString() {
      if (fake.has(this)) return fake.get(this);
      return OTS.apply(this, arguments);
    };
    fake.set(patched, "function toString() { [native code] }");
    Function.prototype.toString = patched;
  } catch (_) {}
})();
