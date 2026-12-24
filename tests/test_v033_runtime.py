#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v0.35.0 runtime control plane (SPEC-001) tests.

Unit (always): runtime_store contracts (register idempotency / generation bump / revoked heartbeat / gate matrix /
resolve_target), job lifecycle (cancel pending + delivered, late result, dedupe), HTTP routes incl. Origin guard.
E2E (default): 2 real Chrome instances against one center -> environment registry, background-mode focus gate,
pause_ai gate on jobs/submit, cancel of an in-flight job, stale-generation poll revoked.

  python tests/test_v033_runtime.py                # full (needs Chrome)
  python tests/test_v033_runtime.py --no-browser   # unit only (CI)
"""
import argparse
import http.server
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SERVER = os.path.join(ROOT, "server")
EXT_DIR = os.path.join(ROOT, "extension")
sys.path.insert(0, SERVER)

import runtime_store as rs  # noqa: E402
import ext_api  # noqa: E402

CAPS = {
    "extension_version": "0.37.4",
    "protocol_version": 3,
    "tools": ["snapshot", "click", "type", "key", "extract", "open", "wait", "scroll"],
    "spec_versions": {"SPEC-001": 1, "SPEC-002": 1},
    "background_capture": False,
    "persistent_outbox": False,
    "transports": ["extension"],
}


def _gate(*a, **kw):
    r = rs.gate(*a, **kw)
    return (True, None) if r is None else (False, r.get("error"))


def _reg(env_id, client_id, conn, **kw):
    body = {"env_id": env_id, "client_id": client_id, "connection_id": conn, "mode": "focus", "label": kw.get("label", env_id),
            "tags": kw.get("tags", {}), "caps": CAPS, "lease_ms": 60000}
    body.update({k: v for k, v in kw.items() if k not in ("label", "tags")})
    data, _code = rs.register(body)
    return data


# ---------------------------------------------------------------------------------------------- unit
def test_unit(tmp_dir):
    db = os.path.join(tmp_dir, "rt_unit.db")
    rs.configure(db)

    # 1. register is idempotent per connection_id, and a new connection bumps the generation
    r1 = _reg("env-alpha", "ext-alpha", "c-1")
    assert r1["ok"] and r1["generation"] == 1, r1
    r1b = _reg("env-alpha", "ext-alpha", "c-1")
    assert r1b["ok"] and r1b["generation"] == 1 and r1b["env_id"] == "env-alpha", r1b
    r2 = _reg("env-alpha", "ext-alpha", "c-2")
    assert r2["generation"] == 2, r2
    assert r2.get("revoked_env") is None and r2["generation"] == 2, r2

    # 2. heartbeat_effect: stale generation / stale connection are revoked; legacy (no gen/conn) untouched
    env, extra, revoked = rs.heartbeat_effect("ext-alpha", 2, "c-2")
    assert env and env["env_id"] == "env-alpha" and not revoked, (env, revoked)
    env, extra, revoked = rs.heartbeat_effect("ext-alpha", 1, "c-2")
    assert revoked and extra["reason"] == "E_STALE_GENERATION", extra
    env, extra, revoked = rs.heartbeat_effect("ext-alpha", 2, "c-1")
    assert revoked and extra["reason"] == "E_STALE_CONNECTION", extra
    env, extra, revoked = rs.heartbeat_effect("ext-alpha", None, None)
    assert not revoked and env is not None, (env, revoked)

    # 3. gate matrix
    e = rs.get_env("env-alpha")
    assert e and e["status"] == "online", e
    ok, err = _gate(e, "click")
    assert ok, err
    ok, err = _gate(e, "snapshot")
    assert ok, err
    ok, err = _gate(e, "im_send")  # unknown to caps.tools -> E_CAP_MISSING (tools list is non-empty)
    assert not ok and err == "E_CAP_MISSING", (ok, err)
    ok, err = _gate(e, "im_send", spec_id="SPEC-002", spec_min_version=1)
    assert not ok and err == "E_CAP_MISSING"
    ok, err = _gate(e, "click", spec_id="SPEC-002", spec_min_version=1)
    assert ok, err  # spec satisfied by caps.spec_versions
    ok, err = _gate(e, "click", spec_id="SPEC-009", spec_min_version=1)
    assert not ok and err == "E_SPEC_STALE", (ok, err)
    bare = dict(e)
    bare["caps_json"] = json.dumps({"protocol_version": 3, "tools": []})
    ok, err = _gate(bare, "click")
    assert ok, "empty tools list means no per-op cap declared -> allowed"
    ok, err = _gate(e, "open", spec_id="SPEC-002", spec_min_version=99)
    assert not ok and err == "E_SPEC_STALE"
    rs.env_action("env-alpha", {"action": "pause_ai"})
    e = rs.get_env("env-alpha")
    assert e["status"] == "human", e        # pause_ai == operator holds the env (status "human")
    ok, err = _gate(e, "click")
    assert not ok and err == "E_ENV_STATE", (ok, err)
    ok, err = _gate(e, "snapshot")
    assert ok, err  # read-only passes even when paused
    rs.env_action("env-alpha", {"action": "resume_ai"})
    assert rs.get_env("env-alpha")["status"] == "idle"
    # offline (expired lease) -> E_ENV_STATE for writes, read-only still allowed
    rs.mark("env-alpha", "offline")
    e = rs.get_env("env-alpha")
    assert e["status"] == "offline", e
    ok, err = _gate(e, "click")
    assert not ok and err == "E_ENV_STATE"
    rs.register({"env_id": "env-alpha", "client_id": "ext-alpha", "connection_id": "c-3", "mode": "focus", "caps": CAPS, "lease_ms": 60000})

    # 4. resolve_target
    _reg("env-beta", "ext-beta", "cb-1", tags={"role": "cs"})
    _reg("env-gamma", "ext-gamma", "cg-1", tags={"role": "cs"})
    t, err = rs.resolve_target({"env_id": "env-beta"})
    assert t and t["env_id"] == "env-beta" and not err, (t, err)
    t, err = rs.resolve_target({"client_id": "ext-gamma"})
    assert t and t["env_id"] == "env-gamma"
    t, err = rs.resolve_target({"tags": {"role": "cs"}})
    assert t is None and err["error"] == "E_TARGET_AMBIGUOUS" and len(err["candidates"]) == 2, (t, err)
    _reg("env-delta", "ext-delta", "cd-1", tags={"role": "ops", "shop": "a"})
    t, err = rs.resolve_target({"tags": {"role": "ops"}})
    assert t and t["env_id"] == "env-delta"
    t, err = rs.resolve_target({"env_id": "nope-xyz"})
    assert t is None and err["error"] == "E_TARGET_UNKNOWN", (t, err)

    # 5. job lifecycle: cancel pending -> cancelled ; cancel delivered -> cancel_requested + extension reports cancelled
    j = ext_api.JOBS.create("ext-alpha", {"kind": "browser", "request": {"op": "click"}})
    jid = j["id"]
    got = ext_api.JOBS.next("ext-alpha", 0)
    assert got and got["id"] == jid and ext_api.JOBS.jobs[jid]["status"] == "delivered", got
    # dedupe
    j2 = ext_api.JOBS.create("ext-alpha", {"kind": "browser", "request": {"op": "click"}}, dedupe="k1")
    j3 = ext_api.JOBS.create("ext-alpha", {"kind": "browser", "request": {"op": "click"}}, dedupe="k1")
    assert j2["id"] == j3["id"], (j2["id"], j3["id"])
    ext_api.JOBS.cancel(jid)
    assert ext_api.JOBS.jobs[jid].get("cancel_requested") is True
    ext_api.JOBS.complete(jid, {"client_id": "ext-alpha", "ok": False, "error": "cancelled", "cancelled": True})
    assert ext_api.JOBS.jobs[jid]["status"] == "done", ext_api.JOBS.jobs[jid]
    jp = ext_api.JOBS.create("ext-alpha", {"kind": "browser", "request": {"op": "type"}})
    ext_api.JOBS.cancel(jp["id"])
    assert ext_api.JOBS.jobs[jp["id"]]["status"] == "cancelled", ext_api.JOBS.jobs[jp["id"]]
    # late result only accepted for a timed-out job
    jl = ext_api.JOBS.create("ext-alpha", {"kind": "browser", "request": {"op": "extract"}})
    assert ext_api.JOBS.late(jl["id"], {"ok": True}) is False
    ext_api.JOBS.jobs[jl["id"]]["status"] = "timeout"
    assert ext_api.JOBS.late(jl["id"], {"ok": True, "late": True}) is True
    assert ext_api.JOBS.jobs[jl["id"]]["status"] == "done_late"
    # a pending cancel wins over a late result (late() returns True but records status cancelled, never revives)
    jc = ext_api.JOBS.create("ext-alpha", {"kind": "browser", "request": {"op": "extract"}})
    ext_api.JOBS.cancel(jc["id"])
    assert ext_api.JOBS.jobs[jc["id"]]["status"] == "cancelled"
    ext_api.JOBS.jobs[jc["id"]]["status"] = "timeout"
    ext_api.JOBS.jobs[jc["id"]]["cancel_requested"] = True
    ext_api.JOBS.late(jc["id"], {"ok": True})
    assert ext_api.JOBS.jobs[jc["id"]]["status"] == "cancelled", ext_api.JOBS.jobs[jc["id"]]
    print("PASS [unit] runtime_store + job lifecycle")

    # 6. HTTP routes through the real handler (Origin guard, register -> list -> events -> action -> cancel)
    import standalone
    standalone.AUTH_TOKEN = ""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), standalone.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_port
    try:
        st, body = http_json(base, "/api/ext/envs")
        assert st == 200 and body.get("ok") and any(x["env_id"] == "env-alpha" for x in body["envs"]), body
        ext_origin = "chrome-extension://" + "a" * 32
        st, body = http_json(base, "/api/ext/envs/register", {"env_id": "env-http", "client_id": "ext-http", "connection_id": "ch-1",
                                                              "mode": "focus", "caps": CAPS, "lease_ms": 60000}, origin=ext_origin)
        assert st == 200 and body.get("ok") and body["generation"] == 1, (st, body)
        st, body = http_json(base, "/api/ext/envs/register", {"env_id": "env-http", "client_id": "ext-http", "connection_id": "ch-1",
                                                              "mode": "focus", "caps": CAPS, "lease_ms": 60000}, origin="https://evil.example")
        assert st == 403, (st, body)
        st, body = http_json(base, "/api/ext/envs/env-http")
        assert st == 200 and body["env"]["env_id"] == "env-http" and body["env"]["generation"] == 1, body
        st, body = http_json(base, "/api/ext/envs/env-http/action", {"action": "pause_ai"}, origin=ext_origin)
        assert st == 200 and body.get("ok"), (st, body)
        st, body = http_json(base, "/api/ext/envs")
        assert next(x for x in body["envs"] if x["env_id"] == "env-http")["status"] == "human", body
        st, body = http_json(base, "/api/ext/envs/events?limit=50")
        assert st == 200 and any(e["kind"] == "status" and e["detail"].get("reason") == "pause_ai" for e in body["events"]), body
        # jobs/submit against a paused env -> 409 E_ENV_STATE; read-only still accepted
        st, body = http_json(base, "/api/ext/jobs/submit", {"kind": "browser", "client_id": "ext-http", "request": {"op": "click"}}, origin=ext_origin)
        assert st == 409 and body.get("error") == "E_ENV_STATE", (st, body)
        st, body = http_json(base, "/api/ext/jobs/submit", {"kind": "browser", "client_id": "ext-http", "request": {"op": "snapshot"}}, origin=ext_origin)
        assert st == 200 and body.get("ok") and body["job_id"], (st, body)
        st, body = http_json(base, "/api/ext/jobs/submit", {"kind": "browser", "target": {"tags": {"role": "cs"}}, "client_id": "ext-http", "request": {"op": "click"}}, origin=ext_origin)
        assert st == 400 and body.get("error") == "E_TARGET_AMBIGUOUS", (st, body)
        st, body = http_json(base, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": "env-delta"}, "client_id": "ext-http", "request": {"op": "click"}}, origin=ext_origin)
        assert st == 200 and body.get("ok"), (st, body)
        # the target env polls with gen/conn -> gets the job and the cancel marker after a cancel
        env = next(x for x in http_json(base, "/api/ext/envs")[1]["envs"] if x["env_id"] == "env-delta")
        st, body = http_json(base, "/api/ext/jobs/next?client_id=ext-delta&wait=0&gen=%d&conn=cd-1" % env["generation"], origin=ext_origin)
        assert st == 200 and body.get("job") and body["job"]["request"]["op"] == "click", body
        jid2 = body["job"]["id"]
        st, body = http_json(base, "/api/ext/jobs/%s/cancel" % jid2, {}, origin=ext_origin)
        assert st == 200 and body.get("ok"), (st, body)
        st, body = http_json(base, "/api/ext/jobs/%s" % jid2, origin=ext_origin)
        assert body["job"].get("cancel_requested") is True, body
        st, body = http_json(base, "/api/ext/jobs/next?client_id=ext-delta&wait=0&gen=%d&conn=cd-1" % env["generation"], origin=ext_origin)
        assert st == 200 and any(c.get("id") == jid2 for c in body.get("cancels", [])), body
        # stale generation on the poll is revoked immediately (env-delta is at generation 1 -> poll claims 5)
        st, body = http_json(base, "/api/ext/jobs/next?client_id=ext-delta&wait=0&gen=5&conn=cd-1", origin=ext_origin)
        assert st == 200 and body.get("revoked") is True and body.get("reason") == "E_STALE_GENERATION", body
        # companion-style env registers through HTTP too
        st, body = http_json(base, "/api/ext/envs/register", {"env_id": "cdp-shop-01", "client_id": "cdpt-shop-01", "connection_id": "cdpc-shop-01", "mode": "background",
                                                              "label": "shop 01", "tags": {"transport": "cdp-terminal"}, "lease_ms": 90000,
                                                              "caps": {"extension_version": "", "protocol_version": 3, "tools": ["snapshot", "click", "type"],
                                                                       "spec_versions": {}, "background_capture": True, "persistent_outbox": False, "transports": ["cdp-terminal"]}}, origin=ext_origin)
        assert st == 200 and body.get("ok"), (st, body)
        e = http_json(base, "/api/ext/envs/cdp-shop-01")[1]["env"]
        assert e["mode"] == "background" and e["tags"].get("transport") == "cdp-terminal" and "cdp-terminal" in e["caps"]["transports"], e
        print("PASS [unit] HTTP routes + gate on jobs/submit + cancel + stale-gen revoked")
    finally:
        srv.shutdown()
        srv.server_close()


    # client_id re-bound to a NEW env_id (options envLabel edit / profile env rename): no UNIQUE crash, old claim released
    _rb1 = _reg("env-rb-alpha", "ext-reb-client", "c-rb-1")
    assert _rb1.get("ok") and _rb1.get("revoked_env") is None, _rb1
    _rb2 = _reg("env-rb-beta", "ext-reb-client", "c-rb-2")
    assert _rb2.get("ok") and _rb2.get("revoked_env") == "env-rb-alpha", _rb2
    _old_rb = rs.get_env("env-rb-alpha")
    _new_rb = rs.get_env("env-rb-beta")
    assert _old_rb["status"] == "offline" and _old_rb["client_id"] != "ext-reb-client", _old_rb
    assert _new_rb["status"] == "online" and _new_rb["client_id"] == "ext-reb-client", _new_rb
    assert rs.env_by_client("ext-reb-client")["env_id"] == "env-rb-beta"
    _rb3 = _reg("env-rb-alpha", "ext-reb-client", "c-rb-3")
    assert _rb3.get("ok") and _rb3.get("revoked_env") == "env-rb-beta" and rs.get_env("env-rb-alpha")["client_id"] == "ext-reb-client", _rb3
    # two existing env_ids swapped client_id claims sequentially (env-rb-alpha already holds client, moving a third client to it):
    _rb4 = _reg("env-rb-third", "ext-reb-third", "c-rb-4")
    assert _rb4.get("ok"), _rb4
    _rb5 = _reg("env-rb-alpha", "ext-reb-third", "c-rb-5")
    assert _rb5.get("ok") and _rb5.get("revoked_env") == "env-rb-third", _rb5
    assert rs.get_env("env-rb-alpha")["client_id"] == "ext-reb-third"
    print("PASS client_id rebound to new/different env_id releases UNIQUE claim cleanly")

def http_json(base, path, body=None, origin=None, timeout=20):
    headers = {"content-type": "application/json"}
    if origin:
        headers["origin"] = origin
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if body is not None else "GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw}


# ---------------------------------------------------------------------------------------------- E2E
def _sw_eval(sw, js, *args):
    return sw.evaluate(js, *args) if args else sw.evaluate(js)


def test_runtime_2_browsers(tmp_dir, hub_url):
    from playwright.sync_api import sync_playwright
    base = hub_url  # the hub doubles as a plain http origin for test tabs (ops only run on http/https pages)

    contexts, profs = [], []
    try:
        with sync_playwright() as p:
            for idx, label in enumerate(("PC-A", "PC-B")):
                prof = tempfile.mkdtemp(prefix="bp_v033_prof_%d_" % idx, dir=tmp_dir)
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
                cdp = ctx.browser.new_browser_cdp_session()
                ext_id = cdp.send("Extensions.loadUnpacked", {"path": EXT_DIR})["id"]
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
                assert sw, "SW not found for %s" % label
                contexts[-1]._bp_sw = sw
                contexts[-1]._bp_label = label

            swA, swB = contexts[0]._bp_sw, contexts[1]._bp_sw

            # ---- 1. both register on install/startup (relayLoop -> RuntimeAgent.ensure) and show up in the registry
            for sw, label in ((swA, "PC-A"), (swB, "PC-B")):
                sw.evaluate("""async (cfg) => { await chrome.storage.local.set(cfg); return true; }""",
                            {"dash": hub_url, "token": "", "envLabel": label, "envTags": "role:test", "envMode": "focus"})
            for _ in range(60):
                envs = http_json(hub_url, "/api/ext/envs")[1]["envs"]
                if {e["label"] for e in envs} >= {"PC-A", "PC-B"}:
                    break
                time.sleep(0.25)
            envs = http_json(hub_url, "/api/ext/envs")[1]["envs"]
            labels = {e["label"] for e in envs}
            assert {"PC-A", "PC-B"} <= labels, envs
            ea = next(e for e in envs if e["label"] == "PC-A")
            assert ea["status"] == "online" and ea["generation"] == 1 and ea["mode"] == "focus", ea
            assert "snapshot" in ea["caps"]["tools"] and ea["caps"]["protocol_version"] == 3, ea
            assert ea["tags"] == {"role": "test"}, ea
            cidA = ea["client_id"]
            assert cidA.startswith("ext-") and ea["env_id"] in ("pc-a", "env-pc-a"), ea
            print("PASS [E2E-1] two environments registered from one center, matrix shows both online")

            # ---- 2. background mode: open(active:true) keeps the operator's current tab in front
            t_other = swA.evaluate("async (u) => await browserOp('open', {url: u})", "data:text/html,<title>op</title>op")
            swA.evaluate("""async () => { await chrome.storage.local.set({envMode: 'background'}); return true; }""")
            time.sleep(1.0)
            opened = swA.evaluate("async (u) => await browserOp('open', {url: u, active: true})", "data:text/html,<title>bg</title>bg")
            tabs = swA.evaluate("async () => await chrome.tabs.query({})")
            active_ids = [t["id"] for t in tabs if t.get("active")]
            assert active_ids and active_ids != [opened["tab"]["id"]], (active_ids, opened["tab"]["id"])
            assert any(t["id"] == opened["tab"]["id"] for t in tabs), "background open must still create the tab"
            print("PASS [E2E-2] background mode: AI-opened tab did not steal focus")

            # ---- 3. pause_ai from the center -> jobs/submit write op rejected (409), read-only accepted
            st, body = http_json(hub_url, "/api/ext/envs/%s/action" % ea["env_id"], {"action": "pause_ai"}, origin="chrome-extension://" + "a" * 32)
            assert st == 200 and body.get("ok"), (st, body)
            st, body = http_json(hub_url, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": ea["env_id"]}, "client_id": "wall", "request": {"op": "click", "selector": "body"}}, origin="chrome-extension://" + "a" * 32)
            assert st == 409 and body.get("error") == "E_ENV_STATE", (st, body)
            st, body = http_json(hub_url, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": ea["env_id"]}, "client_id": "wall", "request": {"op": "tabs"}}, origin="chrome-extension://" + "a" * 32)
            assert st == 200 and body.get("ok"), (st, body)
            rs.env_action(ea["env_id"], {"action": "resume_ai"})
            print("PASS [E2E-3] pause_ai gates writes at the center (409), read-only passes")

            # ---- 4. cancel an in-flight job: submitted -> delivered -> cancel -> extension reports cancelled
            # (ops only run on http/https tabs: give PC-A a real page first)
            st, body = http_json(hub_url, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": ea["env_id"]}, "client_id": "wall", "request": {"op": "open", "url": base + "/api/ext/status"}}, origin="chrome-extension://" + "a" * 32)
            assert st == 200 and body.get("ok"), (st, body)
            time.sleep(3.0)
            st, body = http_json(hub_url, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": ea["env_id"]}, "client_id": "wall", "request": {"op": "wait", "ms": 12000, "network_idle": False}}, origin="chrome-extension://" + "a" * 32)
            assert st == 200 and body.get("ok"), (st, body)
            jid = body["job_id"]
            # the extension's relay long-poll (wait=20) picks the job on its next loop iteration
            for _ in range(50):
                st, body = http_json(hub_url, "/api/ext/jobs/%s" % jid, origin="chrome-extension://" + "a" * 32)
                if body["job"]["status"] != "pending":
                    break
                time.sleep(0.5)
            assert body["job"]["status"] in ("delivered", "done"), body
            delivered = body["job"]["status"] == "delivered"
            assert delivered, "job finished before the test could cancel it: %r" % (body["job"].get("result"),)
            st, body = http_json(hub_url, "/api/ext/jobs/%s/cancel" % jid, {}, origin="chrome-extension://" + "a" * 32)
            assert st == 200 and body.get("ok"), (st, body)
            for _ in range(60):
                st, body = http_json(hub_url, "/api/ext/jobs/%s" % jid, origin="chrome-extension://" + "a" * 32)
                if body["job"]["status"] not in ("delivered", "pending"):
                    break
                time.sleep(0.5)
            if delivered:
                # the extension honours the cancel marker before the next atomic step and reports it
                assert body["job"]["status"] == "done" and (body["job"].get("result") or {}).get("cancelled") is True, body
            else:
                assert body["job"]["status"] in ("done", "cancelled"), body
            print("PASS [E2E-4] in-flight job cancel -> extension returns cancelled")

            # ---- 5. stale generation poll is revoked by the center
            gen = http_json(hub_url, "/api/ext/envs/%s" % ea["env_id"], origin="chrome-extension://" + "a" * 32)[1]["env"]["generation"]
            st, body = http_json(hub_url, "/api/ext/jobs/next?client_id=%s&wait=0&gen=%d&conn=bogus" % (cidA, gen + 7), origin="chrome-extension://" + "a" * 32)
            assert body.get("revoked") is True, body
            # re-register with a new connection -> generation bumps and the old conn is revoked
            st, body = http_json(hub_url, "/api/ext/envs/register", {"env_id": ea["env_id"], "client_id": cidA, "connection_id": "c-manual", "mode": "focus", "caps": CAPS, "lease_ms": 60000}, origin="chrome-extension://" + "a" * 32)
            assert st == 200 and body["generation"] == gen + 1, body
            print("PASS [E2E-5] stale generation revoked; re-register bumps generation")

            # ---- 6. Hub page shows the environment matrix
            html = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(hub_url + "/api/ext/hub", timeout=20).read().decode("utf-8")
            assert 'data-tab="envs"' in html and "pane-envs" in html and "loadEnvs" in html, "hub must render the env matrix"
            scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.S | re.I)
            assert scripts
            for i, s in enumerate(scripts):
                fn = os.path.join(tempfile.gettempdir(), "bp_v033_hub_%d.js" % i)
                with open(fn, "w", encoding="utf-8") as f:
                    f.write(s)
                r = __import__("subprocess").run(["node", "--check", fn], capture_output=True, text=True, timeout=20)
                os.remove(fn)
                assert r.returncode == 0, r.stderr[:400]
            print("PASS [E2E-6] Hub renders environment matrix, inline JS parses")
    finally:
        for ctx in contexts:
            try:
                ctx.close()
            except Exception:
                pass
        for prof in profs:
            shutil.rmtree(prof, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-browser", action="store_true", help="skip 2-Chrome E2E")
    args = ap.parse_args()
    tmp_dir = tempfile.mkdtemp(prefix="bp_v033_runtime_")
    try:
        test_unit(tmp_dir)
        if not args.no_browser:
            # E2E needs a long-lived hub server + fresh registry
            import standalone
            standalone.AUTH_TOKEN = ""
            rs.configure(os.path.join(tmp_dir, "rt_e2e.db"))
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), standalone.Handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            hub_url = "http://127.0.0.1:%d" % srv.server_port
            base = hub_url
            try:
                test_runtime_2_browsers(tmp_dir, hub_url)
            finally:
                srv.shutdown()
                srv.server_close()
        print("ALL v0.35.0 RUNTIME TESTS PASS (%s)" % ("no-browser" if args.no_browser else "full E2E"))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
