/* ReplayPilot Web Studio · MAIN world 外部执行器与录制器（v0.39.0）
 * 通过 <script src="chrome-extension://..."> 加载，作为外部脚本可在 MAIN world 执行，
 * 避免 MV3 ISOLATED world 注入内联 <script> 被扩展 CSP script-src 'self' 拦截的问题。
 */
(function () {
  if (!window.__yhStudioRec) {
    window.__yhStudioRec = true;
    window.__yhPageErrors = window.__yhPageErrors || [];
    function wErr() {
      try {
        var el = document.getElementById('__yh-studio-errlog');
        if (el) el.textContent = JSON.stringify((window.__yhPageErrors || []).slice(-25));
      } catch (_) {}
    }
    window.addEventListener('error', function (e) {
      if (e && e.target && e.target !== window && e.target.tagName) return;
      window.__yhPageErrors.push(String((e && e.message) || 'error') + ' @' + String((e && e.filename) || '').slice(-40) + ':' + ((e && e.lineno) || 0));
      window.__yhPageErrors = window.__yhPageErrors.slice(-40);
      wErr();
    }, true);
    window.addEventListener('unhandledrejection', function (e) {
      var r = e && e.reason;
      window.__yhPageErrors.push('unhandledrejection: ' + String(r && (r.stack || r.message) || r));
      window.__yhPageErrors = window.__yhPageErrors.slice(-40);
      wErr();
    });
    function pushEv(kind, ev) {
      try {
        if (ev.composedPath) {
          var p = ev.composedPath();
          for (var i = 0; i < p.length; i++) {
            if (p[i] && (p[i].id === '__yh-studio-dock-host' || p[i].id === '__yh-studio-cursor-host')) return;
          }
        }
        var el = document.getElementById('__yh-studio-events');
        if (!el) return;
        var arr = [];
        try { arr = JSON.parse(el.textContent || '[]'); } catch (_) { arr = []; }
        var t = ev.target || {};
        var txt = String(t.innerText || t.value || t.textContent || '').replace(/\s+/g, ' ').slice(0, 40);
        arr.push({ kind: kind, isTrusted: !!ev.isTrusted, tag: String(t.tagName || '').toLowerCase(), id: String(t.id || ''), text: txt, key: ev.key || '', x: ev.clientX || 0, y: ev.clientY || 0, t: Date.now() });
        el.textContent = JSON.stringify(arr.slice(-30));
      } catch (_) {}
    }
    document.addEventListener('click', function (e) { pushEv('click', e); }, true);
    document.addEventListener('keydown', function (e) { pushEv('key', e); }, true);
  }

  var cs = document.currentScript;
  if (!cs) return;
  var raw = cs.getAttribute('data-yh-cfg');
  if (!raw) { try { cs.remove(); } catch (_) {} return; }
  var cfg = {};
  try { cfg = JSON.parse(raw); } catch (_) {}
  var outId = cfg.outId;
  if (!outId) { try { cs.remove(); } catch (_) {} return; }

  function fin(o) {
    try {
      var box = document.getElementById(outId);
      if (box) {
        try { box.textContent = JSON.stringify(o); }
        catch (_) { box.textContent = '{"ok":false,"error":"ser_fail"}'; }
        box.setAttribute('data-done', '1');
      }
    } catch (_) {}
    try { cs.remove(); } catch (_) {}
  }

  try {
    var rawJs = String(cfg.js || '');
    var fn;
    try {
      fn = new Function('return (async function(){\n' + rawJs + '\n}).apply(window);');
    } catch (synErr) {
      var isSyn = synErr && (synErr.name === 'SyntaxError' || /SyntaxError|Unexpected token/i.test(String(synErr)));
      var m = isSyn && rawJs.match(/^\s*return\s*\(\s*([\s\S]+?)\s*\)\s*;?\s*$/);
      if (!m || !m[1]) throw synErr;
      var inner = m[1];
      var body = /\breturn\b/.test(inner) ? inner : (inner + '\nreturn true;');
      fn = new Function('return (async function(){\n' + body + '\n}).apply(window);');
    }
    Promise.resolve(fn()).then(function (v) {
      var s = null;
      if (typeof v !== 'undefined') {
        try { s = JSON.parse(JSON.stringify(v)); } catch (_) { try { s = String(v); } catch (__) { s = '[obj]'; } }
      }
      fin({ ok: true, value: s });
    }, function (e) {
      fin({ ok: false, error: String(e && e.stack || e) });
    });
  } catch (err) {
    fin({ ok: false, error: String(err && err.message || err) });
  }
})();
