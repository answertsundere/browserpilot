# -*- coding: utf-8 -*-
"""BrowserPilot / Ops Copilot v0.31.0 contract + real-Chrome E2E tests.

Coverage:
  1. Python contracts: backend arg plumbing/schema, _is_hard_risk_result, run_chat hard-risk circuit breaker.
  2. L1 humanized DOM input: press duration > 35ms (vs legacy 0ms burst), non-center offset, isTrusted=false.
  3. L2 CDP native input: isTrusted=true mouse events, Chinese insertText input isTrusted=true, key input,
     backend selection auto->cdp on stealth domains and auto->dom on normal pages.
  4. Stealth mode: zero MAIN world hooks (no __yhApiSense / __yhNetLog / __yhApiTemplates), zero FX overlay DOM
     (no __yh-agent-takeover__), manifest exclude_matches on built-in strong-risk domains, NetGuard passive
     webRequest capture + ISOLATED fetch replay + secret redaction + POST allow_post guard + non-readonly guard.
  5. Risk grading & hard cooldown lock: benign "security tip" text not flagged hard; soft slider not locked;
     hard risk text sets cooldown; cooldown blocks click/type/api replay while allowing snapshot; SSE handoff
     renders red cooldown card (.hard-cooldown, countdown timer, manual release button, NO normal verify button);
     clicking manual release button clears cooldown in SW and permits subsequent actions.
  6. CDP graceful degradation: when debugger attach fails, dispatch falls back to L1 DOM with cdp_fallback=True.

Run standalone: python tests/test_v031.py [--no-browser]
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT = os.path.join(ROOT, "extension")
for _p in (os.path.join(ROOT, "server"), ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def test_v031_contracts():
    import ext_api as api

    assert re.fullmatch(r"\d+\.\d+\.\d+", api.VERSION), api.VERSION

    def props_of(tool_name):
        for t in api.TOOLS:
            fn = t.get("function") or {}
            if fn.get("name") == tool_name:
                return ((fn.get("parameters") or {}).get("properties")) or {}
        raise AssertionError("tool not found: " + tool_name)

    for tn in ("browser_click", "browser_type", "browser_key", "browser_do"):
        p = props_of(tn)
        bp = p.get("backend") or (((p.get("steps") or {}).get("items") or {}).get("properties") or {}).get("backend")
        assert bp is not None, f"{tn} schema missing backend: {list(p.keys())}"
        assert set(bp.get("enum") or []) == {"auto", "cdp", "dom"}, bp

    assert api.t_browser_click(selector="#a", backend="cdp")["request"]["backend"] == "cdp"
    assert api.t_browser_click(selector="#a", backend="DOM")["request"]["backend"] == "dom"
    assert "backend" not in api.t_browser_click(selector="#a", backend="evil")["request"]
    assert api.t_browser_type(selector="#a", text="hi", backend="cdp")["request"]["backend"] == "cdp"
    assert api.t_browser_key(key="Enter", backend="cdp")["request"]["backend"] == "cdp"

    hr = api._is_hard_risk_result
    assert hr({"ok": False, "needs_human": "hard_risk"})
    assert hr({"ok": False, "needs_human": "cooldown"})
    assert hr({"ok": False, "error": "cooldown_active"})
    assert hr({"ok": False, "error": "hard_risk_block"})
    assert not hr({"ok": False, "needs_human": "verification"})
    assert not hr({"ok": True})

    # run_chat circuit breaker on cooldown_active: model called exactly once, handoff emitted, loop broken
    llm_calls = {"n": 0}
    relay_calls = {"n": 0}
    events = []
    old_ollama = api._ollama_chat
    old_relay = api._run_relay
    old_try_skill = None
    try:
        import skill_engine
        old_try_skill = skill_engine.try_run_for_chat
        skill_engine.try_run_for_chat = lambda *a, **k: None

        def fake_llm(msgs, tools=True):
            llm_calls["n"] += 1
            return {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"id": "tc_hr1", "type": "function", "function": {"name": "browser_click", "arguments": json.dumps({"selector": "#buy"})}}
            ]}}

        def fake_relay(client_id, job, emit=None, label="", **kw):
            relay_calls["n"] += 1
            return {"ok": False, "error": "cooldown_active", "needs_human": "cooldown", "cooldown": True,
                    "host": "shop.example.org", "cooldown_until": int(time.time() * 1000) + 600000, "cooldown_sec": 600}

        api._ollama_chat = fake_llm
        api._run_relay = fake_relay
        cid = "v031-hr-" + str(int(time.time() * 1000))
        api.run_chat(cid, "帮我点购买按钮", {"url": "https://shop.example.org/p"}, cid + "-conv",
                     lambda k, d: events.append((k, d)), reset=True, confirm=False)
        assert llm_calls["n"] == 1, f"expected 1 LLM call before circuit break, got {llm_calls['n']}"
        assert relay_calls["n"] == 1, f"expected 1 relay call, got {relay_calls['n']}"
        ho = [d for k, d in events if k == "handoff"]
        assert ho and ho[-1].get("kind") in ("cooldown", "hard_risk"), events[-6:]
        assert ho[-1].get("hard_risk") is True, ho[-1]
    finally:
        api._ollama_chat = old_ollama
        api._run_relay = old_relay
        if old_try_skill is not None:
            import skill_engine
            skill_engine.try_run_for_chat = old_try_skill

    # Stealth excludes in manifest cover built-in risk domains on both http/https
    import json as _json
    mf = _json.load(open(os.path.join(EXT, "manifest.json"), encoding="utf-8"))
    assert "webRequest" in mf["permissions"], mf["permissions"]
    assert "debugger" in mf["permissions"], mf["permissions"]
    # api_sense.js must NOT be a static content_script (static exclude_matches cannot cover user stealthDomainsExtra)
    for cs in mf.get("content_scripts", []):
        assert "api_sense.js" not in (cs.get("js") or []), "api_sense.js must be dynamically registered by SW for Stealth exclude support"
    sw_src = open(os.path.join(EXT, "sw.js"), encoding="utf-8").read()
    assert "registerContentScripts" in sw_src and "bp-api-sense-main" in sw_src
    for dom in ("taobao.com", "tmall.com", "alipay.com", "alimama.com"):
        assert dom in sw_src, f"builtin stealth domain missing in sw.js: {dom}"

    print("1 v0.31.0 Python contracts (backend schema/plumbing, hard-risk breaker, cooldown handoff, stealth manifest): PASS")


def test_v031_browser():
    from playwright.sync_api import sync_playwright
    import ext_api as api

    hits = []

    class Fixture(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, code, ctype, body):
            b = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            try:
                self.wfile.write(b)
            except Exception:
                pass

        def do_GET(self):
            u = urllib.parse.urlsplit(self.path)
            hits.append(("GET", u.path + ("?" + u.query if u.query else "")))
            if u.path == "/api/query":
                pg = int((urllib.parse.parse_qs(u.query).get("page") or ["1"])[0])
                return self._send(200, "application/json", json.dumps({
                    "ok": True, "page": pg, "list": [{"sku": "SKU-%d-A" % pg, "token": "LEAK_SECRET_999", "mobile": "13812345678"}]
                }))
            html = """<!doctype html><html><head><meta charset="utf-8"><title>Fixture Lab</title>
