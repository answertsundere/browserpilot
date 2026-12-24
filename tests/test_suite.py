# -*- coding: utf-8 -*-
"""Self-contained BrowserPilot verification suite.

Usage:
    python -X utf8 tests/test_suite.py             # Full suite (including Playwright Chrome E2E)
    python -X utf8 tests/test_suite.py --no-browser # CI / headless server-only checks
"""
import ast, io, json, os, shutil, socket, subprocess, sys, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXT = os.path.join(ROOT, "extension")
SRV_DIR = os.path.join(ROOT, "server")
sys.path.insert(0, SRV_DIR)

FORBIDDEN = [
    "\x31\x39\x32.168.110.",
    "\u82f1\u79be",
    "babypods",
    "\u8d1d\u591a\u559c",
    "\u8d1d\u9645",
    "sycm.taobao.com",
    "\u805a\u6c34\u6f6d",
    "duckAI",
    "kb-shadow",
    "fleet.js",
    "sycm_bridge.js",
    "market_lookup",
    "jst_bridge",
    "duck_bridge",
]

# 1) Full-repo zero-leak audit
leaks = []
for base, dirs, names in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in (".git", "dist", "__pycache__", "logs", "artifacts") and not d.startswith("_profile")]
    for fn in names:
        if not fn.endswith((".py", ".js", ".html", ".css", ".json", ".md", ".yml", ".yaml", ".example")):
            continue
        fp = os.path.join(base, fn)
        rel = os.path.relpath(fp, ROOT).replace(os.sep, "/")
        if rel in ("build.py", "tests/test_suite.py"):
            continue
        txt = io.open(fp, encoding="utf-8", errors="replace").read()
        for tok in FORBIDDEN:
            if tok in txt:
                leaks.append((rel, tok))
assert not leaks, f"LEAK AUDIT FAILED: {leaks}"
print("1 zero-leak full-repo audit: PASS")

# 2) Syntax checks (Python AST + Node JS)
for py_rel in ("server/ext_api.py", "server/standalone.py", "server/skill_engine.py", "server/sentinel.py", "server/artifact_studio.py", "server/hub_studio.py", "evolve/distill.py", "build.py", "tests/test_v030.py", "tests/test_v031.py"):
    ast.parse(io.open(os.path.join(ROOT, py_rel), encoding="utf-8").read())
if shutil.which("node"):
    for fn in sorted(os.listdir(EXT)):
        if fn.endswith(".js"):
            r = subprocess.run(["node", "--check", os.path.join(EXT, fn)], capture_output=True, text=True)
            assert r.returncode == 0, (fn, r.stderr)
print("2 syntax checks (Python + JS): PASS")

# 3) Server unit contracts
import ext_api  # noqa: E402

assert ext_api.VERSION == "0.37.3", ext_api.VERSION
assert len(ext_api.TOOLS) == 18 and all(t["function"]["name"].startswith(("browser_", "create_artifact")) for t in ext_api.TOOLS)
assert "browser_api" in {t["function"]["name"] for t in ext_api.TOOLS}
assert len(ext_api._tools_for_mode("chat")) == 18 and len(ext_api._tools_for_mode("browser")) == 18

# 3a) Streaming think_delta + delta
old_urlopen, old_stream = ext_api.urllib.request.urlopen, ext_api.CFG.get("stream")
try:
    class _FakeResp:
        def __init__(self, ls): self._ls = ls
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def __iter__(self): return iter(self._ls)
    ext_api.CFG["stream"] = True
    ext_api.urllib.request.urlopen = lambda req, timeout=600: _FakeResp([
        b'data: {"choices":[{"delta":{"reasoning_content":"Analyzing page structure"}}]}\n',
        b'data: {"choices":[{"delta":{"content":"Done"}}]}\n',
        b'data: [DONE]\n',
    ])
    evs = []
    ext_api._TL.emit = lambda ev, d: evs.append((ev, d))
    out = ext_api._openai_chat([{"role": "user", "content": "hi"}], tools=False)
    assert out["message"]["thinking"] == "Analyzing page structure" and out["message"]["content"] == "Done"
    assert any(e == "think_delta" and "Analyzing" in (d.get("text") or "") for e, d in evs), evs
    assert any(e == "delta" and d.get("text") == "Done" for e, d in evs), evs
