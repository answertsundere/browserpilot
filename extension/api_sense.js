/* 通用只读网络响应感知 API Sense（0.25.0，MAIN world，document_start，全站生效）
 * 仅旁路缓存页面自身已经收到的 JSON/JSONP XHR/Fetch 响应摘要（零额外请求、不改请求、不碰敏感页）：
 * - 自动跳过静态资源 / 埋点 / 登录与支付接口
 * - 递归脱敏敏感键（password/token/cookie/session/card/phone 等）
 * - 写入 window.__yhApiCache（最多 25 条），供 browser_extract(include_api=true) 零点击直接读取完整 SKU/表格 JSON
 */
(() => {
  if (window.__yhApiSense || window.__yhApiSenseDisabled) return;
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
  // v0.30.0 API Sense Replay: 保存页面自身已发出的只读请求模板（分页参数可替换，限速重放）。
  // 独立于 __yhApiCache，绝不直接暴露给 browser_extract / 模型上下文；只由 __yhApiSenseApi 内部消费。
  const tplStore = [];
  try { Object.defineProperty(window, "__yhApiTemplates", { value: tplStore, writable: false, configurable: true, enumerable: false }); } catch (_) { window.__yhApiTemplates = tplStore; }
  let lastReplayAt = 0;

  function isReadOnlyTemplate(method, url) {
    const m = String(method || "GET").toUpperCase();
    if (m !== "GET" && m !== "POST") return false;
    const u = String(url || "");
    if (shouldSkip(u)) return false;
    if (/(?:delete|remove|update|save|submit|create|pay|refund|cancel|order\/confirm|logout|send_|bind|unbind)/i.test(u)) return false;
    return true;
  }

  function sanitizeUrl(u) {
    try {
      const x = new URL(u, location.href);
      // Strip obvious signing/timestamp/session tokens from display, keep raw internally for replay
      const disp = x.origin + x.pathname;
      return { origin: x.origin, path: x.pathname, full: x.href, display: disp };
    } catch (_) { return { origin: location.origin, path: "", full: String(u || ""), display: String(u || "").slice(0, 120) }; }
  }

  function recordTemplate(method, url, body, headers, contentType) {
    try {
      const m = String(method || "GET").toUpperCase();
      if (!isReadOnlyTemplate(m, url)) return;
      const su = sanitizeUrl(url);
      if (!/^https?:$/.test(new URL(su.full).protocol)) return;
      const hasPageParam = /([?&]|^)(page|pageNo|pageNum|currentPage|page_no|page_num|current|p|pn)(=|%3D|\d)/i.test(su.full) || (body && /"(page|pageNo|pageNum|currentPage|page_no|current)"\s*:\s*\d+/.test(body)) || (body && /(page|pageNo|pageNum|currentPage)=\d+/.test(body));
      const sig = m + " " + su.path;
      const rec = {
        id: "tpl_" + Math.abs(hashCodeStr(sig)).toString(36),
        method: m, url: su.full, path: su.path, origin: su.origin,
        body: (typeof body === "string" && body.length <= 8000 && !/(password|passwd|token|sign|_m_h5_tk)/i.test(body.slice(0, 60))) ? body : (typeof body === "string" && body.length <= 8000 && /page/i.test(body) ? body : null),
        contentType: String(contentType || (m === "POST" ? "application/json" : "")).slice(0, 80),
        headers: headers || {},
        ts: Date.now(), has_page_param: !!hasPageParam
      };
      // Never persist raw cookie/authorization headers in template headers map (fetch uses browser cookie jar)
      rec.headers = Object.assign({}, rec.headers || {});
      for (const hk of Object.keys(rec.headers)) { if (/cookie|authorization|token|sign|csrf/i.test(hk)) delete rec.headers[hk]; }
      const idx = tplStore.findIndex((x) => x.method === m && x.path === su.path);
      if (idx >= 0) tplStore[idx] = rec; else { tplStore.push(rec); if (tplStore.length > 20) tplStore.shift(); }
    } catch (_) {}
  }

  function hashCodeStr(s) {
    let h = 0;
    for (let i = 0; i < s.length; i++) { h = ((h << 5) - h + s.charCodeAt(i)) | 0; }
    return h;
  }

  function replacePageParam(url, body, pageParam, pageVal, pageSize, sizeParam) {
    let newUrl = url, newBody = body;
    const pn = pageParam || "page";
    // URL query replacement (or append if not present)
    try {
      const u = new URL(url, location.href);
      const keys = [pageParam, "page", "pageNo", "pageNum", "currentPage", "page_no", "page_num"].filter(Boolean);
      let hit = false;
      for (const k of keys) { if (u.searchParams.has(k)) { u.searchParams.set(k, String(pageVal)); hit = true; } }
      if (!hit || pageParam) u.searchParams.set(pn, String(pageVal));
      if (pageSize != null) {
        const sks = sizeParam ? [sizeParam] : ["pageSize", "page_size", "limit", "size"];
        let sHit = false;
        for (const k of sks) { if (u.searchParams.has(k)) { u.searchParams.set(k, String(pageSize)); sHit = true; } }
        if (!sHit && sizeParam) u.searchParams.set(sizeParam, String(pageSize));
      }
      newUrl = u.href;
    } catch (_) {}
    if (newBody) {
      const b = String(newBody);
      if (b.trim().startsWith("{")) {
        try {
          const o = JSON.parse(b);
          const keys = [pageParam, "page", "pageNo", "pageNum", "currentPage", "page_no"].filter(Boolean);
          let hit = false;
          for (const k of keys) { if (k in o) { o[k] = pageVal; hit = true; } }
          if (!hit || pageParam) o[pn] = pageVal;
          if (pageSize != null) { for (const k of ["pageSize", "page_size", "limit", "size"]) { if (k in o) o[k] = pageSize; } }
          newBody = JSON.stringify(o);
        } catch (_) {}
      } else if (b.includes("=")) {
        const params = new URLSearchParams(b);
        params.set(pn, String(pageVal));
        if (pageSize != null) params.set(sizeParam || "pageSize", String(pageSize));
        newBody = params.toString();
      }
    }
    return { url: newUrl, body: newBody };
  }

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
  const XRH = XMLHttpRequest.prototype.setRequestHeader;
  XMLHttpRequest.prototype.setRequestHeader = function (k, v) {
    try { (this.__yhApiHeaders = this.__yhApiHeaders || {})[String(k)] = String(v); } catch (_) {}
    return XRH.apply(this, arguments);
  };
  XMLHttpRequest.prototype.open = function (method, url) {
    try { this.__yhApiUrl = String(url || ""); this.__yhApiMethod = String(method || "GET").toUpperCase(); this.__yhApiHeaders = {}; } catch (_) {}
    return XO.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (bodyArg) {
    try {
      const url = this.__yhApiUrl || "";
      const method = this.__yhApiMethod || "GET";
      const hdrs = this.__yhApiHeaders || {};
      const bodyStr = typeof bodyArg === "string" ? bodyArg : (bodyArg instanceof URLSearchParams ? bodyArg.toString() : null);
      recordTemplate(method, url, bodyStr, hdrs, hdrs["Content-Type"] || hdrs["content-type"] || "");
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
      try {
        const hObj = {};
        const rawH = (init && init.headers) || (input && input.headers);
        if (rawH) { if (typeof rawH.forEach === "function") rawH.forEach((v, k) => { hObj[k] = String(v); }); else if (typeof rawH === "object") { for (const k of Object.keys(rawH)) hObj[k] = String(rawH[k]); } }
        const bRaw = init && init.body;
        const bStr = typeof bRaw === "string" ? bRaw : (bRaw instanceof URLSearchParams ? bRaw.toString() : null);
        recordTemplate(method, url, bStr, hObj, hObj["content-type"] || hObj["Content-Type"] || "");
      } catch (_) {}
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

  // ---- v0.30.0 只读分页模板直接重放（严格限速 + 同源 + 非敏感 + compactJson 脱敏）
  async function listTemplates(q) {
    if (window.__yhApiSenseDisabled) return [];
    const query = String(q || "").toLowerCase();
    return tplStore.slice().reverse().filter((t) => !query || (t.url + " " + t.path).toLowerCase().includes(query)).slice(0, 15).map((t) => ({
      id: t.id, method: t.method, path: t.path, display: t.url.length > 160 ? t.url.slice(0, 160) + "…" : t.url,
      has_page_param: t.has_page_param, ts: t.ts, content_type: t.contentType || ""
    }));
  }

  async function replay(opt) {
    if (window.__yhApiSenseDisabled) return { ok: false, error: 'api_sense_disabled', message: '当前域名已启用 Stealth 隐身，MAIN 采集钩子已停用，请走 NetGuard 被动通道。' };
    opt = opt || {};
    const now = Date.now();
    const intervalMs = Math.max(300, Math.min(Number(opt.interval_ms || 600) || 600, 3000));
    const maxPages = Math.max(1, Math.min(Number(opt.max_pages || opt.pages || 3) || 3, 10));
    if (now - lastReplayAt < 250) return { ok: false, error: "rate_limited", message: "重放调用过于频繁，请间隔后再试" };
    lastReplayAt = now;
    let tpl = null;
    if (opt.template_id) tpl = tplStore.find((t) => t.id === opt.template_id);
    if (!tpl && opt.url_contains) {
      const uc = String(opt.url_contains).toLowerCase();
      tpl = tplStore.slice().reverse().find((t) => (t.url + " " + t.path).toLowerCase().includes(uc));
    }
    if (!tpl && opt.template && opt.template.url) {
      tpl = { method: String(opt.template.method || "GET").toUpperCase(), url: String(opt.template.url), path: String(opt.template.url).split("?")[0], body: opt.template.body || null, contentType: opt.template.contentType || opt.template.content_type || "application/json", headers: opt.template.headers || {} };
    }
    if (!tpl) return { ok: false, error: "template_not_found", message: "未找到匹配的已捕获请求模板；请先在页面上手动翻一次页让 API Sense 捕获" };
    if (!isReadOnlyTemplate(tpl.method, tpl.url)) return { ok: false, error: "not_readonly_template", message: "该请求不在只读重放白名单（仅允许非敏感 GET / 查询型 POST）" };
    if (tpl.method === "POST" && opt.allow_post !== true) return { ok: false, error: "post_requires_allow", message: "POST 模板重放需显式传 allow_post=true（且必须为只读查询接口）" };
    try { const u0 = new URL(tpl.url, location.href); if (u0.origin !== location.origin) return { ok: false, error: "cross_origin_blocked", message: "只允许重放当前站点同源请求模板" }; } catch (_) {}

    const startPage = Math.max(1, Math.min(Number(opt.start_page != null ? opt.start_page : opt.page_start != null ? opt.page_start : 1) || 1, 100000));
    const stepDir = opt.direction === "down" ? -1 : 1;
    const pageParam = String(opt.page_param || "");
    const sizeParam = String(opt.size_param || "");
    const pageSize = opt.page_size != null ? Number(opt.page_size) : null;
    const pages = [];
    let totalOk = 0;
    for (let i = 0; i < maxPages; i++) {
      const pno = startPage + i * stepDir;
      if (pno < 1) break;
      const rp = replacePageParam(tpl.url, tpl.body, pageParam, pno, pageSize, sizeParam);
      const headers = Object.assign({ "Accept": "application/json, text/plain, */*" }, tpl.headers || {});
      if (tpl.method === "POST" && !Object.keys(headers).some((k) => k.toLowerCase() === "content-type")) {
        headers["Content-Type"] = (tpl.contentType && tpl.contentType.indexOf("form") >= 0) ? tpl.contentType : "application/x-www-form-urlencoded;charset=UTF-8";
      }
      const t0 = Date.now();
      let realResp = null;
      try {
        realResp = await OF.call(window, rp.url, { method: tpl.method, headers, body: tpl.method === "POST" ? rp.body : undefined, credentials: "include", cache: "no-store" });
      } catch (e) {
        pages.push({ page: pno, ok: false, error: String(e && e.message || e) });
        break;
      }
      const status = realResp.status;
      const ct = (realResp.headers && realResp.headers.get("content-type")) || "";
      const ms = Date.now() - t0;
      if (status === 401 || status === 403 || /login|passport/i.test(realResp.url || "")) {
        pages.push({ page: pno, ok: false, status, error: "login_required_or_forbidden" });
        break;
      }
      if (status >= 400) {
        pages.push({ page: pno, ok: false, status, error: "http_" + status });
        break;
      }
      const tx = await realResp.text();
      if (!/json|javascript|text\/plain|^\s*[\[{]/i.test(ct + tx.slice(0, 1))) {
        pages.push({ page: pno, ok: false, status, error: "non_json_response" });
        break;
      }
      let data = null;
      try { data = JSON.parse(tx); } catch (_) { data = tx.slice(0, 2000); }
      totalOk++;
      pages.push({ page: pno, ok: true, status, ms, data: compactJson(data, 0) });
      if (opt.stop_on_empty !== false && i > 0 && data && Array.isArray(data.data) && data.data.length === 0) break;
      if (i + 1 < maxPages) await new Promise((r) => setTimeout(r, intervalMs));
    }
    return { ok: totalOk > 0, template: { method: tpl.method, path: tpl.path }, pages, count: pages.length, ok_pages: totalOk, interval_ms: intervalMs, ms: Date.now() - now };
  }

  try {
    Object.defineProperty(window, "__yhApiSenseApi", {
      value: { listTemplates, replay }, writable: false, configurable: true, enumerable: false
    });
  } catch (_) {}

  // ---- 保持原生函数文本
  try {
    const OTS = Function.prototype.toString;
    const fake = new WeakMap();
    fake.set(XMLHttpRequest.prototype.open, "function open() { [native code] }");
    fake.set(XMLHttpRequest.prototype.send, "function send() { [native code] }");
    fake.set(XMLHttpRequest.prototype.setRequestHeader, "function setRequestHeader() { [native code] }");
    if (typeof window.fetch === "function") fake.set(window.fetch, "function fetch() { [native code] }");
    const patched = function toString() {
      if (fake.has(this)) return fake.get(this);
      return OTS.apply(this, arguments);
    };
    fake.set(patched, "function toString() { [native code] }");
    Function.prototype.toString = patched;
  } catch (_) {}
})();
