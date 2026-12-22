/* v0.31.0 CDP 原生输入执行器（L2 真人级输入层）
 * 使用 chrome.debugger 的 Input.* 域发出 isTrusted=true 的原生鼠标/键盘/文本事件。
 * 纪律：
 *  1) 绝不调用 Runtime.enable / Runtime.evaluate（降低页面侧暴露面）；
 *  2) 会话池按 tab 管理，单飞 attach、每 tab 指令串行队列，避免并发点击交错或重复 attach；
 *  3) 默认空闲 cdpIdleSec（25s）自动 detach，避免黄色调试条常驻或反复闪烁；
 *  4) 遇 F12 占用（Another debugger is already attached）或用户关闭调试条，返回结构化 cdp_unavailable 错误供上层降级 L1。
 */
(function () {
  "use strict";
  const root = typeof self !== "undefined" ? self : globalThis;
  if (root.CdpInput) return;

  const VERSION = "1.3";
  const sessions = new Map();      // tabId -> { attached: true, lastUsed: number, detachTimer: number|null }
  const locks = new Map();         // tabId -> Promise chain tail
  const cursors = new Map();       // tabId -> { x, y }
  let idleMs = 25000;

  function rnd(a, b) { return a + Math.random() * (b - a); }
  function irnd(a, b) { return Math.floor(rnd(a, b + 1)); }
  function sleep(ms) { return new Promise((r) => setTimeout(r, Math.max(0, Math.round(ms)))); }

  function _cdpError(msg) {
    const m = String(msg || "cdp_error");
    const err = new Error(m);
    err.cdp_unavailable = /another debugger|already attached|not allowed|cannot access|target closed|session closed|no tab with given id|debugger is not attached|cannot find default context/i.test(m);
    return err;
  }

  function isDebuggerBusyError(m) {
    return /another debugger|already attached/i.test(String(m || ""));
  }

  function _armIdleTimer(tabId) {
    const s = sessions.get(tabId);
    if (!s) return;
    if (s.detachTimer) { clearTimeout(s.detachTimer); s.detachTimer = null; }
    s.detachTimer = setTimeout(() => {
      const cur = sessions.get(tabId);
      if (!cur) return;
      const since = Date.now() - (cur.lastUsed || 0);
      if (since + 50 >= idleMs) detach(tabId, "idle_timeout").catch(() => {});
      else _armIdleTimer(tabId);
    }, Math.max(1000, idleMs - 1000));
  }

  function _touch(tabId) {
    const s = sessions.get(tabId);
    if (s) { s.lastUsed = Date.now(); _armIdleTimer(tabId); }
  }

  // 串行化同一个 tab 上的所有 CDP 会话动作，防止并发轨迹穿插
  function _serial(tabId, fn) {
    const prev = locks.get(tabId) || Promise.resolve();
    const next = prev.catch(() => {}).then(fn);
    locks.set(tabId, next);
    next.finally(() => { if (locks.get(tabId) === next) locks.delete(tabId); }).catch(() => {});
    return next;
  }

  async function _send(tabId, method, params) {
    try {
      const r = await chrome.debugger.sendCommand({ tabId }, method, params || {});
      return r;
    } catch (e) {
      const msg = String((e && e.message) || e || "");
      if (/not attached|session closed|target closed|no tab/i.test(msg)) {
        sessions.delete(tabId);
      }
      throw _cdpError(msg);
    }
  }

  async function attach(tabId) {
    tabId = Number(tabId);
    if (!tabId || tabId <= 0) throw _cdpError("invalid_tab_id");
    if (sessions.has(tabId)) { _touch(tabId); return true; }
    try {
      await chrome.debugger.attach({ tabId }, VERSION);
    } catch (e) {
      const msg = String((e && e.message) || e || "");
      const err = _cdpError(msg);
      if (isDebuggerBusyError(msg)) err.code = "debugger_busy";
      throw err;
    }
    sessions.set(tabId, { attached: true, lastUsed: Date.now(), detachTimer: null });
    // 只校准目标列表，不启用 Runtime 域
    try { await chrome.debugger.getTargets(); } catch (_) {}
    _armIdleTimer(tabId);
    return true;
  }

  async function detach(tabId, reason) {
    const s = sessions.get(tabId);
    if (s && s.detachTimer) { clearTimeout(s.detachTimer); s.detachTimer = null; }
    sessions.delete(tabId);
    cursors.delete(tabId);
    if (!s) return { ok: true, already: true };
    try { await chrome.debugger.detach({ tabId }); } catch (_) {}
    return { ok: true, reason: reason || "manual" };
  }

  async function detachNow(tabId) {
    try {
      await detach(tabId, "risk_cooldown");
    } catch (_) {}
  }

  // 全局 debugger / tab 生命周期监听（顶层同步注册，符合 MV3 SW 唤醒规则）
  try {
    chrome.debugger.onDetach.addListener((src) => {
      if (src && src.tabId) {
        const s = sessions.get(src.tabId);
        if (s && s.detachTimer) clearTimeout(s.detachTimer);
        sessions.delete(src.tabId);
        cursors.delete(src.tabId);
      }
    });
    chrome.tabs.onRemoved.addListener((tabId) => {
      const s = sessions.get(tabId);
      if (s && s.detachTimer) clearTimeout(s.detachTimer);
      sessions.delete(tabId);
      cursors.delete(tabId);
    });
  } catch (_) {}

  function _bez(t, p0, p1, p2) {
    const u = 1 - t;
    return u * u * p0 + 2 * u * t * p1 + u * u * p2;
  }

  async function _moveCurve(tabId, x, y, opts) {
    opts = opts || {};
    const prev = cursors.get(tabId);
    let sx, sy;
    if (prev && Math.hypot(prev.x - x, prev.y - y) < 900) {
      sx = prev.x; sy = prev.y;
    } else {
      sx = Math.max(4, x - rnd(90, 240));
      sy = Math.max(4, y - rnd(30, 110));
    }
    const dist = Math.hypot(x - sx, y - sy);
    const steps = Math.max(4, Math.min(14, Math.round(dist / 28)));
    const perp = rnd(-12, 12) * Math.min(1.5, dist / 120);
    const cx = (sx + x) / 2 + perp * 0.4;
    const cy = (sy + y) / 2 - rnd(4, 18);
    for (let i = 1; i <= steps; i++) {
      const t = i / steps;
      const px = Math.round(_bez(t, sx, cx, x) * 10) / 10;
      const py = Math.round(_bez(t, sy, cy, y) * 10) / 10;
      await _send(tabId, "Input.dispatchMouseEvent", { type: "mouseMoved", x: px, y: py, button: "none", buttons: 0 });
      await sleep(rnd(7, 17));
    }
    await _send(tabId, "Input.dispatchMouseEvent", { type: "mouseMoved", x, y, button: "none", buttons: 0 });
    cursors.set(tabId, { x, y });
  }

  async function _pressOnce(tabId, x, y, pressMs) {
    await _send(tabId, "Input.dispatchMouseEvent", {
      type: "mousePressed", x, y, button: "left", buttons: 1, clickCount: 1,
    });
    await sleep(pressMs || rnd(55, 115));
    await _send(tabId, "Input.dispatchMouseEvent", {
      type: "mouseReleased", x, y, button: "left", buttons: 0, clickCount: 1,
    });
  }

  async function click(tabId, x, y, opts) {
    opts = opts || {};
    return _serial(tabId, async () => {
      await attach(tabId);
      x = Math.round(Number(x)); y = Math.round(Number(y));
      if (!isFinite(x) || !isFinite(y)) throw _cdpError("invalid_point");
      const t0 = Date.now();
      await _moveCurve(tabId, x, y);
      await sleep(rnd(18, 55));
      const pressMs = rnd(58, 112);
      if (opts.double) {
        await _pressOnce(tabId, x, y, pressMs);
        await sleep(rnd(75, 115));
        await _send(tabId, "Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", buttons: 1, clickCount: 2 });
        await sleep(rnd(40, 75));
        await _send(tabId, "Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", buttons: 0, clickCount: 2 });
      } else {
        await _pressOnce(tabId, x, y, pressMs);
      }
      _touch(tabId);
      return { ok: true, backend: "cdp", is_trusted: true, x, y, press_ms: Math.round(pressMs), elapsed_ms: Date.now() - t0, double: !!opts.double };
    });
  }

  function _modBits(mods) {
    const arr = Array.isArray(mods) ? mods.map((x) => String(x || "").toLowerCase()) : [];
    let bits = 0;
    if (arr.some((m) => m === "alt")) bits |= 1;
    if (arr.some((m) => m === "ctrl" || m === "control")) bits |= 2;
    if (arr.some((m) => m === "meta" || m === "cmd" || m === "command")) bits |= 4;
    if (arr.some((m) => m === "shift")) bits |= 8;
    return bits;
  }

  function _isMac() {
    try { return /Mac|iPhone|iPad/.test(String((navigator && navigator.userAgent) || "")); } catch (_) { return false; }
  }

  async function _keyEvent(tabId, keyName, opts) {
    opts = opts || {};
    const bits = opts.modifiers || 0;
    const keyMap = {
      esc: ["Escape", "Escape", 27], escape: ["Escape", "Escape", 27],
      enter: ["Enter", "Enter", 13], return: ["Enter", "Enter", 13],
      tab: ["Tab", "Tab", 9], space: [" ", "Space", 32], " ": [" ", "Space", 32],
      backspace: ["Backspace", "Backspace", 8], delete: ["Delete", "Delete", 46],
      arrowdown: ["ArrowDown", "ArrowDown", 40], down: ["ArrowDown", "ArrowDown", 40],
      arrowup: ["ArrowUp", "ArrowUp", 38], up: ["ArrowUp", "ArrowUp", 38],
      arrowleft: ["ArrowLeft", "ArrowLeft", 37], left: ["ArrowLeft", "ArrowLeft", 37],
      arrowright: ["ArrowRight", "ArrowRight", 39], right: ["ArrowRight", "ArrowRight", 39],
      home: ["Home", "Home", 36], end: ["End", "End", 35],
      pageup: ["PageUp", "PageUp", 33], pagedown: ["PageDown", "PageDown", 34],
    };
    const raw = String(keyName || "");
    const km = keyMap[raw.toLowerCase()];
    const isSpecial = !!km;
    // 非 ASCII 多字文本（模型误把中文整句传给 key）→ 走 insertText 真输入法通道，绝不逐字 keyDown 乱码
    if (!isSpecial && (raw.length > 1 || /[^\x00-\x7f]/.test(raw))) {
      await _send(tabId, "Input.insertText", { text: raw });
      return { ok: true, backend: "cdp_insertText", text: raw };
    }
    const key = km ? km[0] : raw.slice(0, 1);
    const code = km ? km[1] : (/^[a-z]$/i.test(key) ? "Key" + key.toUpperCase() : (/^\d$/.test(key) ? "Digit" + key : key));
    const vk = km ? km[2] : (key.length === 1 ? key.toUpperCase().charCodeAt(0) : 0);
    let text = "";
    if (!bits) {
      if (key === "Enter") text = "\r";
      else if (key.length === 1 && key !== "Backspace" && key !== "Tab") text = key;
    }
    const base = { key, code, windowsVirtualKeyCode: vk, nativeVirtualKeyCode: vk, modifiers: bits };
    const downType = (text && !(bits & 7)) ? "keyDown" : "rawKeyDown";
    const downEv = Object.assign({}, base, { type: downType });
    if (text && !(bits & 7)) downEv.text = text;
    if ((bits & 6) && String(key).toLowerCase() === "a") { downEv.commands = ["SelectAll"]; downEv.type = "keyDown"; }
    await _send(tabId, "Input.dispatchKeyEvent", downEv);
    await sleep(rnd(18, 45));
    await _send(tabId, "Input.dispatchKeyEvent", Object.assign({}, base, { type: "keyUp" }));
    return { ok: true, backend: "cdp", key, is_trusted: true };
  }

  async function key(tabId, keyName, modifiers, opts) {
    opts = opts || {};
    return _serial(tabId, async () => {
      await attach(tabId);
      const r = await _keyEvent(tabId, keyName, { modifiers: _modBits(modifiers) });
      _touch(tabId);
      return r;
    });
  }

  async function typeText(tabId, x, y, text, opts) {
    opts = opts || {};
    return _serial(tabId, async () => {
      await attach(tabId);
      x = Math.round(Number(x)); y = Math.round(Number(y));
      const s = String(text != null ? text : "");
      const t0 = Date.now();
      // 1) 真实鼠标移动并点击聚焦输入框
      await _moveCurve(tabId, x, y);
      await sleep(rnd(15, 45));
      await _pressOnce(tabId, x, y, rnd(45, 85));
      await sleep(rnd(45, 95));
      // 2) 清空已有内容（Ctrl/Meta+A + Backspace，真实可信按键）
      if (opts.clear !== false) {
        await _keyEvent(tabId, "a", { modifiers: _isMac() ? 4 : 2 });
        await sleep(rnd(20, 45));
        await _keyEvent(tabId, "Backspace", { modifiers: 0 });
        await sleep(rnd(20, 45));
      }
      // 3) 分段 insertText 输入（支持中文，isTrusted=true，触发真实 beforeinput/input）
      if (s) {
        let pos = 0;
        while (pos < s.length) {
          const cs = s.length <= 8 ? s.length : (3 + Math.floor(Math.random() * 5));
          const part = s.slice(pos, pos + cs);
          await _send(tabId, "Input.insertText", { text: part });
          pos += part.length;
          if (pos < s.length) await sleep(rnd(28, 70));
        }
      }
      await sleep(rnd(40, 90));
      // 4) 回车提交
      if (opts.submit) {
        await sleep(rnd(60, 140));
        await _keyEvent(tabId, "Enter", { modifiers: 0 });
      }
      _touch(tabId);
      return { ok: true, backend: "cdp", is_trusted: true, typed_len: s.length, submit: !!opts.submit, elapsed_ms: Date.now() - t0 };
    });
  }

  function status(tabId) {
    const out = [];
    for (const [id, s] of sessions) {
      if (tabId == null || Number(tabId) === id) out.push({ tabId: id, attached: !!s.attached, idle_ms: Date.now() - (s.lastUsed || 0) });
    }
    return { idle_ms: idleMs, sessions: out };
  }

  function configure(cfg) {
    cfg = cfg || {};
    if (cfg.idleMs != null || cfg.cdpIdleSec != null) {
      const ms = cfg.idleMs != null ? Number(cfg.idleMs) : Number(cfg.cdpIdleSec) * 1000;
      if (isFinite(ms) && ms > 0) idleMs = Math.max(5000, Math.min(ms, 180000));
    }
  }

  function isAttached(tabId) { return sessions.has(Number(tabId)); }

  root.CdpInput = {
    attach, detach, detachNow, click, key, typeText, status, configure, isAttached,
    _internal: { _keyEvent, _modBits, sessions, isDebuggerBusyError },
  };
})();
