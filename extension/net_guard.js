/* v0.31.0 NetGuard —— 基于 chrome.webRequest 的零注入被动网络感知与请求配额护栏
 * 用途：
 *  1) 在 Stealth / 强风控站点（manifest 已排除 api_sense.js 的 MAIN 世界原型 Hook）被动旁听 XHR 模板与元数据；
 *  2) 提供真正的「在途 XHR 计数」网络空闲感知（供 settle/wait 使用）；
 *  3) 跟踪单 tab 每分钟同源请求速率，防批量重放超配额触发站点风控。
 */
(function () {
  "use strict";
  const root = typeof self !== "undefined" ? self : globalThis;
  if (root.NetGuard) return;

  const EXT_ORIGIN = (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.getURL) ? chrome.runtime.getURL("") : "chrome-extension://invalid/";
  const inflight = new Map();      // tabId -> number
  const lastEnd = new Map();       // tabId -> ts (ms)
  const reqLog = new Map();        // tabId -> Array<ts> (近 10 分钟页面请求时间戳)
  const tpls = new Map();          // tabId -> Map(sig -> template)
  const metaLog = new Map();       // tabId -> Array<meta> (最近 40 条请求元数据)
  const pendingMeta = new Map();   // requestId -> meta
  const MAX_TPL = 24;
  const KEEP_MS = 10 * 60 * 1000;

  const SKIP_EXT_RE = /\.(?:png|jpe?g|gif|webp|avif|svg|ico|woff2?|ttf|css|js|mjs|map|mp4|webm|mp3|wasm)(?:\?|$)/i;
  const WRITE_PATH_RE = /(?:delete|remove|update|save|submit|create|pay|refund|cancel|confirmorder|logout|sendmsg|bind|unbind)/i;
  const SENS_HDR_RE = /^(cookie|set-cookie|authorization|proxy-authorization|x-token|_m_h5_tk|x-sign|sign|x-mini-wua|x-umidtoken|bx-v)$/i;

  function isReadOnlyTemplate(method, url) {
    const m = String(method || "GET").toUpperCase();
    if (m !== "GET" && m !== "POST") return false;
    const u = String(url || "");
    if (!/^https?:\/\//i.test(u) || SKIP_EXT_RE.test(u)) return false;
    if (/(__yh|analytics|log|beacon|goldlog|mmstat|aplus|track)/i.test(u) && !/page|pageNo|pageNum|currentPage|rank/i.test(u)) return false;
    let path = u;
    try { path = new URL(u).pathname; } catch (_) {}
    if (WRITE_PATH_RE.test(path)) return false;
    if (/(password|passwd|captcha)/i.test(u)) return false;
    return true;
  }

  function _bodyText(rb) {
    try {
      if (!rb) return null;
      if (rb.formData) {
        const p = new URLSearchParams();
        for (const k of Object.keys(rb.formData)) {
          const arr = rb.formData[k] || [];
          if (arr.length) p.set(k, String(arr[0]));
        }
        return p.toString();
      }
      if (Array.isArray(rb.raw) && rb.raw.length) {
        const bytes = new Uint8Array(rb.raw[0].bytes || []);
        if (!bytes.length || bytes.length > 32768) return null;
        const s = new TextDecoder("utf-8").decode(bytes);
        return s.length <= 16000 ? s : null;
      }
    } catch (_) {}
    return null;
  }

  function _hasPageParam(url, body) {
    const re = /(?:[?&]|^|"|,)(?:page|pageNo|pageNum|currentPage|page_no|page_num|current|pn)\s*["']?\s*[:=]\s*["']?\d+/i;
    return re.test(String(url || "")) || re.test(String(body || ""));
  }

  function _pruneArr(arr, cutoff) {
    let i = 0;
    while (i < arr.length && arr[i] < cutoff) i++;
    if (i > 0) arr.splice(0, i);
  }

  function _tabState(tabId) {
    if (tabId == null || tabId < 0) return null;
    if (!inflight.has(tabId)) inflight.set(tabId, 0);
    if (!reqLog.has(tabId)) reqLog.set(tabId, []);
    if (!tpls.has(tabId)) tpls.set(tabId, new Map());
    if (!metaLog.has(tabId)) metaLog.set(tabId, []);
    return true;
  }

  function _recordStart(d) {
    try {
      if (d.tabId == null || d.tabId < 0) return;
      const init = String(d.initiator || "");
      if (init && EXT_ORIGIN.indexOf(init) === 0) return;  // 排除扩展自身后台请求
      if (d.type !== "xmlhttprequest" && d.type !== "fetch") return;
      if (!_tabState(d.tabId)) return;
      const now = Date.now();
      inflight.set(d.tabId, (inflight.get(d.tabId) || 0) + 1);
      const rl = reqLog.get(d.tabId);
      rl.push(now);
      _pruneArr(rl, now - KEEP_MS);
      const meta = { id: d.requestId, method: String(d.method || "GET").toUpperCase(), url: String(d.url || ""), type: d.type, ts: now, status: 0, headers: {} };
      pendingMeta.set(d.requestId, meta);

      // 捕获只读模板（不含 cookie/auth/sign 头）
      if (isReadOnlyTemplate(meta.method, meta.url)) {
        const body = _bodyText(d.requestBody);
        const u = new URL(meta.url);
        const rec = {
          id: "ng_" + Math.abs(_hash(meta.method + " " + u.pathname)).toString(36),
          method: meta.method, url: meta.url, path: u.pathname, origin: u.origin,
          body: body, contentType: meta.method === "POST" ? "application/x-www-form-urlencoded;charset=UTF-8" : "",
          headers: {}, ts: now, has_page_param: _hasPageParam(meta.url, body), source: "webRequest",
        };
        const map = tpls.get(d.tabId);
        map.set(meta.method + " " + u.pathname, rec);
        while (map.size > MAX_TPL) { const k0 = map.keys().next().value; map.delete(k0); }
      }
    } catch (_) {}
  }

  function _recordHeaders(d) {
    try {
      const meta = pendingMeta.get(d.requestId);
      if (!meta) return;
      for (const h of (d.requestHeaders || [])) {
        const name = String(h.name || "");
        if (!h.value || SENS_HDR_RE.test(name) || /^sec-|^cf-|^user-agent$/i.test(name)) continue;
        if (/^(content-type|accept|x-requested-with|x-csrf-token|x-xsrf-token|x-requested-by|referer)$/i.test(name)) {
          if (name.toLowerCase() === "referer") continue;  // Referer 由浏览器按上下文自动带
          meta.headers[name] = String(h.value).slice(0, 300);
          if (name.toLowerCase() === "content-type") {
            const map = tpls.get(d.tabId);
            if (map) {
              const u = new URL(meta.url);
              const t = map.get(meta.method + " " + u.pathname);
              if (t) t.contentType = String(h.value).slice(0, 100);
            }
          }
        }
      }
      if (meta.headers["x-csrf-token"] || meta.headers["X-CSRF-Token"]) {
        // CSRF token 存进模板供同会话重放使用（不落服务端磁盘）
        const map = tpls.get(d.tabId);
        if (map) {
          const u = new URL(meta.url);
          const t = map.get(meta.method + " " + u.pathname);
          if (t) { t.headers = Object.assign({}, t.headers || {}, meta.headers); }
        }
      } else if (Object.keys(meta.headers).length) {
        const map = tpls.get(d.tabId);
        if (map) {
          const u = new URL(meta.url);
          const t = map.get(meta.method + " " + u.pathname);
          if (t) { t.headers = Object.assign({}, t.headers || {}, meta.headers); }
        }
      }
    } catch (_) {}
  }

  function _recordEnd(d, ok) {
    try {
      if (d.tabId != null && d.tabId >= 0) {
        const cur = inflight.get(d.tabId) || 0;
        inflight.set(d.tabId, Math.max(0, cur - 1));
        lastEnd.set(d.tabId, Date.now());
      }
      const meta = pendingMeta.get(d.requestId);
      if (meta) {
        pendingMeta.delete(d.requestId);
        meta.status = ok ? (d.statusCode || 0) : -1;
        meta.ms = Date.now() - meta.ts;
        meta.fromCache = !!d.fromCache;
        const list = metaLog.get(d.tabId) || [];
        list.push({ method: meta.method, url: _maskUrlStr(meta.url.slice(0, 200)), s: meta.status, ms: meta.ms });
        while (list.length > 40) list.shift();
        metaLog.set(d.tabId, list);
      }
    } catch (_) {}
  }

  function _maskUrlStr(u) {
    return String(u || "").replace(/([?&](?:token|sign|sid|session|cookie|_tb_token_|_m_h5_tk|access_token)=)[^&#\s]+/gi, "$1[REDACTED]");
  }

  function _hash(s) {
    let h = 0;
    for (let i = 0; i < s.length; i++) h = ((h << 5) - h + s.charCodeAt(i)) | 0;
    return h;
  }

  try {
    const urls = { urls: ["http://*/*", "https://*/*"] };
    chrome.webRequest.onBeforeRequest.addListener(_recordStart, urls);
    try { chrome.webRequest.onSendHeaders.addListener(_recordHeaders, urls, ["requestHeaders", "extraHeaders"]); }
    catch (_) { chrome.webRequest.onSendHeaders.addListener(_recordHeaders, urls); }
    chrome.webRequest.onCompleted.addListener((d) => _recordEnd(d, true), urls);
    chrome.webRequest.onErrorOccurred.addListener((d) => _recordEnd(d, false), urls);
    chrome.tabs.onRemoved.addListener((tabId) => {
      inflight.delete(tabId); lastEnd.delete(tabId); reqLog.delete(tabId);
      tpls.delete(tabId); metaLog.delete(tabId);
    });
  } catch (_) {}

  function recent(tabId, limit) {
    const list = metaLog.get(tabId) || [];
    return list.slice(-Math.max(1, Math.min(Number(limit) || 12, 30))).map((x) => ({ method: x.method, u: _maskUrlStr(String(x.url || x.u || "")).slice(0, 160), s: x.s || x.status || 0, ms: x.ms || 0 }));
  }

  function networkIdle(tabId) {
    const n = inflight.get(tabId) || 0;
    const le = lastEnd.get(tabId) || 0;
    return { inflight: n, idle_ms: le ? Math.max(0, Date.now() - le) : 999999 };
  }

  function ratePerMin(tabId) {
    const now = Date.now();
    const rl = reqLog.get(tabId) || [];
    _pruneArr(rl, now - 60000);
    return rl.length;
  }

  function list(tabId, query) {
    const map = tpls.get(tabId);
    if (!map) return [];
    const q = String(query || "").toLowerCase();
    return Array.from(map.values()).reverse()
      .filter((t) => !q || (t.url + " " + t.path).toLowerCase().includes(q))
      .slice(0, 15)
      .map((t) => ({
        id: t.id, method: t.method, path: t.path,
        display: _maskUrlStr(t.url).length > 160 ? _maskUrlStr(t.url).slice(0, 160) + "…" : _maskUrlStr(t.url),
        has_page_param: !!t.has_page_param, ts: t.ts, source: "webRequest",
      }));
  }

  function getTemplateForRun(tabId, opts) {
    opts = opts || {};
    const map = tpls.get(tabId);
    let tpl = null;
    if (map && map.size) {
      const all = Array.from(map.values()).slice().reverse();
      if (opts.template_id) tpl = all.find((t) => t.id === opts.template_id) || null;
      const mWant = opts.method ? String(opts.method).toUpperCase() : "";
      if (!tpl && opts.url_contains) {
        const q = String(opts.url_contains).toLowerCase();
        tpl = all.find((t) => (t.url + " " + t.path).toLowerCase().includes(q) && (!mWant || String(t.method || "GET").toUpperCase() === mWant)) || null;
      }
    }
    if (!tpl) return null;
    // 只把去敏后允许的头带进重放：Accept / Content-Type / X-Requested-With / CSRF token
    const hdrs = {};
    for (const k of Object.keys(tpl.headers || {})) {
      if (SENS_HDR_RE.test(k)) continue;
      if (/^(accept|content-type|x-requested-with|x-csrf-token|x-xsrf-token)$/i.test(k)) hdrs[k] = tpl.headers[k];
    }
    if (!Object.keys(hdrs).some((k) => k.toLowerCase() === "content-type") && tpl.contentType) hdrs["Content-Type"] = tpl.contentType;
    return { method: tpl.method, url: tpl.url, path: tpl.path, body: tpl.body, headers: hdrs, contentType: tpl.contentType };
  }

  // 注入到页面 ISOLATED 世界执行分页重放（chrome.scripting 自动 await 返回的 Promise；不触碰 MAIN 世界 window）
  async function replayInPageFn(tpl, spec) {
    const intervalMs = Math.max(300, Math.min(Number(spec.interval_ms || 600) || 600, 3000));
    const maxPages = Math.max(1, Math.min(Number(spec.max_pages || spec.pages || 3) || 3, 10));
    const startPage = Math.max(1, Math.min(Number(spec.start_page != null ? spec.start_page : spec.page_start != null ? spec.page_start : 1) || 1, 100000));
    const stepDir = spec.direction === "down" ? -1 : 1;
    const pageParam = String(spec.page_param || "");
    const sizeParam = String(spec.size_param || "");
    const pageSize = spec.page_size != null ? Number(spec.page_size) : null;
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    let pnoCur = startPage;

    function replacePage(url, body) {
      let newUrl = url, newBody = body;
      const pn = pageParam || "page";
      try {
        const u = new URL(url, location.href);
        const keys = [pageParam, "page", "pageNo", "pageNum", "currentPage", "page_no", "page_num"].filter(Boolean);
        let hit = false;
        for (const k of keys) { if (u.searchParams.has(k)) { u.searchParams.set(k, String(pnoCur)); hit = true; } }
        if (!hit || pageParam) u.searchParams.set(pn, String(pnoCur));
        if (pageSize != null) {
          for (const k of (sizeParam ? [sizeParam] : ["pageSize", "page_size", "limit", "size"])) { if (u.searchParams.has(k)) u.searchParams.set(k, String(pageSize)); }
        }
        newUrl = u.href;
      } catch (_) {}
      if (newBody) {
        const b = String(newBody);
        if (b.trim().startsWith("{")) {
          try {
            const o = JSON.parse(b);
            for (const k of [pageParam, "page", "pageNo", "pageNum", "currentPage", "page_no"].filter(Boolean)) { if (k in o) o[k] = pnoCur; }
            o[pn] = pnoCur;
            if (pageSize != null) { for (const k of ["pageSize", "page_size", "limit", "size"]) { if (k in o) o[k] = pageSize; } }
            newBody = JSON.stringify(o);
          } catch (_) {}
        } else if (b.includes("=")) {
          const params = new URLSearchParams(b);
          params.set(pn, String(pnoCur));
          if (pageSize != null) params.set(sizeParam || "pageSize", String(pageSize));
          newBody = params.toString();
        }
      }
      return { url: newUrl, body: newBody };
    }

    // 结果脱敏（与 api_sense compactJson 同思路：去密码/token/cookie/手机号）
    const SECRET_RE = /pass|pwd|token|cookie|secret|auth|sign|mobile|phone|idcard|realname/i;
    function clean(val, depth) {
      if (depth > 7) return "[DEEP]";
      if (val == null || typeof val === "number" || typeof val === "boolean") return val;
      if (typeof val === "string") {
        const s = val;
        if (s.length > 500) return s.slice(0, 500) + "…";
        return s.replace(/\b1[3-9]\d{9}\b/g, "[PHONE]").replace(/([?&](?:token|sign|sid|session|cookie|_tb_token_)=)[^&#\s]+/gi, "$1[REDACTED]");
      }
      if (Array.isArray(val)) {
        const out = [];
        for (let i = 0; i < Math.min(val.length, 80); i++) out.push(clean(val[i], depth + 1));
        return out;
      }
      if (typeof val === "object") {
        const o = {};
        for (const k of Object.keys(val).slice(0, 60)) {
          if (SECRET_RE.test(k)) { o[k] = "[REDACTED]"; continue; }
          o[k] = clean(val[k], depth + 1);
        }
        return o;
      }
      return String(val);
    }

    try {
      const u0 = new URL(tpl.url, location.href);
      if (u0.origin !== location.origin) return { ok: false, error: "cross_origin_blocked", message: "只允许重放当前站点同源请求模板" };
    } catch (_) { return { ok: false, error: "bad_template_url" }; }

    const pages = [];
    let okPages = 0;
    for (let i = 0; i < maxPages; i++) {
      pnoCur = startPage + i * stepDir;
      if (pnoCur < 1) break;
      const rp = replacePage(tpl.url, tpl.body);
      const headers = Object.assign({ "Accept": "application/json, text/plain, */*" }, tpl.headers || {});
      if (tpl.method === "POST" && !Object.keys(headers).some((k) => k.toLowerCase() === "content-type")) {
        headers["Content-Type"] = (tpl.contentType && String(tpl.contentType).indexOf("form") >= 0) ? tpl.contentType : "application/x-www-form-urlencoded;charset=UTF-8";
      }
      const t0 = Date.now();
      let resp;
      try {
        resp = await fetch(rp.url, { method: tpl.method, headers, body: tpl.method === "POST" ? rp.body : undefined, credentials: "include", cache: "no-store" });
      } catch (e) {
        pages.push({ page: pnoCur, ok: false, error: String((e && e.message) || e) });
        break;
      }
      const status = resp.status, ct = resp.headers.get("content-type") || "";
      const ms = Date.now() - t0;
      if (status === 401 || status === 403 || /login|passport/i.test(resp.url || "")) {
        pages.push({ page: pnoCur, ok: false, status, error: "login_required_or_forbidden" });
        break;
      }
      if (status >= 400) { pages.push({ page: pnoCur, ok: false, status, error: "http_" + status }); break; }
      const tx = await resp.text();
      if (!/json|javascript|text\/plain|^\s*[\[{]/i.test(ct + tx.slice(0, 1))) {
        pages.push({ page: pnoCur, ok: false, status, error: "non_json_response" });
        break;
      }
      let data;
      try { data = JSON.parse(tx); } catch (_) { data = tx.slice(0, 2000); }
      okPages++;
      pages.push({ page: pnoCur, ok: true, status, ms, data: clean(data, 0) });
      if (i + 1 < maxPages) await sleep(intervalMs);
    }
    return { ok: okPages > 0, template: { method: tpl.method, path: tpl.path }, pages, count: pages.length, ok_pages: okPages, interval_ms: intervalMs };
  }

  root.NetGuard = {
    recent, networkIdle, ratePerMin, list, getTemplateForRun, replayInPageFn,
    isReadOnlyTemplate,
    _resetForTests: function () { inflight.clear(); lastEnd.clear(); reqLog.clear(); tpls.clear(); metaLog.clear(); pendingMeta.clear(); },
  };
})();