<style>
body{font-family:sans-serif;margin:24px}
#wide-btn{width:220px;height:52px;font-size:16px;margin:18px 0;display:block}
#input-a,#input-b{width:300px;height:34px;margin:8px 0;display:block}
.overlay{position:fixed;inset:0;background:rgba(0,0,0,.35);z-index:99999;display:flex;align-items:center;justify-content:center}
.modal{background:#fff;padding:24px;border-radius:8px;width:420px}
</style></head><body>
<h1>Lab Fixture</h1>
<div id="tip-area">普通页面内容，无风控提示。</div>
<button id="wide-btn" type="button">提交订单</button>
<input id="input-a" type="text" placeholder="关键词A">
<input id="input-b" type="text" placeholder="关键词B">
<button id="api-btn" type="button">加载分页</button>
<button id="post-btn" type="button">提交查询POST</button>
<button id="delete-btn" type="button">删除记录</button>
<div id="risk-box"></div>
<script>
window.__ptr = []; window.__clicks = 0; window.__inEv = []; window.__keys = [];
window.__clearStats = function(){ window.__ptr=[]; window.__clicks=0; window.__inEv=[]; window.__keys=[]; };
const btn = document.getElementById('wide-btn');
btn.addEventListener('pointerdown', e => window.__ptr.push({t:e.type, trusted:e.isTrusted, ts:performance.now(), x:e.clientX, y:e.clientY}));
btn.addEventListener('pointerup', e => window.__ptr.push({t:e.type, trusted:e.isTrusted, ts:performance.now(), x:e.clientX, y:e.clientY}));
btn.addEventListener('click', e => { window.__clicks++; window.__ptr.push({t:'click', trusted:e.isTrusted, ts:performance.now(), x:e.clientX, y:e.clientY}); });
for (const id of ['input-a','input-b']) {
  const el = document.getElementById(id);
  el.addEventListener('input', e => window.__inEv.push({trusted:e.isTrusted, it:e.inputType, data:e.data}));
  el.addEventListener('keydown', e => window.__keys.push({key:e.key, trusted:e.isTrusted}));
}
document.getElementById('api-btn').addEventListener('click', () => fetch('/api/query?page=1&pageSize=2&token=URL_TOKEN_ABC').then(r=>r.json()));
document.getElementById('post-btn').addEventListener('click', () => fetch('/api/query?page=1', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({page:1, pageSize:2})}).then(r=>r.json()));
document.getElementById('delete-btn').addEventListener('click', () => fetch('/api/delete_item?id=12', {method:'POST'}));
</script></body></html>"""
            return self._send(200, "text/html; charset=utf-8", html)

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(ln).decode("utf-8", "replace") if ln else ""
            u = urllib.parse.urlsplit(self.path)
            hits.append(("POST", u.path, body))
            if u.path == "/api/query":
                try:
                    pg = int(json.loads(body or "{}").get("page") or 1)
                except Exception:
                    pg = 1
                return self._send(200, "application/json", json.dumps({
                    "ok": True, "page": pg, "list": [{"sku": "P-%d-A" % pg, "password": "NEVER_SHOW_PW"}]
                }))
            return self._send(200, "application/json", '{"ok":true}')

        def log_message(self, *a):
            pass

    fsrv = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    threading.Thread(target=fsrv.serve_forever, daemon=True).start()
    port = fsrv.server_port
    normal_url = f"http://127.0.0.1:{port}/"
    stealth_url = f"http://stealth.test:{port}/"

    # Mock OpenAI server (streaming SSE) for end-to-end cooldown card test via real run_chat -> SSE -> sidepanel
    mock_llm_calls = {"n": 0}

    class MockLLM(BaseHTTPRequestHandler):
        def do_GET(self):
            b = b'{"data":[{"id":"mock-model"}]}'
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def do_POST(self):
            ln = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(ln).decode("utf-8", "replace") or "{}")
            msgs = req.get("messages") or []
            has_tool_reply = any((m or {}).get("role") == "tool" for m in msgs)
            if not has_tool_reply:
                mock_llm_calls["n"] += 1
            chunks = []
            if not has_tool_reply:
                args_s = json.dumps({"selector": "#wide-btn", "text": "", "backend": "cdp"}, ensure_ascii=False)
                chunks.append({"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"role": "assistant", "tool_calls": [{"index": 0, "id": "call_cd1", "type": "function", "function": {"name": "browser_click", "arguments": args_s}}]}}]})
                chunks.append({"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
            else:
                chunks.append({"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"role": "assistant", "content": "不应到达：硬风控后应立即熔断"}}]})
                chunks.append({"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
            raw = "".join("data: " + json.dumps(c, ensure_ascii=False) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
            b = raw.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def log_message(self, *a):
            pass

    msrv = ThreadingHTTPServer(("127.0.0.1", 0), MockLLM)
    threading.Thread(target=msrv.serve_forever, daemon=True).start()
    mock_llm_url = f"http://127.0.0.1:{msrv.server_port}"

    # In-process standalone server with in-memory CFG (no repo config files modified)
    import standalone
    old_cfg = dict(api.CFG)
    api.CFG["ai_protocol"] = "openai"
    api.CFG["ai_url"] = mock_llm_url
    api.CFG["model"] = "mock-model"
    api.CFG["ai_api_key"] = "test-key"
    api.CFG["stream"] = True
    api.CFG["skills_enabled"] = False
    srv = ThreadingHTTPServer(("127.0.0.1", 0), standalone.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    dash_url = f"http://127.0.0.1:{srv.server_port}"

    prof = tempfile.mkdtemp(prefix="bp_v031_prof_")
    try:
        with sync_playwright() as p:
            os.makedirs(os.path.join(prof, "Default"), exist_ok=True)
            json.dump({"extensions": {"ui": {"developer_mode": True}}}, open(os.path.join(prof, "Default", "Preferences"), "w", encoding="utf-8"))
            ctx = p.chromium.launch_persistent_context(
                prof, headless=True, channel="chrome",
                args=["--no-sandbox", "--enable-unsafe-extension-debugging", "--no-proxy-server", f"--host-resolver-rules=MAP stealth.test 127.0.0.1"],
                ignore_default_args=["--disable-extensions", "--disable-component-extensions-with-background-pages"],
            )
            try:
                cdp = ctx.browser.new_browser_cdp_session()
                ext_id = cdp.send("Extensions.loadUnpacked", {"path": EXT})["id"]
                ep = ctx.new_page(); ep.goto(f"chrome-extension://{ext_id}/options.html"); ep.wait_for_load_state("domcontentloaded"); ep.close()
                sw = None
                for _ in range(100):
                    sw = next((w for w in ctx.service_workers if ext_id in w.url and w.url.endswith("/sw.js")), None)
                    if sw:
                        break
                    time.sleep(0.1)
                assert sw, "service worker not found"

                # Configure Stealth extra domain = stealth.test, normal policy auto, dash to our in-process server
                sw.evaluate("""async (dash) => {
                  await chrome.storage.local.set({ dash: dash, token: '', stealthDomainsExtra: 'stealth.test', inputBackend: 'auto', hardCooldownMin: 20, cdpIdleSec: 25 });
                  if (typeof _execPolicyCache !== 'undefined') { _execPolicyCache = null; }
                  if (!relayOn) relayLoop();
                  return true;
                }""", dash_url)
                regs = []
                for _ in range(50):
                    regs = sw.evaluate("() => chrome.scripting.getRegisteredContentScripts({ids:['bp-api-sense-main']})") or []
                    ex_m = (regs[0].get("excludeMatches") or []) if regs else []
                    # 启动即注册的是“仅内置域”；storage.onChanged 触发的重同步是异步链，这里等到自定义域真正落到 excludeMatches 为止（<=5s）
                    if any("stealth.test" in e for e in ex_m):
                        break
                    time.sleep(0.1)
                assert regs, "dynamic api_sense content script not registered"
                assert any("stealth.test" in e for e in ex_m), ex_m
                assert any("taobao.com" in e for e in ex_m), ex_m
                assert any("tmall.com" in e for e in ex_m), ex_m
                print("1b dynamic registerContentScripts excludeMatches covers builtin + custom Stealth domains: PASS")
                time.sleep(0.4)

                # ---------- Scenario 1: L1 humanized DOM click + type on normal site ----------
                op = sw.evaluate("async (u) => await browserOp('open', {url: u, active: true})", normal_url)
                tid = op["tab"]["id"]
                time.sleep(0.8)
                sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'window.__clearStats(); return true;'})", tid)
                r_l1 = sw.evaluate("async (t) => await browserOp('click', {tab_id: t, selector: '#wide-btn', backend: 'dom', wait_ms: 0})", tid)
                assert r_l1 and r_l1.get("ok"), f"L1 click failed: {r_l1}"
                l1_stats = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: `(function(){const r=document.getElementById('wide-btn').getBoundingClientRect();return {w:r.width,h:r.height,clicks:window.__clicks,ptr:window.__ptr};})()`})", tid)["result"]
                assert l1_stats["clicks"] == 1, l1_stats
                evs = l1_stats["ptr"]
                pd = next(e for e in evs if e["t"] == "pointerdown")
                pu = next(e for e in evs if e["t"] == "pointerup")
                press_ms = pu["ts"] - pd["ts"]
                assert press_ms >= 35, f"L1 press duration too short (legacy 0ms burst?): {press_ms}"
                assert pd["trusted"] is False and pu["trusted"] is False, "L1 DOM events must be isTrusted=false"
                rel_x = (pd["x"] - (pd["x"] - (pd["x"] - 0)))  # placeholder replaced below via rect left
                rect = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: '(()=>{const b=document.getElementById(\\'wide-btn\\').getBoundingClientRect();return {x:b.x,y:b.y,w:b.width,h:b.height};})()'})", tid)["result"]
                rx = (pd["x"] - rect["x"]) / rect["w"]
                ry = (pd["y"] - rect["y"]) / rect["h"]
                assert 0.1 < rx < 0.9 and 0.1 < ry < 0.9, f"L1 click outside safe zone: {rx},{ry}"

                # L1 type: isTrusted=false synthetic
                sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'window.__inEv=[]; document.getElementById(\\'input-a\\').value=\\'\\'; return true;'})", tid)
                r_l1t = sw.evaluate("async (t) => await browserOp('type', {tab_id: t, selector: '#input-a', text: '普通词A', clear: true, submit: false, backend: 'dom', wait_ms: 0})", tid)
                assert r_l1t and r_l1t.get("ok"), r_l1t
                v_a = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'document.getElementById(\\'input-a\\').value'})", tid)["result"]
                assert v_a == "普通词A", f"L1 type value mismatch: {v_a!r}"
                in_a = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'window.__inEv'})", tid)["result"]
                assert in_a and all(e["trusted"] is False for e in in_a), f"L1 input events should be untrusted: {in_a}"
                print("2 L1 humanized DOM input (press >=35ms, off-center safe coords, untrusted events): PASS")

                # ---------- Scenario 2: L2 CDP native input (isTrusted=true, Chinese text, key) ----------
                sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'window.__clearStats(); return true;'})", tid)
                r_l2 = sw.evaluate("async (t) => await browserOp('click', {tab_id: t, selector: '#wide-btn', backend: 'cdp', wait_ms: 0})", tid)
                assert r_l2 and r_l2.get("ok"), f"L2 CDP click failed: {r_l2}"
                assert r_l2.get("backend") == "cdp" or not r_l2.get("cdp_fallback"), f"CDP click fell back unexpectedly: {r_l2}"
                l2_stats = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'window.__ptr'})", tid)["result"]
                pd2 = next((e for e in l2_stats if e["t"] == "pointerdown"), None)
                pu2 = next((e for e in l2_stats if e["t"] == "pointerup"), None)
                assert pd2 and pu2, f"CDP pointerdown/up not observed: {l2_stats}"
                assert pd2["trusted"] is True and pu2["trusted"] is True, f"CDP events must be isTrusted=true: {l2_stats}"
                assert (pu2["ts"] - pd2["ts"]) >= 30, f"CDP press too fast: {pu2['ts']-pd2['ts']}"

                # Chinese + ASCII mixed input via CDP insertText (the bug in naive dispatchKeyEvent proposals)
                cdp_text = "儿童积木AB12"
                sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'window.__inEv=[]; window.__keys=[]; document.getElementById(\\'input-a\\').value=\\'旧值\\'; return true;'})", tid)
                r_l2t = sw.evaluate("async ([t, txt]) => await browserOp('type', {tab_id: t, selector: '#input-a', text: txt, clear: true, submit: false, backend: 'cdp', wait_ms: 0})", [tid, cdp_text])
                assert r_l2t and r_l2t.get("ok"), f"CDP type failed: {r_l2t}"
                va2 = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'document.getElementById(\\'input-a\\').value'})", tid)["result"]
                assert va2 == cdp_text, f"CDP Chinese text mismatch: got {va2!r}, want {cdp_text!r}"
                in_cdp = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'window.__inEv'})", tid)["result"]
                assert in_cdp and all(e["trusted"] is True for e in in_cdp), f"CDP input events must all be isTrusted=true: {in_cdp}"

                # Key via CDP dispatchKeyEvent
                sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'window.__keys=[]; document.getElementById(\\'input-b\\').focus(); return true;'})", tid)
                r_k = sw.evaluate("async (t) => await browserOp('key', {tab_id: t, key: 'z', selector: '#input-b', backend: 'cdp', wait_ms: 0})", tid)
                assert r_k and r_k.get("ok"), r_k
                vb2 = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'document.getElementById(\\'input-b\\').value'})", tid)["result"]
                keys2 = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'window.__keys'})", tid)["result"]
                assert vb2 == "z", f"CDP key 'z' should input 'z' once (not doubled), got {vb2!r}"
                assert any(k["key"] == "z" and k["trusted"] is True for k in keys2), f"CDP keydown not trusted: {keys2}"
                # Detach CDP explicitly so chrome.debugger yellow bar closes cleanly
                sw.evaluate("async (t) => { if (typeof CdpInput !== 'undefined') await CdpInput.detachNow(t); return true; }", tid)
                print("3 L2 CDP native input (isTrusted=true click, Chinese+ASCII insertText, single-char key no double): PASS")

                # ---------- Scenario 3: Stealth mode (zero MAIN hook, zero FX DOM, NetGuard passive capture + replay) ----------
                op2 = sw.evaluate("async (u) => await browserOp('open', {url: u, active: true})", stealth_url)
                stid = op2["tab"]["id"]
                time.sleep(1.0)
                assert await_domain_stealth(sw, stid), "stealth.test should be treated as Stealth domain"

                # Stealth auto policy -> click uses CDP, no FX overlay DOM left, isTrusted=true
                r_st_click = sw.evaluate("async (t) => await browserOp('click', {tab_id: t, selector: '#wide-btn', wait_ms: 0})", stid)
                assert r_st_click and r_st_click.get("ok"), r_st_click
                assert r_st_click.get("backend") == "cdp", f"Stealth auto backend should be cdp: {r_st_click}"
                st_dom_check = sw.evaluate("""async (t) => {
                  const m = await browserOp('eval', {tab_id: t, js: 'JSON.stringify({hasApiSense: typeof window.__yhApiSense !== \\'undefined\\', hasNetLog: typeof window.__yhNetLog !== \\'undefined\\', hasTpl: typeof window.__yhApiTemplates !== \\'undefined\\', fxDom: !!document.getElementById(\\'__yh-agent-takeover__\\'), clicks: window.__clicks, lastTrusted: window.__ptr.length ? window.__ptr[window.__ptr.length-1].trusted : null})'});
                  return m.result;
                }""", stid)
                st_obj = json.loads(st_dom_check)
                assert st_obj["hasApiSense"] is False, f"Stealth page leaked __yhApiSense: {st_obj}"
                assert st_obj["hasNetLog"] is False, f"Stealth page leaked __yhNetLog: {st_obj}"
                assert st_obj["hasTpl"] is False, f"Stealth page leaked __yhApiTemplates: {st_obj}"
                assert st_obj["fxDom"] is False, f"Stealth page has FX overlay DOM: {st_obj}"
                assert st_obj["clicks"] == 1 and st_obj["lastTrusted"] is True, st_obj

                # NetGuard passive capture on Stealth page (no api_sense running): click buttons that issue fetch
                for bsel in ("#api-btn", "#api-btn", "#post-btn", "#delete-btn"):
                    rr = sw.evaluate("async ([t, s]) => await browserOp('click', {tab_id: t, selector: s, wait_ms: 0})", [stid, bsel])
                    assert rr and rr.get("ok"), f"Stealth click {bsel} failed: {rr}"
                    time.sleep(0.35)
                lst = sw.evaluate("async (t) => await browserOp('api', {tab_id: t, action: 'list', url_contains: '/api/'})", stid)
                assert lst and lst.get("ok"), lst
                tpls = lst.get("templates") or []
                urls_all = " ".join(str(x.get("url") or x.get("display") or "") + " " + str(x.get("method") or "") for x in tpls)
                assert "/api/query" in urls_all, f"NetGuard did not capture /api/query on Stealth page: {lst}"
                assert "URL_TOKEN_ABC" not in urls_all, f"URL token leaked unmasked in list: {lst}"

                # Replay GET template (non-POST, read-only) -> multi-page & secret redaction
                rep = sw.evaluate("async (t) => await browserOp('api', {tab_id: t, action: 'replay', url_contains: '/api/query', method: 'GET', start_page: 2, max_pages: 2, interval_ms: 320})", stid)
                assert rep and rep.get("ok"), f"NetGuard replay failed: {rep}"
                assert rep.get("transport") == "webRequest+isolated", rep
                pages = rep.get("pages") or []
                assert [p.get("page") for p in pages] == [2, 3], f"replay pages wrong: {pages}"
                rep_s = json.dumps(pages, ensure_ascii=False)
                assert "LEAK_SECRET_999" not in rep_s and "13812345678" not in rep_s and "SKU-2-A" in rep_s, f"replay redaction failed: {rep_s}"

                # Non-readonly URL blocked even if it matches url_contains
                bad_ro = sw.evaluate("async (t) => await browserOp('api', {tab_id: t, action: 'replay', url_contains: '/api/delete_item', allow_post: true})", stid)
                assert bad_ro and not bad_ro.get("ok") and bad_ro.get("error") == "not_readonly_template", bad_ro
                sw.evaluate("async (t) => { if (typeof CdpInput !== 'undefined') await CdpInput.detachNow(t); return true; }", stid)
                print("4 Stealth mode (zero MAIN hook, zero FX DOM, auto CDP isTrusted=true, NetGuard passive capture/replay/redact/readonly guard): PASS")

                # ---------- Scenario 4: Risk grading & cooldown lock + real SSE sidepanel card ----------
                # (a) Benign security tip must NOT be classified hard
                hr_benign = sw.evaluate("""async (t) => {
                  await browserOp('eval', {tab_id: t, js: `document.getElementById('risk-box').innerHTML = '<div role="alert" class="modal" style="display:block">安全提示：请勿将账号密码告诉他人</div>'; return true;`});
                  const s = await browserOp('snapshot', {tab_id: t});
                  const cds = await listCooldowns();
                  return {risk: s.capabilities && s.capabilities.risk_level, cooldowns: (cds || []).length};
                }""", stid)
                assert hr_benign["risk"] == "none", f"benign security tip misclassified: {hr_benign}"
                assert hr_benign["cooldowns"] == 0, hr_benign

                # (b) Soft slider overlay does NOT trigger hard cooldown
                hr_soft = sw.evaluate("""async (t) => {
                  await browserOp('eval', {tab_id: t, js: `document.getElementById('risk-box').innerHTML = '<div class="overlay baxia-dialog baxia-punish"><div class="modal"><div>请拖动滑块完成验证</div><canvas id="cv-s" width="260" height="150" style="display:block;width:260px;height:150px"></canvas><div class="btn_slide" style="width:40px;height:40px">滑块</div></div></div>'; return true;`});
                  const s = await browserOp('snapshot', {tab_id: t});
                  const cds = await listCooldowns();
                  return {risk: s.capabilities && s.capabilities.risk_level, vo: !!(s.capabilities && s.capabilities.verification_overlay), cooldowns: (cds || []).length};
                }""", stid)
                assert hr_soft["cooldowns"] == 0, f"soft slider must not create hard cooldown: {hr_soft}"
                assert hr_soft["vo"] is True and hr_soft["risk"] == "soft", f"soft slider overlay should be classified soft (verification_overlay=True): {hr_soft}"

                # (c) Hard risk text triggers cooldown, blocks click/type/api replay, allows snapshot
                hr_hard = sw.evaluate("""async (t) => {
                  await browserOp('eval', {tab_id: t, js: `document.getElementById('risk-box').innerHTML = '<div role="alert" class="baxia-dialog" style="position:fixed;top:80px;left:60px;width:460px;padding:20px;background:#fff;z-index:999999;display:block">【安全提示】检测到异常访问行为，限制访问：请稍后再试。</div>'; window.__clicks=0; return true;`});
                  const s = await browserOp('snapshot', {tab_id: t});
                  const clickR = await browserOp('click', {tab_id: t, selector: '#wide-btn', backend: 'cdp'});
                  const typeR = await browserOp('type', {tab_id: t, selector: '#input-a', text: 'x', backend: 'cdp'});
                  const apiR = await browserOp('api', {tab_id: t, action: 'replay', url_contains: '/api/query', max_pages: 1});
                  const readR = await browserOp('snapshot', {tab_id: t});
                  const cdpSt = (typeof CdpInput !== 'undefined') ? CdpInput.isAttached(t) : false;
                  const cds = await listCooldowns();
                  return {snapRisk: s.capabilities && s.capabilities.risk_level, clickR, typeR, apiR, readOk: readR && readR.ok, cdpAttached: cdpSt, cooldowns: cds || []};
                }""", stid)
                assert hr_hard["snapRisk"] == "hard", hr_hard
                assert hr_hard["clickR"] and not hr_hard["clickR"].get("ok") and hr_hard["clickR"].get("error") == "cooldown_active", hr_hard["clickR"]
                assert hr_hard["typeR"] and not hr_hard["typeR"].get("ok") and hr_hard["typeR"].get("error") == "cooldown_active", hr_hard["typeR"]
                assert hr_hard["apiR"] and not hr_hard["apiR"].get("ok") and hr_hard["apiR"].get("error") == "cooldown_active", hr_hard["apiR"]
                assert hr_hard["readOk"] is True, "snapshot must be allowed during cooldown"
                assert hr_hard["cdpAttached"] is False, "CDP must detach when hard cooldown triggers"
                assert any(c.get("host") == "stealth.test" for c in hr_hard["cooldowns"]), hr_hard["cooldowns"]
                still_clicks = sw.evaluate("async (t) => { const r = await chrome.scripting.executeScript({target:{tabId:t}, world:'MAIN', func:()=>window.__clicks}); return r[0].result; }", stid)
                assert still_clicks == 0, f"page button clicked during cooldown: {still_clicks}"

                # (d) End-to-end SSE: model calls browser_click on cooldown tab -> run_chat breaks -> handoff SSE -> sidepanel red card -> manual release
                sw.evaluate("async (t) => { await chrome.tabs.update(t, {active: true}); return true; }", stid)
                # Clear any fx session label so sidepanel open doesn't override active tab target
                sp = ctx.new_page()
                sp.set_viewport_size({"width": 420, "height": 780})
                sp_errs = []
                sp.on("pageerror", lambda e: sp_errs.append(str(e)))
                sp.goto(f"chrome-extension://{ext_id}/sidepanel.html")
                sp.wait_for_selector("#in", timeout=8000)
                # Ensure sidepanel uses same backend clientId and active tab context is cooldown tab
                time.sleep(1.2)
                # ctx.new_page() opened sp as a new foreground tab -> restore cooldown tab stid as active tab!
                sw.evaluate("async (t) => { await chrome.tabs.update(t, {active: true}); return true; }", stid)
                time.sleep(0.5)
                sp.fill("#in", "帮我点击页面上的提交订单按钮")
                sp.click("#btn-send")
                try:
                    sp.wait_for_selector(".hard-cooldown .ho-cd-release", state="visible", timeout=25000)
                except Exception:
                    body_txt = sp.inner_text("body")[-1600:]
                    raise AssertionError("cooldown card not rendered. mock_llm_calls=%s sidepanel_tail=%s" % (mock_llm_calls, body_txt))
                cd_ui = sp.evaluate("""() => {
                  const c = document.querySelector('.hard-cooldown');
                  return {
                    text: c.innerText,
                    timer: (c.querySelector('.ho-cd-timer') || {}).textContent || '',
                    hasVerifyBtn: !!c.querySelector('.ho-ok, .handoff-ok, [data-act="resume"], button:not(.ho-cd-release):not(.ho-cd-wait)'),
                    releaseText: (c.querySelector('.ho-cd-release') || {}).textContent || ''
                  };
                }""")
                assert "硬风控" in cd_ui["text"] and "冷却剩余" in cd_ui["timer"], cd_ui
                assert cd_ui["releaseText"] and not cd_ui["hasVerifyBtn"], f"cooldown card must not show normal verify-resume buttons: {cd_ui}"
                assert mock_llm_calls["n"] == 1, f"mock LLM called more than once (loop not broken): {mock_llm_calls['n']}"
                # Cooldown must still be active before manual release; clicking release clears it in SW
                before_rel = sw.evaluate("async () => await listCooldowns()")
                assert any(c.get("host") == "stealth.test" for c in (before_rel or [])), before_rel
                sp.click(".hard-cooldown .ho-cd-release")
                # Clicking release triggers a follow-up send() if !busy — mock LLM 2nd call sees tool reply? No: fresh send has no tool reply!
                # So set mock LLM to answer plain content on next call by toggling a flag, and verify cooldown is cleared.
                # clearCooldown happens before send(), so immediately check cooldown map in SW:
                time.sleep(0.8)
                after_rel = sw.evaluate("async () => await listCooldowns()")
                assert not any(c.get("host") == "stealth.test" for c in (after_rel or [])), after_rel
                assert not sp_errs, f"sidepanel JS errors: {sp_errs}"
                # Close sp before removing overlay so follow-up send doesn't interfere
                try:
                    sp.close()
                except Exception:
                    pass
                # Clean stealth cooldown leftovers and overlay
                sw.evaluate("async () => { await clearCooldown('stealth.test'); return true; }")
                sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: `document.getElementById('risk-box').innerHTML=''; return true;`})", stid)
                print("5 Risk grading + hard cooldown lock + real SSE sidepanel cooldown card & manual release: PASS")

                # ---------- Scenario 5: CDP attach failure graceful fallback to L1 DOM ----------
                # Simulate debugger.attach throwing (like F12 DevTools already attached) by wrapping chrome.debugger.attach in SW? SW uses native chrome.debugger — test dispatchClickAction fallback by forcing CdpInput.attach rejection via page CDP debugger attach!
                # Real external debugger occupy: attach via Playwright CDP to same target -> chrome.debugger.attach may conflict or coexist depending on Chrome version.
                # Deterministic SW-level simulation: monkeypatch CdpInput.click once to reject and verify fallback path executes cleanly.
                fb = sw.evaluate("""async (t) => {
                  const orig = CdpInput.click;
                  CdpInput.click = async () => { throw new Error('Another debugger is already attached'); };
                  try {
                    await browserOp('eval', {tab_id: t, js: 'window.__clearStats(); return true;'});
                    const r = await browserOp('click', {tab_id: t, selector: '#wide-btn', backend: 'cdp', wait_ms: 0});
                    const st = await browserOp('eval', {tab_id: t, js: '({clicks: window.__clicks, trusted: window.__ptr.length ? window.__ptr[0].trusted : null})'});
                    return {r, st: st.result};
                  } finally {
                    CdpInput.click = orig;
                  }
                }""", tid)
                assert fb["r"] and fb["r"].get("ok"), fb
                assert fb["r"].get("backend") == "dom" and fb["r"].get("cdp_fallback"), fb["r"]
                assert fb["st"]["clicks"] == 1 and fb["st"]["trusted"] is False, fb["st"]
                print("6 CDP attach-occupied graceful fallback to L1 DOM (cdp_fallback=True, action still succeeds): PASS")

                # Options card smoke check (execution & stealth settings card exists and saves)
                opage = ctx.new_page()
                opage.goto(f"chrome-extension://{ext_id}/options.html")
                opage.wait_for_selector("#exec-card #input-backend", state="visible", timeout=8000)
                opage.select_option("#input-backend", "dom")
                opage.fill("#stealth-domains-extra", "stealth.test")
                opage.click("#exec-save")
                time.sleep(0.4)
                saved = opage.evaluate("async () => await chrome.storage.local.get(['inputBackend','stealthDomainsExtra','hardCooldownMin','quotaPerMin'])")
                assert saved.get("inputBackend") == "dom" and "stealth.test" in str(saved.get("stealthDomainsExtra")), saved
                opage.close()
                print("7 Options execution/stealth control card save & persistence: PASS")
            finally:
                ctx.close()
    finally:
        api.CFG.clear()
        api.CFG.update(old_cfg)
        try:
            srv.shutdown()
        except Exception:
            pass
        try:
            msrv.shutdown()
        except Exception:
            pass
        try:
            fsrv.shutdown()
        except Exception:
            pass
        shutil.rmtree(prof, ignore_errors=True)

    print("ALL v0.31.0 tests: PASS")


def await_domain_stealth(sw, tid):
    return bool(sw.evaluate("async (t) => await isStealthTab(t)", tid))


if __name__ == "__main__":
    test_v031_contracts()
    if "--no-browser" not in sys.argv:
        test_v031_browser()
