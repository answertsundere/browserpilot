#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SPEC-002 v0.35.0 fault-matrix acceptance tests (F1–F8).

--no-browser runs the non-Chrome half (real subprocess Hub kill/restart for F2, real HTTP concurrency for F4,
cancellation state-machine for F5, generation/connection fencing for F6, lease/companion buffering & replay for F7).
Default (browser) additionally runs E2E Chrome against the unpacked extension for:
  F1  send happened, result POST failed, SW reloaded -> persistent outbox keeps receipt, replays -> step confirmed, exactly-once on page
  F2  in-flight write across SW restart path + ledger-driven recovery
  F3  timeout -> late result -> confirmed (and done_late is not flipped back to timeout)
  F4  concurrent same-dedupe submissions -> exactly one execution
  F5  cancel before click -> cancelled; cancel after click before readback -> completed + receipt.unknown
  F6  result posted under superseded gen/conn from the real extension -> rejected, step unknown, stale_connection_result event
  F8  browser-side second idempotency gate -> replayed:true without a second DOM side effect
"""
from __future__ import annotations

import argparse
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
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_DIR = os.path.join(ROOT, "server")
EXT_DIR = os.path.join(ROOT, "extension")
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

os.environ["BP_QUIET"] = "1"
os.environ.setdefault("AGENT_PROFILE", "open")
_TMP_BOOT = tempfile.mkdtemp(prefix="bp_v035_boot_")
os.environ["BP_RUNTIME_DB"] = os.path.join(_TMP_BOOT, "boot_runtime.db")
os.environ["BP_FLYWHEEL_DB"] = os.path.join(_TMP_BOOT, "boot_flywheel.db")

import runtime_store as rs  # noqa: E402
import ext_api as api  # noqa: E402
import standalone  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_json(base, path, body=None, timeout=20):
    url = base + path
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=("POST" if data is not None else "GET"),
                                 headers={"Content-Type": "application/json"})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(raw)
        except Exception:
            j = {"raw": raw}
        return e.code, j


def start_hub(tmp_dir):
    standalone.AUTH_TOKEN = ""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), standalone.Handler)
    httpd.daemon_threads = True
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
    t.start()
    return httpd, "http://127.0.0.1:%d" % httpd.server_address[1]


def register_env(base, env_id, client_id, conn, **kw):
    body = {"env_id": env_id, "client_id": client_id, "connection_id": conn, "mode": "background",
            "lease_ms": kw.pop("lease_ms", 60000), "caps": kw.pop("caps", {"tools": ["click", "type", "wait", "snapshot"]})}
    body.update(kw)
    st, j = http_json(base, "/api/ext/envs/register", body)
    assert st == 200 and j.get("ok"), (st, j)
    return j


def submit_job(base, client_id, op, dedupe=None, extra_req=None, **kw):
    req = {"op": op}
    if extra_req:
        req.update(extra_req)
    body = {"client_id": client_id, "kind": "browser", "request": req}
    if dedupe is not None:
        body["dedupe"] = dedupe
    body.update(kw)
    return http_json(base, "/api/ext/jobs/submit", body)


def env_events(rs_obj, env_id):
    with rs_obj._tx() as c:
        rows = c.execute("SELECT kind, detail_json FROM env_events WHERE env_id=? ORDER BY id ASC", (env_id,)).fetchall()
    return [(r["kind"], json.loads(r["detail_json"] or "{}")) for r in rows]


# ---------------------------------------------------------------------------
# F2: hard-kill a real Hub subprocess and start a fresh one on the same runtime.db
# ---------------------------------------------------------------------------
_CHILD_HUB = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
os.environ["BP_QUIET"] = "1"
port_file = sys.argv[2]
import standalone
standalone.AUTH_TOKEN = ""
from http.server import ThreadingHTTPServer
httpd = ThreadingHTTPServer(("127.0.0.1", 0), standalone.Handler)
httpd.daemon_threads = True
with open(port_file, "w", encoding="utf-8") as f:
    f.write(str(httpd.server_address[1]))
httpd.serve_forever(poll_interval=0.2)
"""