finally:
    ext_api.urllib.request.urlopen = old_urlopen
    ext_api.CFG["stream"] = old_stream
    ext_api._TL.emit = None

# 3b) 3-tier safety guardrails + domain lock
ro = ext_api._readonly_guard("browser_click", {"index": 1}, {}, {"url": "https://example.com", "safety_mode": "readonly"})
assert ro and ro["blocked"] is True and ro["reason"] == "readonly_mode"
assert ext_api._readonly_guard("browser_extract", {}, {}, {"url": "https://example.com", "safety_mode": "readonly"}) is None
dl = ext_api._readonly_guard("browser_type", {"text": "x"}, {}, {"url": "https://erp.acme.org/orders", "safety_mode": "auto", "readonly_domains": ["acme.org"]})
assert dl and dl["reason"] == "readonly_mode"

# 3c) Outbound redaction
red = ext_api.redact("password=SuperSecret123 token=abc123456 phone 13812345678 mail a@b.com")
assert "SuperSecret123" not in red and "abc123456" not in red and "13812345678" not in red and "a@b.com" not in red, red

# 3d) Ledger extraction
le = ext_api._extract_ledger_entry("browser_extract", {"ok": True, "title": "Widget Pro", "url": "https://example.com/p", "price_hints": [{"value": "$49", "strikethrough": False}], "option_groups": [{"selected_text": "Large"}]})
assert le and le["price"] == "$49" and le["spec"] == "Large", le

# 3e) Artifacts Studio (straight-line SVG chart, Excel .xlsx + .csv, HTML report)
import tempfile
_tmp_art = tempfile.mkdtemp(prefix="bp_art_")
try:
    ac = ext_api.artifact_studio.create_artifact(
        _tmp_art, kind="chart", chart_type="line", title="Daily Sales",
        labels=[f"D{i}" for i in range(1, 13)],
        series=[
            {"name": "Units", "values": [1, 0, 3, 3, 4, 5, 5, 4, 4, 7, 10, 9]},
            {"name": "Returns", "values": [1, 0, 1, 2, 2, 0, 2, 3, 1, 1, 0, 0], "dashed": True},
        ],
        unit="pcs", peak_label="Peak 10 pcs", footer="Net 55 pcs",
    )
    assert ac["ok"] and "<polyline" in ac["svg"] and " C " not in ac["svg"] and " Q " not in ac["svg"]
    assert 'stroke-dasharray="5,4"' in ac["svg"] and "Peak 10 pcs" in ac["svg"] and "Net 55 pcs" in ac["svg"]
    import re as _re
    _mpk = _re.search(r'<g class="peak-badge"><rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)"', ac["svg"])
    assert _mpk and float(_mpk.group(1)) + float(_mpk.group(3)) <= 760.0, ac["svg"]
    ax = ext_api.artifact_studio.create_artifact(_tmp_art, kind="excel", title="Sales", headers=["Day", "Units"], rows=[["D1", 10], ["D2", 24]])
    assert ax["ok"] and ext_api.artifact_studio.get_artifact(_tmp_art, ax["id"], "xlsx")[0][:2] == b"PK"
    ar = ext_api.artifact_studio.create_artifact(_tmp_art, kind="report", title="Weekly", kpis=[{"label": "Total", "value": "52"}])
    assert ar["ok"] and "52" in ar["preview_html"]
finally:
    shutil.rmtree(_tmp_art, ignore_errors=True)
# 3f) handle_get / handle_post must strictly return True even when handler._json returns None
class _NullJsonHandler:
    def __init__(self): self.calls = []
    def _json(self, data, code=200):
        self.calls.append((code, data))
        return None
