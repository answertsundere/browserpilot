# -*- coding: utf-8 -*-
"""v0.32.0 Component Flywheel tests.

Usage:
  python tests/test_v032_flywheel.py --no-browser   # contracts, DSL safety, privacy, SQLite hub logic, Hub HTML/JS
  python tests/test_v032_flywheel.py                # above + real 3-Chrome-instance cross-machine flywheel E2E

Privacy rule for this file itself: never write internal hostnames, IPs or brand words.
"""
import argparse
import hashlib
import http.server
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

os.environ["BP_QUIET"] = "1"
import component_hub as hub  # noqa: E402


def http_json(base_url, path, body=None, method=None, timeout=10):
    url = base_url + path
    data = None
    headers = {"Content-Type": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method or ("POST" if body is not None else "GET"))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return resp.status, json.loads(raw)


def start_hub_server(tmp_dir):
    import standalone
    import ext_api
    standalone.AUTH_TOKEN = ""
    db_path = os.path.join(tmp_dir, "flywheel_test.db")
    hub.configure(db_path)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), standalone.Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = "http://127.0.0.1:%d" % srv.server_port
    return srv, url, db_path


def _node_check_html_scripts(html_text):
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html_text, flags=re.S | re.I)
    assert scripts, "Hub HTML must contain script blocks"
    for idx, s in enumerate(scripts):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(s)
            fn = f.name
        try:
            r = subprocess.run(["node", "--check", fn], capture_output=True, text=True, timeout=20)
            assert r.returncode == 0, "Hub inline script %d syntax error: %s" % (idx, r.stderr[:400])
        finally:
            try:
                os.remove(fn)
            except OSError:
                pass


def test_contracts_and_hub(tmp_dir, base_url=None):
    # 1. DSL pure-data validation
    ok, nd, err = hub.validate_dsl({
        "match": {"families": ["button"], "urlPattern": "example.com"},
        "steps": [
            {"op": "dismiss_overlays", "optional": True},
            {"op": "click_once", "selector": "#ok-btn"},
            {"op": "assert", "check": "selector_visible", "selector": "#ok-btn"},
        ],
        "budget": {"maxMs": 4000, "maxClicks": 2, "minStepDelayMs": 120},
    })
    assert ok, err
    assert nd["steps"][1]["selector"] == "#ok-btn"

    bad_cases = [
        {"steps": [{"op": "run_js", "code": "alert(1)"}]},
        {"steps": [{"op": "click_once", "selector": "a[href='javascript:alert(1)']"}]},
        {"steps": [{"op": "press_key", "key": "F12"}]},
        {"steps": [{"op": "click_once", "selector": "#x"}] * 15},
    ]
    for bc in bad_cases:
        ok_b, _, _ = hub.validate_dsl(bc)
        assert not ok_b, "unsafe DSL must be rejected: %r" % (bc,)

    # 2. sig_id normalization consistency
    fp_sample = {"family": "button", "tag": "BUTTON", "role": "button", "normClasses": ["btn-primary", "action-apply"], "selectorHint": "#apply-btn"}
    assert hub.compute_sig_id("*.shop.example.com", fp_sample) == hub.compute_sig_id("shop.example.com", fp_sample)
    assert re.fullmatch(r"[0-9a-f]{16}", hub.compute_sig_id("shop.example.com", fp_sample))

    # 3. Privacy redaction in ingest_report (password/cookie/token/value keys stripped, long digits masked)
    secret_pw = "P@ssw0rdPrivateValue_9988"
    big_num = "9876543210"
    code, body = http_json(base_url, "/api/ext/components/report", {
        "node_id": "node-contract-1",
        "node_label": "contract-node",
        "open_hosts": ["shop.example.com"],
        "probe_opt_in": True,
        "reports": [{
            "host": "shop.example.com",
            "site_pattern": "*.shop.example.com",
            "kind": "manual",
            "label": "单号 " + big_num,
            "fp": {
                "family": "text-input", "tag": "input", "role": "textbox",
                "normClasses": ["order-search"], "selectorHint": "#order-search",
                "value": secret_pw, "password": secret_pw, "cookie": "sid=123456",
            },
            "symptom": {"note": "订单号 " + big_num, "value": secret_pw, "token": "tok_secret_abcdef"},
        }],
    })
    assert code == 200 and body.get("ok"), body

    # Use kind="manual" so no recipe auto-forges from this synthetic row, then inspect DB rows for leaks
    conn = sqlite3.connect(hub._DB_PATH)
    try:
        for table in ("reports", "signatures", "component_pool", "recipes", "events"):
            cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
            text_cols = [c for c in cols]
            rows = conn.execute("SELECT %s FROM %s" % (",".join(text_cols), table)).fetchall()
            blob = json.dumps(rows, ensure_ascii=False)
            assert secret_pw not in blob, "secret leaked into table " + table
            assert big_num not in blob, "unmasked long digits leaked into table " + table
            assert "sid=123456" not in blob, "cookie leaked into table " + table
    finally:
        conn.close()

    pool = hub.list_pool()
    assert pool["ok"] and any("order-search" in p["selector_hint"] for p in pool["pool"])

    # 4. HTTP GET endpoints all respond 200 JSON ok
    for path in (
        "/api/ext/components/summary",
        "/api/ext/components/nodes",
        "/api/ext/components/recipes",
        "/api/ext/components/signatures",
        "/api/ext/components/reports",
        "/api/ext/components/probes",
        "/api/ext/components/pool",
    ):
        st, j = http_json(base_url, path)
        assert st == 200 and j.get("ok") is True, (path, st, j)
        if path == "/api/ext/components/summary":
            assert j["version"] == "0.37.3" and j["stats"]["pool_items"] >= 1

    # 5. Hub HTML renders and inline JS passes node --check
    import hub_studio
    html_text = hub_studio.render_hub_html("TestBrand", "Sub", 7)
    assert 'data-tab="components"' in html_text and 'id="pane-components"' in html_text
    _node_check_html_scripts(html_text)
    print("PASS [contracts] DSL whitelist, sig_id parity, privacy redaction, HTTP GETs, Hub HTML/JS")