def _start_child_hub(db_path, work_dir, tag):
    port_file = os.path.join(work_dir, "port_%s_%d.txt" % (tag, time.time_ns()))
    env = dict(os.environ, BP_RUNTIME_DB=db_path,
               BP_FLYWHEEL_DB=os.path.join(work_dir, "flywheel_%s.db" % tag), PYTHONIOENCODING="utf-8")
    p = subprocess.Popen([sys.executable, "-X", "utf8", "-c", _CHILD_HUB, SERVER_DIR, port_file],
                         env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    deadline = time.time() + 20
    port = None
    while time.time() < deadline:
        if os.path.exists(port_file):
            try:
                txt = open(port_file, encoding="utf-8").read().strip()
                if txt:
                    port = int(txt)
                    break
            except Exception:
                pass
        if p.poll() is not None:
            err = p.stderr.read().decode("utf-8", "replace")
            raise AssertionError("child hub exited early: %s" % err)
        time.sleep(0.1)
    assert port is not None, "child hub did not publish port"
    base = "http://127.0.0.1:%d" % port
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            st, j = http_json(base, "/health", timeout=2)
            if st == 200:
                return p, base
        except Exception:
            pass
        time.sleep(0.1)
    p.kill()
    raise AssertionError("child hub health never came up")


def test_f2_real_process_restart(tmp):
    db = os.path.join(tmp, "f2_runtime.db")
    pa = pb = None
    try:
        pa, base_a = _start_child_hub(db, tmp, "A")
        env = register_env(base_a, "env-f2p", "cli-f2p", "cnx-f2-1")
        # 1) delivered job (will be unknown after restart)
        st, j = submit_job(base_a, "cli-f2p", "click", dedupe="f2-deliv", extra_req={"selector": "#a"}, peer_id="b1")
        assert st == 200, (st, j)
        jid_deliv = j["job_id"]
        st, nj = http_json(base_a, "/api/ext/jobs/next?client_id=cli-f2p&wait=0")
        assert st == 200 and nj.get("job", {}) and nj["job"]["id"] == jid_deliv, nj
        # 2) job that finishes before restart (terminal must survive)
        st, j = submit_job(base_a, "cli-f2p", "click", dedupe="f2-done", extra_req={"selector": "#b"}, peer_id="b1")
        jid_done = j["job_id"]
        nj = http_json(base_a, "/api/ext/jobs/next?client_id=cli-f2p&wait=0")[1]
        assert nj["job"]["id"] == jid_done
        st, cj = http_json(base_a, "/api/ext/jobs/%s/result" % jid_done,
                           {"ok": True, "client_id": "cli-f2p", "receipt": {"state": "sent"}})
        assert st == 200 and cj.get("status") == "confirmed", cj
        # 3) never-leased job (will expire on restart and release its idempotency key)
        st, j = submit_job(base_a, "cli-f2p", "click", dedupe="f2-pend", extra_req={"selector": "#c"}, peer_id="b1")
        jid_pend = j["job_id"]
        assert http_json(base_a, "/api/ext/steps/%s" % jid_pend)[1]["step"]["status"] == "pending"

        # hard kill process A (no cleanup handlers run)
        pa.kill()
        pa.wait(timeout=10)
        pa = None
        try:
            http_json(base_a, "/health", timeout=1)
            raise AssertionError("old hub port still answering after kill")
        except AssertionError:
            raise
        except Exception:
            pass

        # fresh process B on the same runtime.db — module import runs recover_on_startup()
        pb, base_b = _start_child_hub(db, tmp, "B")
        j_mem = http_json(base_b, "/api/ext/jobs/%s" % jid_deliv)[1]
        assert j_mem.get("job") is None, ("in-memory _Jobs must be empty after real restart", j_mem)
        s_deliv = http_json(base_b, "/api/ext/steps/%s" % jid_deliv)[1]["step"]
        assert s_deliv["status"] == "unknown", s_deliv
        s_pend = http_json(base_b, "/api/ext/steps/%s" % jid_pend)[1]["step"]
        assert s_pend["status"] == "expired", s_pend
        s_done = http_json(base_b, "/api/ext/steps/%s" % jid_done)[1]["step"]
        assert s_done["status"] == "confirmed", s_done

        # inflight idempotency for the unknown job stays reserved -> E_UNKNOWN on blind resubmit
        st, re_u = submit_job(base_b, "cli-f2p", "click", dedupe="f2-deliv", extra_req={"selector": "#a"}, peer_id="b1")
        assert st == 409 and re_u.get("error") == "E_UNKNOWN", (st, re_u)
        # cancelled on unknown -> E_UNKNOWN (cannot claim cancel succeeded)
        st, cx_u = http_json(base_b, "/api/ext/jobs/%s/cancel" % jid_deliv, {})
        assert st == 409 and cx_u.get("error") == "E_UNKNOWN", (st, cx_u)
        # expired pending released its idempotency row -> same key can be submitted again
        st, re_p = submit_job(base_b, "cli-f2p", "click", dedupe="f2-pend", extra_req={"selector": "#c"}, peer_id="b1")
        assert st == 200 and re_p.get("job_id") and re_p["job_id"] != jid_pend, (st, re_p)

        # late result from the still-alive browser after centre restart -> accepted -> confirmed
        st, late = http_json(base_b, "/api/ext/jobs/%s/result" % jid_deliv,
                             {"ok": True, "client_id": "cli-f2p", "receipt": {"state": "sent"}, "text": "回读一致"})
        assert st == 200 and late.get("ok") and late.get("late") and late.get("status") == "confirmed", (st, late)
        s_after = http_json(base_b, "/api/ext/steps/%s" % jid_deliv)[1]["step"]
        assert s_after["status"] == "confirmed" and (s_after.get("receipt") or {}).get("state") == "sent", s_after
        # duplicate post (outbox retry after response lost) -> idempotent duplicate ack
        st, dup = http_json(base_b, "/api/ext/jobs/%s/result" % jid_deliv,
                            {"ok": True, "client_id": "cli-f2p", "receipt": {"state": "sent"}})
        assert st == 200 and dup.get("ok") and dup.get("duplicate") and dup.get("status") == "confirmed", (st, dup)
        evs = http_json(base_b, "/api/ext/envs/events?limit=200")[1]["events"]
        assert any(e["env_id"] == "env-f2p" and e["kind"] == "late_result" and e["detail"].get("after_restart") for e in evs), evs[-10:]
        print("[unit-F2] real subprocess kill -> memory lost, delivered->unknown, pending->expired, late result -> confirmed  PASS")
    finally:
        for p in (pa, pb):
            if p is not None:
                try:
                    p.kill(); p.wait(timeout=5)
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Remaining unit/HTTP matrix (in-process Hub, ledger shared via runtime.db)
# ---------------------------------------------------------------------------
def test_unit_matrix(httpd_tmp):
    httpd, base = start_hub(httpd_tmp)
    rs.configure(os.path.join(httpd_tmp, "unit_runtime.db"))
    api.JOBS.jobs.clear(); api.JOBS.queue.clear(); api.JOBS._dedupe.clear()
    try:
        # ---- F3: timeout -> unknown -> late ok -> confirmed; done_late sticky in wait(); E_UNKNOWN while unknown ----
        register_env(base, "env-f3", "cli-f3", "cnx-f3")
        st, j = submit_job(base, "cli-f3", "click", dedupe="f3-late", extra_req={"selector": "#s"}, peer_id="p3")
        jid = j["job_id"]
        assert api.JOBS.next("cli-f3", 0)["id"] == jid
        w = api.JOBS.wait(jid, 0.2)
        assert w["ok"] is False and w.get("unknown") is True and w.get("error_code") == "E_UNKNOWN", w
        assert rs.step_get(jid)["status"] == "unknown"
        st, r_un = submit_job(base, "cli-f3", "click", dedupe="f3-late", extra_req={"selector": "#s"}, peer_id="p3")
        assert st == 409 and r_un["error"] == "E_UNKNOWN", (st, r_un)
        st, c_un = http_json(base, "/api/ext/jobs/%s/cancel" % jid, {})
        assert st == 409 and c_un["error"] == "E_UNKNOWN", (st, c_un)
        st, lres = http_json(base, "/api/ext/jobs/%s/result" % jid,
                             {"ok": True, "client_id": "cli-f3", "receipt": {"state": "sent"}})
        assert st == 200 and lres.get("late") is True and lres.get("status") == "confirmed", lres
        assert rs.step_get(jid)["status"] == "confirmed"
        # done_late must stay done_late (regression for wait() overwriting done_late -> timeout)
        w2 = api.JOBS.wait(jid, 0.05)
        assert w2.get("ok") is True and api.JOBS.jobs[jid]["status"] == "done_late", (w2, api.JOBS.jobs[jid]["status"])
        assert rs.step_get(jid)["status"] == "confirmed"
        st, rp = submit_job(base, "cli-f3", "click", dedupe="f3-late", extra_req={"selector": "#s"}, peer_id="p3")
        assert st == 200 and rp.get("replayed") is True and rp.get("job_id") == jid and rp.get("first_ok") is True, (st, rp)
        print("[unit-F3] timeout(unknown) -> E_UNKNOWN guard -> late result -> confirmed -> replay  PASS")

        # ---- F4: 2 concurrent identical five-tuples -> exactly 1 job enqueued, other E_INFLIGHT ----
        register_env(base, "env-f4", "cli-f4", "cnx-f4")
        barrier = threading.Barrier(2)
        def _race(_):
            barrier.wait(timeout=5)
            return submit_job(base, "cli-f4", "click", dedupe="f4-race", extra_req={"selector": "#f4"}, peer_id="buyer-f4")
        with ThreadPoolExecutor(max_workers=2) as ex:
            r1, r2 = list(ex.map(_race, [0, 1]))
        codes = sorted([r1[0], r2[0]])
        assert codes == [200, 409], (r1, r2)
        ok_body = r1[1] if r1[0] == 200 else r2[1]
        err_body = r1[1] if r1[0] == 409 else r2[1]
        assert err_body.get("error") == "E_INFLIGHT" and err_body.get("job_id") == ok_body["job_id"], (ok_body, err_body)
        assert api.JOBS.queue.count(ok_body["job_id"]) == 1, api.JOBS.queue
        s4 = http_json(base, "/api/ext/steps?env_id=env-f4")[1]["steps"]
        assert sum(1 for s in s4 if s.get("dedupe") == "f4-race") == 1, s4
        print("[unit-F4] concurrent same-key submit -> 1x200 + 1x409 E_INFLIGHT, single queued job  PASS")

        # ---- F5: cancel semantics table (5 rows) ----
        register_env(base, "env-f5", "cli-f5", "cnx-f5")
        # row1: pending -> cancelled, removed from queue
        _, b1 = submit_job(base, "cli-f5", "click", dedupe="f5-r1", extra_req={"selector": "#x"})
        j1 = b1["job_id"]
        st, c1 = http_json(base, "/api/ext/jobs/%s/cancel" % j1, {})
        assert st == 200 and c1.get("status") == "cancelled", (st, c1)
        assert rs.step_get(j1)["status"] == "cancelled" and j1 not in api.JOBS.queue
        assert api.JOBS.next("cli-f5", 0) is None

        # row2/3: delivered, cancelled before click -> cancelled
        _, b2 = submit_job(base, "cli-f5", "click", dedupe="f5-r2", extra_req={"selector": "#x"})
        j2 = b2["job_id"]
        api.JOBS.next("cli-f5", 0)
        st, c2 = http_json(base, "/api/ext/jobs/%s/cancel" % j2, {})
        assert st == 200 and c2.get("status") == "cancel_requested", (st, c2)
        # cancel is queued in controls for the env
        poll = http_json(base, "/api/ext/jobs/next?client_id=cli-f5&wait=0&ctrl_only=1")[1]
        assert any((x.get("id") if isinstance(x, dict) else x) == j2 for x in poll.get("cancels", [])), poll
        st, rr2 = http_json(base, "/api/ext/jobs/%s/result" % j2, {"ok": False, "client_id": "cli-f5", "error": "cancelled", "cancelled": True})
        assert st == 200 and rs.step_get(j2)["status"] == "cancelled", (st, rr2)

        # row4: delivered, click already sent, cancel before readback -> completed + receipt.state unknown (idem stays unknown)
        _, b4 = submit_job(base, "cli-f5", "click", dedupe="f5-r4", extra_req={"selector": "#x"}, peer_id="p5r4")
        j4 = b4["job_id"]
        api.JOBS.next("cli-f5", 0)
        st, c4 = http_json(base, "/api/ext/jobs/%s/cancel" % j4, {})
        assert st == 200 and c4.get("status") == "cancel_requested"
        st, r4 = http_json(base, "/api/ext/jobs/%s/result" % j4,
                           {"ok": False, "client_id": "cli-f5", "error": "cancelled_after_send", "receipt": "unknown"})
        assert st == 200, (st, r4)
        s4r = rs.step_get(j4)
        assert s4r["status"] == "completed" and (s4r.get("receipt") or {}).get("state") == "unknown", s4r
        st, resub4 = submit_job(base, "cli-f5", "click", dedupe="f5-r4", extra_req={"selector": "#x"}, peer_id="p5r4")
        assert st == 409 and resub4["error"] == "E_UNKNOWN", (st, resub4)

        # row5a: result arrives first -> confirmed; late cancel -> 409 E_CANCEL_IGNORED + cancel_ignored event
        _, b5 = submit_job(base, "cli-f5", "click", dedupe="f5-r5a", extra_req={"selector": "#x"})
        j5 = b5["job_id"]
        api.JOBS.next("cli-f5", 0)
        http_json(base, "/api/ext/jobs/%s/result" % j5, {"ok": True, "client_id": "cli-f5", "receipt": {"state": "sent"}})
        st, c5 = http_json(base, "/api/ext/jobs/%s/cancel" % j5, {})
        assert st == 409 and c5.get("error") == "E_CANCEL_IGNORED", (st, c5)
        assert rs.step_get(j5)["status"] == "confirmed"

        # row5b: cancel_requested then ok result arrives -> confirmed + cancel_ignored
        _, b6 = submit_job(base, "cli-f5", "click", dedupe="f5-r5b", extra_req={"selector": "#x"})
        j6 = b6["job_id"]
        api.JOBS.next("cli-f5", 0)
        http_json(base, "/api/ext/jobs/%s/cancel" % j6, {})
        http_json(base, "/api/ext/jobs/%s/result" % j6, {"ok": True, "client_id": "cli-f5", "receipt": {"state": "sent"}})
        assert rs.step_get(j6)["status"] == "confirmed"
        ev_f5 = env_events(rs, "env-f5")
        assert any(k == "cancel_ignored" and d.get("job_id") == j5 for k, d in ev_f5), ev_f5[-8:]
        assert any(k == "cancel_ignored" and d.get("job_id") == j6 for k, d in ev_f5), ev_f5[-8:]
        print("[unit-F5] SPEC §4 all cancel rows (cancelled / before_act / after_act unknown / E_CANCEL_IGNORED / cancel_ignored)  PASS")

        # ---- F6: superseded connection/gen result rejected, ledger -> unknown + stale_connection_result ----
        register_env(base, "env-f6", "cli-f6", "cnx-f6-old")
        _, b6f = submit_job(base, "cli-f6", "type", dedupe="f6-a", extra_req={"selector": "#i", "text": "hi"})
        jf = b6f["job_id"]
        api.JOBS.next("cli-f6", 0)
        env_f6 = http_json(base, "/api/ext/envs/env-f6")[1]["env"]
        g_old = env_f6["generation"]
        j_up = register_env(base, "env-f6", "cli-f6", "cnx-f6-new")
        assert j_up["generation"] == g_old + 1, (g_old, j_up)
        st, rf = http_json(base, "/api/ext/jobs/%s/result" % jf,
                           {"ok": True, "client_id": "cli-f6", "conn": "cnx-f6-old", "gen": g_old, "receipt": {"state": "sent"}})
        assert st == 409 and rf.get("error") in ("E_STALE_GENERATION", "E_STALE_CONNECTION"), (st, rf)
        assert rs.step_get(jf)["status"] == "unknown", rs.step_get(jf)
        assert any(k == "stale_connection_result" for k, _ in env_events(rs, "env-f6"))
        # ended connection with current generation also rejected
        st, rf2 = http_json(base, "/api/ext/jobs/%s/result" % jf,
                            {"ok": True, "client_id": "cli-f6", "conn": "cnx-f6-old", "gen": j_up["generation"]})
        assert st == 409 and rf2.get("error") == "E_STALE_CONNECTION", (st, rf2)
        print("[unit-F6] stale generation / ended connection result -> 409, step unknown, event  PASS")

        # ---- F7 (centre half): lease expiry -> offline -> reconnect event batch -> idle + ordered terminal_events ----
        register_env(base, "cdp-f7c", "cdpt-f7c", "cdpc-f7c", lease_ms=4000,
                     caps={"transports": ["cdp-terminal"], "tools": ["snapshot", "click"]})
        # 30 s silence simulated by backdating last_seen by 31 s (> 2x lease)
        with rs._tx() as c:
            c.execute("UPDATE envs SET last_seen=? WHERE env_id=?", (time.time() - 31.0, "cdp-f7c"))
        e_f7 = http_json(base, "/api/ext/envs/cdp-f7c")[1]["env"]
        assert e_f7["status"] == "offline", e_f7["status"]
        assert any(k == "status" and d.get("reason") == "lease_expired" for k, d in env_events(rs, "cdp-f7c")), env_events(rs, "cdp-f7c")[-5:]
        # while offline, write ops are gated (409)
        st, g_off = submit_job(base, "cdpt-f7c", "click", dedupe="f7-offline")
        assert st == 409, (st, g_off)
        # companion reconnects and uploads buffered ordered events
        batch = [{"id": "ev-%d" % i, "profileId": "shop-f7", "state": "ok" if i == 3 else "running", "line": "L%d" % i}
                 for i in (1, 2, 3)]
        st, rep = http_json(base, "/api/ext/envs/cdp-f7c/events", {"events": batch})
        assert st == 200 and rep.get("ok") and rep.get("stored") == 3, (st, rep)
        e_after = http_json(base, "/api/ext/envs/cdp-f7c")[1]["env"]
        assert e_after["status"] == "idle", e_after["status"]
        ev7 = env_events(rs, "cdp-f7c")
        tids = [d.get("id") for k, d in ev7 if k == "terminal_event"]
        assert tids[-3:] == ["ev-1", "ev-2", "ev-3"], tids
        assert any(k == "status" and (d.get("reason") == "upstream_reconnected" or d.get("detail", {}).get("reason") == "upstream_reconnected")
                   for k, d in ev7), ev7[-12:]
        st, unk7 = http_json(base, "/api/ext/envs/no-such-cdp/events", {"events": batch})
        assert st == 404 and unk7.get("error") == "E_ENV_UNKNOWN", (st, unk7)
        print("[unit-F7-centre] lease offline -> write gate 409 -> buffered batch -> idle + ordered events  PASS")
    finally:
        httpd.shutdown()


def test_companion_node():
    mjs = os.path.join(ROOT, "tests", "companion_upstream.test.mjs")
    comp = os.path.join(ROOT, "companion", "companion.mjs")
    node = shutil.which("node")
    if not (os.path.isfile(comp) and os.path.isfile(mjs)):
        print("[unit-F7-companion] SKIP (companion/companion.mjs not present in this repo)")
        return
    assert node, "node executable required for companion F7 test"
    r = subprocess.run([node, mjs], capture_output=True, text=True, timeout=90, encoding="utf-8", errors="replace")
    assert r.returncode == 0 and "PASS companion F7" in r.stdout, (r.returncode, r.stdout, r.stderr[-1500:])
    print("[unit-F7-companion] " + r.stdout.strip().splitlines()[-1] + "  PASS")


# ---------------------------------------------------------------------------
# E2E in real Chrome with the unpacked extension
# ---------------------------------------------------------------------------
_CHAT_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>mock chat</title></head>
<body>
<textarea id="msg"></textarea><button id="sendBtn">发送</button><ul id="log"></ul>
<script>
window.__sent = [];
window.__nextText = "";
window.__send = function () {
  const t = window.__nextText || ("m-" + Date.now());
  window.__sent.push(t);
  const li = document.createElement("li");
  li.className = "m-self";
  li.textContent = t;
  document.getElementById("log").appendChild(li);
  fetch("/sent", {method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify({text: t})}).catch(() => {});
  return t;
};
document.getElementById("sendBtn").addEventListener("click", window.__send);
</script></body></html>"""


def start_chat_server(sent_list):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            if self.path.startswith("/chat"):
                b = _CHAT_HTML.encode("utf-8")
                self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            elif self.path.startswith("/api/messages"):
                b = json.dumps({"ok": True, "messages": sent_list}, ensure_ascii=False).encode("utf-8")
                self.send_response(200); self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            else:
                self.send_response(404); self.end_headers()
        def do_POST(self):
            if self.path.startswith("/sent"):
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                sent_list.append(body.get("text"))
                b = b'{"ok":true}'
                self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            else:
                self.send_response(404); self.end_headers()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


import http.client
import socket as _socket


def start_cut_proxy(target_base, abort_flag):
    """Forward everything to target_base EXCEPT result POSTs when abort_flag[0] is True,
    where the TCP socket is closed with no HTTP response (client fetch fails -> status 0)."""
    from urllib.parse import urlsplit
    u = urlsplit(target_base)
    thost, tport = u.hostname, u.port
    state = {"dropped": 0, "passed": 0}

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _fwd(self):
            p = self.path.split("?")[0]
            if self.command == "POST" and abort_flag[0] and re.match(r"^/api/ext/jobs/[^/]+/result$", p):
                state["dropped"] += 1
                self.close_connection = True
                try:
                    self.connection.shutdown(_socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    self.connection.close()
                except Exception:
                    pass
                return
            state["passed"] += 1
            n = int(self.headers.get("content-length") or 0)
            body = self.rfile.read(n) if n else None
            hdrs = {}
            for k in ("Content-Type", "Authorization", "Accept"):
                if self.headers.get(k):
                    hdrs[k] = self.headers.get(k)
            hdrs["Connection"] = "close"
            conn = http.client.HTTPConnection(thost, tport, timeout=40)
            try:
                conn.request(self.command, self.path, body=body, headers=hdrs)
                r = conn.getresponse()
                rb = r.read()
                self.send_response(r.status)
                ct = r.getheader("Content-Type") or "application/json"
                self.send_header("Content-Type", ct)
                self.send_header("Content-Length", str(len(rb)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(rb)
            except Exception:
                try:
                    self.send_response(502); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
                except Exception:
                    pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
            self.close_connection = True

        do_GET = _fwd
        do_POST = _fwd

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1], state




def test_e2e_chrome(tmp):
    from playwright.sync_api import sync_playwright

    httpd, hub = start_hub(os.path.join(tmp, "e2e_hub"))
    rs.configure(os.path.join(tmp, "e2e_runtime.db"))
    api.JOBS.jobs.clear(); api.JOBS.queue.clear(); api.JOBS._dedupe.clear()

    sent_server_log = []
    chat_srv, chat_base = start_chat_server(sent_server_log)
    prof = os.path.join(tmp, "chrome-prof-f1")
    abort_results = [True]

    try:
        with sync_playwright() as p:
            os.makedirs(os.path.join(prof, "Default"), exist_ok=True)
            with open(os.path.join(prof, "Default", "Preferences"), "w", encoding="utf-8") as pf:
                json.dump({"extensions": {"ui": {"developer_mode": True}}}, pf)
            ctx = p.chromium.launch_persistent_context(
                prof, headless=True, channel="chrome",
                args=["--no-sandbox", "--enable-unsafe-extension-debugging", "--no-proxy-server"],
                ignore_default_args=["--disable-extensions", "--disable-component-extensions-with-background-pages"])
            try:
                cdp = ctx.browser.new_browser_cdp_session()
                ext_id = cdp.send("Extensions.loadUnpacked", {"path": EXT_DIR})["id"]
                ep = ctx.new_page()
                ep.goto("chrome-extension://%s/options.html" % ext_id)
                ep.wait_for_load_state("domcontentloaded")
                ep.close()
                sw0 = None
                for _ in range(60):
                    cands = [s for s in ctx.service_workers if s.url.startswith("chrome-extension://%s/" % ext_id)]
                    if cands:
                        sw0 = cands[0]; break
                    time.sleep(0.25)
                assert sw0 is not None, "service worker never appeared"

                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(chat_base + "/chat")
                tab_id = sw0.evaluate("async (u) => { const ts = await chrome.tabs.query({url: u}); return ts[0].id; }", chat_base + "/chat*")

                # Proxy drops result POSTs by closing TCP without response (SW fetch gets status 0, like a network outage).
                # ctx.route cannot see service worker fetches, so proxy sits between extension dash and real hub.
                proxy_srv, proxy_base, pstate = start_cut_proxy(hub, abort_results)
                try:
                    sw0.evaluate("async (cfg) => { await chrome.storage.local.set(cfg); return true; }",
                                 {"dash": proxy_base, "token": "", "envLabel": "pc-f1-e2e", "envTags": "role:f1", "envMode": "background"})
                    # wait for registration
                    env_id = None
                    deadline = time.time() + 20
                    while time.time() < deadline:
                        envs = http_json(hub, "/api/ext/envs")[1]["envs"]
                        hit = [e for e in envs if e["env_id"] == "pc-f1-e2e" and e["status"] in ("online", "idle")]
                        if hit:
                            env_id = hit[0]["env_id"]; break
                        time.sleep(0.3)
                    assert env_id is not None, "extension env never registered online"
                    # let relayLoop settle into its long poll
                    time.sleep(1.0)

                    # ---- F1: click executes on page, result POST fails (network down), SW reloaded, outbox replays -> confirmed ----
                    page.evaluate("window.__nextText = 'f1-buyer-quote-100'")
                    # gateway requires client_id non-empty
                    st, sub = http_json(hub, "/api/ext/jobs/submit", {
                        "client_id": http_json(hub, "/api/ext/envs/%s" % env_id)[1]["env"]["client_id"],
                        "kind": "browser",
                        "request": {"op": "click", "selector": "#sendBtn", "tab_id": tab_id},
                        "dedupe": "f1-send-1", "account_id": "acct-f1", "peer_id": "buyer-1", "task_id": "task-f1-1"})
                    assert st == 200 and sub.get("ok"), (st, sub)
                    jid_f1 = sub["job_id"]
                    idem_key_f1 = sub["idem_key"]

                    deadline = time.time() + 15
                    while time.time() < deadline:
                        cnt = page.evaluate("window.__sent.length")
                        ob = sw0.evaluate("async () => (await chrome.storage.local.get({resultOutbox:[]})).resultOutbox")
                        if cnt >= 1 and any(x.get("job_id") == jid_f1 for x in ob):
                            break
                        time.sleep(0.25)
                    _jj = http_json(hub, "/api/ext/jobs/%s" % jid_f1)[1]
                    assert page.evaluate("window.__sent.length") == 1, ("sent", page.evaluate("window.__sent"), "job", _jj, "step", http_json(hub, "/api/ext/steps/%s" % jid_f1)[1], "tab_id", tab_id, "pages", [pg.url for pg in ctx.pages])
                    stp_mid = http_json(hub, "/api/ext/steps/%s" % jid_f1)[1]["step"]
                    assert stp_mid["status"] != "confirmed", stp_mid
                    ob_mid = sw0.evaluate("async () => (await chrome.storage.local.get({resultOutbox:[]})).resultOutbox")
                    assert any(x.get("job_id") == jid_f1 for x in ob_mid), ob_mid

                    # Kill ONLY the MV3 service worker process (CDP Target.closeTarget on the SW target), keeping the
                    # extension itself loaded. (chrome.runtime.reload() unloads CDP-ephemeral unpacked extensions in
                    # headless Chrome permanently — verified in probe_sw_diag.py — so closeTarget is the faithful "SW 被杀".)
                    old_origin = sw0.evaluate("performance.timeOrigin")

                    def _sw_target():
                        for t in cdp.send("Target.getTargets")["targetInfos"]:
                            if t.get("type") == "service_worker" and str(t.get("url", "")).endswith("/sw.js"):
                                return t
                        return None

                    t_old = _sw_target()
                    assert t_old is not None, "service worker target not found via CDP"
                    cdp.send("Target.closeTarget", {"targetId": t_old["targetId"]})
                    deadline = time.time() + 8
                    while time.time() < deadline and _sw_target() is not None:
                        time.sleep(0.2)
                    assert _sw_target() is None, "service worker process did not stop after Target.closeTarget"

                    # While SW is DEAD, outbox entry must still live in chrome.storage.local on disk (read from options page).
                    # Also a later MV3 event wakes the extension -> fresh SW -> startRelayLoop() -> _outboxFlush().
                    ep2 = ctx.new_page()
                    ep2.goto("chrome-extension://%s/options.html" % ext_id)
                    ep2.wait_for_load_state("domcontentloaded")
                    ob_dead = ep2.evaluate("async () => (await chrome.storage.local.get({resultOutbox:[]})).resultOutbox")
                    assert any(x.get("job_id") == jid_f1 for x in ob_dead), ("outbox lost while SW dead", ob_dead)
                    ep2.evaluate("async () => { try { await chrome.runtime.sendMessage({type: 'envStatus'}); } catch (e) {} }")

                    sw_new = None
                    deadline = time.time() + 20
                    while time.time() < deadline:
                        for w in ctx.service_workers:
                            if w.url.endswith("/sw.js"):
                                try:
                                    if w.evaluate("performance.timeOrigin") != old_origin:
                                        sw_new = w
                                        break
                                except Exception:
                                    continue
                        if sw_new is not None:
                            break
                        time.sleep(0.3)
                    ep2.close()
                    assert sw_new is not None, "service worker did not restart on MV3 wake event after kill"
                    time.sleep(0.8)

                    # outbox entry must have survived SW restart in chrome.storage.local
                    ob_after_sw = sw_new.evaluate("async () => (await chrome.storage.local.get({resultOutbox:[]})).resultOutbox")
                    assert any(x.get("job_id") == jid_f1 for x in ob_after_sw), ("outbox lost across SW restart", ob_after_sw)

                    # network still down for a moment -> automatic outbox flush must KEEP the entry (status 0, not drop)
                    sw_new.evaluate("async () => { await _outboxFlush(); return true; }")
                    ob_keep = sw_new.evaluate("async () => (await chrome.storage.local.get({resultOutbox:[]})).resultOutbox")
                    assert any(x.get("job_id") == jid_f1 for x in ob_keep), ("status 0 network failure must keep outbox item", ob_keep)

                    # network recovers -> relayLoop's periodic outbox flush replays automatically (no manual push)
                    abort_results[0] = False
                    deadline = time.time() + 30
                    confirmed = False
                    while time.time() < deadline:
                        s = http_json(hub, "/api/ext/steps/%s" % jid_f1)[1]["step"]
                        if s and s["status"] == "confirmed":
                            confirmed = True
                            break
                        time.sleep(0.5)
                    assert confirmed, ("outbox replay after SW restart did not confirm step", http_json(hub, "/api/ext/steps/%s" % jid_f1)[1])
                    time.sleep(0.5)
                    ob_fin = sw_new.evaluate("async () => (await chrome.storage.local.get({resultOutbox:[]})).resultOutbox")
                    assert all(x.get("job_id") != jid_f1 for x in ob_fin), ob_fin
                    assert page.evaluate("window.__sent.length") == 1, ("replaying result must not click again", page.evaluate("window.__sent"))

                    # im_read-equivalent reconciliation: page ground-truth / server-sent log matches the confirmed click receipt
                    msgs = http_json(chat_base, "/api/messages")[1]["messages"]
                    assert msgs == ["f1-buyer-quote-100"], msgs
                    print("[E2E-F1] click sent -> result POST failed -> SW killed (Target.closeTarget) & restarted -> persistent outbox replayed -> confirmed, exactly-once on page  PASS")

                    # ---- F8: browser-side second gate (simulate centre dedupe failure by running runJob twice with same idem.key) ----
                    dup_res = sw_new.evaluate(
                        """async (a) => await runJob({id: "fake-dup-" + Date.now(), kind: "browser", client_id: a.cid,
                           request: {op: "click", selector: "#sendBtn", tab_id: a.tab,
                                     idem: {key: a.k, write: true}}})""",
                        {"cid": http_json(hub, "/api/ext/envs/%s" % env_id)[1]["env"]["client_id"], "tab": tab_id, "k": idem_key_f1})
                    assert dup_res.get("ok") is True and dup_res.get("replayed") is True, dup_res
                    assert page.evaluate("window.__sent.length") == 1, page.evaluate("window.__sent")
                    # control: a fresh idem key with the same selector DOES click (proves gate only blocks duplicates)
                    page.evaluate("window.__nextText = 'f8-control-distinct'")
                    ctl_res = sw_new.evaluate(
                        """async (a) => await runJob({id: "ctl-" + Date.now(), kind: "browser", client_id: a.cid,
                           request: {op: "click", selector: "#sendBtn", tab_id: a.tab,
                                     idem: {key: "idem-control-" + Date.now(), write: true}}})""",
                        {"cid": http_json(hub, "/api/ext/envs/%s" % env_id)[1]["env"]["client_id"], "tab": tab_id})
                    assert ctl_res.get("ok") is True and not ctl_res.get("replayed"), ctl_res
                    assert page.evaluate("window.__sent.length") == 2, page.evaluate("window.__sent")
                    print("[E2E-F8] browser second gate: duplicate idem.key -> replayed:true (sent count stays 1); new key -> executes (2)  PASS")

                    # ---- F4 (browser E2E): two concurrent submits with same dedupe -> browser executes exactly once ----
                    page.evaluate("window.__nextText = 'f4-race-browser'")
                    cid_now = http_json(hub, "/api/ext/envs/%s" % env_id)[1]["env"]["client_id"]
                    barrier = threading.Barrier(2)
                    def _sub4(_):
                        barrier.wait(timeout=5)
                        return http_json(hub, "/api/ext/jobs/submit", {
                            "client_id": cid_now, "kind": "browser",
                            "request": {"op": "click", "selector": "#sendBtn", "tab_id": tab_id},
                            "dedupe": "f4-e2e-race", "peer_id": "buyer-f4"})
                    with ThreadPoolExecutor(max_workers=2) as ex:
                        a4, b4 = list(ex.map(_sub4, [0, 1]))
                    assert sorted([a4[0], b4[0]]) == [200, 409], (a4, b4)
                    jid4 = (a4[1] if a4[0] == 200 else b4[1])["job_id"]
                    deadline = time.time() + 15
                    while time.time() < deadline:
                        s = http_json(hub, "/api/ext/steps/%s" % jid4)[1]["step"]
                        if s and s["status"] in ("confirmed", "completed", "failed"):
                            break
                        time.sleep(0.2)
                    assert http_json(hub, "/api/ext/steps/%s" % jid4)[1]["step"]["status"] == "confirmed"
                    assert page.evaluate("window.__sent.length") == 3, page.evaluate("window.__sent")
                    print("[E2E-F4] concurrent duplicate submits -> one 200 one E_INFLIGHT, browser clicked once  PASS")

                    # ---- F5 (browser E2E): cancel after click before readback -> cancelled_after_send + receipt unknown on centre ----
                    page.evaluate("window.__nextText = 'f5-after-click'")
                    # batch: click first (side effect), then a long wait (readback phase)
                    st, b5j = http_json(hub, "/api/ext/jobs/submit", {
                        "client_id": cid_now, "kind": "browser",
                        "request": {"op": "do", "tab_id": tab_id, "steps": [
                            {"op": "click", "args": {"selector": "#sendBtn", "tab_id": tab_id}},
                            {"op": "wait", "args": {"ms": 6000, "network_idle": False}}]},
                        "dedupe": "f5-e2e-after", "peer_id": "buyer-f5"})
                    assert st == 200, b5j
                    jid5 = b5j["job_id"]
                    deadline = time.time() + 10
                    while time.time() < deadline:
                        if page.evaluate("window.__sent.length") == 4:
                            break
                        time.sleep(0.1)
                    assert page.evaluate("window.__sent.length") == 4, "click step did not run"
                    st, c5e = http_json(hub, "/api/ext/jobs/%s/cancel" % jid5, {})
                    assert st == 200 and c5e.get("status") == "cancel_requested", (st, c5e)
                    deadline = time.time() + 12
                    s5 = None
                    while time.time() < deadline:
                        s5 = http_json(hub, "/api/ext/steps/%s" % jid5)[1]["step"]
                        if s5 and s5["status"] in rs.STEP_FINAL:
                            break
                        time.sleep(0.2)
                    assert s5 and s5["status"] == "completed", s5
                    assert (s5.get("receipt") or {}).get("state") == "unknown", s5
                    print("[E2E-F5] cancel after click before readback -> cancelled_after_send -> centre completed + receipt.unknown  PASS")

                    # ---- F3 (browser E2E): short caller timeout on slow write -> unknown -> late result -> confirmed ----
                    st, b3j = http_json(hub, "/api/ext/jobs/submit", {
                        "client_id": cid_now, "kind": "browser",
                        "request": {"op": "wait", "ms": 4500, "network_idle": False, "tab_id": tab_id}})
                    jid3 = b3j["job_id"]
                    w3 = api.JOBS.wait(jid3, 0.8)   # caller gives up at 0.8 s
                    assert w3.get("unknown") is True, w3
                    assert rs.step_get(jid3)["status"] == "unknown"
                    deadline = time.time() + 12
                    s3 = None
                    while time.time() < deadline:
                        s3 = http_json(hub, "/api/ext/steps/%s" % jid3)[1]["step"]
                        if s3 and s3["status"] in rs.STEP_FINAL:
                            break
                        time.sleep(0.2)
                    assert s3 and s3["status"] == "completed", s3   # read op completes late -> completed
                    print("[E2E-F3] caller timeout -> unknown -> browser finishes late -> result still recorded  PASS")

                    # ---- F6 (browser E2E): stale conn/gen from the real browser rejected ----
                    env_row = http_json(hub, "/api/ext/envs/%s" % env_id)[1]["env"]
                    # create a job directly for this browser, deliver it via centre queue, then bump generation
                    st, b6j = http_json(hub, "/api/ext/jobs/submit", {
                        "client_id": cid_now, "kind": "browser", "request": {"op": "wait", "ms": 500, "network_idle": False, "tab_id": tab_id}})
                    jid6 = b6j["job_id"]
                    # do NOT call JOBS.next here (it races the extension relayLoop); wait until the extension delivers it
                    t_dl6 = time.time() + 15
                    while time.time() < t_dl6 and api.JOBS.jobs.get(jid6, {}).get("status") != "delivered":
                        time.sleep(0.2)
                    assert api.JOBS.jobs.get(jid6, {}).get("status") == "delivered", api.JOBS.jobs.get(jid6)
                    stale_gen = env_row["generation"]
                    stale_conn = sw_new.evaluate("async () => (await chrome.storage.local.get({envConn:''})).envConn")
                    # simulate a newer connection on the centre (e.g. second window / profile cloned)
                    reg_new = register_env(hub, env_id, cid_now, "cnx-usurper-e2e-%d" % int(time.time() * 1000))
                    assert reg_new["generation"] > stale_gen
                    r6 = sw_new.evaluate(
                        """async (a) => { const resp = await fetch(a.base + a.path, {method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify(a.body)}); const t = await resp.text(); let d=null; try{d=JSON.parse(t);}catch(e){d={raw:t};} return JSON.stringify({status: resp.status, data: d}); }""",
                        {"base": proxy_base, "path": "/api/ext/jobs/%s/result" % jid6,
                         "body": {"ok": True, "client_id": cid_now, "conn": stale_conn, "gen": stale_gen}})
                    if isinstance(r6, str):
                        r6 = json.loads(r6)
                    assert r6["status"] == 409 and r6["data"].get("error") in ("E_STALE_GENERATION", "E_STALE_CONNECTION"), r6
                    assert http_json(hub, "/api/ext/steps/%s" % jid6)[1]["step"]["status"] == "unknown"
                    assert any(e["kind"] == "stale_connection_result" for e in http_json(hub, "/api/ext/envs/events?limit=100")[1]["events"])
                    print("[E2E-F6] real extension result under stale gen/conn -> 409 rejected, step unknown, stale_connection_result  PASS")

                finally:
                    abort_results[0] = False
                    proxy_srv.shutdown()
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    finally:
        chat_srv.shutdown()
        httpd.shutdown()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="bp_v035_test_")
    try:
        test_f2_real_process_restart(os.path.join(tmp, "f2"))
        test_unit_matrix(os.path.join(tmp, "unit"))
        test_companion_node()
        if not args.no_browser:
            test_e2e_chrome(tmp)
        print("\nALL v0.35.0 RELIABILITY TESTS PASS (%s)" % ("unit/no-browser" if args.no_browser else "full E2E"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        shutil.rmtree(_TMP_BOOT, ignore_errors=True)


if __name__ == "__main__":
    main()