_nh = _NullJsonHandler()
assert ext_api.handle_get(_nh, "/api/ext/status", {}) is True and len(_nh.calls) == 1
assert ext_api.handle_post(_nh, "/api/ext/ai/stop", {"conversation_id": "x"}) is True and len(_nh.calls) == 2

# 3g) Hub Studio (aliases, activity feed, clustered issues, CSV export, HTML renders)
_hub_tmp = tempfile.mkdtemp(prefix="bp_hub_")
try:
    _hs = ext_api.hub_studio
    _sr = _hs.save_alias(_hub_tmp, "ext-demo01", "Alice", "Ops")
    assert _sr["ok"] and _hs.resolve_display_name(_hs.load_aliases(_hub_tmp), "ext-demo01") == ("Alice", "Ops")
    _act = _hs.build_activity(_hub_tmp, days=7, latest_ext_ver="0.31.0")
    assert _act["ok"] and "kpis" in _act and "active_now" in _act
    _csv = _hs.export_activity_csv(_hub_tmp, days=7)
    assert _csv.startswith(b"\xef\xbb\xbf")
    _hh = _hs.render_hub_html(brand_name="BrowserPilot")
    assert "BrowserPilot" in _hh and "/api/ext/evolve/activity" in _hh and "/api/ext/skills" in _hh and "/api/ext/sentinel" in _hh
finally:
    shutil.rmtree(_hub_tmp, ignore_errors=True)

sys.path.insert(0, os.path.join(ROOT, "tests"))
import test_v030 as _tv030
_tv030.run()
print("3 server unit contracts (18 tools, think_delta, safety, redact, ledger, artifacts, hub_studio + v0.30 contracts): PASS")

