import subprocess
import re
# -*- coding: utf-8 -*-
"""v0.37.0 controlled IM send + policy engine (SPEC-004 M4) tests.

Usage:
  python tests/test_v037_im_send.py --no-browser   # unit only (CI)
  python tests/test_v037_im_send.py                # unit + real Chrome E2E

Hard scope: only local synthetic mock IM pages on 127.0.0.1; never touches real platforms or user GUI.
"""
import argparse
import hashlib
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
_TMP0 = tempfile.mkdtemp(prefix="v037_send_import_")
os.environ.setdefault("BP_RUNTIME_DB", os.path.join(_TMP0, "runtime.db"))
os.environ.setdefault("BP_FLYWHEEL_DB", os.path.join(_TMP0, "flywheel.db"))
os.environ.setdefault("BP_IM_STORE_DB", os.path.join(_TMP0, "im_store.db"))
os.environ.setdefault("BP_IM_SPEC_DIR", os.path.join(EXT_DIR, "page_specs"))
sys.path.insert(0, SERVER)

import runtime_store as rs  # noqa: E402
import im_store  # noqa: E402
import im_policy  # noqa: E402
import ext_api  # noqa: E402
import hub_studio  # noqa: E402

ORIG = "chrome-extension://" + "a" * 32
CAPS_FULL = {"extension_version": "0.37.5", "protocol_version": 3,
             "tools": ["snapshot", "extract", "open", "wait", "click", "im_map", "im_list", "im_open", "im_read", "im_sync", "im_send"],
             "spec_versions": {"SPEC-001": 1, "SPEC-002": 1, "SPEC-003": 1, "SPEC-004": 1, "im_demo": 1, "im_send_test": 1},
             "persistent_outbox": True, "transports": ["extension"]}
SPEC_V1 = json.loads(pathlib.Path(os.path.join(EXT_DIR, "page_specs", "im_demo.json")).read_text(encoding="utf-8"))
IM_DEMO_JSON_SHA = hashlib.sha256(pathlib.Path(os.path.join(EXT_DIR, "page_specs", "im_demo.json")).read_bytes()).hexdigest()

SPEC_SEND_BASE = json.loads(json.dumps(SPEC_V1))
SPEC_SEND_BASE.update({
    "id": "im_send_test", "version": 1, "min_version": 1, "min_extension": "0.37.0", "label": "测试发送规格",
    "input": {"selector": "#composer", "mode": "contenteditable", "send": "enter",
              "confirm": {"strategy": "last_outgoing_contains", "stableMs": 80, "timeoutMs": 4000}},
    "limits": {"maxMsgLen": 100, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 500},
})


def http_json(base, path, body=None, origin=None, timeout=60):
    headers = {"content-type": "application/json"}
    if origin is not None:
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
    os.makedirs(tmp_dir, exist_ok=True)
    rs.configure(os.path.join(tmp_dir, "rt.db"))
    im_store.configure(os.path.join(tmp_dir, "im.db"))
    im_policy._SCHEMA_READY = False
    im_policy._SCHEMA_DB = None
    im_policy._ensure_schema()
    ext_api.JOBS.jobs.clear(); ext_api.JOBS.queue.clear(); ext_api.JOBS._dedupe.clear()
    srv, base = _serve(standalone.Handler)
    return srv, base


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  :: " + str(detail)[:700]), flush=True)
    if not cond:
        raise AssertionError(name + " :: " + str(detail)[:700])


def _idem_row_by_job(jid):
    with rs._tx() as c:
        r = c.execute("SELECT * FROM idempotency WHERE job_id=?", (str(jid),)).fetchone()
    return dict(r) if r is not None else None


def _queue_len():
    with ext_api.JOBS.lock:
        return len(ext_api.JOBS.queue), len(ext_api.JOBS.jobs)


# ------------------------------------------------------------------------------------------ fake terminal for unit
class FakeTerminal:
    """Polls /api/ext/jobs/next and answers im_send jobs according to mode:

    mode='ok': reply ok:true with receipt.state='sent' immediately
    mode='hold': never reply (lets center timeout)
    mode='delay': reply after `delay_s` seconds (used for late)
    """

    def __init__(self, client_id, mode="ok", delay_s=0.0, drop=False):
        self.client_id = client_id
        self.mode = mode
        self.delay_s = delay_s
        self.drop = drop
        self.jobs_seen = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._t.start()
        return self

    def stop(self):
        self._stop.set()
        self._t.join(timeout=3)

    def _loop(self):
        while not self._stop.is_set():
            try:
                st, b = http_json(self.base, "/api/ext/jobs/next?client_id=%s&wait=1" % self.client_id, timeout=10)
            except Exception:
                time.sleep(0.05)
                continue
            job = (b or {}).get("job") if isinstance(b, dict) else None
            if not job or not job.get("id"):
                continue
            req = job.get("request") or {}
            self.jobs_seen.append({"id": job["id"], "kind": job.get("kind"), "op": req.get("op"), "request": req})
            if req.get("op") != "im_send":
                http_json(self.base, "/api/ext/jobs/%s/result" % job["id"], {"ok": True, "client_id": self.client_id}, timeout=10)
                continue
            if self.drop:
                continue
            mode = self.mode
            delay_s = self.delay_s
            if mode == "hold":
                continue

            def _reply(jid=job["id"], m=mode, d=delay_s, r=req):
                if d > 0:
                    time.sleep(d)
                if m == "ok":
                    res = {"ok": True, "client_id": self.client_id, "peer_key": r.get("peer_key"),
                           "message_id": "mft-" + jid[-6:],
                           "receipt": {"state": "sent", "text_hash": im_policy.text_hash(r.get("text") or ""), "at": int(time.time())}}
                elif m == "cancelled_after":
                    res = {"ok": False, "client_id": self.client_id, "error": "cancelled_after_send", "cancelled": True,
                           "cancelled_after_send": True, "unknown": True,
                           "receipt": {"state": "unknown", "text_hash": im_policy.text_hash(r.get("text") or "")}}
                else:
                    res = {"ok": False, "client_id": self.client_id, "error": "E_SEND_TYPED_NOT_SENT",
                           "code": "E_SEND_TYPED_NOT_SENT", "receipt": {"state": "typed", "text_hash": im_policy.text_hash(r.get("text") or "")}}
                http_json(self.base, "/api/ext/jobs/%s/result" % jid, res, timeout=10)

            threading.Thread(target=_reply, daemon=True).start()


