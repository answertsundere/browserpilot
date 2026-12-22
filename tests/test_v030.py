# -*- coding: utf-8 -*-
"""v0.30.0 regression suite: Trace-to-Skill 2.0, self-healing, Event Sentinel, strict client_id relay, Origin guard.

Run standalone: python -X utf8 tests/test_v030.py
Or invoked from tests/test_suite.py (also runs in --no-browser CI mode).
"""
import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRV = os.path.join(ROOT, "server")
if SRV not in sys.path:
    sys.path.insert(0, SRV)


class _Handler:
    def __init__(self, headers=None, body_json=None, raw_body=None, method="POST", path="/"):
        self._h = headers or {}
        self._body = body_json
        self._raw = raw_body
        self.command = method
        self.path = path
        self.status = None
        self.sent_headers = []
        self.written = b""
        self._chunks = []
        self.wfile = self

    @property
    def headers(self):
        h = {k.lower(): v for k, v in self._h.items()}
        return type("Hdr", (), {"get": lambda self, k, d="": h.get(str(k).lower(), d)})()

    def write(self, b):
        self.written += b if isinstance(b, bytes) else str(b).encode("utf-8")
        return len(b)

    def send_response(self, code, *a):
        self.status = code

    def send_header(self, k, v):
        self.sent_headers.append((k, v))

    def end_headers(self):
        pass

    def _json(self, data, code=200):
        self.status = code
        self.written = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        return None

    def json_body(self):
        return json.loads(self.written.decode("utf-8")) if self.written else {}