# 4) Standalone HTTP server check
sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
base = "http://127.0.0.1:%d" % port
_tdir = tempfile.mkdtemp(prefix="bp_test_suite_srv_")
_log_path = os.path.join(_tdir, "standalone.log")
_log_f = open(_log_path, "wb")
env = dict(os.environ, BP_QUIET="1", PYTHONUTF8="1", BP_TRACE_DIR=os.path.join(_tdir, "trace"), BP_SKILLS_DIR=os.path.join(_tdir, "skills"))
proc = subprocess.Popen(
    [sys.executable, "-X", "utf8", os.path.join(SRV_DIR, "standalone.py"), "--port", str(port), "--ai-url", "http://127.0.0.1:9", "--model", "demo-model"],
    cwd=SRV_DIR, env=env, stdout=_log_f, stderr=_log_f,
)
try:
    st = None
    for _ in range(40):
        time.sleep(0.2)
        try:
            st = json.loads(urllib.request.urlopen(base + "/api/ext/status", timeout=2).read().decode("utf-8"))
            if st.get("ok"):
                break
        except Exception:
            pass
    assert st and st["ok"] and st["profile"] == "open" and st["version"] == "0.37.3", st
    tools = json.loads(urllib.request.urlopen(base + "/api/ext/tools", timeout=2).read().decode("utf-8"))["tools"]
    assert len(tools) == 18 and all(t.startswith(("browser_", "create_artifact")) for t in tools) and "browser_api" in tools, tools
    # v0.30.0 HTTP Origin CSRF/DNS-rebinding guard on real standalone server
    def _req_origin(o, method="GET"):
        r0 = urllib.request.Request(base + "/api/ext/status", method=method, headers={"Origin": o})
        try:
            with urllib.request.urlopen(r0, timeout=3) as resp:
                return resp.status, resp.headers.get("Access-Control-Allow-Origin")
        except urllib.error.HTTPError as he:
            return he.code, he.headers.get("Access-Control-Allow-Origin")
    assert _req_origin("https://evil.example.com")[0] == 403, _req_origin("https://evil.example.com")
    assert _req_origin("https://evil.example.com", "OPTIONS")[0] == 403
    s_ok, cors_ok = _req_origin("chrome-extension://abcdefghijklmnop")
    assert s_ok == 200 and cors_ok == "chrome-extension://abcdefghijklmnop", (s_ok, cors_ok)
    print("4 standalone HTTP server check: PASS")

    if "--no-browser" not in sys.argv:
        from playwright.sync_api import sync_playwright

        class Fixture(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/api/data"):
                    b = json.dumps({"items": [{"name": "Alpha", "price": 99}], "auth_token": "RAW_TOK_777"}).encode("utf-8")
                    self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
                if self.path.startswith("/api/paged"):
                    qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    pg = int((qs.get("page") or ["1"])[0])
                    b = json.dumps({"page": pg, "list": [{"sku": "SKU-%d-1" % pg}, {"sku": "SKU-%d-2" % pg}], "secret_token": "DO_NOT_LEAK_TOKEN"}).encode("utf-8")
                    self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
                html = ("<!doctype html><html><head><meta charset='utf-8'><title>Demo Store</title></head><body><h1>Demo</h1>"
                        "<button id='pg-btn'>加载列表</button><input id='kw' placeholder='关键词'>"
                        "<div id='baxia-demo' style='display:none'></div>"
                        "<script>fetch('/api/data');"
                        "document.getElementById('pg-btn').addEventListener('click', function(){ fetch('/api/paged?page=1&pageSize=2'); });"
                        "</script></body></html>").encode("utf-8")
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(html))); self.end_headers(); self.wfile.write(html)
            def log_message(self, *a): pass

        fsrv = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        threading.Thread(target=fsrv.serve_forever, daemon=True).start()
        furl = "http://127.0.0.1:%d/" % fsrv.server_port
        prof = os.path.join(ROOT, "tests", "_profile_suite_%d" % os.getpid())
        shutil.rmtree(prof, ignore_errors=True)
        try:
            with sync_playwright() as p:
                os.makedirs(os.path.join(prof, "Default"), exist_ok=True)
                json.dump({"extensions": {"ui": {"developer_mode": True}}}, open(os.path.join(prof, "Default", "Preferences"), "w", encoding="utf-8"))
                ctx = p.chromium.launch_persistent_context(
                    prof, headless=True, channel="chrome",
                    args=["--no-sandbox", "--enable-unsafe-extension-debugging"],
                    ignore_default_args=["--disable-extensions", "--disable-component-extensions-with-background-pages"],
                )
                cdp = ctx.browser.new_browser_cdp_session()
                ext_id = cdp.send("Extensions.loadUnpacked", {"path": EXT})["id"]
                ep = ctx.new_page(); ep.goto("chrome-extension://%s/options.html" % ext_id); ep.wait_for_load_state("domcontentloaded"); ep.close()
                sw = None
                for _ in range(100):
                    sw = next((w for w in ctx.service_workers if ext_id in w.url and w.url.endswith("/sw.js")), None)
                    if sw: break
                    time.sleep(0.1)
                assert sw, "service worker not found"
                sw.evaluate("async (b) => await chrome.storage.local.set({dash: b, token: ''})", base)

                # Sidepanel + options checks
                sp = ctx.new_page(); sp.set_viewport_size({"width": 400, "height": 720})
                errs = []
                sp.on("pageerror", lambda e: errs.append(str(e)))
                sp.goto("chrome-extension://%s/sidepanel.html" % ext_id)
                sp.wait_for_selector(".welcome .ex", timeout=8000)
                assert sp.locator("#brand-name").inner_text() == "BrowserPilot"
                assert sp.locator("#mode-label").inner_text() == "智能浏览"
                sp.locator("#mode-trigger").click()
                vis = sp.locator("#mode-menu .mode:not([hidden])").all()
                assert len(vis) == 2 and all(el.is_visible() for el in vis), len(vis)
                assert not errs, errs

                # API Sense + Record Mode password masking
                op = sw.evaluate("async (u) => await browserOp('open', {url: u, active: true})", furl)
                tid = op["tab"]["id"]
                time.sleep(0.5)
                ex = sw.evaluate("async (t) => await browserOp('extract', {tab_id: t, include_api: true, api_query: 'api/data'})", tid)
                blob = json.dumps(ex.get("api_data") or [], ensure_ascii=False)
                assert "Alpha" in blob and "RAW_TOK_777" not in blob and "[REDACTED]" in blob, blob[:240]

                sw.evaluate("async (t) => await recordStart(t)", tid)
                sw.evaluate("() => { recordEvent({op:'click', text:'Sign in', sel:'#btn', url:'http://x', at:100}); recordEvent({op:'type', masked:true, value:'SECRET_PW', sel:'#pw', url:'http://x', at:200}); }")
                rec = sw.evaluate("async () => await recordStop()")
                rblob = json.dumps(rec, ensure_ascii=False)
                assert "SECRET_PW" not in rblob and "{{密码}}" in rblob, rblob

                opt = ctx.new_page()
                opt.goto("chrome-extension://%s/options.html" % ext_id)
                opt.wait_for_timeout(150)
                assert opt.locator("#fleet-card").evaluate("el => getComputedStyle(el).display") == "none"

                # ==== v0.30.0 Real Chrome E2E: pageEval top-level return / const / await isolation ====
                ev1 = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'return {sum: 6*7};'})", tid)
                assert ev1.get("ok") and (ev1.get("result") or {}).get("sum") == 42, ev1
                ev2 = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'const __bpVal = 7; return __bpVal + 1;'})", tid)
                assert ev2.get("ok") and ev2.get("result") == 8, ev2
                ev2b = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'const __bpVal = 7; return __bpVal + 1;'})", tid)
                assert ev2b.get("ok") and ev2b.get("result") == 8, ev2b
                ev3 = sw.evaluate("async (t) => await browserOp('eval', {tab_id: t, js: 'return await fetch(\"/api/paged?page=5\").then(r => r.json());'})", tid)
                assert ev3.get("ok") and (ev3.get("result") or {}).get("page") == 5, ev3

                # ==== v0.30.0 Real Chrome E2E: API Sense template list + read-only pagination replay ====
                sw.evaluate("async (t) => await browserOp('click', {tab_id: t, selector: '#pg-btn', text: '加载列表'})", tid)
                time.sleep(0.4)
                api_ls = sw.evaluate("async (t) => await browserOp('api', {tab_id: t, action: 'list'})", tid)
                assert api_ls.get("ok") and any("/api/paged" in (x.get("path") or "") for x in (api_ls.get("templates") or [])), api_ls
                api_rp = sw.evaluate("async (t) => await browserOp('api', {tab_id: t, action: 'replay', url_contains: '/api/paged', page_start: 2, max_pages: 2, interval_ms: 300, page_param: 'page'})", tid)
                assert api_rp.get("ok") and len(api_rp.get("pages") or []) == 2, api_rp
                pages_rp = api_rp["pages"]
                assert pages_rp[0]["page"] == 2 and pages_rp[1]["page"] == 3, pages_rp
                rpblob = json.dumps(api_rp, ensure_ascii=False)
                assert "SKU-2-1" in rpblob and "SKU-3-1" in rpblob and "DO_NOT_LEAK_TOKEN" not in rpblob, rpblob[:500]
                api_bad = sw.evaluate("async (t) => await browserOp('api', {tab_id: t, action: 'replay', template: {url: location.origin + '/api/delete-item', method: 'GET'}})", tid)
                assert not api_bad.get("ok") and api_bad.get("error") == "not_readonly_template", api_bad

                # ==== v0.30.0 Real Chrome E2E: stale baxia verification shell NOT flagged, live slider IS flagged ====
                op_page = None
                for pg in ctx.pages:
                    if pg.url.startswith(furl):
                        op_page = pg
                        break
                assert op_page is not None, [p.url for p in ctx.pages]
                op_page.evaluate("() => { const d = document.getElementById('baxia-demo'); d.className = 'baxia-dialog baxia-punish'; d.style.cssText = 'position:fixed;top:40px;left:40px;width:320px;height:220px;background:#fff;z-index:999999;display:block'; d.innerHTML = '<div style=\"padding:20px\">验证成功</div>'; }")
                time.sleep(0.2)
                sn_stale = sw.evaluate("async (t) => await browserOp('snapshot', {tab_id: t, max_chars: 800})", tid)
                assert not ((sn_stale.get("capabilities") or {}).get("verification_overlay")), sn_stale.get("capabilities")
                op_page.evaluate("() => { const d = document.getElementById('baxia-demo'); d.innerHTML = '<div class=\"nc_wrapper\"><canvas width=\"260\" height=\"120\" style=\"display:block\"></canvas><div class=\"btn_slide\" style=\"width:40px;height:30px;display:block\">滑块</div><span>请拖动滑块完成验证</span></div>'; }")
                time.sleep(0.2)
                sn_live = sw.evaluate("async (t) => await browserOp('snapshot', {tab_id: t, max_chars: 800})", tid)
                assert ((sn_live.get("capabilities") or {}).get("verification_overlay")) is True, sn_live.get("capabilities")
                op_page.evaluate("() => { document.getElementById('baxia-demo').style.display = 'none'; }")

                # ==== v0.30.0 Real Chrome E2E: single shared clientId (no SW/panel cold-start divergence) ====
                cid_sw = sw.evaluate("async () => await clientId()")
                cid_sp = sp.evaluate("async () => { const r = await chrome.runtime.sendMessage({type:'ensureClientId'}); return r && r.clientId; }")
                assert cid_sw and cid_sw == cid_sp, (cid_sw, cid_sp)

                # ==== v0.30.0 Real Chrome E2E: SSE clean FIN without answer/done surfaces inline 断点续跑 button ====
                class CutSse(BaseHTTPRequestHandler):
                    def do_GET(self):
                        b = json.dumps({"ok": True, "profile": "open", "version": "0.31.0", "ai": {"model": "fake-sse"}}).encode("utf-8")
                        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
                    def do_POST(self):
                        ln = int(self.headers.get("Content-Length") or 0)
                        if ln: self.rfile.read(ln)
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        try:
                            self.wfile.write('event: step\ndata: {"tool":"browser_extract","label":"第1页已提取","status":"ok"}\n\n'.encode("utf-8"))
                            self.wfile.write('event: delta\ndata: {"text":"部分结果已生成，模拟连接被对端干净关闭。"}\n\n'.encode("utf-8"))
                            self.wfile.flush()
                        except Exception:
                            pass
                        self.close_connection = True
                    def log_message(self, *a): pass
                ssrv = ThreadingHTTPServer(("127.0.0.1", 0), CutSse)
                threading.Thread(target=ssrv.serve_forever, daemon=True).start()
                try:
                    sp2 = ctx.new_page(); sp2.set_viewport_size({"width": 420, "height": 780})
                    sse_base = "http://127.0.0.1:%d" % ssrv.server_port
                    sp2.goto("chrome-extension://%s/options.html" % ext_id)
                    sp2.evaluate("async (b) => await chrome.storage.local.set({dash: b, token: ''})", sse_base)
                    sp2.goto("chrome-extension://%s/sidepanel.html" % ext_id)
                    sp2.wait_for_selector("#in", timeout=8000)
                    sp2.fill("#in", "帮我连续采集前 10 页订单")
                    sp2.click("#btn-send")
                    sp2.wait_for_selector(".bp-resume-bar .bp-inline-resume", state="visible", timeout=12000)
                    btn_txt = sp2.locator(".bp-resume-bar .bp-inline-resume").first.inner_text()
                    assert "续跑" in btn_txt, btn_txt
                    sp2.close()
                finally:
                    ssrv.shutdown()

                ctx.close()
        finally:
            fsrv.shutdown()
            shutil.rmtree(prof, ignore_errors=True)
        print("5 real Chrome E2E (UI, modes=2, API Sense redaction+replay, Record masking, pageEval return, verification overlay live check, clientId unity, SSE clean-FIN resume button, options): PASS")
finally:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
    try:
        _log_f.close()
        shutil.rmtree(_tdir, ignore_errors=True)
    except Exception:
        pass

print("BROWSERPILOT TEST SUITE ALL PASS")