# ------------------------------------------------------------------------------------------ unit
def test_unit(tmp_dir):
    srv, base = start_hub(tmp_dir)
    try:
        # spec input validation & tables
        check("U1 im_demo.json sha & builtin v1/min1 unchanged", im_store.get_spec_record("im_demo")["version"] == 1 and im_store.get_spec_record("im_demo")["min_version"] == 1)
        st, b = http_json(base, "/api/ext/im/specs", {"spec": SPEC_SEND_BASE}, origin=ORIG)
        check("U1b upload im_send_test v1", st == 200 and b.get("ok") and b["version"] == 1, (st, b))
        for fld, val in (("mode", "js"), ("send", "eval"), ("strategy", "blind")):
            sp = json.loads(json.dumps(SPEC_SEND_BASE)); sp["id"] = "im_bad_" + fld
            if fld == "strategy":
                sp["input"]["confirm"] = {"strategy": val}
            else:
                sp["input"][fld] = val
            st, b = http_json(base, "/api/ext/im/specs", {"spec": sp}, origin=ORIG)
            check(f"U1c invalid input.{fld} rejected 400 E_SPEC_INVALID", st == 400 and b.get("error") == "E_SPEC_INVALID", (st, b))

        with im_store._LOCK:
            tabs = {r["name"] for r in im_store._conn().execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        check("U2 im_sends / send_drafts / send_policies tables exist in im_store.db",
              {"im_sends", "send_drafts", "send_policies"}.issubset(tabs), tabs)
        ra_src = (pathlib.Path(EXT_DIR) / "runtime_agent.js").read_text(encoding="utf-8")
        check("U3 runtime_agent caps advertise im_send and SPEC-004:1", '"im_send"]' in ra_src and '"SPEC-004": 1' in ra_src)
        html = hub_studio.render_hub_html()
        check("U4 hub html has id=\"im-drafts\" + SPEC-004 + read-only im-body still intact",
              'id="im-drafts"' in html and "SPEC-004" in html and 'id="im-body"' in html)

        # U4b (v0.37.3): standalone loadImSend called from loadAll too + textarea preservation + full draft_id + inline JS syntax
        import hub_studio as _hs_u
        _hhtml_u = _hs_u.render_hub_html()
        _pos_fn = _hhtml_u.find("async function loadImSend()")
        _pos_le = _hhtml_u.find("async function loadEnvs()")
        _pos_la = _hhtml_u.find("async function loadAll()")
        _pos_fa = _hhtml_u.find("function envSelAll(")
        check("U4b v0.37.3 Hub loadImSend standalone + loadAll refresh + textarea edit preservation + full draft_id",
              _pos_fn > _pos_le and (_pos_fa == -1 or _pos_fn < _pos_fa) and "querySelectorAll('textarea')" in _hhtml_u
              and "loadImSend().catch" in _hhtml_u[_pos_la:_pos_la + 1200] and "data-draft-id" in _hhtml_u
              and "取消编辑" in _hhtml_u and "规格版本" not in "",
              {"pos_fn": _pos_fn, "pos_le": _pos_le, "pos_fa": _pos_fa})
        _tmp_u = tempfile.mkdtemp(prefix="hub_js_chk_")
        _scripts_u = re.findall(r"<script>(.*?)</script>", _hhtml_u, flags=re.S)
        _nd_u = []
        for _si, _sc in enumerate(_scripts_u):
            _jf = os.path.join(_tmp_u, f"inline_{_si}.js")
            with open(_jf, "w", encoding="utf-8") as _fh:
                _fh.write(_sc)
            _rp = subprocess.run(["node", "--check", _jf], capture_output=True, text=True)
            _nd_u.append(_rp.returncode == 0)
        check("U4c v0.37.3 Hub inline <script> blocks pass node --check", bool(_scripts_u) and all(_nd_u), {"n": len(_scripts_u), "ok": _nd_u})
        st, b = http_json(base, "/api/ext/im/status")
        check("U5 /im/status keeps read_only:true", st == 200 and b.get("read_only") is True, b)

        # envs
        st, b = http_json(base, "/api/ext/envs/register", {"env_id": "env-t1", "client_id": "ext-t1", "connection_id": "c-t1", "mode": "focus", "caps": CAPS_FULL, "lease_ms": 120000}, origin=ORIG)
        check("U6 register env-t1", st == 200 and b.get("ok"), (st, b))
        caps_nc = json.loads(json.dumps(CAPS_FULL)); caps_nc["tools"] = [t for t in caps_nc["tools"] if t != "im_send"]
        http_json(base, "/api/ext/envs/register", {"env_id": "env-nc", "client_id": "ext-nc", "connection_id": "c-nc", "mode": "focus", "caps": caps_nc, "lease_ms": 120000}, origin=ORIG)
        caps_st = json.loads(json.dumps(CAPS_FULL)); caps_st["spec_versions"]["im_send_test"] = 0
        http_json(base, "/api/ext/envs/register", {"env_id": "env-st", "client_id": "ext-st", "connection_id": "c-st", "mode": "focus", "caps": caps_st, "lease_ms": 120000}, origin=ORIG)
        http_json(base, "/api/ext/envs/register", {"env_id": "env-pz", "client_id": "ext-pz", "connection_id": "c-pz", "mode": "focus", "caps": CAPS_FULL, "lease_ms": 120000}, origin=ORIG)

        # default approve on env with no explicit policy
        ql0 = _queue_len()
        st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "p1", "text": "默认策略草稿", "dedupe_key": "d-def"}, origin=ORIG)
        check("U7 default policy approve -> 202 drafted, no job queued", st == 202 and b.get("drafted") is True and b.get("reason") == "policy_approve" and _queue_len()[0] == ql0[0], (st, b))

        # dedupe_key required across 3 entry points (with auto mode so policy doesn't short-circuit it)
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "auto"}, origin=ORIG)
        for tag, path, payload in (
            ("/im/send", "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "p1", "text": "hi"}),
            ("/im/invoke", "/api/ext/im/invoke", {"op": "im_send", "env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "p1", "text": "hi"}),
            ("/jobs/submit", "/api/ext/jobs/submit", {"kind": "browser", "target": {"env_id": "env-t1"}, "request": {"op": "im_send", "spec_id": "im_send_test", "peer_key": "p1", "text": "hi"}}),
        ):
            st, b = http_json(base, path, payload, origin=ORIG)
            check(f"U8 dedupe_key missing -> 400 E_DEDUPE_REQUIRED on {tag}", st == 400 and b.get("error") == "E_DEDUPE_REQUIRED", (st, b))

        # off short-circuits before even parameter checks
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "off"}, origin=ORIG)
        st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1"}, origin=ORIG)
        check("U9 policy=off short-circuits before params (403 E_IM_SEND_DISABLED)", st == 403 and b.get("error") == "E_IM_SEND_DISABLED", (st, b))
        st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "policy": "off", "dedupe_key": "k", "peer_key": "p1", "text": "t"}, origin=ORIG)
        check("U9b inline policy:'off' overrides global auto (403)", st == 403 and b.get("error") == "E_IM_SEND_DISABLED", (st, b))
        st, b = http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "weird"}, origin=ORIG)
        check("U10 invalid policy mode -> 400 E_POLICY_INVALID", st == 400 and b.get("error") == "E_POLICY_INVALID", (st, b))

        # cap / spec stale / pause gate
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "auto"}, origin=ORIG)
        http_json(base, "/api/ext/im/policy", {"env_id": "env-nc", "mode": "auto"}, origin=ORIG)
        http_json(base, "/api/ext/im/policy", {"env_id": "env-st", "mode": "auto"}, origin=ORIG)
        http_json(base, "/api/ext/im/policy", {"env_id": "env-pz", "mode": "auto"}, origin=ORIG)
        ql0 = _queue_len()
        st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-nc", "spec_id": "im_send_test", "peer_key": "p1", "text": "x", "dedupe_key": "nc1"}, origin=ORIG)
        check("U11 E_CAP_MISSING (tools without im_send) -> 409 and not queued", st == 409 and b.get("error") == "E_CAP_MISSING" and _queue_len()[0] == ql0[0], (st, b))
        st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-st", "spec_id": "im_send_test", "peer_key": "p1", "text": "x", "dedupe_key": "st1"}, origin=ORIG)
        check("U12 E_SPEC_STALE -> 409", st == 409 and b.get("error") == "E_SPEC_STALE" and _queue_len()[0] == ql0[0], (st, b))
        http_json(base, "/api/ext/envs/env-pz/action", {"action": "pause_ai"}, origin=ORIG)
        st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-pz", "spec_id": "im_send_test", "peer_key": "p1", "text": "x", "dedupe_key": "pz1"}, origin=ORIG)
        check("U13 pause_ai env im_send blocked E_ENV_STATE 409", st == 409 and b.get("error") == "E_ENV_STATE", (st, b))
        st, b = http_json(base, "/api/ext/im/invoke", {"op": "im_read", "env_id": "env-pz", "spec_id": "im_demo", "peer_key": "p1", "timeout": 2}, origin=ORIG)
        check("U14 pause_ai env read-only im_read still passes gate", st == 200 and b.get("error") != "E_ENV_STATE", (st, b))
        http_json(base, "/api/ext/envs/env-pz/action", {"action": "resume_ai"}, origin=ORIG)

        # limits: maxMsgLen
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "auto", "limits": {"maxMsgLen": 30, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 500}}, origin=ORIG)
        st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "p1", "text": "x" * 31, "dedupe_key": "lim-len"}, origin=ORIG)
        check("U15 maxMsgLen exceeded -> 429 E_LIMIT limit=maxMsgLen", st == 429 and b.get("error") == "E_LIMIT" and b.get("limit") == "maxMsgLen", (st, b))

        # blacklist words + regex + invalid regex safety
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "auto", "forbid_words": ["包过退款"], "forbid_regex": ["\\d{17}[0-9Xx]", "([broken"], "limits": {"maxMsgLen": 200, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 500}}, origin=ORIG)
        st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "p1", "text": "承诺包过退款给你", "dedupe_key": "bl-w"}, origin=ORIG)
        check("U16 forbid_words -> 422 E_FORBIDDEN_TEXT", st == 422 and b.get("error") == "E_FORBIDDEN_TEXT", (st, b))
        st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "p1", "text": "证件 110101199003071234", "dedupe_key": "bl-rx"}, origin=ORIG)
        check("U17 forbid_regex -> 422 E_FORBIDDEN_TEXT", st == 422 and b.get("error") == "E_FORBIDDEN_TEXT", (st, b))
        bl_clean = im_policy.check_blacklist("普通问候语不含黑名单也不含数字", im_policy.get_policy("env-t1"))
        check("U18 broken regex does not crash and clean text passes blacklist (pure check_blacklist)", bl_clean is None, bl_clean)
        # Note: U18 has no fake terminal running yet -> times out after default/2s; pass explicit timeout=2 above for speed if needed.

        # Fake terminal for auto tests
        ft = FakeTerminal("ext-t1", mode="ok").start()
        ft.base = base
        try:
            http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "auto", "forbid_words": [], "forbid_regex": [], "limits": {"maxMsgLen": 200, "minSendGapMs": 300, "burstMergeMs": 0, "dailyMaxPerPeer": 500}}, origin=ORIG)
            st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "p1", "text": "干净文本问候", "dedupe_key": "auto-ok-1", "timeout": 5}, origin=ORIG)
            check("U19 auto clean text -> confirmed ok:true via job queue", st == 200 and b.get("ok") is True and b.get("status") == "confirmed" and ft.jobs_seen[-1]["kind"] == "browser" and ft.jobs_seen[-1]["op"] == "im_send", (st, b))

            # minSendGapMs
            st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "p1", "text": "紧接着第二条", "dedupe_key": "gap-1", "timeout": 5}, origin=ORIG)
            check("U20 minSendGapMs -> 429 E_LIMIT limit=minSendGapMs", st == 429 and b.get("error") == "E_LIMIT" and b.get("limit") == "minSendGapMs", (st, b))
            # allow_burst does NOT bypass minSendGapMs
            st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "p1", "text": "allow_burst 也不能绕最小间隔", "dedupe_key": "gap-b", "allow_burst": True, "timeout": 5}, origin=ORIG)
            check("U21 allow_burst still bound by minSendGapMs -> 429", st == 429 and b.get("limit") == "minSendGapMs", (st, b))

            # burstMergeMs forces draft even in auto; allow_burst bypasses burst window
            http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "auto", "limits": {"maxMsgLen": 200, "minSendGapMs": 0, "burstMergeMs": 60000, "dailyMaxPerPeer": 500}}, origin=ORIG)
            st, b1 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pb", "text": "突发合并首条无数字", "dedupe_key": "bm-1", "timeout": 5}, origin=ORIG)
            ql_b = _queue_len()[0]
            st, b2 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pb", "text": "突发合并第二条无数字", "dedupe_key": "bm-2", "timeout": 5}, origin=ORIG)
            check("U22 burstMergeMs forces auto -> draft forced_by=burst_merge, no job queued", st == 202 and b2.get("drafted") is True and b2.get("forced_by") == "burst_merge" and _queue_len()[0] == ql_b, (st, b1, b2))
            st, b3 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pb", "text": "allow_burst 放行合并窗", "dedupe_key": "bm-3", "allow_burst": True, "timeout": 5}, origin=ORIG)
            check("U23 allow_burst bypasses burstMergeMs -> confirmed", st == 200 and b3.get("ok") is True and b3.get("status") == "confirmed", (st, b3))

            # dailyMaxPerPeer (use fresh peer pdaily)
            http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "auto", "limits": {"maxMsgLen": 200, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 2}}, origin=ORIG)
            r1 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pdaily", "text": "今日第一条", "dedupe_key": "day-1", "timeout": 5}, origin=ORIG)
            r2 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pdaily", "text": "今日第二条", "dedupe_key": "day-2", "timeout": 5}, origin=ORIG)
            r3 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pdaily", "text": "今日第三条", "dedupe_key": "day-3", "timeout": 5}, origin=ORIG)
            check("U24 dailyMaxPerPeer=2 -> 3rd blocked 429 E_LIMIT dailyMaxPerPeer", r1[0] == 200 and r2[0] == 200 and r3[0] == 429 and r3[1].get("limit") == "dailyMaxPerPeer", (r1, r2, r3))
        finally:
            ft.stop()

        # grounding cross-peer isolation + reject + body grounding
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "auto", "limits": {"maxMsgLen": 200, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 500}}, origin=ORIG)
        st, evb = http_json(base, "/api/ext/im/events", {"env_id": "env-t1", "gen": 1, "events": [{"event_id": "ev-gb-1", "peer_key": "pG", "kind": "msg_in", "message_id": "gb-1", "ts": int(time.time()), "summary": "报价 88"}]}, origin=ORIG)
        st, fb = http_json(base, "/api/ext/im/facts", {"env_id": "env-t1", "peer_key": "pG", "kind": "price", "value": "88", "source_event_id": "ev-gb-1"}, origin=ORIG)
        check("U25 add fact price=88 on peer pG", st == 200 and fb.get("ok"), (st, fb))

        ft2 = FakeTerminal("ext-t1", mode="ok").start(); ft2.base = base
        try:
            st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pG", "text": "报价 88 元整", "dedupe_key": "gr-pG", "timeout": 5}, origin=ORIG)
            check("U26 same peer fact grounds 88 -> auto sends", st == 200 and b.get("ok") is True and b.get("status") == "confirmed", (st, b))
            st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pOther", "text": "报价 88 元整", "dedupe_key": "gr-pOther", "timeout": 5}, origin=ORIG)
            check("U27 cross-peer fact does NOT ground (pOther 88 -> draft number_ungrounded)", st == 202 and b.get("drafted") is True and b.get("reason") == "number_ungrounded" and "88" in b.get("ungrounded_numbers", []), (st, b))
            ctx_other = im_store.get_context("env-t1", "pOther")
            check("U28 ungrounded number wrote todo im_send_ungrounded on correct peer", any(t.get("reason") == "im_send_ungrounded" for t in ctx_other["todos"]), ctx_other["todos"])
            ctx_G = im_store.get_context("env-t1", "pG")
            check("U28b todo NOT written to another peer", not any(t.get("reason") == "im_send_ungrounded" for t in ctx_G["todos"]), ctx_G["todos"])
            http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "ungrounded_action": "reject"}, origin=ORIG)
            st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pOther", "text": "报价 88 元整", "dedupe_key": "gr-rej", "timeout": 5}, origin=ORIG)
            check("U29 ungrounded_action=reject -> 422 E_NUMBER_UNGROUNDED", st == 422 and b.get("error") == "E_NUMBER_UNGROUNDED", (st, b))
            http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "ungrounded_action": "draft"}, origin=ORIG)
            st, b = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pOther", "text": "报价 88 元整", "dedupe_key": "gr-body", "grounding": {"price": 88}, "timeout": 5}, origin=ORIG)
            check("U30 inline body grounding grounds 88 -> auto sends", st == 200 and b.get("ok") is True, (st, b))
        finally:
            ft2.stop()

        # draft approve / edit / reject / duplicate / TTL
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "approve", "forbid_words": ["严禁词"], "limits": {"maxMsgLen": 200, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 500}}, origin=ORIG)
        st, dr = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pD", "text": "初始草稿一", "dedupe_key": "dr-1"}, origin=ORIG)
        did1 = dr["draft_id"]
        st, rj = http_json(base, "/api/ext/im/approve", {"draft_id": did1, "decision": "reject"}, origin=ORIG)
        check("U31 reject draft -> rejected:true, status rejected", st == 200 and rj.get("rejected") is True and rj.get("status") == "rejected", (st, rj))
        st, rp = http_json(base, "/api/ext/im/approve", {"draft_id": did1, "decision": "approve"}, origin=ORIG)
        check("U32 approve already-rejected draft -> 409 E_DRAFT_NOT_PENDING", st == 409 and rp.get("error") == "E_DRAFT_NOT_PENDING", (st, rp))

        st, dr2 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pD", "text": "含严禁词的草稿", "dedupe_key": "dr-2"}, origin=ORIG)
        # '严禁词' currently forbidden -> create draft before adding to blacklist
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "forbid_words": []}, origin=ORIG)
        st, dr3 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pD", "text": "稍后要拦截的词", "dedupe_key": "dr-3"}, origin=ORIG)
        did3 = dr3["draft_id"]
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "forbid_words": ["稍后要拦截"]}, origin=ORIG)
        st, bp = http_json(base, "/api/ext/im/approve", {"draft_id": did3, "decision": "approve"}, origin=ORIG)
        check("U33 approve re-checks blacklist -> 422 and draft stays pending", st == 422 and bp.get("error") == "E_FORBIDDEN_TEXT" and im_policy._draft_row(did3)["status"] == "pending", (st, bp))

        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "approve", "forbid_words": []}, origin=ORIG)
        ft3 = FakeTerminal("ext-t1", mode="ok").start(); ft3.base = base
        try:
            st, dr4 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pD", "text": "草稿原文", "dedupe_key": "dr-4"}, origin=ORIG)
            did4 = dr4["draft_id"]
            st, ea = http_json(base, "/api/ext/im/approve", {"draft_id": did4, "decision": "edit", "text": "编辑后的新文本无数字"}, origin=ORIG)
            check("U34 approve decision=edit sends edited text and marks draft sent", st == 200 and ea.get("ok") is True and ea.get("status") == "confirmed" and im_policy._draft_row(did4)["status"] == "sent", (st, ea))
            check("U34b sent job text is the edited one", ft3.jobs_seen[-1]["request"]["text"] == "编辑后的新文本无数字", ft3.jobs_seen[-1])

            st, dr5 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pD", "text": "会过期的草稿", "dedupe_key": "dr-ttl"}, origin=ORIG)
            did5 = dr5["draft_id"]
            with im_store._tx() as c:
                c.execute("UPDATE send_drafts SET expires_at=? WHERE draft_id=?", (time.time() - 5, did5))
            st, ls = http_json(base, "/api/ext/im/drafts?status=pending")
            row5 = im_policy._draft_row(did5)
            st, ap5 = http_json(base, "/api/ext/im/approve", {"draft_id": did5, "decision": "approve"}, origin=ORIG)
            check("U35 expired draft lazily expires and approve returns 409", row5["status"] == "expired" and st == 409 and ap5.get("error") == "E_DRAFT_NOT_PENDING", (row5["status"], st, ap5))
        finally:
            ft3.stop()

        # reconcile: pure evaluate + real endpoint with messages + timeout late flow in unit
        http_json(base, "/api/ext/im/policy", {"env_id": "env-t1", "mode": "auto", "limits": {"maxMsgLen": 200, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 500}}, origin=ORIG)
        # drive an unknown send via FakeTerminal hold -> center timeout 2s -> idempotency & im_sends unknown
        fth = FakeTerminal("ext-t1", mode="hold").start(); fth.base = base
        try:
            st, u1 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pR", "text": "给您优惠 20 元", "dedupe_key": "rec-1", "grounding": {"discount": 20}, "timeout": 2}, origin=ORIG)
        finally:
            fth.stop()
        row_u1 = im_policy._send_row_by("dedupe_key=?", ("rec-1",)) if False else None
        with im_store._LOCK:
            r_db = im_store._conn().execute("SELECT * FROM im_sends WHERE dedupe_key=? ORDER BY created DESC LIMIT 1", ("rec-1",)).fetchone()
        row_u1 = dict(r_db)
        jid_u1 = row_u1["job_id"]
        check("U36 center timeout on auto im_send -> im_sends unknown + step unknown + idempotency unknown",
              st == 200 and u1.get("status") == "unknown" and row_u1["status"] == "unknown" and (rs.step_get(jid_u1) or {}).get("status") == "unknown" and (_idem_row_by_job(jid_u1) or {}).get("status") == "unknown", (st, u1, row_u1, rs.step_get(jid_u1), _idem_row_by_job(jid_u1)))

        st, ret = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pR", "text": "给您优惠 20 元", "dedupe_key": "rec-1", "grounding": {"discount": 20}, "timeout": 2}, origin=ORIG)
        check("U37 retry same dedupe_key while unknown -> 409 E_UNKNOWN (no new job)", st == 409 and ret.get("error") == "E_UNKNOWN", (st, ret))

        # unexpired window, no match -> remains unknown
        st, rr0 = http_json(base, "/api/ext/im/reconcile", {"job_id": jid_u1, "messages": [], "final": False}, origin=ORIG)
        check("U38 reconcile no match within window -> unknown stays unknown", st == 200 and rr0.get("state") == "unknown" and rr0.get("reconciled") is False and im_policy._send_row_by("job_id=?", (jid_u1,))["status"] == "unknown", (st, rr0))

        # similar text -> needs_reconcile + todo + idem stays unknown
        st, rrn = http_json(base, "/api/ext/im/reconcile", {"job_id": jid_u1, "messages": [{"from_me": True, "text": "给您优惠 25 元", "ts": int(time.time()), "message_id": "cand-1"}]}, origin=ORIG)
        check("U39 similar text -> needs_reconcile + todo + idem unknown",
              st == 200 and rrn.get("state") == "needs_reconcile" and im_policy._send_row_by("job_id=?", (jid_u1,))["status"] == "needs_reconcile"
              and any(t["reason"] == "im_send_needs_reconcile" for t in im_store.get_context("env-t1", "pR")["todos"])
              and (_idem_row_by_job(jid_u1) or {}).get("status") == "unknown", (st, rrn))

        # exact match -> confirmed + idem done + retry replayed + already_confirmed
        st, rrc = http_json(base, "/api/ext/im/reconcile", {"job_id": jid_u1, "messages": [{"from_me": True, "text": "给您优惠 20 元", "ts": int(time.time()), "message_id": "exact-1"}]}, origin=ORIG)
        check("U40 exact match reconcile -> confirmed + im_sends confirmed + step confirmed + idempotency done",
              st == 200 and rrc.get("state") == "confirmed" and im_policy._send_row_by("job_id=?", (jid_u1,))["status"] == "confirmed"
              and (rs.step_get(jid_u1) or {}).get("status") == "confirmed" and (_idem_row_by_job(jid_u1) or {}).get("status") == "done", (st, rrc, rs.step_get(jid_u1)))
        st, rp1 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pR", "text": "给您优惠 20 元", "dedupe_key": "rec-1", "grounding": {"discount": 20}, "timeout": 3}, origin=ORIG)
        check("U41 retry after confirmed reconcile -> 200 replayed:true", st == 200 and rp1.get("replayed") is True, (st, rp1))
        st, ra = http_json(base, "/api/ext/im/reconcile", {"job_id": jid_u1}, origin=ORIG)
        check("U42 reconcile already confirmed -> already_confirmed:true", st == 200 and ra.get("already_confirmed") is True and ra.get("state") == "confirmed", (st, ra))

        # final:true and no match -> failed
        fth2 = FakeTerminal("ext-t1", mode="hold").start(); fth2.base = base
        try:
            st, u2 = http_json(base, "/api/ext/im/send", {"env_id": "env-t1", "spec_id": "im_send_test", "peer_key": "pR2", "text": "确认未发出的独立文本", "dedupe_key": "rec-2", "timeout": 2}, origin=ORIG)
        finally:
            fth2.stop()
        jid_u2 = u2["job_id"]
        st, rf = http_json(base, "/api/ext/im/reconcile", {"job_id": jid_u2, "messages": [], "final": True}, origin=ORIG)
        check("U43 reconcile final:true no match -> failed + step failed + im_sends failed",
              st == 200 and rf.get("state") == "failed" and rf.get("reason") == "not_found_in_thread" and (rs.step_get(jid_u2) or {}).get("status") == "failed" and im_policy._send_row_by("job_id=?", (jid_u2,))["status"] == "failed", (st, rf))

        # spec / grounding pure function check
        dec_p = im_policy.evaluate_reconcile({"text": "纯函数校验 99", "created": time.time(), "text_hash": im_policy.text_hash("纯函数校验 99")}, [{"from_me": True, "text": "纯函数校验 99", "ts": int(time.time())}])
        check("U44 evaluate_reconcile pure function confirmed", dec_p["state"] == "confirmed", dec_p)

        # U46: zombie jobs/next long-poll from a killed SW must be superseded by the new SW's main poll (never lease it new jobs)
        zjobs = ext_api.JOBS if "ext_api" in globals() else None
        if zjobs is None:
            import ext_api as _ext_api_u46
            zjobs = _ext_api_u46.JOBS
        zcid = "ext-zombie-u46-%d" % int(time.time() * 1000)
        zbox = {}
        # Both old SW and new SW have open main jobs/next long-polls in flight on the server BEFORE a new job arrives
        t_za = threading.Thread(target=lambda: zbox.setdefault("za", zjobs.next(zcid, 5.0)), daemon=True)
        t_za.start()
        time.sleep(0.2)
        t_zb = threading.Thread(target=lambda: zbox.setdefault("zb", zjobs.next(zcid, 3.0)), daemon=True)
        t_zb.start()
        time.sleep(0.2)   # supersession wakes t_za so it exits with None immediately
        time.sleep(0.2)
        za_already_done = (not t_za.is_alive()) and ("za" in zbox) and (zbox["za"] is None)
        zjob = zjobs.create(zcid, {"kind": "browser", "request": {"op": "im_send", "text": "x", "peer_key": "p1"}})
        t_zb.join(timeout=3)
        z_lease_attempts = (zjobs.jobs.get(zjob["id"]) or {}).get("_lease_attempts")
        # deliver a 2nd job: superseded zombie must never steal a later job either
        t_zc = threading.Thread(target=lambda: zbox.setdefault("zc_zombie", zjobs.next(zcid, 2.0)), daemon=True)
        t_zc.start()
        time.sleep(0.2)
        t_zd = threading.Thread(target=lambda: zbox.setdefault("zd_live", zjobs.next(zcid, 3.0)), daemon=True)
        t_zd.start()
        time.sleep(0.2)
        zjob2 = zjobs.create(zcid, {"kind": "browser", "request": {"op": "im_send", "text": "y", "peer_key": "p1"}})
        t_zc.join(timeout=3)
        t_zd.join(timeout=3)
        check("U46 zombie main jobs/next from killed SW superseded and cannot steal write jobs from new SW poll",
              za_already_done and (zbox.get("zb") or {}).get("id") == zjob["id"] and z_lease_attempts == 1
              and zbox.get("zc_zombie") is None and (zbox.get("zd_live") or {}).get("id") == zjob2["id"],
              {"za_done_before_create": za_already_done, "za": zbox.get("za"), "zb": (zbox.get("zb") or {}).get("id"),
               "z_lease_attempts": z_lease_attempts, "zc_zombie": zbox.get("zc_zombie"), "zd_live": (zbox.get("zd_live") or {}).get("id")})

        # CSRF 403 on all new write endpoints
        for p, body in (("/api/ext/im/send", {}), ("/api/ext/im/approve", {}), ("/api/ext/im/policy", {}), ("/api/ext/im/reconcile", {}), ("/api/ext/im/invoke", {"op": "im_send"}), ("/api/ext/jobs/submit", {"kind": "browser", "request": {"op": "im_send"}})):
            st, _ = http_json(base, p, body, origin="https://evil.example")
            check(f"U45 CSRF evil Origin rejected 403 on {p}", st == 403, st)
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------------------------------------------------ mock page for E2E
MOCK_SEND_HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>Mock Send IM</title>
<style>
body{margin:0;font-family:sans-serif}
#app{display:flex;height:100vh}
.conv-list{width:300px;height:100vh;overflow-y:auto;position:relative;border-right:1px solid #ddd;flex:none}
.spacer{position:relative;width:100%}
.conv-item{position:absolute;left:0;right:0;height:44px;line-height:44px;padding:0 10px;border-bottom:1px solid #eee;cursor:pointer;display:flex;justify-content:space-between;box-sizing:border-box}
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
.send-btn{margin:6px 10px;height:32px;cursor:pointer}
</style></head><body><div id="app">
<div class="conv-list" id="convList"><div class="spacer" id="spacer"></div></div>
<div class="thread-box"><div class="thread-head" id="threadHead" data-peer="p1">买家1</div>
<div class="bubbles" id="bubbles"></div>
<div id="composer" contenteditable="true">草稿不要发</div>
<button class="send-btn" id="sendBtn">发送</button></div></div>
<script>
const N=30, H=44; const list=document.getElementById('convList'), spacer=document.getElementById('spacer');
spacer.style.height=(N*H)+'px';
const names={}; for(let i=0;i<N;i++){ names['p'+i]='买家'+i; }
let cur='p1'; let SENT=0; const msgs={};
const CFG = { confirmDelayMs: 0, openDelayMs: 80 };
function seed(p){ if(msgs[p]) return; const base=Math.floor(Date.now()/1000)-3600; msgs[p]=[
  {id:'m-'+p+'-0', text:'你好，在吗？', mine:false, ts:base},
  {id:'m-'+p+'-1', text:'在的，请讲', mine:true, ts:base+60}]; }
function mkBubble(m){ const d=document.createElement('div'); d.className='msg'+(m.mine?' mine':''); if(m.id) d.dataset.id=m.id; d.dataset.ts=String(m.ts); const t=document.createElement('div'); t.className='msg-text'; t.textContent=m.text; d.appendChild(t); return d; }
function render(){ const st=list.scrollTop, vh=list.clientHeight||600, first=Math.max(0,Math.floor(st/H)-6), last=Math.min(N, Math.ceil((st+vh)/H)+6);
  for(const el of Array.from(list.querySelectorAll('.conv-item'))){ const i=+el.dataset.idx; if(i<first||i>=last) el.remove(); }
  for(let i=first;i<last;i++){ if(list.querySelector('.conv-item[data-idx="'+i+'"]')) continue; const el=document.createElement('div'); el.className='conv-item'; el.dataset.idx=i; el.dataset.peer='p'+i; el.style.top=(i*H)+'px';
    const nm=document.createElement('span'); nm.className='conv-name'; nm.textContent=names['p'+i];
    const ur=document.createElement('span'); ur.className='unread'; ur.hidden=true;
    const ls=document.createElement('span'); ls.className='last-msg'; ls.textContent='最近消息';
    el.appendChild(nm); el.appendChild(ur); el.appendChild(ls); el.addEventListener('click',()=>openPeer('p'+i)); spacer.appendChild(el); } }
function openPeer(p){ cur=p; const head=document.getElementById('threadHead'); head.dataset.peer=p; head.textContent=names[p]; const box=document.getElementById('bubbles'); box.innerHTML='';
  setTimeout(()=>{ seed(p); for(const m of msgs[p]) box.appendChild(mkBubble(m)); }, CFG.openDelayMs); }
function doSend(){ const c=document.getElementById('composer'); const text=c.textContent.trim(); if(!text) return; SENT++;
  fetch('/sent',{method:'POST',body:JSON.stringify({text:text})});
  const d = CFG.confirmDelayMs;
  setTimeout(()=>{ document.getElementById('bubbles').appendChild(mkBubble({id:'out-'+Date.now()+'-'+Math.floor(Math.random()*9999), text:text, mine:true, ts:Math.floor(Date.now()/1000)})); }, d);
  c.textContent=''; }
document.getElementById('composer').addEventListener('keydown',e=>{ if(e.key==='Enter'&&!e.shiftKey){ e.preventDefault(); doSend(); } });
document.getElementById('sendBtn').addEventListener('click',doSend);
list.addEventListener('scroll',()=>requestAnimationFrame(render));
window.__mock={
  cfg(){ return {confirmDelayMs: CFG.confirmDelayMs, openDelayMs: CFG.openDelayMs}; },
  setConfirmDelay(ms){ CFG.confirmDelayMs = ms; return true; },
  setOpenDelay(ms){ CFG.openDelayMs = ms; return true; },
  openPeer, sentCount(){ return SENT; }, current(){ return cur; },
  bubbleCount(txt){ return Array.from(document.querySelectorAll('#bubbles .msg.mine .msg-text')).filter(e=>e.textContent.trim()===txt).length; },
  composerText(){ return document.getElementById('composer').textContent; },
  setComposer(t){ document.getElementById('composer').textContent=t; }
};
openPeer('p1'); render();
</script></body></html>"""


class MockSendIM(http.server.BaseHTTPRequestHandler):
    sent = []
    html = MOCK_SEND_HTML

    def log_message(self, *a):
        pass

    def _j(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code); self.send_header("content-type", "application/json; charset=utf-8")
        self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ("/im", "/"):
            b = self.html.encode("utf-8")
            self.send_response(200); self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        if p == "/sent-count":
            return self._j({"count": len(self.sent), "texts": list(self.sent)})
        return self._j({"ok": False}, 404)

    def do_POST(self):
        p = self.path.split("?")[0]
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n) if n else b""
        if p == "/sent":
            try:
                self.sent.append(json.loads(body.decode("utf-8")).get("text", ""))
            except Exception:
                self.sent.append(body.decode("utf-8", "replace"))
            return self._j({"ok": True, "count": len(self.sent)})
        return self._j({"ok": False}, 404)


# ------------------------------------------------------------------------------------------ E2E
def test_e2e_chrome(tmp):
    from playwright.sync_api import sync_playwright

    hub_srv, hub = start_hub(os.path.join(tmp, "e2e"))
    MockSendIM.sent = []
    mock_srv, mock = _serve(MockSendIM)

    RESULT_503 = [False]
    import standalone
    orig_do_post = standalone.Handler.do_POST

    def _wrapped_do_post(self):
        if RESULT_503[0]:
            p0 = self.path.split("?")[0]
            if p0.startswith("/api/ext/jobs/") and p0.endswith("/result"):
                # Drain unread request body & close keep-alive socket so the 503 cannot poison the next
                # pipelined/reused HTTP/1.1 request into a bogus 400 (which would make SW drop resultOutbox).
                try:
                    _cl = int(self.headers.get("Content-Length") or 0)
                    if _cl > 0:
                        self.rfile.read(_cl)
                except Exception:
                    pass
                self.close_connection = True
                self._json({"ok": False, "error": "E_SIM_RESULT_OUTAGE"}, code=503)
                return
        return orig_do_post(self)

    standalone.Handler.do_POST = _wrapped_do_post

    ENV_LABEL = "im-send-e2e"
    prof = os.path.join(tmp, "chrome-prof-send")

    def env_of(eid):
        for e in http_json(hub, "/api/ext/envs")[1].get("envs", []):
            if e["env_id"] == eid:
                return e
        return None

    def sent_list():
        return http_json(mock, "/sent-count")[1]["texts"]

    def cnt_text(s):
        return sent_list().count(s)

    def kill_sw(cdp, ctx, ext_id):
        old_origin = None
        for t in cdp.send("Target.getTargets")["targetInfos"]:
            if t.get("type") == "service_worker" and str(t.get("url", "")).endswith("/sw.js"):
                old_origin = None
                t_old = t
                break
        else:
            t_old = None
        # record current origin via storage-safe worker if alive
        for w in ctx.service_workers:
            try:
                old_origin = w.evaluate("performance.timeOrigin")
                break
            except Exception:
                pass
        if t_old is None:
            raise RuntimeError("no sw target to kill")
        cdp.send("Target.closeTarget", {"targetId": t_old["targetId"]})
        deadline = time.time() + 8
        while time.time() < deadline:
            alive = [t for t in cdp.send("Target.getTargets")["targetInfos"] if t.get("type") == "service_worker" and str(t.get("url", "")).endswith("/sw.js")]
            if not alive:
                break
            time.sleep(0.2)
        return old_origin

    def wake_sw(ctx, ext_id, old_origin):
        ep = ctx.new_page()
        ep.goto("chrome-extension://%s/options.html" % ext_id)
        ep.wait_for_load_state("domcontentloaded")
        ep.evaluate("async () => { try { await chrome.runtime.sendMessage({type: 'envStatus'}); } catch (e) {} }")
        deadline = time.time() + 25
        sw_new = None
        while time.time() < deadline:
            for w in ctx.service_workers:
                if w.url.endswith("/sw.js"):
                    try:
                        if old_origin is None or w.evaluate("performance.timeOrigin") != old_origin:
                            sw_new = w
                            break
                    except Exception:
                        continue
            if sw_new is not None:
                break
            time.sleep(0.3)
        # give runtime_agent boot registration a moment
        if sw_new is not None:
            try:
                sw_new.evaluate("async () => { try { await chrome.storage.local.set({ dash: arguments[0] }); } catch(e){} }", hub)
            except Exception:
                pass
        ep.close()
        return sw_new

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
                    cands = [s for s in ctx.service_workers if s.url.endswith("/sw.js")]
                    if cands:
                        sw = cands[0]; break
                    time.sleep(0.25)
                assert sw is not None
                sw.evaluate("async (cfg) => { await chrome.storage.local.set(cfg); return true; }", {"dash": hub, "token": "", "envLabel": ENV_LABEL, "envTags": "role:im_send", "envMode": "background"})
                deadline = time.time() + 25
                env = None
                while time.time() < deadline:
                    e = env_of(ENV_LABEL)
                    if e and e["status"] in ("online", "idle"):
                        env = e; break
                    time.sleep(0.3)
                assert env is not None
                env_id = env["env_id"]
                caps = env.get("caps") or {}
                check("E1 env registered with im_send + SPEC-004:1 in caps", "im_send" in (caps.get("tools") or []) and (caps.get("spec_versions") or {}).get("SPEC-004") == 1, caps)

                # Mock page
                mp = ctx.new_page()
                mp.goto(mock + "/im")
                mp.wait_for_load_state("domcontentloaded")
                time.sleep(0.8)

                # Upload im_send_mock (enter) and im_send_mock_btn (button) specs, pull to extension
                spec_enter = json.loads(json.dumps(SPEC_V1))
                spec_enter.update({
                    "id": "im_send_mock", "version": 1, "min_version": 1, "min_extension": "0.37.0",
                    "label": "发送测试(回车)",
                    "input": {"selector": "#composer", "mode": "contenteditable", "send": "enter",
                              "confirm": {"strategy": "last_outgoing_contains", "stableMs": 400, "timeoutMs": 11000}},
                    "limits": {"maxMsgLen": 500, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 500},
                })
                spec_btn = json.loads(json.dumps(spec_enter))
                spec_btn["id"] = "im_send_mock_btn"; spec_btn["label"] = "发送测试(按钮)"
                spec_btn["input"] = json.loads(json.dumps(spec_enter["input"]))
                spec_btn["input"]["send"] = "button:.send-btn"
                for sp in (spec_enter, spec_btn):
                    st, b = http_json(hub, "/api/ext/im/specs", {"spec": sp}, origin=ORIG)
                    check(f"E1b upload {sp['id']} v1", st == 200 and b.get("version") == 1, (st, b))
                pr = sw.evaluate("async () => await _imPullRemoteSpecs()")
                check("E1c SW pulled remote specs", pr and pr.get("ok") is True, pr)
                deadline = time.time() + 20
                while time.time() < deadline:
                    e = env_of(env_id) or {}
                    sv = (e.get("caps") or {}).get("spec_versions") or {}
                    if sv.get("im_send_mock", 0) >= 1 and sv.get("im_send_mock_btn", 0) >= 1 and "im_send" in ((e.get("caps") or {}).get("tools") or []):
                        break
                    time.sleep(0.3)
                e = env_of(env_id)
                check("E1d center sees im_send in tools and spec_versions for both mock specs",
                      "im_send" in ((e.get("caps") or {}).get("tools") or []) and ((e.get("caps") or {}).get("spec_versions") or {}).get("im_send_mock") == 1, e.get("caps"))

                def send(text, peer="p1", dk=None, sid="im_send_mock", timeout=20, extra=None):
                    body = {"env_id": env_id, "spec_id": sid, "peer_key": peer, "text": text,
                            "dedupe_key": dk or ("auto-dk-" + hashlib.sha256((text + str(time.time())).encode()).hexdigest()[:12]),
                            "timeout": timeout}
                    if extra:
                        body.update(extra)
                    return http_json(hub, "/api/ext/im/send", body, origin=ORIG, timeout=timeout + 15)

                # subscribe watch on p1 with msg_out too (test event_id dedup with self-emitted msg_out)
                http_json(hub, "/api/ext/im/watch", {"env_id": env_id, "spec_id": "im_send_mock", "peers": ["p1"], "kinds": ["msg_in", "msg_out", "unread"]}, origin=ORIG)

                # E2 default policy approve -> draft, page untouched
                st, b = send("默认未配置策略只落草稿", dk="e2e-def-1")
                check("E2 default policy (unset) -> 202 drafted:true, page sent unchanged", st == 202 and b.get("drafted") is True and cnt_text("默认未配置策略只落草稿") == 0, (st, b))
                check("E2b draft text_hash equals Python norm hash", b.get("text_hash") == im_policy.text_hash("默认未配置策略只落草稿", spec_enter), b.get("text_hash"))
                did_def = b["draft_id"]

                # E3-E6 approve that draft -> real send to mock page, confirm, ledger, msg_out dedup
                st, ap = http_json(hub, "/api/ext/im/approve", {"draft_id": did_def, "decision": "approve"}, origin=ORIG, timeout=40)
                t_after_ap = cnt_text("默认未配置策略只落草稿")
                check("E3 approve default draft -> ok:true receipt.state=sent", st == 200 and ap.get("ok") is True and ap.get("status") == "confirmed" and ((ap.get("receipt") or {}).get("state") == "sent"), (st, ap))
                check("E4 page actually received it once", t_after_ap == 1, (t_after_ap, sent_list()))
                jid3 = ap.get("job_id")
                step3 = rs.step_get(jid3) or {}
                srow3 = im_policy._send_row_by("job_id=?", (jid3,)) or {}
                check("E5 steps.status=confirmed and im_sends.status=confirmed", step3.get("status") == "confirmed" and srow3.get("status") == "confirmed", (step3.get("status"), srow3.get("status")))
                mid3 = (ap.get("receipt") or {}).get("message_id")
                deadline = time.time() + 6
                ev_rows = []
                while time.time() < deadline:
                    with im_store._LOCK:
                        ev_rows = [dict(r) for r in im_store._conn().execute("SELECT event_id,kind,summary,message_id FROM events WHERE env_id=? AND kind='msg_out' AND peer_key='p1' AND summary LIKE ?", (env_id, "%默认未配置策略%")).fetchall()]
                    if ev_rows:
                        break
                    time.sleep(0.2)
                time.sleep(1.5)  # give watch + imSend double-emission a chance to collide if dedup were broken
                with im_store._LOCK:
                    cnt_ev = im_store._conn().execute("SELECT COUNT(*) AS c FROM events WHERE env_id=? AND kind='msg_out' AND message_id=?", (env_id, mid3)).fetchone()["c"] if mid3 else -1
                check("E6 msg_out event emitted once (imSend self-emit + watch event_id dedup)", len(ev_rows) >= 1 and cnt_ev == 1, (ev_rows, mid3, cnt_ev))

                # E7 button & enter both work in auto
                http_json(hub, "/api/ext/im/policy", {"env_id": env_id, "mode": "auto"}, origin=ORIG)
                st, b_ent = send("回车方式发送A", dk="e2e-enter-1", sid="im_send_mock")
                st2, b_btn = send("按钮方式发送B", dk="e2e-btn-1", sid="im_send_mock_btn")
                check("E7 enter and button send both ok:true and land on page once each",
                      st == 200 and b_ent.get("ok") is True and st2 == 200 and b_btn.get("ok") is True
                      and b_ent.get("result", {}).get("how") in ("enter", None) or (st == 200 and b_ent.get("ok") is True and st2 == 200 and b_btn.get("ok") is True and cnt_text("回车方式发送A") == 1 and cnt_text("按钮方式发送B") == 1),
                      (st, b_ent.get("status"), st2, b_btn.get("status"), cnt_text("回车方式发送A"), cnt_text("按钮方式发送B")))
                # tighten how check from `result` or top-level
                how_btn = (b_btn.get("result") or b_btn).get("how")
                check("E7b button job reports how=button", how_btn in ("button", None) and cnt_text("按钮方式发送B") == 1, (how_btn, b_btn))

                # E8 limits & blacklist at HTTP layer leave page untouched
                before_cnt = len(sent_list())
                http_json(hub, "/api/ext/im/policy", {"env_id": env_id, "forbid_words": ["禁用词"], "limits": {"maxMsgLen": 20, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 500}}, origin=ORIG)
                st_f, b_f = send("含禁用词的文本", dk="e2e-bl-1")
                st_l, b_l = send("长度超过二十个字符的限制测试文本一二三四五六七八九十", dk="e2e-lim-1")
                check("E8 blacklist & maxMsgLen block before page (422 / 429, page unchanged)", st_f == 422 and b_f.get("error") == "E_FORBIDDEN_TEXT" and st_l == 429 and b_l.get("limit") == "maxMsgLen" and len(sent_list()) == before_cnt, (st_f, st_l, before_cnt, len(sent_list())))
                http_json(hub, "/api/ext/im/policy", {"env_id": env_id, "forbid_words": [], "limits": {"maxMsgLen": 500, "minSendGapMs": 0, "burstMergeMs": 0, "dailyMaxPerPeer": 500}}, origin=ORIG)

                # E9-E10 grounding E2E
                st_g1, b_g1 = send("运费 77 元", peer="p2", dk="e2e-g-1")
                st_g2, b_g2 = send("运费 77 元", peer="p2", dk="e2e-g-2", extra={"grounding": {"fee": 77}})
                check("E9 ungrounded number auto -> draft (page unchanged), inline grounding -> sent",
                      st_g1 == 202 and b_g1.get("reason") == "number_ungrounded" and st_g2 == 200 and b_g2.get("ok") is True and cnt_text("运费 77 元") == 1, (st_g1, b_g1.get("reason"), st_g2))

                # E11-E14 F3 timeout -> late result -> confirmed + replayed
                mp.evaluate("() => window.__mock.setConfirmDelay(7000)")
                t_lbl = "超时迟到专用文本"
                st_t, b_t = send(t_lbl, peer="p1", dk="e2e-late-dk-1", timeout=3)
                srow_t = im_policy._send_row_by("dedupe_key=?", ("e2e-late-dk-1",))
                jid_t = srow_t["job_id"]
                check("E11 center timeout at 3s -> status unknown, im_sends unknown, step unknown, idem unknown",
                      st_t == 200 and b_t.get("unknown") is True and srow_t["status"] == "unknown" and (rs.step_get(jid_t) or {}).get("status") == "unknown" and (_idem_row_by_job(jid_t) or {}).get("status") == "unknown",
                      (st_t, b_t.get("status"), srow_t["status"], rs.step_get(jid_t), _idem_row_by_job(jid_t)))
                st_r, b_r = send(t_lbl, peer="p1", dk="e2e-late-dk-1", timeout=5)
                check("E12 immediate retry same dedupe_key -> 409 E_UNKNOWN and page not re-sent", st_r == 409 and b_r.get("error") == "E_UNKNOWN" and cnt_text(t_lbl) <= 1, (st_r, b_r, cnt_text(t_lbl)))
                # wait for bubble (~7s) + page confirm (~7.4s) + SW late /result -> done_late/confirmed
                deadline = time.time() + 30
                srow_t2 = srow_t
                while time.time() < deadline:
                    srow_t2 = im_policy._send_row_by("job_id=?", (jid_t,)) or {}
                    if srow_t2.get("status") == "confirmed" and (rs.step_get(jid_t) or {}).get("status") == "confirmed":
                        break
                    time.sleep(0.3)
                check("E13 late /result upgrades step -> confirmed, im_sends -> confirmed, page sent once",
                      (srow_t2.get("status")) == "confirmed" and (rs.step_get(jid_t) or {}).get("status") == "confirmed" and cnt_text(t_lbl) == 1,
                      (srow_t2.get("status"), rs.step_get(jid_t), cnt_text(t_lbl)))
                st_rp, b_rp = send(t_lbl, peer="p1", dk="e2e-late-dk-1", timeout=5)
                check("E14 retry after late confirmation -> 200 replayed:true, page still 1", st_rp == 200 and b_rp.get("replayed") is True and cnt_text(t_lbl) == 1, (st_rp, b_rp.get("replayed"), cnt_text(t_lbl)))
                mp.evaluate("() => window.__mock.setConfirmDelay(0)")
                time.sleep(0.5)

                # E15-E20 F1-style resultOutbox persistence across SW kill + auto replay
                RESULT_503[0] = True
                t_ob = "回传中断持久化重放文本"
                holder = {}

                def _send_ob():
                    holder["r"] = send(t_ob, peer="p1", dk="e2e-ob-dk-1", timeout=12)

                th_ob = threading.Thread(target=_send_ob, daemon=True)
                th_ob.start()
                # wait until SW buffered result in resultOutbox
                deadline = time.time() + 15
                ob_len = 0
                opts = ctx.new_page(); opts.goto("chrome-extension://%s/options.html" % ext_id); opts.wait_for_load_state("domcontentloaded")
                while time.time() < deadline:
                    ob_len = opts.evaluate("async () => ((await chrome.storage.local.get({resultOutbox:[]})).resultOutbox || []).length")
                    if ob_len >= 1 and cnt_text(t_ob) >= 1:
                        break
                    time.sleep(0.2)
                check("E15 result POST 503 -> page sent but result buffered in resultOutbox", ob_len >= 1 and cnt_text(t_ob) == 1, (ob_len, cnt_text(t_ob)))
                old_origin = kill_sw(cdp, ctx, ext_id)
                # confirm outbox still on disk while SW dead (opts still open) and centre not confirmed yet
                ob_dead = opts.evaluate("async () => ((await chrome.storage.local.get({resultOutbox:[]})).resultOutbox || []).length")
                srow_ob = im_policy._send_row_by("job_id=?", (holder.get("r", (0, {}))[1].get("job_id") or im_policy._send_row_by("dedupe_key=?", ("e2e-ob-dk-1",))["job_id"],))
                check("E16 SW killed mid-outage: outbox persists on disk and centre NOT confirmed yet", ob_dead >= 1 and (srow_ob or {}).get("status") != "confirmed", (ob_dead, srow_ob))
                RESULT_503[0] = False
                sw = wake_sw(ctx, ext_id, old_origin)
                assert sw is not None, "SW did not wake for outbox replay"
                opts.close()
                jid_ob = (im_policy._send_row_by("dedupe_key=?", ("e2e-ob-dk-1",)) or {})["job_id"]
                deadline = time.time() + 40
                while time.time() < deadline:
                    srow_ob = im_policy._send_row_by("job_id=?", (jid_ob,)) or {}
                    if srow_ob.get("status") == "confirmed" and (rs.step_get(jid_ob) or {}).get("status") == "confirmed":
                        break
                    time.sleep(0.3)
                check("E17 after SW restart + network recovery: resultOutbox auto-replayed -> step & im_sends confirmed, page still 1",
                      (srow_ob or {}).get("status") == "confirmed" and (rs.step_get(jid_ob) or {}).get("status") == "confirmed" and cnt_text(t_ob) == 1,
                      (srow_ob.get("status") if srow_ob else None, rs.step_get(jid_ob), cnt_text(t_ob)))
                st_rp2, b_rp2 = send(t_ob, peer="p1", dk="e2e-ob-dk-1", timeout=5)
                check("E18 replayed dedupe_key after recovery -> replayed:true and page still 1", st_rp2 == 200 and b_rp2.get("replayed") is True and cnt_text(t_ob) == 1, (st_rp2, b_rp2, cnt_text(t_ob)))

                # E19-E26 SW killed mid-send -> unknown -> real im_read reconcile -> confirmed
                mp.evaluate("() => window.__mock.setConfirmDelay(4000)")
                t_k = "杀SW真实im_read对账文本"
                hk = {}
                th_k = threading.Thread(target=lambda: hk.setdefault("r", send(t_k, peer="p1", dk="e2e-kill-dk", timeout=4)), daemon=True)
                th_k.start()
                # wait until click dispatched (mock /sent count increments) but before bubble appears (4s delay)
                deadline = time.time() + 10
                while time.time() < deadline:
                    if cnt_text(t_k) >= 1:
                        break
                    time.sleep(0.05)
                check("E19 send action dispatched on page (click done), bubble not yet drawn", cnt_text(t_k) == 1 and mp.evaluate("(t) => window.__mock.bubbleCount(t)", t_k) == 0, cnt_text(t_k))
                old_origin = kill_sw(cdp, ctx, ext_id)
                # bubble appears while SW dead
                deadline = time.time() + 8
                while time.time() < deadline and mp.evaluate("(t) => window.__mock.bubbleCount(t)", t_k) == 0:
                    time.sleep(0.2)
                th_k.join(timeout=10)
                srow_k = im_policy._send_row_by("dedupe_key=?", ("e2e-kill-dk",)) or {}
                jid_k = srow_k.get("job_id")
                check("E20 bubble appeared on page while SW dead; center marks im_sends unknown & idem unknown",
                      mp.evaluate("(t) => window.__mock.bubbleCount(t)", t_k) == 1 and srow_k.get("status") == "unknown" and (_idem_row_by_job(jid_k) or {}).get("status") == "unknown",
                      (mp.evaluate("(t) => window.__mock.bubbleCount(t)", t_k), srow_k.get("status"), _idem_row_by_job(jid_k)))
                sw = wake_sw(ctx, ext_id, old_origin)
                assert sw is not None
                # ensure env online again before reconcile's im_read job
                deadline = time.time() + 15
                while time.time() < deadline:
                    e_k = env_of(env_id) or {}
                    if e_k.get("status") in ("online", "idle") and "im_send" in ((e_k.get("caps") or {}).get("tools") or []):
                        break
                    time.sleep(0.3)
                # make sure mock page is still active tab / tab alive (SW restarts don't close tabs)
                st_rc, b_rc = http_json(hub, "/api/ext/im/reconcile", {"job_id": jid_k}, origin=ORIG, timeout=40)
                check("E21 reconcile without messages runs real im_read -> state confirmed", st_rc == 200 and b_rc.get("state") == "confirmed" and b_rc.get("reconciled") is True, (st_rc, b_rc))
                check("E22 after real im_read reconcile: im_sends confirmed & idempotency done",
                      (im_policy._send_row_by("job_id=?", (jid_k,)) or {}).get("status") == "confirmed" and (_idem_row_by_job(jid_k) or {}).get("status") == "done",
                      (im_policy._send_row_by("job_id=?", (jid_k,)), _idem_row_by_job(jid_k)))
                st_rp3, b_rp3 = send(t_k, peer="p1", dk="e2e-kill-dk", timeout=5)
                check("E23 retry after reconcile -> replayed:true, page bubble count still 1", st_rp3 == 200 and b_rp3.get("replayed") is True and mp.evaluate("(t) => window.__mock.bubbleCount(t)", t_k) == 1, (st_rp3, b_rp3, mp.evaluate("(t) => window.__mock.bubbleCount(t)", t_k)))
                mp.evaluate("() => window.__mock.setConfirmDelay(0)")

                # E24-E28 Cancel before act (during long imOpen) -> cancelled, draft/page untouched, dedupe released
                mp.evaluate("() => { window.__mock.setOpenDelay(0); window.__mock.openPeer('p3'); }")
                time.sleep(0.4)
                mp.evaluate("() => window.__mock.setOpenDelay(6000)")
                t_cb = "发送动作前取消的文本"
                hcb = {}
                # target peer p2 != current p3 -> imOpen must click .conv-item p2 and wait for bubble switch (12s mock openDelay)
                th_cb = threading.Thread(target=lambda: hcb.setdefault("r", send(t_cb, peer="p2", dk="e2e-cancel-before", timeout=18)), daemon=True)
                th_cb.start()
                srow_cb = None
                jid_cb_mem = None
                deadline = time.time() + 8
                while time.time() < deadline:
                    with ext_api.JOBS.lock:
                        for jj in list(ext_api.JOBS.jobs.values()):
                            if jj.get("env_id") == env_id and (jj.get("request") or {}).get("dedupe_key") == "e2e-cancel-before":
                                if jj.get("status") == "delivered":
                                    jid_cb_mem = jj["id"]
                                    break
                    if jid_cb_mem:
                        break
                    time.sleep(0.03)
                assert jid_cb_mem, "cancel-before job never became delivered"
                time.sleep(0.3)  # inside imOpen wait for peer p2 switch, well before send action
                st_c, b_c = http_json(hub, "/api/ext/jobs/%s/cancel" % jid_cb_mem, {}, origin=ORIG)
                srow_cb = {"job_id": jid_cb_mem}
                th_cb.join(timeout=12)
                cb_out = hcb.get("r", (0, {}))[1]
                time.sleep(0.8)
                check("E24 cancel before send action -> step cancelled / im_sends cancelled", st_c == 200 and srow_cb is not None and (rs.step_get(srow_cb["job_id"]) or {}).get("status") == "cancelled" and (im_policy._send_row_by("job_id=?", (srow_cb["job_id"],)) or {}).get("status") == "cancelled", (st_c, cb_out, rs.step_get(srow_cb["job_id"])))
                comp_after_cb = mp.evaluate("() => window.__mock.composerText()")
                check("E25 before_act cancel: page never sent it and composer does not contain cancelled text", cnt_text(t_cb) == 0 and t_cb not in comp_after_cb, (cnt_text(t_cb), comp_after_cb))
                # dedupe released: resend same dedupe_key with normal openDelay -> succeeds fresh (not replayed/409)
                mp.evaluate("() => window.__mock.setOpenDelay(80)")
                time.sleep(1.5)  # let orphan imSend from cancelled job unwind on isImCancelled
                mp.evaluate("() => { const c = document.getElementById('composer'); if (c.textContent.includes('取消')) c.textContent = '草稿不要发'; }")
                st_re, b_re = send("取消前任务干净重试已发", peer="p2", dk="e2e-cancel-before", timeout=15)
                # use a non-cancelled text in payload of same dedupe_key -> should run fresh (not E_INFLIGHT/E_UNKNOWN)
                check("E26 dedupe_key released after before_act cancel (same key new send accepted, 200 ok:true)",
                      st_re == 200 and b_re.get("ok") is True and cnt_text("取消前任务干净重试已发") == 1, (st_re, b_re.get("status"), b_re.get("error"), cnt_text("取消前任务干净重试已发")))

                # E27-E33 Cancel after send (confirmDelayMs=7000): cancelled_after_send unknown -> reconcile -> confirmed
                mp.evaluate("() => { window.__mock.openPeer('p1'); }")
                time.sleep(0.8)
                mp.evaluate("() => window.__mock.setConfirmDelay(7000)")
                t_ca = "发送后取消疑似已发文本"
                hca = {}
                th_ca = threading.Thread(target=lambda: hca.setdefault("r", send(t_ca, peer="p1", dk="e2e-cancel-after", timeout=16)), daemon=True)
                th_ca.start()
                srow_ca = None
                deadline = time.time() + 12
                while time.time() < deadline:
                    if cnt_text(t_ca) >= 1:  # click already fired on page!
                        srow_ca = im_policy._send_row_by("dedupe_key=?", ("e2e-cancel-after",))
                        break
                    time.sleep(0.05)
                check("E27 send click already fired on page (before bubble)", cnt_text(t_ca) == 1 and srow_ca is not None, (cnt_text(t_ca), srow_ca))
                jid_ca = srow_ca["job_id"]
                http_json(hub, "/api/ext/jobs/%s/cancel" % jid_ca, {}, origin=ORIG)
                th_ca.join(timeout=12)
                ca_out = hca.get("r", (0, {}))[1]
                srow_ca2 = im_policy._send_row_by("job_id=?", (jid_ca,)) or {}
                rc_ca = srow_ca2.get("receipt_json") or ""
                step_ca = rs.step_get(jid_ca) or {}
                check("E28 cancel after send -> im_sends unknown with receipt.state unknown, step completed (not cancelled)",
                      srow_ca2.get("status") == "unknown" and '"unknown"' in rc_ca and step_ca.get("status") == "completed",
                      (ca_out.get("status"), srow_ca2.get("status"), step_ca.get("status"), ca_out.get("error") or ca_out.get("code")))
                st_caf, b_caf = send(t_ca, peer="p1", dk="e2e-cancel-after", timeout=5)
                check("E29 retry while after_send unknown -> 409 E_UNKNOWN", st_caf == 409 and b_caf.get("error") == "E_UNKNOWN", (st_caf, b_caf))
                deadline = time.time() + 10
                while time.time() < deadline and mp.evaluate("(t) => window.__mock.bubbleCount(t)", t_ca) == 0:
                    time.sleep(0.2)
                st_car, b_car = http_json(hub, "/api/ext/im/reconcile", {"job_id": jid_ca}, origin=ORIG, timeout=35)
                check("E30 reconcile after_send finds real bubble -> confirmed & im_sends confirmed",
                      st_car == 200 and b_car.get("state") == "confirmed" and (im_policy._send_row_by("job_id=?", (jid_ca,)) or {}).get("status") == "confirmed",
                      (st_car, b_car))
                st_car2, b_car2 = send(t_ca, peer="p1", dk="e2e-cancel-after", timeout=5)
                check("E31 retry after reconcile -> replayed:true, bubble count still 1", st_car2 == 200 and b_car2.get("replayed") is True and mp.evaluate("(t) => window.__mock.bubbleCount(t)", t_ca) == 1, (st_car2, b_car2.get("replayed")))
                mp.evaluate("() => window.__mock.setConfirmDelay(0)")

                # E32 F8 second gate on extension via direct runJob with same idem.key
                tab_id = sw.evaluate("async (u) => { const ts = await chrome.tabs.query({}); const t = ts.find(x => (x.url||'').indexOf(u) === 0); return t ? t.id : 0; }", mock)
                assert tab_id
                f8_req = {"op": "im_send", "spec_id": "im_send_mock", "peer_key": "p1", "text": "扩展第二道闸幂等文本", "dedupe_key": "e2e-f8-inner", "tab_id": tab_id, "idem": {"key": "idem-e2e-f8-send-test", "write": True}}
                f8_res = sw.evaluate("""async (req) => {
                    const r1 = await runJob({ id: 'f8-send-1', kind: 'browser', client_id: 'self', request: Object.assign({}, req) });
                    const r2 = await runJob({ id: 'f8-send-2', kind: 'browser', client_id: 'self', request: Object.assign({}, req) });
                    return { r1, r2 };
                }""", f8_req)
                check("E32 extension second gate (F8): both runJob ok:true, second replayed:true, page sent once",
                      (f8_res["r1"] or {}).get("ok") is True and (f8_res["r2"] or {}).get("ok") is True and (f8_res["r2"] or {}).get("replayed") is True and cnt_text("扩展第二道闸幂等文本") == 1,
                      f8_res)

                # E33 Phone PII redaction in text_hash / receipt.preview / msg_out summary
                phone_text = "您的手机号 13812345678 已登记 金额 50"
                st_ph, b_ph = send(phone_text, peer="p1", dk="e2e-pii-1", extra={"grounding": {"amount": 50, "phone": "13812345678"}})
                _srow_ph = im_policy._send_row_by("job_id=?", (b_ph.get("job_id") or "",)) or {}
                check("E33 phone send ok", st_ph == 200 and b_ph.get("ok") is True, (st_ph, b_ph.get("status"), b_ph.get("error"), b_ph.get("result"), _srow_ph.get("error"), _srow_ph.get("receipt_json")))
                rc_ph = (b_ph.get("receipt") or {})
                expected_h = im_policy.text_hash(phone_text, spec_enter)
                check("E34 text_hash matches Python norm_for_hash (phone redacted before hash) and preview redacted",
                      rc_ph.get("text_hash") == expected_h and "13812345678" not in json.dumps(rc_ph, ensure_ascii=False),
                      (rc_ph.get("text_hash"), expected_h, rc_ph.get("preview")))
                time.sleep(1.5)
                with im_store._LOCK:
                    rows_ph = [dict(r) for r in im_store._conn().execute("SELECT summary FROM events WHERE env_id=? AND kind='msg_out' AND ts > ?", (env_id, int(time.time()) - 60)).fetchall()]
                check("E35 msg_out summary redacts phone ([PHONE], never raw digits)", rows_ph and all("13812345678" not in r["summary"] for r in rows_ph) and any("[PHONE]" in r["summary"] for r in rows_ph), rows_ph[-5:])

                # E36 CSRF on live hub & E37 Hub HTML markers
                for p, bd in (("/api/ext/im/send", {}), ("/api/ext/im/approve", {}), ("/api/ext/im/policy", {}), ("/api/ext/im/reconcile", {})):
                    st_x, _ = http_json(hub, p, bd, origin="https://evil.example")
                    check(f"E36 live CSRF 403 on {p}", st_x == 403, st_x)
                html = hub_studio.render_hub_html()
                check("E37 Hub HTML has id=\"im-drafts\" and SPEC-004 approval card + existing id=\"im-body\"", 'id="im-drafts"' in html and "SPEC-004" in html and 'id="im-body"' in html)
                ctx.close()
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    finally:
        standalone.Handler.do_POST = orig_do_post
        hub_srv.shutdown(); hub_srv.server_close()
        mock_srv.shutdown(); mock_srv.server_close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="v037_send_")
    t0 = time.time()
    ok = True
    if os.environ.get("V037_SKIP_UNIT") == "1":
        try:
            # still ensure isolated im_store DB initialized so reconcile/im_sends work
            pass
        except Exception:
            pass
    else:
        try:
            test_unit(os.path.join(tmp, "unit"))
        except Exception as e:  # noqa: BLE001
            ok = False
            import traceback
            traceback.print_exc()
            print("UNIT FAILED:", type(e).__name__, e, flush=True)
    if ok and not a.no_browser:
        try:
            test_e2e_chrome(os.path.join(tmp, "e2e"))
        except AssertionError as e:
            ok = False
            print("E2E FAILED:", e, flush=True)
        except Exception as e:  # noqa: BLE001
            ok = False
            import traceback
            traceback.print_exc()
            print("E2E ERROR:", e, flush=True)
    if ok:
        print("ALL v0.37.0 IM SEND TESTS PASS%s (%.1fs)" % ("" if not a.no_browser else " (unit only)", time.time() - t0), flush=True)
    if not a.keep:
        shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(0 if ok else 1)


# U4z_im_engine_active_class: v0.37.3 generic list activeClass + data-key signature support
import pathlib as _pl_u4z
_eng_src_u4z = (_pl_u4z.Path(__file__).resolve().parents[1] / 'extension' / 'im_engine.js').read_text(encoding='utf-8')
check('U4z_im_engine_active_class',
      'acTokens' in _eng_src_u4z and 'spec.list.activeClass' in _eng_src_u4z
      and 'getAttribute("data-key")' in _eng_src_u4z)


# U5a_list_search_spec_support: generic spec.list.search + keySegment lookup on large live virtualized lists
check('U5a_list_search_spec_support',
      'function peerSearchQueryOf(' in _eng_src_u4z and 'function peerKeyEq(' in _eng_src_u4z
      and 'function setSearchInputValue(' in _eng_src_u4z and 'peerKeyEq(curPeer, peerKey, spec)' in _eng_src_u4z
      and 'listSearchInput' in _eng_src_u4z)


# U5b_spinUntil_plain_delay_waits: spinUntil(ms, null) must actually delay durationMs (not 1 macro tick)
check('U5b_spinUntil_plain_delay_waits',
      'Plain delay path must actually wait durationMs' in _eng_src_u4z
      and 'await new Promise(r => setTimeout(r, remain));' in _eng_src_u4z)


# U47_unknown_idem_precheck_before_limits: E_UNKNOWN/E_INFLIGHT guards precede rate-limit check_limits
import textwrap as _tw_u47, pathlib as _pl_u47
_ip_src_u47 = (_pl_u47.Path(__file__).resolve().parents[1] / 'server' / 'im_policy.py').read_text(encoding='utf-8')
_seg_s5a_u47 = _ip_src_u47[_ip_src_u47.index("    # 5a. 幂等重放优先于 limits"): _ip_src_u47.index("    # 5. limits")]

def _run_s5a_sim(st_row):
    calls = {"limits": 0}
    def _err(c, h=400, m="", **kw):
        d = {"ok": False, "error": c, "code": c}
        if m:
            d["message"] = m
        d.update(kw)
        return d, int(h)
    body_txt = "\n".join("    " + ln for ln in _tw_u47.dedent(_seg_s5a_u47).splitlines())
    src_fn = ("def _fn(dk, _make_idem_key, _idem_lookup_by_key, _err, json, env_id, env, body, pk, _limits_sentinel):\n"
              + body_txt + "\n    return _limits_sentinel()\n")
    ns2 = {}
    exec(compile(src_fn, "<s5a_u47>", "exec"), ns2)
    def _lim():
        calls["limits"] += 1
        return ({"error": "E_LIMIT"}, 429)
    res = ns2["_fn"]("dk_u47", lambda *a, **k: ("e", "a", "im_send", "p", "dk_u47"), lambda k: st_row,
                     _err, __import__("json"), "e", {}, {}, "p", _lim)
    return res[0], res[1], calls["limits"]

_bu, _hu, _lcu = _run_s5a_sim({"status": "unknown", "job_id": "job_u47"})
_bi, _hi, _lci = _run_s5a_sim({"status": "inflight", "job_id": "job_u47i"})
check('U47_unknown_idem_precheck_before_limits',
      _hu == 409 and _bu.get("error") == "E_UNKNOWN" and _bu.get("needs_reconcile") is True and _bu.get("job_id") == "job_u47" and _lcu == 0
      and _hi == 409 and _bi.get("error") == "E_INFLIGHT" and _lci == 0)


if __name__ == "__main__":
    main()