def run():
    import ext_api
    import skill_engine
    import sentinel

    tmp = tempfile.mkdtemp(prefix="bp_v030_test_")
    saved_cfg = dict(ext_api.CFG)
    saved_env = {k: os.environ.get(k) for k in ("BP_SKILLS_DIR",)}
    orig_relay = ext_api._run_relay
    orig_chat = ext_api._ollama_chat
    orig_openai = ext_api._openai_chat
    orig_jobs = ext_api.JOBS

    def model_forbidden(*a, **k):
        raise AssertionError("MODEL WAS CALLED during deterministic execution (must be 0 model tokens)!")

    try:
        ext_api.CFG.update({
            "skills_dir": os.path.join(tmp, "skills"),
            "trace_dir": os.path.join(tmp, "trace"),
            "confirm_mode": "off",
            "skills_enabled": True,
            "skill_auto_run": True,
            "skill_auto_heal": True,
        })
        os.makedirs(ext_api.CFG["trace_dir"], exist_ok=True)
        ext_api._STOP_TS.clear()
        ext_api.JOBS = ext_api._Jobs()

        # ---- 1) Strict relay owner targeting (no cross-browser theft / result spoofing) ----
        j1 = ext_api.JOBS.create("browser-A", {"kind": "browser", "request": {"op": "snapshot"}})
        # Unmatched client_id polling must NOT steal browser-A's job
        assert ext_api.JOBS.next("browser-B", 0) is None, "browser-B stole browser-A job"
        assert ext_api.JOBS.next("", 0) is None, "anonymous poller stole targeted job"
        got = ext_api.JOBS.next("browser-A", 0)
        assert got and got["id"] == j1["id"], got
        # Wrong-owner result completion must be rejected
        ok_bad = ext_api.JOBS.complete(j1["id"], {"ok": True, "client_id": "browser-B", "forged": True})
        assert ok_bad is False, "forged result from browser-B was accepted"
        ok_good = ext_api.JOBS.complete(j1["id"], {"ok": True, "client_id": "browser-A"})
        assert ok_good is True
        # Unspecified client_id job must not be served to named pollers
        j2 = ext_api.JOBS.create("", {"kind": "browser", "request": {"op": "snapshot"}})
        assert ext_api.JOBS.next("browser-A", 0) is None, "job with empty target client_id served to browser-A"
        ext_api.JOBS.complete(j2["id"], {"ok": True, "client_id": ""})

        # HTTP /jobs/submit rejects missing client_id
        h_sub = _Handler(method="POST", path="/api/ext/jobs/submit")
        handled = ext_api.handle_post(h_sub, "/api/ext/jobs/submit", {"kind": "browser", "request": {"op": "tabs"}})
        assert handled is True and h_sub.status == 400, (handled, h_sub.status, h_sub.written)

        # ---- 2) Origin allowlist (CSRF / DNS-rebinding protection) ----
        assert ext_api.origin_allowed(_Handler(headers={"Origin": "chrome-extension://abcdefghijklmnop"})) is True
        assert ext_api.origin_allowed(_Handler(headers={"Origin": "http://127.0.0.1:9999"})) is True
        assert ext_api.origin_allowed(_Handler(headers={"Origin": "http://localhost:8080"})) is True
        assert ext_api.origin_allowed(_Handler(headers={})) is True
        assert ext_api.origin_allowed(_Handler(headers={"Origin": "https://evil.example.com"})) is False
        assert ext_api.origin_allowed(_Handler(headers={"Origin": "http://198.51.100.77:8000", "Host": "127.0.0.1:18765"})) is False
        # Same-origin Hub page (Origin netloc == Host header) allowed even on LAN address
        assert ext_api.origin_allowed(_Handler(headers={"Origin": "http://198.51.100.12:18866", "Host": "198.51.100.12:18866"})) is True
        h_evil = _Handler(headers={"Origin": "https://evil.example.com"}, method="GET", path="/api/ext/skills")
        assert ext_api.handle_get(h_evil, "/api/ext/skills", {}) is True and h_evil.status == 403, (h_evil.status, h_evil.written)
        h_opt = _Handler(headers={"Origin": "https://evil.example.com"}, method="OPTIONS", path="/api/ext/skills")
        if hasattr(ext_api, "handle_options"):
            r_opt = ext_api.handle_options(h_opt)
            assert r_opt is True and h_opt.status == 403, (r_opt, h_opt.status)

        # ---- 3) Skill compilation from trace + slot inference + password secrecy ----
        conv_recs = [
            {"turn_id": "t1", "seq": 1, "tool": "browser_open", "args": {"url": "https://demo.test/orders"}, "url": "https://demo.test/orders", "ok": True, "ms": 300},
            {"turn_id": "t1", "seq": 2, "tool": "browser_type", "args": {"selector": "#kw", "text": "保温杯"}, "url": "https://demo.test/orders", "ok": True, "ms": 200},
            {"turn_id": "t1", "seq": 3, "tool": "browser_click", "args": {"selector": "#search-btn", "text": "查询"}, "url": "https://demo.test/orders", "ok": True, "ms": 400},
            {"turn_id": "t1", "seq": 4, "tool": "browser_extract", "args": {}, "url": "https://demo.test/orders", "ok": True, "ms": 350},
        ]
        c_res = skill_engine.compile_from_trace(trace_records=conv_recs, title="查询保温杯订单", host="demo.test")
        assert c_res.get("ok") and c_res.get("skill", {}).get("id"), c_res
        sk = c_res["skill"]
        assert len(sk["steps"]) >= 3, sk["steps"]
        blob = json.dumps(sk, ensure_ascii=False)
        assert "保温杯" in blob  # kept as slot default (non-sensitive query parameter)
        type_steps = [s for s in sk["steps"] if s["op"] == "type"]
        assert type_steps and type_steps[0]["text"].startswith("{{"), sk["steps"]
        sk = skill_engine.get_skill(sk["id"])
        assert sk and sk.get("slots"), sk

        # Password recording never stores secret
        sk_pw = skill_engine.compile_from_recorded([
            {"op": "open", "url": "https://demo.test/login"},
            {"op": "type", "sel": "#u", "value": "alice", "field": "账号"},
            {"op": "type", "sel": "#p", "value": "SuperSecretPw999", "masked": True, "field": "密码"},
            {"op": "click", "sel": "#login-btn", "text": "登录"},
        ], title="演示登录技能", host="demo.test", start_url="https://demo.test/login")
        pwblob = json.dumps(sk_pw, ensure_ascii=False)
        assert "SuperSecretPw999" not in pwblob, "password leaked into skill json!"

        # match_skill & bind_slots
        m_sk, score = skill_engine.match_skill("查询保温杯订单", host="demo.test")
        assert m_sk and m_sk["id"] == sk["id"], (m_sk and m_sk["id"], score)
        slot_name = sk["slots"][0]["name"]
        slots = skill_engine.bind_slots(sk, "", {slot_name: "奶瓶"})
        assert isinstance(slots, dict) and slots.get(slot_name) == "奶瓶", slots

        # ---- 4) Deterministic 0-Token execution via mocked relay ----
        relay_calls = []
        click_fail_once = {"flag": False, "left": 0}

        def fake_relay(client_id, job, emit, label):
            relay_calls.append((client_id, job.get("request", {}).get("op"), job.get("request")))
            req = job.get("request", {})
            op = req.get("op")
            assert job.get("kind") == "browser", job
            if op == "open":
                return {"ok": True, "tab_id": 101, "url": req.get("url"), "title": "Demo"}
            if op == "type":
                return {"ok": True, "tab_id": 101, "value_ok": True, "typed": req.get("text")}
            if op == "click":
                if click_fail_once["left"] > 0 and (req.get("selector") == "#search-btn" or req.get("text") == "查询"):
                    click_fail_once["left"] -= 1
                    return {"ok": False, "tab_id": 101, "error": "not_found", "hint": "按钮文案已改为 查找"}
                return {"ok": True, "tab_id": 101, "target": {"sel": req.get("selector") or "#search-btn", "text": req.get("text") or "查询"}}
            if op == "extract":
                return {"ok": True, "tab_id": 101, "tables": [{"headers": ["商品", "销量"], "rows": [["保温杯A", "128"]]}], "api_data": []}
            if op == "snapshot":
                return {"ok": True, "tab_id": 101, "url": "https://demo.test/orders", "title": "Demo", "items": [{"i": 1, "text": "查找", "sel": "#find-new"}], "text": "查找"}
            return {"ok": True, "tab_id": 101}

        ext_api._run_relay = fake_relay
        ext_api._ollama_chat = model_forbidden
        ext_api._openai_chat = model_forbidden

        events = []
        emit = lambda ev, data: events.append((ev, data))
        res = skill_engine.execute_skill(sk, "browser-A", context={"mode": "browser", "url": "https://demo.test/orders"},
                                         emit=emit, confirm=False, conversation_id="conv-det-1", slots=slots, auto_heal=False)
        assert res.get("ok") and not res.get("paused") and res.get("answer"), res
        assert isinstance(res.get("tokens_saved_est"), int) and res["tokens_saved_est"] > 0
        # typed value uses slot override (奶瓶)
        typed_vals = [c[2].get("text") for c in relay_calls if c[1] == "type"]
        assert "奶瓶" in typed_vals, typed_vals

        # ---- 5) Single-step self-heal with hot update + resume from idx+1 (only 1-2 model calls, rest 0 Token) ----
        click_fail_once["left"] = 1
        model_calls = []

        def fake_heal_chat(msgs, tools=True):
            model_calls.append({"msgs": msgs, "tools": tools, "mode": getattr(ext_api._TL, "mode", "")})
            n_calls = len([m for m in msgs if m.get("role") == "tool"])
            if n_calls == 0:
                return {"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "browser_click", "arguments": json.dumps({"selector": "#find-new", "text": "查找"})}}
                ]}}
            return {"message": {"role": "assistant", "content": '{"done": true, "used_selector": "#find-new", "used_text": "查找"}', "tool_calls": []}}

        ext_api._ollama_chat = fake_heal_chat
        events_heal = []
        res_heal = skill_engine.execute_skill(skill_engine.get_skill(sk["id"]), "browser-A", context={"mode": "browser", "url": "https://demo.test/orders"},
                                              emit=lambda ev, d: events_heal.append((ev, d)), confirm=False, conversation_id="conv-heal-1", auto_heal=True)
        assert res_heal.get("ok"), res_heal
        assert res_heal.get("healed"), res_heal
        assert 1 <= len(model_calls) <= 3, "healer model rounds out of bound: %d" % len(model_calls)
        # Skill hot-updated on disk (step selector became #find-new or text updated) and stats.heals incremented
        sk_after = skill_engine.get_skill(sk["id"])
        assert int((sk_after.get("stats") or {}).get("heals") or 0) >= 1, sk_after.get("stats")
        assert any(h.get("old_selector") == "#search-btn" or h.get("new_selector") == "#find-new" for h in (sk_after.get("history") or [])), sk_after.get("history")
        # Rest of steps after healed step executed deterministically (extract ran after click)
        ext_api._ollama_chat = model_forbidden
        ext_api._openai_chat = model_forbidden
        # Second run now uses hot-updated selector (#find-new) and needs 0 model calls again!
        relay_calls.clear()
        res_clean2 = skill_engine.execute_skill(skill_engine.get_skill(sk["id"]), "browser-A",
                                                context={"mode": "browser", "url": "https://demo.test/orders"},
                                                emit=lambda *a: None, confirm=False, conversation_id="conv-clean2", auto_heal=True)
        assert res_clean2.get("ok") and not res_clean2.get("healed"), res_clean2
        assert not click_fail_once["left"], "healed step did not replace old failing selector"

        # ---- 6) Password handoff checkpoint -> resume from next step ----
        sk_pw2 = skill_engine.get_skill(sk_pw["id"])
        pw_res = skill_engine.execute_skill(sk_pw2, "browser-A", context={"mode": "browser"}, emit=lambda *a: None,
                                           confirm=False, conversation_id="conv-pw-1", auto_heal=False)
        assert pw_res.get("paused") and pw_res.get("needs_human") == "password", pw_res
        nxt = pw_res["next_index"]
        steps_after_pw = [s["op"] for s in sk_pw2["steps"][nxt:]]
        assert "click" in steps_after_pw, sk_pw2["steps"]
        out_pack = skill_engine.try_run_for_chat("browser-A", "我已完成", {"mode": "browser"}, "conv-pw-1",
                                                lambda *a: None, [{"role": "user", "content": "我已完成"}], [], confirm=False)
        assert out_pack is not None and out_pack[0], out_pack

        # ---- 7) HTTP routes for skills via ext_api.handle_get / handle_post ----
        h_sk = _Handler(headers={"Origin": "chrome-extension://abc"}, method="GET", path="/api/ext/skills")
        assert ext_api.handle_get(h_sk, "/api/ext/skills", {"limit": ["10"]}) is True and h_sk.status == 200
        assert h_sk.json_body().get("ok") and isinstance(h_sk.json_body().get("skills"), list)
        h_bad_run = _Handler(method="POST", path="/api/ext/skills")
        assert ext_api.handle_post(h_bad_run, "/api/ext/skills", {"action": "run", "id": sk["id"], "client_id": ""}) is True
        assert h_bad_run.status == 400, h_bad_run.status

        # ---- 8) Event Sentinel rules, edge-trigger condition, alert & badge enqueue ----
        h_c = _Handler(method="POST", path="/api/ext/sentinel")
        sentinel.handle_post(h_c, "/api/ext/sentinel", {"action": "create", "title": "库存变动哨兵", "client_id": "browser-A",
                                                        "url": "https://demo.test/item/1", "selector": "#stock",
                                                        "condition": "change", "interval_sec": 60})
        assert h_c.json_body().get("ok"), h_c.json_body()
        # Missing client_id must be rejected
        h_bad_sn = _Handler(method="POST", path="/api/ext/sentinel")
        sentinel.handle_post(h_bad_sn, "/api/ext/sentinel", {"action": "create", "title": "x", "client_id": "", "url": "https://demo.test"})
        assert not h_bad_sn.json_body().get("ok"), h_bad_sn.json_body()

        h_gl = _Handler(method="GET", path="/api/ext/sentinel")
        sentinel.handle_get(h_gl, "/api/ext/sentinel", {})
        rules = h_gl.json_body().get("rules") or []
        assert rules, h_gl.json_body()
        rid = rules[0]["id"]

        class _FakeJobs:
            def __init__(self):
                self.created = []
                self.text = "库存 100 件"

            def create(self, client_id, job):
                self.created.append((client_id, job))
                return {"id": "fake-%d" % len(self.created), "client_id": client_id, "kind": job.get("kind"), "status": "pending", "created": time.time()}

            def wait(self, jid, timeout=None):
                return {"ok": True, "client_id": "browser-A", "text": self.text}

            def stats(self):
                return {"total": len(self.created), "pending": 0}

        fj = _FakeJobs()
        ext_api.JOBS = fj
        # Baseline run -> unchanged run (0 alerts) -> changed run (1 alert) -> unchanged again (still 1 alert, edge-trigger)
        sentinel.run_now(rid)
        sentinel.run_now(rid)
        h_al1 = _Handler(method="GET", path="/api/ext/sentinel")
        sentinel.handle_get(h_al1, "/api/ext/sentinel", {})
        a1 = len(h_al1.json_body().get("alerts") or [])
        fj.text = "库存 0 件（已售罄）"
        sentinel.run_now(rid)
        sentinel.run_now(rid)
        h_al2 = _Handler(method="GET", path="/api/ext/sentinel")
        sentinel.handle_get(h_al2, "/api/ext/sentinel", {})
        a2 = len(h_al2.json_body().get("alerts") or [])
        assert a1 == 0 and a2 == 1, "sentinel edge-trigger violated: a1=%s a2=%s (expected 0 -> 1)" % (a1, a2)
        # Sentinel badge notification jobs were dispatched to the rule's client_id
        badge_jobs = [c for c in fj.created if c[1].get("request", {}).get("op") == "sentinel_notify"]
        assert len(badge_jobs) == 1 and badge_jobs[0][0] == "browser-A", badge_jobs

        # ---- 9) Real HTTP server test (standalone.py): Origin 403 + skills + status ----
        sock_srv = ThreadingHTTPServer(("127.0.0.1", 0), _make_standalone_handler())
        th = threading.Thread(target=sock_srv.serve_forever, daemon=True)
        th.start()
        try:
            sport = sock_srv.server_port
            c = http.client.HTTPConnection("127.0.0.1", sport, timeout=5)
            c.request("GET", "/api/ext/skills", headers={"Origin": "https://evil.example.com"})
            r = c.getresponse()
            r.read()
            assert r.status == 403, "cross-origin evil website was NOT blocked over HTTP: %d" % r.status
            assert (r.getheader("Access-Control-Allow-Origin") or "") != "*", "wildcard CORS still present!"
            c.close()

            c2 = http.client.HTTPConnection("127.0.0.1", sport, timeout=5)
            c2.request("OPTIONS", "/api/ext/skills", headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "POST"})
            r2 = c2.getresponse()
            r2.read()
            assert r2.status == 403, "preflight from evil origin not rejected: %d" % r2.status
            c2.close()

            c3 = http.client.HTTPConnection("127.0.0.1", sport, timeout=5)
            c3.request("GET", "/api/ext/skills", headers={"Origin": "chrome-extension://abc"})
            r3 = c3.getresponse()
            body3 = json.loads(r3.read().decode("utf-8"))
            assert r3.status == 200 and body3.get("ok") is True
            assert r3.getheader("Access-Control-Allow-Origin") == "chrome-extension://abc", r3.getheaders()
            c3.close()

            # 9b) /api/ext/status must never block on slow/unreachable GitHub release API (regression: request-thread urlopen hang)
            import urllib.request as _ureq
            orig_uo = _ureq.urlopen
            def _slow_gh(req, *a, **kw):
                u = getattr(req, "full_url", str(req))
                if "api.github.com" in u:
                    time.sleep(5.0)
                    raise TimeoutError("simulated github timeout")
                return orig_uo(req, *a, **kw)
            _ureq.urlopen = _slow_gh
            try:
                ext_api.CFG["github_update_check"] = True
                ext_api._RELEASE_CACHE["gh_ts"] = 0.0
                ext_api._RELEASE_CACHE["gh_data"] = None
                hammer_errs = []
                def _hit_status():
                    try:
                        for _ in range(3):
                            cc = http.client.HTTPConnection("127.0.0.1", sport, timeout=3.0)
                            t0 = time.time()
                            cc.request("GET", "/api/ext/status")
                            rr = cc.getresponse()
                            b = rr.read()
                            dt_ms = (time.time() - t0) * 1000
                            cc.close()
                            assert rr.status == 200 and dt_ms < 2000, "status blocked on GitHub! %d ms" % dt_ms
                    except Exception as e:
                        hammer_errs.append(repr(e))
                hths = [threading.Thread(target=_hit_status) for _ in range(8)]
                for x in hths: x.start()
                for x in hths: x.join(timeout=8)
                assert not hammer_errs, hammer_errs
            finally:
                _ureq.urlopen = orig_uo
                if hasattr(ext_api, '_RELEASE_BG_LOCK') and ext_api._RELEASE_BG_LOCK.acquire(timeout=8):
                    ext_api._RELEASE_BG_LOCK.release()
        finally:
            sock_srv.shutdown()

        print("6 v0.30.0 core contracts (relay owner lock, Origin CSRF guard, Skill 2.0 compile+0Token+self-heal hot-update+password checkpoint, Sentinel edge-trigger, HTTP routes): PASS")
    finally:
        ext_api._run_relay = orig_relay
        ext_api._ollama_chat = orig_chat
        ext_api._openai_chat = orig_openai
        ext_api.JOBS = orig_jobs
        ext_api.CFG.clear()
        ext_api.CFG.update(saved_cfg)
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)


def get_skill_id(sk):
    return sk["id"]


def _make_standalone_handler():
    import standalone
    standalone.AUTH_TOKEN = ""
    return standalone.Handler


if __name__ == "__main__":
    run()
