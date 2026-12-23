#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v0.36.0 read-only IM primitives (SPEC-003 M3) tests.

Unit (always, CI): im_store contracts through the REAL handler chain (standalone.Handler -> ext_api -> im_store):
  specs (builtin + upload + DB override), watch -> queue_hint -> jobs/next watch_set (consumed once), events ingest
  (idempotent INSERT OR IGNORE, server-side redaction, stale gen 409, unknown env 404, batch > 50 400), invoke
  (im_send 403 / im_watch 400 / unknown 400; im_map job lifecycle unknown -> late -> completed), V3 spec version gate
  (E_SPEC_STALE then pass after re-register), V6 facts/context isolation, jobs/submit target-only + request.spec_id,
  hub page carries the read-only IM summary table, runtime_store readonly set + gate matrix.
E2E (default): 1 real Chrome with the unpacked extension against the in-process hub + a local mock Web IM page:
  V1 im_map / im_list (virtualized 500-item list, search hits #480) / im_open / im_read (no data-id duplicate bubbles),
  V4 read-only (activeElement / composer draft / send counter untouched), watch subscription -> in-page new bubble
  <= 2s to centre (msg_in, phone redacted) + unread event, outage window (centre /api/ext/im/events -> 503 for 60s)
  + SW killed (Target.closeTarget) mid-outage -> outbox survives -> auto replay exactly-once after recovery,
  V3 (upload v2 -> E_SPEC_STALE -> _imPullRemoteSpecs -> caps spec_versions.im_demo=2 -> 200), V6, im_sync cursor.

  python tests/test_v036_im.py                # full (needs Chrome)
  python tests/test_v036_im.py --no-browser   # unit only (CI)
"""
import argparse
import http.server
import json
import os
import pathlib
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
# Import-time init of ext_api must not touch the repo's default DBs.
_TMP0 = tempfile.mkdtemp(prefix="v036_import_")
os.environ.setdefault("BP_RUNTIME_DB", os.path.join(_TMP0, "runtime.db"))
os.environ.setdefault("BP_FLYWHEEL_DB", os.path.join(_TMP0, "flywheel.db"))
os.environ.setdefault("BP_IM_STORE_DB", os.path.join(_TMP0, "im_store.db"))
os.environ.setdefault("BP_IM_SPEC_DIR", os.path.join(EXT_DIR, "page_specs"))
sys.path.insert(0, SERVER)

import runtime_store as rs  # noqa: E402
import im_store  # noqa: E402
import ext_api  # noqa: E402

ORIG = "chrome-extension://" + "a" * 32
CAPS = {"extension_version": "0.36.0", "protocol_version": 3,
        "tools": ["snapshot", "extract", "open", "wait", "click", "im_map", "im_list", "im_open", "im_read", "im_sync", "im_send"],
        "spec_versions": {"SPEC-001": 1, "SPEC-002": 1, "SPEC-003": 1, "im_demo": 1}, "persistent_outbox": True, "transports": ["extension"]}
SPEC_V1 = json.loads(pathlib.Path(os.path.join(EXT_DIR, "page_specs", "im_demo.json")).read_text(encoding="utf-8"))


def http_json(base, path, body=None, origin=None, timeout=60):
    headers = {"content-type": "application/json"}
    if origin:
        headers["origin"] = origin
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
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


def _serve(handler):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://127.0.0.1:%d" % srv.server_port


def start_hub(tmp_dir):
    import standalone
    standalone.AUTH_TOKEN = ""
    rt = os.path.join(tmp_dir, "rt.db")
    im = os.path.join(tmp_dir, "im.db")
    rs.configure(rt)
    im_store.configure(im)
    ext_api.JOBS.jobs.clear(); ext_api.JOBS.queue.clear(); ext_api.JOBS._dedupe.clear()
    srv, base = _serve(standalone.Handler)
    return srv, base


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  :: " + str(detail)[:600]))
    if not cond:
        raise AssertionError(name + " :: " + str(detail)[:600])


# ---------------------------------------------------------------------------------------------- unit
def test_unit(tmp_dir):
    srv, base = start_hub(tmp_dir)
    try:
        st, b = http_json(base, "/api/ext/im/specs")
        check("U1 specs builtin im_demo v1", st == 200 and any(s["id"] == "im_demo" and s["version"] == 1 for s in b["specs"]) and b["min_versions"]["im_demo"] == 1, b)
        st, b = http_json(base, "/api/ext/im/status")
        check("U2 status read_only + specs", st == 200 and b.get("read_only") is True and "im_demo" in b["specs"], b)
        st, b = http_json(base, "/api/ext/im/specs", {"spec": {"id": "bad spec"}}, origin=ORIG)
        check("U3 invalid spec upload -> 400 E_SPEC_INVALID", st == 400 and b.get("error") == "E_SPEC_INVALID", b)
        st, b = http_json(base, "/api/ext/im/specs", {"spec": dict(SPEC_V1, id="im_bad", urlPattern="(")}, origin=ORIG)
        check("U3b spec with bad regex -> 400", st == 400 and b.get("error") == "E_SPEC_INVALID", b)
        st, b = http_json(base, "/api/ext/envs/register", {"env_id": "env-im", "client_id": "ext-im", "connection_id": "cim-1", "mode": "focus", "caps": CAPS, "lease_ms": 60000}, origin=ORIG)
        check("U4 register env-im", st == 200 and b.get("ok") and b["generation"] == 1, b)
        gen = b["generation"]
        # watch -> hint -> ctrl_only poll -> consumed once
        st, b = http_json(base, "/api/ext/im/watch", {"target": {"env_id": "env-im"}, "spec_id": "im_demo", "peers": "*", "kinds": ["msg_in"]}, origin=ORIG)
        hint = {"op": "set", "spec": "im_demo", "peers": "*", "kinds": ["msg_in"]}
        check("U5 watch 200 + hint shape", st == 200 and b.get("ok") and b["watch_set"] == [hint] and b["queued"] is True, b)
        st, b = http_json(base, "/api/ext/jobs/next?client_id=ext-im&wait=0&ctrl_only=1&gen=%d&conn=cim-1" % gen, origin=ORIG)
        check("U6 jobs/next ctrl_only carries watch_set", st == 200 and b.get("watch_set") == [hint], b)
        st, b = http_json(base, "/api/ext/jobs/next?client_id=ext-im&wait=0&ctrl_only=1&gen=%d&conn=cim-1" % gen, origin=ORIG)
        check("U7 watch_set consumed once", not b.get("watch_set"), b)
        st, b = http_json(base, "/api/ext/im/watch", {"target": {"env_id": "nope"}, "spec_id": "im_demo"}, origin=ORIG)
        check("U8 watch unknown env -> 409/404", st in (404, 409) and not b.get("ok"), b)
        st, b = http_json(base, "/api/ext/im/watch", {"env_id": "env-im", "spec_id": "im_nosuch"}, origin=ORIG)
        check("U9 watch unknown spec -> 400 E_NO_SPEC", st == 400 and b.get("error") == "E_NO_SPEC", b)
        st, b = http_json(base, "/api/ext/im/watch", {"env_id": "env-im", "spec_id": "im_demo", "op": "bogus"}, origin=ORIG)
        check("U9b watch bad op -> 400", st == 400 and b.get("error") == "E_WATCH_OP", b)
        # events
        now = time.time()
        ev1 = {"event_id": "e1", "peer_key": "p1", "kind": "msg_in", "spec_id": "im_demo", "message_id": "m1", "ts": now, "observed_at": now,
               "summary": "买家 13812345678 要 20 件，邮箱 a@b.cn", "text": "SHOULD NEVER BE STORED"}
        ev_bad = {"event_id": "bad id!", "peer_key": "p1", "kind": "msg_in", "summary": "x"}
        st, b = http_json(base, "/api/ext/im/events", {"env_id": "env-im", "gen": gen, "events": [ev1, ev_bad]}, origin=ORIG)
        check("U10 ingest ack + reject invalid", st == 200 and b.get("ok") and b["ack"] == ["e1"] and b["received"] == 2 and b["valid"] == 1 and b["inserted"] == 1 and b["env_total"] == 1, b)
        cur = b["cursor"]
        st, b = http_json(base, "/api/ext/im/events", {"env_id": "env-im", "gen": gen, "events": [ev1]}, origin=ORIG)
        check("U11 idempotent re-ingest", st == 200 and b["inserted"] == 0 and b["deduped"] == 1 and b["env_total"] == 1 and b["env_distinct"] == 1 and b["cursor"] == cur, b)
        st, b = http_json(base, "/api/ext/im/events?env_id=env-im&since=0")
        blob = json.dumps(b, ensure_ascii=False)
        check("U12 GET redacted + no body text", st == 200 and b["count"] == 1 and "13812345678" not in blob and "a@b.cn" not in blob and "SHOULD NEVER" not in blob and b["events"][0]["event_id"] == "e1" and b["cursor"] == cur, b)
        check("U12b summary <= 60 chars", len(b["events"][0]["summary"]) <= 60, b["events"][0]["summary"])
        st, b = http_json(base, "/api/ext/im/events?env_id=env-im&since=%d" % cur)
        check("U13 GET since=cursor empty", b["count"] == 0 and b["has_more"] is False, b)
        st, b = http_json(base, "/api/ext/im/events", {"env_id": "env-im", "gen": gen + 5, "events": [ev1]}, origin=ORIG)
        check("U14 stale gen -> 409 E_STALE_GENERATION", st == 409 and b.get("error") == "E_STALE_GENERATION", b)
        st, b = http_json(base, "/api/ext/im/events", {"env_id": "env-nope", "events": []}, origin=ORIG)
        check("U15 unknown env -> 404", st == 404 and b.get("error") == "E_ENV_UNKNOWN", b)
        st, b = http_json(base, "/api/ext/im/events", {"env_id": "env-im", "gen": gen, "events": [{"event_id": "x%d" % i, "peer_key": "p", "kind": "msg_in"} for i in range(51)]}, origin=ORIG)
        check("U16 batch > 50 -> 400", st == 400 and b.get("error") == "E_BATCH_TOO_LARGE", b)
        st, b = http_json(base, "/api/ext/im/events", {"env_id": "env-im", "gen": gen, "events": [{"event_id": "k%d" % i, "peer_key": "p", "kind": "not_a_kind"} for i in range(3)]}, origin=ORIG)
        check("U16b unknown kind rejected (ack empty)", st == 200 and b["ack"] == [] and b["valid"] == 0, b)
        st, b = http_json(base, "/api/ext/im/peers?env_id=env-im")
        check("U17 peers derived from events", st == 200 and any(p["peer_key"] == "p1" for p in b["peers"]), b)
        # invoke refusals
        # v0.37.0 SPEC-004 契约演进：im_send 默认 policy=approve 转待审批草稿；policy=off 仍一律 403 E_IM_SEND_DISABLED
        st_p, _bp = http_json(base, "/api/ext/im/policy", {"env_id": "env-im", "mode": "off"}, origin=ORIG)
        check("U18a set policy off", st_p == 200 and _bp.get("policy", {}).get("mode") == "off", (st_p, _bp))
        st, b = http_json(base, "/api/ext/im/invoke", {"op": "im_send", "target": {"env_id": "env-im"}, "spec_id": "im_demo", "peer_key": "p1", "text": "hi", "dedupe_key": "k"}, origin=ORIG)
        check("U18 im_send policy=off still 403 E_IM_SEND_DISABLED", st == 403 and b.get("error") == "E_IM_SEND_DISABLED", b)
        st, b = http_json(base, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": "env-im"}, "request": {"op": "im_send", "peer_key": "p1", "text": "hi"}}, origin=ORIG)
        check("U18b jobs/submit im_send policy=off -> 403 E_IM_SEND_DISABLED (never queued)", st == 403 and b.get("error") == "E_IM_SEND_DISABLED" and not b.get("job_id"), (st, b))
        http_json(base, "/api/ext/im/policy", {"env_id": "env-im", "mode": "approve"}, origin=ORIG)
        st, b = http_json(base, "/api/ext/im/invoke", {"op": "im_watch", "target": {"env_id": "env-im"}}, origin=ORIG)
        check("U19 im_watch -> 400 E_USE_WATCH_ENDPOINT", st == 400 and b.get("error") == "E_USE_WATCH_ENDPOINT", b)
        st, b = http_json(base, "/api/ext/im/invoke", {"op": "bogus", "target": {"env_id": "env-im"}}, origin=ORIG)
        check("U20 unknown op -> 400", st == 400 and b.get("error") == "E_IM_OP_UNKNOWN", b)
        # im_map job: no terminal -> unknown; delivered to a fake terminal; late result -> completed (read-only ledger)
        st, b = http_json(base, "/api/ext/im/invoke", {"op": "im_map", "target": {"env_id": "env-im"}, "spec_id": "im_demo", "timeout": 2}, origin=ORIG)
        jid = b.get("job_id")
        check("U21 invoke im_map no terminal -> timeout/unknown with job_id", jid and b.get("unknown") is True and b.get("error") == "timeout", b)
        stp = http_json(base, "/api/ext/steps/%s" % jid)[1].get("step") or {}
        check("U21b ledger unknown after timeout", stp.get("status") == "unknown", stp)
        st, b = http_json(base, "/api/ext/jobs/%s" % jid)
        check("U21c GET job shows step", st == 200 and (b.get("step") or {}).get("status") == "unknown", b)
        # a real terminal thread must pick it up BEFORE timeout to execute: emulate by re-creating with a poller
        poller = {"job": None, "posted": None}

        def _poll():
            t_end = time.time() + 20
            while time.time() < t_end and poller["job"] is None:
                st2, b2 = http_json(base, "/api/ext/jobs/next?client_id=ext-im&wait=3&gen=%d&conn=cim-1" % gen, origin=ORIG)
                job = (b2 or {}).get("job")
                if job and str((job.get("request") or {}).get("op")) == "im_map":
                    poller["job"] = job
                    sr, br = http_json(base, "/api/ext/jobs/%s/result" % job["id"],
                                       {"ok": True, "frame": {"selector": ".conv-item", "found": True, "count": 500},
                                        "input": {"tag": "DIV", "contenteditable": True}, "readonly": True}, origin=ORIG)
                    poller["posted"] = (sr, br)
                elif job:
                    http_json(base, "/api/ext/jobs/%s/cancel" % job["id"], {}, origin=ORIG)

        th = threading.Thread(target=_poll, daemon=True); th.start()
        st, b = http_json(base, "/api/ext/im/invoke", {"op": "im_map", "target": {"env_id": "env-im"}, "spec_id": "im_demo", "timeout": 12}, origin=ORIG)
        th.join(timeout=5)
        jid2 = b.get("job_id")
        check("U22 invoke im_map (terminal polling) returns terminal result passthrough", st == 200 and b.get("ok") is True and b.get("frame", {}).get("found") is True and b.get("readonly") is True and b.get("job_id") == jid2, b)
        j = poller["job"]
        check("U22b job request carries op/spec_id/spec(v1) + result posted 200", j and j["request"]["op"] == "im_map" and j["request"]["spec_id"] == "im_demo" and j["request"]["spec"]["id"] == "im_demo" and j["request"].get("spec_version") == 1 and poller["posted"] and poller["posted"][0] == 200, (j and j["request"], poller["posted"]))

        def _result(job):
            return {"ok": True, "frame": {"selector": ".conv-item", "found": True, "count": 500}, "input": {"tag": "DIV", "contenteditable": True}, "readonly": True}
        # deliver jid (the unknown one) late -> completed
        st, b = http_json(base, "/api/ext/jobs/%s/result" % jid, _result(None), origin=ORIG)
        check("U23 late result for unknown im_map -> accepted late", st == 200 and b.get("ok") and b.get("late") is True, b)
        st, b = http_json(base, "/api/ext/steps/%s" % jid)
        check("U23b ledger final completed (read-only op, not confirmed)", (b.get("step") or {}).get("status") == "completed", b)
        # V3
        spec2 = dict(SPEC_V1); spec2["version"] = 2; spec2["min_version"] = 2; spec2["label"] = (SPEC_V1.get("label") or "demo") + " v2"
        st, b = http_json(base, "/api/ext/im/specs", {"spec": spec2}, origin=ORIG)
        check("U24 upload im_demo v2 -> version 2 min 2", st == 200 and b.get("record", {}).get("version") == 2 and b["record"]["min_version"] == 2, b)
        st, b = http_json(base, "/api/ext/im/specs")
        check("U25 specs list im_demo v2 (DB overrides builtin) + sig present", any(s["id"] == "im_demo" and s["version"] == 2 and s.get("sig") for s in b["specs"]) and b["min_versions"]["im_demo"] == 2, b)
        st, b = http_json(base, "/api/ext/im/specs/get?id=im_demo")
        check("U25b specs/get returns record+spec+sha256", st == 200 and b["record"]["version"] == 2 and len(b["sha256"]) == 64 and b["spec"]["id"] == "im_demo", b)
        st, b = http_json(base, "/api/ext/im/invoke", {"op": "im_map", "target": {"env_id": "env-im"}, "spec_id": "im_demo", "timeout": 2}, origin=ORIG)
        check("U26 V3 invoke -> 409 E_SPEC_STALE (terminal im_demo=1 < 2)", st == 409 and b.get("error") == "E_SPEC_STALE" and b.get("code") == "E_SPEC_STALE" and b.get("have") == 1 and b.get("need") == 2 and b.get("job_id") is None, b)
        st, b = http_json(base, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": "env-im"}, "request": {"op": "im_list", "spec_id": "im_demo"}}, origin=ORIG)
        check("U27 V3 jobs/submit (target only, request.spec_id) -> 409 E_SPEC_STALE + code", st == 409 and b.get("error") == "E_SPEC_STALE" and b.get("code") == "E_SPEC_STALE", b)
        caps2 = json.loads(json.dumps(CAPS)); caps2["spec_versions"]["im_demo"] = 2
        st, b = http_json(base, "/api/ext/envs/register", {"env_id": "env-im", "client_id": "ext-im", "connection_id": "cim-1", "mode": "focus", "caps": caps2, "lease_ms": 60000}, origin=ORIG)
        check("U28 re-register same conn keeps generation", b.get("ok") and b.get("generation") == gen, b)
        st, b = http_json(base, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": "env-im"}, "request": {"op": "im_list", "spec_id": "im_demo"}}, origin=ORIG)
        jid3 = b.get("job_id")
        check("U29 after re-register (im_demo=2) jobs/submit 200 with target only", st == 200 and b.get("ok") and jid3 and b.get("idem_key") == "", b)
        j3 = ext_api.JOBS.jobs.get(jid3)
        check("U29b centre attaches spec v2 to submitted im_list job", j3 and j3["request"].get("spec", {}).get("version") == 2 and j3["request"].get("spec_version") == 2, j3 and j3["request"].keys())
        st, b = http_json(base, "/api/ext/jobs/submit", {"kind": "browser", "request": {"op": "im_list"}}, origin=ORIG)
        check("U30 jobs/submit without client_id/target -> 400 (no broadcast)", st == 400, b)
        st, b = http_json(base, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": "env-im"}, "request": {"op": "im_list", "spec_id": "im_demo"}, "spec_min_version": 3}, origin=ORIG)
        check("U30b explicit spec_min_version=3 > 2 -> 409 E_SPEC_STALE", st == 409 and b.get("error") == "E_SPEC_STALE", b)
        # V6
        st, b = http_json(base, "/api/ext/im/facts", {"env_id": "env-im", "peer_key": "pA", "kind": "quoted_price", "value": "¥128/件", "source_event_id": "e1"}, origin=ORIG)
        check("U31 fact with source accepted", st == 200 and b.get("ok"), b)
        st, b = http_json(base, "/api/ext/im/facts", {"env_id": "env-im", "peer_key": "pA", "kind": "qty", "value": "20"}, origin=ORIG)
        check("U32 fact without source_event_id -> 400", st == 400 and b.get("error") == "E_FACT_SOURCE_REQUIRED", b)
        st, b = http_json(base, "/api/ext/im/facts", {"env_id": "env-im", "peer_key": "pA", "kind": "qty", "value": "20", "source_event_id": "e1"}, origin=ORIG)
        check("U32b second fact keeps first", st == 200 and set(http_json(base, "/api/ext/im/facts?env_id=env-im&peer_key=pA")[1]["facts"].keys()) == {"quoted_price", "qty"}, b)
        st, b = http_json(base, "/api/ext/im/context?env_id=env-im&peer_key=pB")
        check("U33 V6 context pB has no pA price", st == 200 and "128" not in json.dumps(b, ensure_ascii=False) and b.get("conversation_id") == "im:env-im:pB", b)
        st, b = http_json(base, "/api/ext/im/context?env_id=env-im&peer_key=pA")
        blob = json.dumps(b, ensure_ascii=False)
        check("U34 V6 context pA has price + source_event_id + conversation_id", st == 200 and "128" in blob and "e1" in blob and b.get("conversation_id") == "im:env-im:pA", b)
        st, b = http_json(base, "/api/ext/im/context?env_id=env-other&peer_key=pA")
        check("U34b V6 other env sees nothing", st == 200 and "128" not in json.dumps(b, ensure_ascii=False), b)
        st, b = http_json(base, "/api/ext/im/todos", {"env_id": "env-im", "peer_key": "pA", "reason": "缺尺码", "question": "要哪个尺码？"}, origin=ORIG)
        check("U35 todos create", st == 200 and b.get("ok") and b.get("id"), b)
        # hub + runtime_store
        import hub_studio
        html = hub_studio.render_hub_html()
        check("U36 hub page has im-body/im-count + fetches /api/ext/im/events", 'id="im-body"' in html and 'id="im-count"' in html and "/api/ext/im/events?limit=20" in html and "IM 事件流" in html, len(html))
        check("U37 is_write_op(im_open/im_list)=False, im_send=True", rs.is_write_op("im_open") is False and rs.is_write_op("im_send") is True and rs.is_write_op("im_list") is False)
        rs.register({"env_id": "env-old", "client_id": "ext-old", "connection_id": "co-1", "mode": "focus", "caps": dict(CAPS, tools=["snapshot", "click"]), "lease_ms": 60000})
        env_old = dict(rs.get_env("env-old")); env_old["status"] = "offline"
        g = rs.gate(env_old, "im_map")
        check("U38 gate E_CAP_MISSING on old terminal", g and g.get("error") == "E_CAP_MISSING", g)
        g = rs.gate(env_old, "click")
        check("U39 gate E_ENV_STATE on offline for write op", g and g.get("error") == "E_ENV_STATE", g)
        env_ok = dict(rs.get_env("env-im")); env_ok["status"] = "offline"
        check("U40 gate offline + im_open (readonly, spec v2) passes", rs.gate(env_ok, "im_open", spec_id="im_demo", spec_min_version=2) is None)
        g = rs.gate(env_ok, "im_open", spec_id="im_demo", spec_min_version=3)
        check("U41 gate spec_min 3 > 2 -> E_SPEC_STALE have/need", g and g.get("error") == "E_SPEC_STALE" and g.get("have") == 2 and g.get("need") == 3, g)
        st, b = http_json(base, "/api/ext/im/status")
        check("U42 status counters", st == 200 and b["events_distinct"] == 1 and b["peers"] >= 1 and b["facts"] == 2 and b["subscriptions"] == 1, b)
        st, b = http_json(base, "/api/ext/im/streams?env_id=env-im")
        check("U43 streams cursor for env-im/im_demo", st == 200 and any(s["env_id"] == "env-im" and s["spec_id"] == "im_demo" and s["cursor"] == cur for s in b["streams"]), b)
        print("PASS [unit] im_store / invoke / watch / events / V3 / V6 / gate matrix")
    finally:
        srv.shutdown(); srv.server_close()


# ---------------------------------------------------------------------------------------------- mock IM page
MOCK_IM_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>Mock Web IM</title>
<style>
body{margin:0;font-family:system-ui,sans-serif;font-size:13px}
#app{display:flex;height:100vh}
.conv-list{width:300px;height:100vh;overflow-y:auto;position:relative;border-right:1px solid #ddd;flex:none}
.spacer{position:relative;width:100%}
.conv-item{position:absolute;left:0;right:0;height:44px;line-height:44px;padding:0 10px;border-bottom:1px solid #eee;cursor:pointer;display:flex;justify-content:space-between;box-sizing:border-box}
.conv-item.is-pinned{background:#fffbe6}
.conv-name{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.unread{background:#f56c6c;color:#fff;border-radius:8px;padding:0 6px;font-size:11px;margin-left:4px;line-height:18px;height:18px;align-self:center}
.unread[hidden]{display:none}
.last-msg{color:#888;font-size:12px;margin-left:6px;max-width:100px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.thread-box{flex:1;display:flex;flex-direction:column;min-width:0}
.thread-head{height:40px;line-height:40px;padding:0 14px;border-bottom:1px solid #ddd;font-weight:bold}
.bubbles{flex:1;overflow-y:auto;padding:10px}
.msg{max-width:60%;padding:6px 10px;margin:6px 0;border-radius:8px;background:#f1f1f1}
.msg.mine{margin-left:auto;background:#d2f0d2}
.msg-text{white-space:pre-wrap}
#composer{height:60px;border-top:1px solid #ddd;padding:8px;outline:none}
.send-btn{position:absolute;right:10px;bottom:70px}
</style></head><body><div id="app">
<div class="conv-list" id="convList"><div class="spacer" id="spacer"></div></div>
<div class="thread-box"><div class="thread-head" id="threadHead" data-peer="p1">买家1</div>
<div class="bubbles" id="bubbles"></div>
<div id="composer" contenteditable="true">草稿不要发</div>
<button class="send-btn" id="sendBtn">发送</button></div></div>
<script>
const N=500, H=44; const list=document.getElementById('convList'), spacer=document.getElementById('spacer');
spacer.style.height=(N*H)+'px';
const names={}; for(let i=0;i<N;i++){ names['p'+i]= (i===480? '买家四百八十·目标' : ('买家'+i+'（测试）')); }
let cur='p1'; let SENT=0; const msgs={}; const un={};
function seed(p){ if(msgs[p]) return; const base=Math.floor(Date.now()/1000)-3600; msgs[p]=[
  {id:'m-'+p+'-0', text:'你好，在吗？', mine:false, ts:base},
  {id:'m-'+p+'-1', text:'在的，请讲', mine:true, ts:base+60},
  {id:'m-'+p+'-2', text:'我的电话 13812345678，邮箱 x@y.cn', mine:false, ts:base+120},
  {id:'', text:'好的，谢谢', mine:false, ts:base+180},
  {id:'', text:'好的，谢谢', mine:false, ts:base+181},
  {id:'m-'+p+'-5', text:'[图片]', mine:false, ts:base+240, kind:'image'}]; }
function mkBubble(m){ const d=document.createElement('div'); d.className='msg'+(m.mine?' mine':''); if(m.id) d.dataset.id=m.id; d.dataset.ts=String(m.ts); if(m.kind==='image'){ const im=document.createElement('div'); im.className='msg-img'; im.textContent='[图片]'; d.appendChild(im); } else { const t=document.createElement('div'); t.className='msg-text'; t.textContent=m.text; d.appendChild(t); } return d; }
function render(){ const st=list.scrollTop, vh=list.clientHeight||600, first=Math.max(0,Math.floor(st/H)-6), last=Math.min(N, Math.ceil((st+vh)/H)+6);
  for(const el of Array.from(list.querySelectorAll('.conv-item'))){ const i=+el.dataset.idx; if(i<first||i>=last) el.remove(); }
  for(let i=first;i<last;i++){ if(list.querySelector('.conv-item[data-idx="'+i+'"]')) continue; const el=document.createElement('div'); el.className='conv-item'+(i===3?' is-pinned':''); el.dataset.idx=i; el.dataset.peer='p'+i; el.style.top=(i*H)+'px';
    const nm=document.createElement('span'); nm.className='conv-name'; nm.textContent=names['p'+i];
    const ur=document.createElement('span'); ur.className='unread'; ur.hidden=true; if(un['p'+i]) { ur.textContent=String(un['p'+i]); ur.hidden=false; }
    const ls=document.createElement('span'); ls.className='last-msg'; ls.textContent='最近：在吗';
    el.appendChild(nm); el.appendChild(ur); el.appendChild(ls); el.addEventListener('click',()=>openPeer('p'+i)); spacer.appendChild(el); } }
function openPeer(p, twoPhase){ cur=p; const head=document.getElementById('threadHead'); head.dataset.peer=p; head.textContent=names[p]; const box=document.getElementById('bubbles'); box.innerHTML='';
  const draw=()=>{ seed(p); for(const m of msgs[p]) box.appendChild(mkBubble(m)); };
  if(twoPhase===false) draw(); else setTimeout(draw, 150); }
function doSend(){ const c=document.getElementById('composer'); const text=c.textContent.trim(); if(!text) return; SENT++; fetch('/sent',{method:'POST',body:JSON.stringify({text:text})}); document.getElementById('bubbles').appendChild(mkBubble({id:'out-'+SENT,text:text,mine:true,ts:Math.floor(Date.now()/1000)})); c.textContent=''; }
document.getElementById('composer').addEventListener('keydown',e=>{ if(e.key==='Enter'&&!e.shiftKey){ e.preventDefault(); doSend(); } });
document.getElementById('sendBtn').addEventListener('click',doSend);
list.addEventListener('scroll',()=>requestAnimationFrame(render));
window.__mock={ receive(text, mine){ const d=mkBubble({id:'', text:text, mine:!!mine, ts:Math.floor(Date.now()/1000)}); document.getElementById('bubbles').appendChild(d); return Number(d.dataset.ts); },
  unread(p, n){ un[p]=n; const el=list.querySelector('.conv-item[data-peer="'+p+'"] .unread'); if(el){ el.textContent=String(n); el.hidden=false; } return !!el; },
  openPeer, sentCount(){ return SENT; }, current(){ return cur; }, renderList: render, rendered(){ return list.querySelectorAll('.conv-item').length; } };
openPeer('p1', false); render();
</script></body></html>"""


class MockIM(http.server.BaseHTTPRequestHandler):
    sent = []
    html = MOCK_IM_HTML

    def log_message(self, *a):  # quiet
        pass

    def _j(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code); self.send_header("content-type", "application/json; charset=utf-8"); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/im", "/"):
            b = self.html.encode("utf-8")
            self.send_response(200); self.send_header("content-type", "text/html; charset=utf-8"); self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        if p == "/sent-count":
            return self._j({"count": len(self.sent)})
        if p == "/composer":
            return self._j({"ok": True})
        return self._j({"ok": False, "error": "nf"}, 404)

    def do_POST(self):
        p = self.path.split("?")[0]
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n) if n else b""
        if p == "/sent":
            self.sent.append(body.decode("utf-8", "replace"))
            return self._j({"ok": True, "count": len(self.sent)})
        return self._j({"ok": False}, 404)


