/* BrowserPilot · runtime_agent.js — v0.33.0 M1 environment registry agent (service-worker side).
 *
 * Owns the extension half of SPEC-001 (control plane & identity):
 *   - stable identity: installId (per user-data-dir) + envId (operator label or derived) + clientId (kept for 0.3x compat)
 *   - registers with the center on startup / on config change / on revoked, sends caps + mode + tags
 *   - long-poll carries &gen=&conn= ; a `revoked` answer means "a newer connection took this env" → stop acting,
 *     clear env state and re-register with a fresh connection (generation bump is decided by the center, never here)
 *   - `cancels` delivered on the poll are applied to in-flight jobs (cooperative cancel before the next atomic step)
 *   - `mode` (focus | background) decides whether the AI may bring tabs to the front: in background mode every
 *     focus request goes through _bringToFront() and is refused unless the operator explicitly handed over.
 * Pure Chrome APIs + the sw.js helpers (getK/setK are NOT assumed; everything uses chrome.storage directly).
 */
var RuntimeAgent = (function () {
  "use strict";
  var PROTOCOL_VERSION = 3;
  var TOOLS = ["open", "tabs", "snapshot", "extract", "click", "type", "key", "scroll", "vision", "wait", "do", "batch",
    "close", "hover", "drag", "patch", "login", "eval", "record", "mine_components", "flywheel_status", "flywheel_pull",
    "region_pick", "marks", "im_map", "im_list", "im_open", "im_read", "im_sync", "im_send"];   // v0.37.0 SPEC-004：im_send 广告能力，实际放行由中心策略引擎与 gate 决定（policy=off 一律拒）
  var state = { envId: "", clientId: "", gen: 0, conn: "", registered: false, lastRegister: 0, mode: "focus", revoked: false };
  var _pending = null;

  function log() { try { console.log.apply(console, ["[runtime-agent]"].concat([].slice.call(arguments))); } catch (_) {} }

  function getK(keys) {
    return new Promise(function (res) {
      try { chrome.storage.local.get(keys, function (s) { res(s || {}); }); } catch (_) { res({}); }
    });
  }
  function setK(obj) {
    return new Promise(function (res) { try { chrome.storage.local.set(obj, function () { res(true); }); } catch (_) { res(false); } });
  }

  function randomId(prefix) {
    var s = "";
    try { var a = new Uint8Array(8); crypto.getRandomValues(a); for (var i = 0; i < a.length; i++) s += (a[i] + 256).toString(16).slice(1); } catch (_) {}
    while (s.length < 16) s += Math.random().toString(16).slice(2);
    return prefix + s.slice(0, 16);
  }

  function normalizeEnvId(raw, fallback) {
    var s = String(raw || "").trim().toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").replace(/-{2,}/g, "-");
    if (!s) s = fallback || "";
    if (!/^[a-z0-9]/.test(s)) s = "e" + s;
    return s.slice(0, 64);
  }

  async function identity() {
    var s = await getK({ installId: "", clientId: "", envId: "", envLabel: "", envGen: 0, envConn: "", envMode: "" });
    var changed = false;
    if (!s.installId) { s.installId = randomId("inst-"); changed = true; }
    if (!s.clientId) { s.clientId = "ext-" + s.installId.slice(5, 13); changed = true; }
    // envId: operator label > explicit envId > derived from installId. Never derived from clientId (shared across copies).
    var derived = "env-" + s.installId.slice(5, 13);
    var envId = normalizeEnvId(s.envLabel, derived);
    if (envId !== s.envId) { s.envId = envId; changed = true; }
    if (changed) await setK({ installId: s.installId, clientId: s.clientId, envId: s.envId });
    state.clientId = s.clientId; state.envId = s.envId;
    state.gen = Number(s.envGen) || 0; state.conn = s.envConn || "";
    state.mode = s.envMode === "background" ? "background" : "focus";
    return s;
  }

  async function tags() {
    var s = await getK({ envTags: "", operatorName: "" });
    var out = {};
    var raw = String(s.envTags || "").trim();
    raw.split(/[,，;；\s]+/).forEach(function (kv) {
      var i = kv.indexOf(":"); if (i <= 0) i = kv.indexOf("=");
      if (i > 0) { var k = kv.slice(0, i).trim().slice(0, 24), v = kv.slice(i + 1).trim().slice(0, 60); if (k && v) out[k] = v; }
    });
    if (!out.operator && s.operatorName) out.operator = String(s.operatorName).slice(0, 60);
    return out;
  }

  async function caps() {
    var ver = "";
    try { ver = String(chrome.runtime.getManifest().version); } catch (_) {}
    var node = "";
    try { node = (await getK({ flywheelNodeId: "" })).flywheelNodeId || ""; } catch (_) {}
    return {
      extension_version: ver,
      protocol_version: PROTOCOL_VERSION,
      tools: TOOLS,
      spec_versions: Object.assign({ "SPEC-001": 1, "SPEC-002": 1, "SPEC-003": 1, "SPEC-004": 1 }, (await getK({ imSpecVersions: {} })).imSpecVersions || {}),   // v0.36.0：IM 规格版本表（sw.js _refreshImSpecVersions 写入）
      background_capture: false,       // M1: no CDP background screenshot yet (stays honest until measured)
      persistent_outbox: true,     // resultOutbox in chrome.storage.local survives SW restart (v0.35.0 F1)
      transports: ["extension"],
      node_id: node
    };
  }

  async function register(reason) {
    var now = Date.now();
    if (_pending) return _pending;
    if (!reason && now - state.lastRegister < 4000) return state.registered;
    _pending = (async function () {
      try {
        var id = await identity();
        var c = await cfgDash();
        if (!c.dash) { state.registered = false; return false; }
        var conn = state.conn || randomId("cnx-");
        var body = {
          env_id: id.envId, client_id: id.clientId, connection_id: conn, mode: state.mode,
          label: String((await getK({ envLabel: "" })).envLabel || ""),
          tags: await tags(), caps: await caps(), lease_ms: 60000
        };
        var r = await dashFetch("/api/ext/envs/register", { method: "POST", body: JSON.stringify(body) });
        state.lastRegister = Date.now();
        if (!(r && r.ok && r.data && r.data.ok)) {
          state.registered = false;
          log("register failed", r && r.status, r && (r.data && r.data.error || r.text));
          return false;
        }
        state.gen = Number(r.data.generation) || 0;
        state.conn = conn; state.registered = true; state.revoked = false;
        await setK({ envGen: state.gen, envConn: conn, envId: r.data.env_id || id.envId, clientId: id.clientId });
        // a re-bound client_id elsewhere revokes that other env on the center; nothing to do here
        log("registered", r.data.env_id, "gen", state.gen);
        return true;
      } catch (e) {
        state.registered = false; log("register error", e && e.message);
        return false;
      } finally { _pending = null; }
    })();
    return _pending;
  }

  async function cfgDash() {
    try { return await cfg(); } catch (_) { return (await getK({ dash: "" })) || {}; }
  }

  async function onRevoked(data) {
    // SPEC-001 §3.2: a newer connection owns this env now. Stop acting, drop stale identity, re-register as the new connection.
    state.revoked = true; state.registered = false;
    await setK({ envGen: 0, envConn: "" });
    state.gen = 0; state.conn = "";
    log("revoked", data && data.reason);
    try { await relayLog("env revoked: " + String((data && data.reason) || "") + " → 重新注册"); } catch (_) {}
    await register("revoked");
  }

  async function ensure() {
    var s = await identity();
    if (!s.clientId) return false;
    if (!state.registered) return await register("ensure");
    return true;
  }

  async function pollParams() {
    var s = await identity();
    return { client_id: s.clientId, gen: state.gen, conn: state.conn, env_id: s.envId };
  }

  async function onStorageChanged(ch, area) {
    if (area !== "local" || !ch) return;
    if (ch.envMode || ch.envLabel || ch.envTags || ch.dash || ch.imSpecVersions) {   // v0.36.0：IM 规格版本变化 → 重注册让中心 gate 拿到新 spec_versions
      state.registered = false;             // re-register with the new mode / label / tags on next poll
      await register("storage");
    }
  }

  async function status() {
    var s = await identity();
    return { ok: true, env_id: s.envId, client_id: s.clientId, generation: state.gen, connection_id: state.conn,
      registered: state.registered, mode: state.mode, revoked: state.revoked, protocol_version: PROTOCOL_VERSION,
      extension_version: (await caps()).extension_version };
  }

  async function setMode(mode) {
    mode = mode === "background" ? "background" : "focus";
    state.mode = mode;
    await setK({ envMode: mode });
    state.registered = false;
    await register("mode");
    return mode;
  }

  try { chrome.storage.onChanged.addListener(onStorageChanged); } catch (_) {}

  return {
    PROTOCOL_VERSION: PROTOCOL_VERSION,
    ensure: ensure, register: register, onRevoked: onRevoked, pollParams: pollParams, status: status, setMode: setMode,
    identity: identity,
    get mode() { return state.mode; },
    get envId() { return state.envId; },
    get generation() { return state.gen; },
    get registered() { return state.registered; }
  };
})();