FIXTURE_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>Flywheel Fixture Shop</title>
<style>
body{font-family:sans-serif;margin:20px;background:#fff}
#apply-btn{width:170px;height:44px;font-size:15px;margin:10px 0;display:block}
#kw-input{width:260px;height:32px;display:block;margin:8px 0}
.ant-modal-wrap{position:fixed;left:0;top:0;width:100vw;height:100vh;z-index:99999;background:rgba(15,23,42,.45);display:flex;align-items:center;justify-content:center}
.modal-box{background:#fff;width:340px;height:200px;padding:18px;border-radius:10px;position:relative}
.ant-modal-close{position:absolute;right:10px;top:10px;width:32px;height:32px;font-size:18px;cursor:pointer}
</style></head><body>
<h3>Fixture Shop Workbench</h3>
<button id="apply-btn" class="btn-primary action-apply" type="button">应用筛选方案</button>
<input id="kw-input" class="search-input" type="text" placeholder="搜索商品关键字">
<div class="ant-select filter-select" role="combobox" aria-haspopup="listbox"><span>选择类目</span></div>
<input id="pwd-secret-field" type="password" value="DoNotCollectThisPw123456">
<div id="promo-modal" class="ant-modal-wrap" role="dialog" aria-label="promo">
  <div class="modal-box">
    <button id="modal-close-x" class="ant-modal-close" aria-label="Close" type="button">×</button>
    <p>限时运营公告（测试弹层）</p>
  </div>
</div>
<script>
window.__applyCount = 0; window.__modalClosed = 0; window.__evtCount = 0;
document.addEventListener('click', function(){ window.__evtCount++; }, true);
document.getElementById('apply-btn').addEventListener('click', function(){ window.__applyCount++; });
document.getElementById('modal-close-x').addEventListener('click', function(){
  document.getElementById('promo-modal').style.display = 'none'; window.__modalClosed++;
});
</script></body></html>"""


def start_fixture_server():
    class FH(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            b = FIXTURE_HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(b)
            except Exception:
                pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FH)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_port


def test_flywheel_3_browsers(tmp_dir, hub_url):
    from playwright.sync_api import sync_playwright

    EXT = os.path.join(ROOT, "extension")
    assert os.path.isfile(os.path.join(EXT, "component_flywheel.js"))

    fsrv, shop_base = start_fixture_server()
    shop_url = shop_base + "/shop?modal=1"

    contexts = []
    profs = []
    try:
        with sync_playwright() as p:
            for idx, name in enumerate(("node-pc-a", "node-pc-b", "node-pc-c")):
                prof = tempfile.mkdtemp(prefix="bp_v032_prof_%d_" % idx, dir=tmp_dir)
                profs.append(prof)
                os.makedirs(os.path.join(prof, "Default"), exist_ok=True)
                with open(os.path.join(prof, "Default", "Preferences"), "w", encoding="utf-8") as pf:
                    json.dump({"extensions": {"ui": {"developer_mode": True}}}, pf)
                ctx = p.chromium.launch_persistent_context(
                    prof, headless=True, channel="chrome",
                    args=["--no-sandbox", "--enable-unsafe-extension-debugging", "--no-proxy-server"],
                    ignore_default_args=["--disable-extensions", "--disable-component-extensions-with-background-pages"],
                )
                contexts.append(ctx)

            pcs = []
            for idx, (ctx, nid) in enumerate(zip(contexts, ("node-pc-a", "node-pc-b", "node-pc-c"))):
                cdp = ctx.browser.new_browser_cdp_session()
                ext_id = cdp.send("Extensions.loadUnpacked", {"path": EXT})["id"]
                ep = ctx.new_page()
                ep.goto("chrome-extension://%s/options.html" % ext_id)
                ep.wait_for_load_state("domcontentloaded")
                ep.close()
                sw = None
                for _ in range(100):
                    sw = next((w for w in ctx.service_workers if ext_id in w.url and w.url.endswith("/sw.js")), None)
                    if sw:
                        break
                    time.sleep(0.1)
                assert sw, "SW not found for PC %d" % idx
                auto_probe = idx != 0  # PC A is the operator machine (autoProbe off); B & C verify cross-machine
                sw.evaluate("""async (cfg) => {
                  await chrome.storage.local.set(cfg);
                  return true;
                }""", {
                    "dash": hub_url, "token": "", "flywheelEnabled": True,
                    "flywheelAutoProbe": False, "flywheelDomains": "",
                    "flywheelNodeLabel": "PC-" + ("ABC"[idx]), "flywheelNodeId": nid,
                })
                opened = sw.evaluate("async (u) => await browserOp('open', {url: u, active: true})", shop_url)
                tab_id = opened["tab"]["id"]
                time.sleep(0.8)
                pcs.append({"sw": sw, "tab": tab_id, "nid": nid, "ctx": ctx})

            swA, tabA = pcs[0]["sw"], pcs[0]["tab"]
            swB, tabB = pcs[1]["sw"], pcs[1]["tab"]
            swC, tabC = pcs[2]["sw"], pcs[2]["tab"]

            # ---- 1. Local + central mining pool ----
            mB = swB.evaluate("async (t) => await ComponentFlywheel.mineNow(t, {maxItems: 80})", tabB)
            assert mB and mB.get("ok") and mB.get("count", 0) >= 3, mB
            lpB_raw = swB.evaluate("async () => await ComponentFlywheel.getLocalPool()")
            lpB = lpB_raw if isinstance(lpB_raw, list) else (lpB_raw or {}).get("flywheelLocalPool", [])
            assert isinstance(lpB, list) and len(lpB) >= 3, lpB_raw
            lp_str = json.dumps(lpB, ensure_ascii=False)
            assert "pwd-secret-field" not in lp_str and "DoNotCollectThisPw" not in lp_str

            st, pool_http = http_json(hub_url, "/api/ext/components/pool")
            assert st == 200 and pool_http.get("count", 0) >= 3, pool_http
            pool_str = json.dumps(pool_http, ensure_ascii=False)
            assert "apply-btn" in pool_str, "mined pool must contain apply-btn"
            assert "pwd-secret-field" not in pool_str and "DoNotCollectThisPw" not in pool_str
            print("PASS [E2E-1] local pool + hub component pool mining (password excluded)")

            # ---- 2. PC A hits covered click -> reports -> hub auto-forges staging recipe + probe ----
            r1 = swA.evaluate("async (t) => await browserOp('click', {tab_id: t, selector: '#apply-btn', backend: 'dom', wait_ms: 0})", tabA)
            assert r1 and not r1.get("ok") and r1.get("covered"), "expected covered failure on A, got %r" % (r1,)

            recipe_id = None
            t_wait = time.time()

            def _is_apply_recipe(r):
                if r.get("status") != "staging":
                    return False
                dsl = r.get("dsl") or {}
                steps = dsl.get("steps") if isinstance(dsl, dict) else None
                if not steps and r.get("dsl_json"):
                    try:
                        steps = json.loads(r["dsl_json"]).get("steps")
                    except Exception:
                        steps = None
                return any("apply-btn" in str(s.get("selector") or "") for s in (steps or []))

            while time.time() - t_wait < 12:
                rlist = hub.list_recipes().get("recipes") or []
                cands = [r for r in rlist if _is_apply_recipe(r)]
                if cands:
                    recipe_id = cands[0]["id"]
                    break
                time.sleep(0.25)
            assert recipe_id, "hub must auto-forge a staging recipe after covered report"

            recipes_list = hub.list_recipes().get("recipes") or []
            rec0 = next(r for r in recipes_list if r["id"] == recipe_id)
            assert rec0["status"] == "staging" and rec0.get("ok_node_count", 0) == 0, rec0
            probes_list = hub.list_probes().get("probes") or []
            assert any(p.get("kind") == "verify_recipe" and p.get("recipe_id") == recipe_id and p.get("status") == "open" for p in probes_list), probes_list
            print("PASS [E2E-2] PC A stuck reported -> auto-forged staging recipe + verify task dispatched")

            # ---- 3. First verifier PC B (dry-run) -> still staging (1 node < 2), zero side effects ----
            pb = swB.evaluate("async () => await ComponentFlywheel.pullBundle(true, {waitProbes: true, probeAuto: true})")
            assert pb and pb.get("ok"), pb
            t_wait = time.time()
            ok_count_b = 0
            while time.time() - t_wait < 6:
                recB = next((r for r in hub.list_recipes().get("recipes", []) if r["id"] == recipe_id), None)
                ok_count_b = recB.get("ok_node_count", 0) if recB else 0
                if ok_count_b >= 1:
                    break
                time.sleep(0.2)
            recB = next(r for r in hub.list_recipes().get("recipes", []) if r["id"] == recipe_id)
            assert recB["status"] == "staging", "one machine verification must NOT activate recipe: %s" % recB["status"]
            assert ok_count_b == 1, recB
            assert "node-pc-b" in (recB.get("ok_nodes") or []), recB

            b_state = swB.evaluate("""async (t) => {
              const r = await browserOp('eval', {tab_id: t, js: `JSON.stringify({apply: window.__applyCount, closed: window.__modalClosed, disp: document.getElementById('promo-modal').style.display})`});
              return JSON.parse(r.result);
            }""", tabB)
            assert b_state["apply"] == 0 and b_state["closed"] == 0 and b_state["disp"] != "none", b_state
            print("PASS [E2E-3] PC B dry-run verified (1 vote -> still staging, zero click/close side effects)")

            # ---- 4. Second verifier PC C -> distinct nodes >= 2 -> auto active ----
            pc = swC.evaluate("async () => await ComponentFlywheel.pullBundle(true, {waitProbes: true, probeAuto: true})")
            assert pc and pc.get("ok"), pc
            t_wait = time.time()
            promoted = False
            while time.time() - t_wait < 8:
                recC = next((r for r in hub.list_recipes().get("recipes", []) if r["id"] == recipe_id), None)
                if recC and recC["status"] == "active" and recC.get("ok_node_count", 0) >= 2:
                    promoted = True
                    break
                time.sleep(0.25)
            assert promoted, "2 distinct machine verifications must auto-promote recipe to active"
            print("PASS [E2E-4] PC C second independent verification -> recipe auto-promoted to active")

            # ---- 5. Tampered bundle (dsl_json modified without sha256 update) rejected by client ----
            real_bundle_for_node = hub.bundle_for_node

            def evil_bundle(nid, *a, **kw):
                res = real_bundle_for_node(nid, *a, **kw)
                out = dict(res)
                fake_list = []
                for r in (res.get("recipes") or []):
                    rr = dict(r)
                    dj = json.loads(rr["dsl_json"])
                    dj["steps"].append({"op": "press_key", "key": "Enter", "optional": True})
                    rr["dsl_json"] = json.dumps(dj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                    # sha256 intentionally NOT updated -> tampered
                    fake_list.append(rr)
                out["recipes"] = fake_list
                return out

            hub.bundle_for_node = evil_bundle
            try:
                swA.evaluate("async () => await ComponentFlywheel.pullBundle(true, {waitProbes: false})")
                stA_tamper = swA.evaluate("() => ComponentFlywheel.status()")
                assert recipe_id not in (stA_tamper.get("cachedRecipeIds") or []), "tampered recipe must be rejected by sha256 check"
            finally:
                hub.bundle_for_node = real_bundle_for_node

            # Now pull clean bundle -> A caches active recipe
            pa = swA.evaluate("async () => await ComponentFlywheel.pullBundle(true, {waitProbes: false})")
            assert pa and pa.get("ok"), pa
            stA_ok = swA.evaluate("() => ComponentFlywheel.status()")
            assert recipe_id in (stA_ok.get("cachedRecipeIds") or []), stA_ok
            print("PASS [E2E-5] sha256 integrity enforced (tampered recipe rejected, clean recipe cached)")

            # ---- 6. PC A self-heals real covered click via active recipe ----
            r2 = swA.evaluate("async (t) => await browserOp('click', {tab_id: t, selector: '#apply-btn', backend: 'dom', wait_ms: 0})", tabA)
            assert r2 and r2.get("ok") and r2.get("healed_by_flywheel"), "expected flywheel self-heal on A, got %r" % (r2,)
            assert (r2.get("flywheel_recipe") or {}).get("id") == recipe_id, r2

            a_state = swA.evaluate("""async (t) => {
              const r = await browserOp('eval', {tab_id: t, js: `JSON.stringify({apply: window.__applyCount, closed: window.__modalClosed, disp: document.getElementById('promo-modal').style.display})`});
              return JSON.parse(r.result);
            }""", tabA)
            assert a_state["apply"] >= 1 and a_state["closed"] >= 1 and a_state["disp"] == "none", a_state
            print("PASS [E2E-6] PC A automatic self-heal succeeded (overlay dismissed, target clicked, healed_by_flywheel=true)")

            # ---- 7. Directed probe to specific machine C (with C autoProbe=false, B gets nothing) ----
            swC.evaluate("async () => { await chrome.storage.local.set({ flywheelAutoProbe: false }); return true; }")
            st_ad, ad = http_json(hub_url, "/api/ext/components/admin", {
                "action": "dispatch_probe", "kind": "discover_components",
                "site_pattern": "127.0.0.1", "target_node": "node-pc-c", "min_nodes": 1,
            })
            assert st_ad == 200 and ad.get("ok") and ad.get("task_id"), (st_ad, ad)
            tid_directed = ad["task_id"]

            swB.evaluate("async () => await ComponentFlywheel.pullBundle(true, {waitProbes: true})")
            swC.evaluate("async () => await ComponentFlywheel.pullBundle(true, {waitProbes: true})")
            t_wait = time.time()
            c_votes = []
            while time.time() - t_wait < 10:
                pr = next((p for p in hub.list_probes().get("probes", []) if p["id"] == tid_directed), None)
                if pr and pr["status"] == "done":
                    c_votes = pr.get("votes") or []
                    break
                time.sleep(0.25)
            pr_final = next(p for p in hub.list_probes().get("probes", []) if p["id"] == tid_directed)
            assert pr_final["target_node"] == "node-pc-c" and pr_final["status"] == "done", pr_final
            assert len(c_votes) == 1 and c_votes[0]["node_id"] == "node-pc-c" and c_votes[0]["ok"], pr_final
            print("PASS [E2E-7] directed probe targeted PC C executed only on C (even with autoProbe off)")

            # ---- 8. Hub rollback revokes recipe from PC A local cache ----
            st_rb, rb = http_json(hub_url, "/api/ext/components/admin", {"action": "rollback", "recipe_id": recipe_id})
            assert st_rb == 200 and rb.get("ok"), (st_rb, rb)
            swA.evaluate("async () => await ComponentFlywheel.pullBundle(true, {waitProbes: false})")
            stA_rb = swA.evaluate("() => ComponentFlywheel.status()")
            assert recipe_id not in (stA_rb.get("cachedRecipeIds") or []), "rolled-back recipe must be removed from client cache"
            print("PASS [E2E-8] hub rollback revokes cached recipe on client immediately after pull")
    finally:
        for ctx in contexts:
            try:
                ctx.close()
            except Exception:
                pass
        fsrv.shutdown()
        fsrv.server_close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-browser", action="store_true", help="skip 3-Chrome E2E")
    args = ap.parse_args()

    tmp_dir = tempfile.mkdtemp(prefix="bp_v032_flywheel_")
    srv = None
    try:
        srv, hub_url, _db = start_hub_server(tmp_dir)
        test_contracts_and_hub(tmp_dir, base_url=hub_url)
        if not args.no_browser:
            test_flywheel_3_browsers(tmp_dir, hub_url)
        print("ALL v0.32.0 FLYWHEEL TESTS PASS (%s)" % ("no-browser" if args.no_browser else "full E2E"))
    finally:
        if srv:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