def start_mock_im():
    MockIM.sent = []
    return _serve(MockIM)


# ---------------------------------------------------------------------------------------------- E2E
def test_e2e_chrome(tmp):
    from playwright.sync_api import sync_playwright

    hub_srv, hub = start_hub(os.path.join(tmp, "e2e"))
    mock_srv, mock = start_mock_im()
    CENTER_DOWN = [False]
    orig_handle_post = im_store.handle_post

    def _gated_handle_post(handler, p, body):
        if CENTER_DOWN[0] and p == "/api/ext/im/events":
            handler._json({"ok": False, "error": "E_CENTER_DOWN", "message": "simulated outage"}, code=503)
            return True
        return orig_handle_post(handler, p, body)
    im_store.handle_post = _gated_handle_post
    ENV_LABEL = "im-e2e"
    prof = os.path.join(tmp, "chrome-prof-im")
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
                ep = ctx.new_page(); ep.goto("chrome-extension://%s/options.html" % ext_id); ep.wait_for_load_state("domcontentloaded"); ep.close()
                sw = None
                for _ in range(60):
                    cands = [s for s in ctx.service_workers if s.url.startswith("chrome-extension://%s/" % ext_id)]
                    if cands:
                        sw = cands[0]; break
                    time.sleep(0.25)
                assert sw is not None, "service worker never appeared"
                sw.evaluate("async (cfg) => { await chrome.storage.local.set(cfg); return true; }", {"dash": hub, "token": "", "envLabel": ENV_LABEL, "envTags": "role:im", "envMode": "background"})
                env = None
                deadline = time.time() + 20
                while time.time() < deadline:
                    envs = http_json(hub, "/api/ext/envs")[1]["envs"]
                    hit = [e for e in envs if e["env_id"] == ENV_LABEL and e["status"] in ("online", "idle")]
                    if hit:
                        env = hit[0]; break
                    time.sleep(0.3)
                assert env is not None, "extension env never registered online"
                env_id = env["env_id"]
                caps = env.get("caps") or {}
                check("E1 env registered with im_* tools + SPEC-003 + im_demo=1", all(t in (caps.get("tools") or []) for t in ("im_map", "im_list", "im_open", "im_read", "im_sync")) and (caps.get("spec_versions") or {}).get("SPEC-003") == 1 and (caps.get("spec_versions") or {}).get("im_demo") == 1, caps)

                def invoke(op, timeout=40, **extra):
                    body = {"op": op, "target": {"env_id": env_id}, "spec_id": "im_demo", "timeout": timeout}
                    body.update(extra)
                    return http_json(hub, "/api/ext/im/invoke", body)

                page = ctx.new_page()
                page.goto(mock + "/im")
                page.wait_for_load_state("load")
                tab_id = sw.evaluate("async (u) => { const ts = await chrome.tabs.query({url: u}); return ts[0].id; }", mock + "/im*")
                check("E2 mock IM tab open + virtualized list rendered (<= 60 items of 500)", page.evaluate("window.__mock.rendered()") <= 60 and page.evaluate("document.querySelectorAll('.conv-item').length") <= 60, page.evaluate("window.__mock.rendered()"))

                def v4_state():
                    return page.evaluate("() => ({active: (document.activeElement && (document.activeElement.id || document.activeElement.tagName)) || null, composer: document.getElementById('composer').textContent, sent: window.__mock.sentCount(), mine: document.querySelectorAll('.msg.mine').length, bubbles: document.querySelectorAll('.msg').length})")
                v4_before = v4_state()
                check("E3 V4 baseline: composer draft present, nothing sent", v4_before["composer"] == "草稿不要发" and v4_before["sent"] == 0, v4_before)

                # ---- V1 im_map ----
                t0 = time.time()
                st, b = invoke("im_map", timeout=15, tab_id=tab_id)
                check("E4 im_map 200 ok readonly, frame found, input contenteditable, spec v1", st == 200 and b.get("ok") is True and b.get("readonly") is True and (b.get("frame") or {}).get("found") is True and (b.get("input") or {}).get("contenteditable") is True and b.get("spec_version") == 1, b)
                hits = b.get("selector_hits") or {}
                check("E4b im_map selector hits > 0 for list/bubble/input", hits.get("list_item", 0) > 0 and hits.get("bubble", 0) > 0 and hits.get("input", 0) == 1, hits)
                check("E4c im_map leaks no message text", "在吗" not in json.dumps(b, ensure_ascii=False) and "13812345678" not in json.dumps(b, ensure_ascii=False), b)
                # ---- V1 im_list search on virtualized list ----
                st, b = invoke("im_list", timeout=40, tab_id=tab_id, search="买家四百八十·目标", limit=50)
                check("E5 im_list search hits #480 after scrolling (pages>5, stopped_by=search)", st == 200 and b.get("ok") is True and b.get("found") is True and b["peers"][0]["peer_key"] == "p480" and b.get("pages", 0) > 5 and b.get("stopped_by") == "search", {k: b.get(k) for k in ("ok", "found", "count", "pages", "scanned", "stopped_by", "error")})
                check("E5b im_list scrolled far (scanned >= 480) and list scrollTop restored", b.get("scanned", 0) >= 480 and page.evaluate("document.getElementById('convList').scrollTop") == 0, (b.get("scanned"), page.evaluate("document.getElementById('convList').scrollTop")))
                st, b = invoke("im_list", timeout=40, tab_id=tab_id, search="不存在的名字xyz")
                check("E5c im_list search miss -> ok found False", st == 200 and b.get("ok") is True and b.get("found") is False and b.get("count") == 0, b)
                # ---- V1 im_open / im_read ----
                page.evaluate("() => { document.getElementById('composer').focus(); }")
                v4_b2 = v4_state()
                st, b = invoke("im_open", timeout=20, tab_id=tab_id, peer_key="p480")
                check("E6 im_open p480 ok, 6 bubbles, focus restored", st == 200 and b.get("ok") is True and b.get("peer_key") == "p480" and b.get("bubble_count") == 6 and b.get("active_restored") and b.get("thread_ready_ms", 99999) < 15000, b)
                check("E6b page really switched to p480 thread (two-phase async render settled)", page.evaluate("window.__mock.current()") == "p480" and page.evaluate("document.querySelectorAll('.msg').length") == 6, (page.evaluate("window.__mock.current()"), page.evaluate("document.querySelectorAll('.msg').length")))
                st, b = invoke("im_read", timeout=20, tab_id=tab_id, peer_key="p480", limit=50)
                msgs = b.get("messages") or []
                ids = [m["message_id"] for m in msgs]
                dup = [m for m in msgs if m["text"] == "好的，谢谢"]
                check("E7 im_read 6 messages, unique ids incl. two no-data-id duplicates (mh- hash fallback)", st == 200 and b.get("ok") is True and b.get("count") == 6 and len(set(ids)) == 6 and len(dup) == 2 and all(m["message_id"].startswith("mh-") for m in dup) and dup[0]["message_id"] != dup[1]["message_id"], (b.get("count"), ids))
                check("E7b im_read from_me exactly 1 (bubble .mine), ts parsed seconds, kind image flagged", sum(1 for m in msgs if m["from_me"]) == 1 and all(isinstance(m["ts"], int) and m["ts"] > 1e9 for m in msgs) and any(m.get("kind") == "image" for m in msgs), msgs)
                check("E7c im_read has no raw_hint field", all("raw_hint" not in m for m in msgs), msgs[:1])
                # ---- V4 read-only after V1 ----
                invoke("im_map", timeout=20, tab_id=tab_id)
                invoke("im_list", timeout=35, tab_id=tab_id, search="买家p11")
                invoke("im_open", timeout=20, tab_id=tab_id, peer_key="p480")
                invoke("im_read", timeout=20, tab_id=tab_id, peer_key="p480")
                v4_after = v4_state()
                check("E8 V4 after im_map/list/open/read: activeElement, composer draft, send count, .mine count unchanged", v4_after == v4_b2, (v4_b2, v4_after))
                check("E8b mock /sent never called", http_json(mock, "/sent-count")[1]["count"] == 0 and len(MockIM.sent) == 0, MockIM.sent)
                # ---- watch subscription ----
                st, b = http_json(hub, "/api/ext/im/watch", {"target": {"env_id": env_id}, "spec_id": "im_demo", "peers": ["p480", "p1"], "kinds": ["msg_in", "unread"]}, origin=ORIG)
                check("E9 im_watch accepted + hint", st == 200 and b.get("ok") and b.get("watch_set"), b)
                deadline = time.time() + 12
                w = None
                while time.time() < deadline:
                    w = sw.evaluate("async () => (await chrome.storage.local.get({imWatch:{}})).imWatch")
                    if w and w.get("im_demo") and (w["im_demo"].get("spec") or {}).get("id") == "im_demo":
                        break
                    time.sleep(0.25)
                check("E10 SW applied watch_set -> storage.imWatch with full spec object + peers filter", bool(w and w.get("im_demo") and w["im_demo"].get("spec", {}).get("id") == "im_demo" and w["im_demo"].get("peers") == ["p480", "p1"] and w["im_demo"].get("kinds") == ["msg_in", "unread"]), w)
                reg = sw.evaluate("async () => (await chrome.scripting.getRegisteredContentScripts({ids:['bp-im-watch']})).length")
                check("E11 content script bp-im-watch registered", reg == 1, reg)
                has_engine = sw.evaluate("async (tid) => { const r = await chrome.scripting.executeScript({target:{tabId:tid}, func:() => !!(window.__yhIM && window.__yhIM.__loaded)}); return (r && r[0] && r[0].result) || false; }", tab_id)
                check("E12 im_engine.js injected (ISOLATED) into already-open matching tab", has_engine is True, has_engine)
                time.sleep(2.5)  # baseline scan (60ms) + poll; thread p480 seeded
                n0 = http_json(hub, "/api/ext/im/events?env_id=%s" % env_id)[1]
                base_total = n0.get("env_total") or 0
                # ---- V2: new bubble -> msg_in within 2s, phone redacted ----
                t_send = time.time()
                ts_new = page.evaluate("() => window.__mock.receive('新消息：有货吗？电话 13900001111')")
                got = None
                while time.time() < t_send + 2.5:
                    ev = http_json(hub, "/api/ext/im/events?env_id=%s&kind=msg_in" % env_id)[1]
                    hit = [e for e in ev.get("events", []) if "有货吗" in (e.get("summary") or "")]
                    if hit:
                        got = hit[0]; break
                    time.sleep(0.1)
                dt = time.time() - t_send
                check("E13 V2 msg_in reached centre <= 2.5s (target 2s)", got is not None and dt <= 2.5, (got, round(dt, 2)))
                check("E13b msg_in redacted (no phone), peer p480, ts == bubble data-ts, summary <= 60", got and "13900001111" not in got["summary"] and got["peer_key"] == "p480" and got["ts"] == ts_new and len(got["summary"]) <= 60 and got["spec_id"] == "im_demo", got)
                # ---- V2: unread bump on p1 -> unread event ----
                page.evaluate("() => { const c = document.querySelector('.conv-list'); c.scrollTop = 0; c.dispatchEvent(new Event('scroll')); window.__mock.renderList(); }")
                time.sleep(1.5)  # let scanWatchOnce poll refresh listSnap with p1 visible at top
                ok_u = page.evaluate("() => window.__mock.unread('p1', 3)")
                got_u = None
                t_u = time.time()
                while time.time() < t_u + 3:
                    ev = http_json(hub, "/api/ext/im/events?env_id=%s&kind=unread" % env_id)[1]
                    hit = [e for e in ev.get("events", []) if e.get("peer_key") == "p1"]
                    if hit:
                        got_u = hit[0]; break
                    time.sleep(0.1)
                check("E14 V2 unread event for p1 (+3)", ok_u and got_u is not None and "+3" in got_u["summary"], (ok_u, got_u))
                # ---- V2: outage + SW kill durability ----
                CENTER_DOWN[0] = True
                t_down = time.time()
                texts = ["断线消息甲", "断线消息乙", "断线消息丙"]
                for tx in texts:
                    page.evaluate("(t) => window.__mock.receive(t)", tx)
                deadline = time.time() + 6
                ob = {}
                while time.time() < deadline:
                    ob = sw.evaluate("async () => (await chrome.storage.local.get({imEventOutbox:{}})).imEventOutbox || {}")
                    if len(ob) >= 3:
                        break
                    time.sleep(0.2)
                check("E15 outage: 3 new events buffered in chrome.storage.local.imEventOutbox", len(ob) >= 3 and sorted(ob.keys()) == sorted(set(ob.keys())), list(ob.keys()))
                time.sleep(1.5)  # let SW attempt flush at least once (503 -> kept)
                fails = sw.evaluate("_imStats.batches_fail")
                next_in = sw.evaluate("_imNextAt - Date.now()")
                check("E16 outage: SW flush attempted and failed (503) -> backoff scheduled, outbox intact", fails >= 1 and next_in > 0 and len(sw.evaluate("async () => Object.keys((await chrome.storage.local.get({imEventOutbox:{}})).imEventOutbox || {})")) >= 3, (fails, next_in))
                # kill SW mid-outage
                old_origin = sw.evaluate("performance.timeOrigin")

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
                check("E17 SW killed (Target.closeTarget)", _sw_target() is None)
                ep2 = ctx.new_page(); ep2.goto("chrome-extension://%s/options.html" % ext_id); ep2.wait_for_load_state("domcontentloaded")
                ob_dead = ep2.evaluate("async () => Object.keys((await chrome.storage.local.get({imEventOutbox:{}})).imEventOutbox || {})")
                check("E18 SW dead: IM outbox persists on disk (>= 3)", len(ob_dead) >= 3, ob_dead)
                ep2.evaluate("async () => { try { await chrome.runtime.sendMessage({type: 'envStatus'}); } catch (e) {} }")
                sw_new = None
                deadline = time.time() + 20
                while time.time() < deadline:
                    for w2 in ctx.service_workers:
                        if w2.url.endswith("/sw.js"):
                            try:
                                if w2.evaluate("performance.timeOrigin") != old_origin:
                                    sw_new = w2; break
                            except Exception:
                                continue
                    if sw_new is not None:
                        break
                    time.sleep(0.3)
                ep2.close()
                assert sw_new is not None, "service worker did not restart after kill"
                time.sleep(3)
                check("E19 SW restarted during outage: boot flush failed but outbox kept", sw_new.evaluate("async () => Object.keys((await chrome.storage.local.get({imEventOutbox:{}})).imEventOutbox || {}).length") >= 3 and sw_new.evaluate("_imStats.batches_fail") >= 1, sw_new.evaluate("_imStats"))
                # hold the outage to a full 60s (SPEC-003 V2), verifying nothing is dropped meanwhile
                while time.time() < t_down + 60:
                    time.sleep(2)
                    n_now = sw_new.evaluate("async () => Object.keys((await chrome.storage.local.get({imEventOutbox:{}})).imEventOutbox || {}).length")
                    assert n_now >= 3, ("outbox dropped during outage", n_now)
                st, b = http_json(hub, "/api/ext/im/events?env_id=%s" % env_id)
                check("E20 outage 60s: centre received none of the 3", st == 200 and (b.get("env_total") or 0) == base_total + 2, (b.get("env_total"), base_total))
                CenterDown = CENTER_DOWN
                CenterDown[0] = False
                t_rec = time.time()
                got3 = None
                while time.time() < t_rec + 75:
                    st, b = http_json(hub, "/api/ext/im/events?env_id=%s" % env_id)
                    sm = [e.get("summary") for e in b.get("events", [])]
                    if all(any(tx[:4] in (s or "") for s in sm) for tx in texts):
                        got3 = b; break
                    time.sleep(1.0)
                dt_rec = time.time() - t_rec
                check("E21 V2 recovery: all 3 outage events auto-replayed (no manual flush) within backoff cap", got3 is not None and dt_rec <= 75, (got3 and got3.get("env_total"), round(dt_rec, 1)))
                check("E21b exactly-once: env_total == env_distinct == base+5, outbox empty, backoff reset", got3 and got3["env_total"] == got3["env_distinct"] == base_total + 5 and sw_new.evaluate("async () => Object.keys((await chrome.storage.local.get({imEventOutbox:{}})).imEventOutbox || {}).length") == 0 and sw_new.evaluate("_imBackMs") == 5000, (got3 and (got3["env_total"], got3["env_distinct"]), base_total))
                sw = sw_new
                # ---- V3: upload v2 -> E_SPEC_STALE -> pull -> caps update -> pass ----
                spec2 = json.loads(json.dumps(SPEC_V1)); spec2["version"] = 2; spec2["min_version"] = 2; spec2["label"] = SPEC_V1["label"] + " v2"
                st, b = http_json(hub, "/api/ext/im/specs", {"spec": spec2}, origin=ORIG)
                check("E22 V3 upload im_demo v2 (min 2)", st == 200 and b["record"]["version"] == 2, b)
                st, b = invoke("im_map", timeout=15, tab_id=tab_id)
                check("E23 V3 terminal still v1 -> 409 E_SPEC_STALE", st == 409 and b.get("error") == "E_SPEC_STALE" and b.get("have") == 1 and b.get("need") == 2, b)
                st, b = http_json(hub, "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": env_id}, "request": {"op": "im_read", "spec_id": "im_demo", "peer_key": "p480"}}, origin=ORIG)
                check("E23b V3 jobs/submit also gated (E_SPEC_STALE, no job)", st == 409 and b.get("error") == "E_SPEC_STALE" and not b.get("job_id"), b)
                pr = sw.evaluate("async () => await _imPullRemoteSpecs()")
                check("E24 SW pulled remote specs (sha256 self-check passed, count>=1)", pr and pr.get("ok") is True and pr.get("count", 0) >= 1, pr)
                v_sw = sw.evaluate("async () => (await _imSpecs(true)).find(s => s.id === 'im_demo').version")
                v_store = sw.evaluate("async () => (await chrome.storage.local.get({imSpecVersions:{}})).imSpecVersions")
                check("E25 SW spec cache now im_demo v2 (remote overrides builtin) + imSpecVersions written", v_sw == 2 and (v_store or {}).get("im_demo") == 2, (v_sw, v_store))
                deadline = time.time() + 12
                caps_now = None
                while time.time() < deadline:
                    caps_now = (http_json(hub, "/api/ext/envs/%s" % env_id)[1].get("env") or {}).get("caps") or {}
                    if (caps_now.get("spec_versions") or {}).get("im_demo") == 2:
                        break
                    time.sleep(0.3)
                check("E26 terminal re-registered with spec_versions.im_demo=2 (runtime_agent storage.onChanged -> register)", (caps_now.get("spec_versions") or {}).get("im_demo") == 2, caps_now.get("spec_versions"))
                st, b = invoke("im_map", timeout=15, tab_id=tab_id)
                check("E27 V3 after pull: im_map 200 with spec_version 2", st == 200 and b.get("ok") is True and b.get("spec_version") == 2, b)
                # ---- V6 + im_sync ----
                evs = http_json(hub, "/api/ext/im/events?env_id=%s" % env_id)[1]
                src_ev = (evs.get("events") or [{}])[0].get("event_id")
                st, b = http_json(hub, "/api/ext/im/facts", {"env_id": env_id, "peer_key": "p480", "kind": "quoted_price", "value": "¥128/件", "source_event_id": src_ev}, origin=ORIG)
                check("E28 V6 fact for p480", st == 200 and b.get("ok"), b)
                ctxB = http_json(hub, "/api/ext/im/context?env_id=%s&peer_key=p1" % env_id)[1]
                check("E29 V6 context p1 does not contain p480 price", "128" not in json.dumps(ctxB, ensure_ascii=False) and ctxB.get("conversation_id") == "im:%s:p1" % env_id, ctxB)
                st, b = invoke("im_sync", timeout=20, limit=500)
                check("E30 im_sync 200: events + cursor == env_max_cursor, count >= 5, no body text", st == 200 and b.get("ok") is True and b.get("count", 0) >= 5 and b.get("cursor") == evs.get("env_max_cursor") and "草稿" not in json.dumps(b, ensure_ascii=False), {k: b.get(k) for k in ("ok", "count", "cursor", "has_more", "env_total", "env_distinct")})
                cursor_stored = sw.evaluate("async () => (await chrome.storage.local.get({imSyncCursor:0})).imSyncCursor")
                check("E30b im_sync stored cursor", cursor_stored == evs.get("env_max_cursor"), (cursor_stored, evs.get("env_max_cursor")))
                # ---- V4 final ----
                v4_end = v4_state()
                check("E31 V4 after watch/outage/V3/sync: still read-only on the page", v4_end["composer"] == v4_before["composer"] and v4_end["sent"] == 0 and v4_end["mine"] == v4_before["mine"] and len(MockIM.sent) == 0, (v4_before, v4_end))
                # ---- Hub page live (through HTTP) ----
                import hub_studio
                html = hub_studio.render_hub_html()
                check("E32 hub page has read-only IM summary table", 'id="im-body"' in html and "IM 事件流" in html, len(html))
                print("PASS [E2E] V1 map/list/open/read · V4 read-only · V2 watch<=2s + 60s outage + SW kill exactly-once · V3 spec gate · V6 isolation · im_sync")
            finally:
                CENTER_DOWN[0] = False
                im_store.handle_post = orig_handle_post
                try:
                    ctx.close()
                except Exception:
                    pass
    finally:
        hub_srv.shutdown(); hub_srv.server_close()
        mock_srv.shutdown(); mock_srv.server_close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="v036_im_")
    t0 = time.time()
    ok = True
    try:
        test_unit(os.path.join(tmp, "unit"))
    except AssertionError as e:
        ok = False
        print("UNIT FAILED:", e)
    if ok and not a.no_browser:
        try:
            test_e2e_chrome(os.path.join(tmp, "e2e"))
        except AssertionError as e:
            ok = False
            print("E2E FAILED:", e)
        except Exception as e:  # noqa: BLE001
            ok = False
            import traceback
            traceback.print_exc()
            print("E2E ERROR:", e)
    if ok:
        print("ALL v0.36.0 IM TESTS PASS%s (%.1fs)" % ("" if not a.no_browser else " (unit only)", time.time() - t0))
    if not a.keep:
        shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
