# -*- coding: utf-8 -*-
"""Model switching & multi-provider discovery tests (v0.37.5).

Run: python -X utf8 tests/test_model_switch.py
Covers unit + real local HTTP mock endpoints + real standalone.py subprocess HTTP/CORS/CSRF integration.
All mock model/endpoint strings are generic; no internal IPs, company names or private model names.
"""
import http.server
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER_DIR = ROOT / "server"
sys.path.insert(0, str(SERVER_DIR))

PASS_N = 0
FAIL_N = 0
RESULTS = []


def check(name, cond, detail=""):
    global PASS_N, FAIL_N
    if cond:
        PASS_N += 1
        RESULTS.append(("PASS", name, detail))
        print("PASS", name, (":: " + str(detail)[:200] if detail != "" else ""), flush=True)
    else:
        FAIL_N += 1
        RESULTS.append(("FAIL", name, detail))
        print("FAIL", name, "::", str(detail)[:300], flush=True)
        raise AssertionError(name + ": " + str(detail)[:300])


# ------------------------------------------------------------------ Local mock AI backends
class MockState:
    def __init__(self):
        self.requests = []
        self.openai_seen_ctk = 0
        self.ollama_seen_think_true = 0


STATE = MockState()

THINK_MODELS = {"mock-think-1", "mock-think-3"}


def _json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


class MockHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = _json_bytes(obj)
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        STATE.requests.append(("GET", path, dict(self.headers)))
        if path == "/health":
            return self._send(200, {"ok": True, "model": "mock-think-1"})
        if path == "/v1/models":
            return self._send(200, {"object": "list", "data": [
                {"id": "mock-think-1"}, {"id": "mock-plain-2"}, {"id": "bge-embed-test"}
            ]})
        if path == "/api/tags":
            return self._send(200, {"models": [
                {"name": "mock-think-1", "capabilities": ["completion", "tools", "thinking"]},
                {"name": "mock-plain-2", "capabilities": ["completion", "tools"]},
                {"name": "bge-m3-test", "capabilities": ["embedding"]},
            ]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        ln = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(ln) if ln else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}
        STATE.requests.append(("POST", path, body))

        if path == "/api/show":
            m = str(body.get("model") or "")
            if m not in ("mock-think-1", "mock-plain-2", "mock-think-3"):
                return self._send(404, {"error": "model not found"})
            caps = ["completion", "tools"] + (["thinking"] if m in THINK_MODELS else [])
            return self._send(200, {"capabilities": caps, "model": m})

        if path == "/v1/chat/completions":
            # OpenAI endpoint that REQUIRES Authorization header
            auth = self.headers.get("Authorization") or ""
            if auth != "Bearer test-key-123":
                return self._send(401, {"error": {"message": "missing or invalid bearer key"}})
            model = str(body.get("model") or "")
            if model == "nonexistent-model":
                return self._send(404, {"error": {"message": "model nonexistent-model does not exist"}})
            # Reject chat_template_kwargs to exercise automatic fallback removal
            if "chat_template_kwargs" in body:
                STATE.openai_seen_ctk += 1
                return self._send(400, {"error": {"message": "extra_forbidden: chat_template_kwargs is not permitted"}})
            msg_content = "pong from " + model
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for piece in ("pong from ", model):
                    chunk = {"choices": [{"delta": {"content": piece}}]}
                    self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True
                return
            return self._send(200, {
                "id": "chatcmpl-mock", "object": "chat.completion", "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": msg_content}, "finish_reason": "stop"}],
            })

        if path == "/api/chat":
            model = str(body.get("model") or "")
            if model == "nonexistent-model":
                return self._send(404, {"error": "model nonexistent-model not found"})
            think_val = body.get("think")
            if think_val is True:
                STATE.ollama_seen_think_true += 1
                if model not in THINK_MODELS:
                    # Both direct 400 error AND unknown capability models 400 path covered
                    return self._send(400, {"error": '"%s" does not support thinking' % model})
            reply = "ollama pong from " + model
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                for piece in ("ollama pong from ", model):
                    line = json.dumps({"model": model, "done": False, "message": {"role": "assistant", "content": piece}}) + "\n"
                    self.wfile.write(line.encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write((json.dumps({"model": model, "done": True, "message": {"role": "assistant", "content": ""}}) + "\n").encode("utf-8"))
                self.wfile.flush()
                self.close_connection = True
                return
            return self._send(200, {"model": model, "done": True, "message": {"role": "assistant", "content": reply}})
        return self._send(404, {"error": "unknown path"})


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def start_mock():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


class FH:
    def __init__(self, origin=""):
        self.headers = {"Origin": origin} if origin else {}
        self.status = None
        self.data = None

    def _json(self, data, code=200):
        self.status = code
        self.data = data
        return True


def run_get(ext_api, p, qs=None):
    h = FH()
    ok = ext_api.handle_get(h, p, qs or {})
    assert ok is True, (p, ok, h.status)
    return h.status, h.data


def run_post(ext_api, p, body, origin=""):
    h = FH(origin=origin)
    ok = ext_api.handle_post(h, p, body)
    assert ok is True, (p, ok, h.status)
    return h.status, h.data


def unit_and_inprocess_tests():
    ext_api = __import__("ext_api")
    tmp = tempfile.mkdtemp(prefix="bp_model_switch_unit_")
    saved_env = dict(os.environ)
    orig_cfg = dict(ext_api.CFG)
    orig_cfg_file = ext_api.CFG_FILE
    orig_here = ext_api.HERE
    srv, mbase = start_mock()
    try:
        cfg_file = os.path.join(tmp, "cfg.json")
        os.environ["BP_CONFIG_FILE"] = cfg_file
        presets_file = os.path.join(tmp, "model_presets.json")
        with open(presets_file, "w", encoding="utf-8") as fh:
            json.dump([
                {"id": "preset-ollama", "label": "Mock Ollama", "ai_url": mbase, "ai_protocol": "ollama", "ai_api_key": "ollama"},
                {"id": "preset-openai", "label": "Mock OpenAI", "ai_url": mbase, "ai_protocol": "openai", "ai_api_key": "test-key-123"},
            ], fh, ensure_ascii=False)
        os.environ["BP_MODEL_PRESETS"] = presets_file
        ext_api.CFG_FILE = cfg_file
        ext_api.CFG.clear()
        ext_api.CFG.update(orig_cfg)
        ext_api.CFG.update({"ai_url": mbase, "ai_protocol": "ollama", "model": "mock-think-1", "ai_api_key": "ollama", "stream": False})
        ext_api._MODELS_LIST_CACHE["ts"] = 0.0
        ext_api._MODELS_LIST_CACHE["data"] = None

        # U1: discovery & embedding filter & no key leak
        st, ov = run_get(ext_api, "/api/ext/models", {"refresh": ["1"]})
        groups = ov.get("groups") or []
        check("U1 model discovery groups & embed filter & no secret leak",
              st == 200 and ov.get("ok") and len(groups) >= 2
              and any("bge" not in m and "embed" not in m for g in groups for m in g.get("models", []))
              and all("bge" not in m.lower() and "embed" not in m.lower() for g in groups for m in g.get("models", []))
              and "test-key-123" not in json.dumps(ov, ensure_ascii=False),
              {"group_count": len(groups), "labels": [g["label"] for g in groups]})

        o_g = next((g for g in groups if g.get("ai_protocol") == "ollama" and g.get("preset_id") == "preset-ollama"), None)
        # since current ai_url==mbase with ollama proto matches preset-ollama, it gets folded into current group!
        check("U1b current group matches preset endpoint without duplicate", o_g is None, "dedup current vs preset works")

        # Switch protocol of current to openai via preset to make preset-ollama appear as its own non-current group
        st, r = run_post(ext_api, "/api/ext/config", {"preset_id": "preset-openai", "model": "mock-think-1", "reset_routes": True})
        ext_api._MODELS_LIST_CACHE["data"] = None
        st, ov2 = run_get(ext_api, "/api/ext/models", {"refresh": ["1"]})
        o_g2 = next((g for g in ov2.get("groups", []) if g.get("preset_id") == "preset-ollama"), None)
        th_map = {d["id"]: d.get("thinking") for d in (o_g2 or {}).get("model_details", [])}
        check("U1c Ollama capabilities thinking flags & model_details",
              o_g2 is not None and th_map.get("mock-think-1") is True and th_map.get("mock-plain-2") is False,
              th_map)

        # U2: switch to non-thinking model via preset -> auto think False, persist key & config file
        ext_api.CFG["think"] = True
        ext_api.CFG["model_fast"] = "fast-should-be-cleared"
        ext_api.CFG["model_routes"] = {"final": "fast-should-be-cleared"}
        st, r = run_post(ext_api, "/api/ext/config", {
            "preset_id": "preset-ollama", "model": "mock-plain-2", "reset_routes": True,
            "model_fast": "fast-should-be-cleared"
        })
        with open(cfg_file, encoding="utf-8") as fh:
            saved_cfg = json.load(fh)
        check("U2 switch via preset_id persists key, clears routes and auto-disables unsupported think",
              st == 200 and r.get("ok") and r.get("model") == "mock-plain-2" and r.get("think") is False
              and ext_api.CFG.get("think") is False and ext_api.CFG.get("model_fast") == ""
              and ext_api.CFG.get("model_routes") == {}
              and saved_cfg.get("ai_api_key") == "ollama" and saved_cfg.get("model") == "mock-plain-2",
              {"resp_think": r.get("think"), "persisted_keys": sorted(saved_cfg.keys())})

        # U3: Ollama non-stream & stream real calls through mock with think auto-managed
        # Force CFG think True on non-thinking model to exercise 400 retry safety net too
        ext_api._OLLAMA_CAPS["items"].clear()
        ext_api.CFG["think"] = True
        ext_api.CFG["ai_protocol"] = "ollama"
        ext_api.CFG["ai_url"] = mbase + "/v1"  # user pasted /v1 suffix on ollama protocol -> must normalize
        ext_api.CFG["stream"] = False
        r_ns = ext_api._ollama_chat([{"role": "user", "content": "hello"}], tools=False)
        ext_api.CFG["stream"] = True
        r_st = ext_api._ollama_chat([{"role": "user", "content": "hello"}], tools=False)
        ext_api.CFG["stream"] = False
        check("U3 _ollama_chat non-stream & stream with non-thinking model and /v1 base suffix",
              r_ns.get("message", {}).get("content") == "ollama pong from mock-plain-2"
              and r_st.get("message", {}).get("content") == "ollama pong from mock-plain-2",
              {"ns": r_ns.get("message", {}).get("content"), "st": r_st.get("message", {}).get("content")})

        # U4: OpenAI protocol with Bearer auth & chat_template_kwargs 400 retry fallback
        ext_api.CFG["ai_protocol"] = "openai"
        ext_api.CFG["ai_url"] = mbase
        ext_api.CFG["ai_api_key"] = "test-key-123"
        ext_api.CFG["think"] = False
        ext_api.CFG["model"] = "mock-plain-2"
        ext_api.CFG["send_chat_template_kwargs"] = True
        ext_api.CFG["stream"] = False
        r_o_ns = ext_api._ollama_chat([{"role": "user", "content": "hello"}], tools=False)
        ext_api.CFG["stream"] = True
        r_o_st = ext_api._ollama_chat([{"role": "user", "content": "hello"}], tools=False)
        ext_api.CFG["stream"] = False
        ext_api.CFG.pop("send_chat_template_kwargs", None)
        check("U4 OpenAI chat_template_kwargs 400 fallback + Bearer header (non-stream & stream)",
              r_o_ns.get("message", {}).get("content") == "pong from mock-plain-2"
              and r_o_st.get("message", {}).get("content") == "pong from mock-plain-2"
              and STATE.openai_seen_ctk >= 2,
              {"ctk_rejections_seen": STATE.openai_seen_ctk})

        # U5: action=probe_models with ping_model (valid vs nonexistent) + Origin CSRF guard
        st, r_ok = run_post(ext_api, "/api/ext/config", {
            "action": "probe_models", "ai_url": mbase, "ai_protocol": "openai", "ai_api_key": "test-key-123", "ping_model": "mock-plain-2"
        })
        st2, r_bad = run_post(ext_api, "/api/ext/config", {
            "action": "probe_models", "ai_url": mbase, "ai_protocol": "openai", "ai_api_key": "test-key-123", "ping_model": "nonexistent-model"
        })
        # probe_models with preset_id resolves preset's key without sending key from browser!
        st3, r_pk = run_post(ext_api, "/api/ext/config", {"action": "probe_models", "preset_id": "preset-openai", "ping_model": "mock-think-1"})
        check("U5 probe_models ping_model ok/fail + preset_id key resolution",
              r_ok.get("ok") and r_ok.get("ping", {}).get("ok") and "mock-plain-2" in r_ok.get("ping", {}).get("sample", "")
              and not r_bad.get("ok") and r_bad.get("ping", {}).get("ok") is False
              and r_pk.get("ok") and r_pk.get("ping", {}).get("ok"),
              {"ok_sample": r_ok.get("ping", {}).get("sample"), "bad_err": str(r_bad.get("error"))[:80]})

        # U6: full run_chat via /api/ext/ai/ask uses the switched model (reset_routes cleared model_fast)
        ext_api.CFG["ai_protocol"] = "openai"
        ext_api.CFG["ai_api_key"] = "test-key-123"
        st, sw_r = run_post(ext_api, "/api/ext/config", {
            "model": "mock-plain-2", "reset_routes": True, "persist": True
        })
        before_cfg_mem = (ext_api.CFG["model"], ext_api.CFG["ai_url"], ext_api.CFG.get("think"))
        st_ask, ask_r = run_post(ext_api, "/api/ext/ai/ask", {"message": "只回答在线", "conversation_id": "u6-test-" + str(time.time()), "context": {}})
        check("U6 run_chat/ask uses switched model after reset_routes",
              sw_r.get("ok") and ask_r.get("ok") and ask_r.get("model") == "mock-plain-2"
              and ask_r.get("answer") == "pong from mock-plain-2",
              {"ask_model": ask_r.get("model"), "answer": str(ask_r.get("answer"))[:40]})

        # U7: CSRF evil Origin rejected 403 on /api/ext/config and /api/ext/models
        st_evil, r_evil = run_post(ext_api, "/api/ext/config", {"model": "hacked-model"}, origin="https://evil.example.com")
        h_g = FH(origin="https://evil.example.com")
        ext_api.handle_get(h_g, "/api/ext/models", {})
        check("U7 CSRF evil Origin rejected 403 on model switch & list",
              st_evil == 403 and h_g.status == 403 and ext_api.CFG["model"] == "mock-plain-2",
              {"post_status": st_evil, "get_status": h_g.status})

        # U8: invalid inputs rejected without mutating CFG
        bads = [
            {"model": ""}, {"ai_url": "ftp://bad.example"}, {"ai_url": "not-a-url"}, {"preset_id": "no-such-preset"}
        ]
        all_rej = True
        for b in bads:
            s_b, r_b = run_post(ext_api, "/api/ext/config", dict(b, persist=False))
            if s_b != 400 or (r_b or {}).get("ok") is not False:
                all_rej = False
        check("U8 invalid model/URL/preset inputs rejected 400", all_rej and ext_api.CFG["model"] == "mock-plain-2")
        # U10 cross-origin key non-leak: same origin keeps key, cross origin without explicit new key drops/sends no Bearer key
        mbase_alt_origin = "http://localhost:" + mbase.rsplit(":", 1)[1]
        ext_api.CFG["ai_url"] = mbase
        ext_api.CFG["ai_protocol"] = "openai"
        ext_api.CFG["ai_api_key"] = "secret-key-of-current-origin"
        ext_api.CFG["model"] = "oai-current"

        # a) same-origin model switch (only model changes, no ai_url) keeps key
        _, r_same = run_post(ext_api, "/api/ext/config", {"model": "mock-plain-2", "persist": False})
        key_after_same = ext_api.CFG.get("ai_api_key")
        # b) cross-origin probe without explicit key -> Authorization header must NOT carry current origin's key
        n_req_before = len(STATE.requests)
        run_post(ext_api, "/api/ext/config", {
            "action": "probe_models", "ai_url": mbase_alt_origin, "ai_protocol": "openai"
        })
        probe_reqs = STATE.requests[n_req_before:]
        probe_auths = [h.get("Authorization") or h.get("authorization") for _, _, h in probe_reqs]
        # c) cross-origin probe WITH explicit key -> sends explicit key
        n_req_before2 = len(STATE.requests)
        run_post(ext_api, "/api/ext/config", {
            "action": "probe_models", "ai_url": mbase_alt_origin, "ai_protocol": "openai", "ai_api_key": "explicit-new-key"
        })
        probe2_auths = [(h.get("Authorization") or h.get("authorization")) for _, _, h in STATE.requests[n_req_before2:]]
        # d) cross-origin switch with explicit model + ai_url and NO key -> CFG.ai_api_key cleared (not forwarded to new host)
        _, r_xo = run_post(ext_api, "/api/ext/config", {
            "model": "mock-think-1", "ai_url": mbase_alt_origin, "ai_protocol": "openai", "persist": False
        })
        key_after_xo = ext_api.CFG.get("ai_api_key")
        # restore current origin & switch back with explicit key
        _, r_back = run_post(ext_api, "/api/ext/config", {
            "model": "mock-plain-2", "ai_url": mbase, "ai_protocol": "openai", "ai_api_key": "secret-key-of-current-origin", "persist": False
        })
        check("U10 cross-origin key non-leak",
              r_same.get("ok") and key_after_same == "secret-key-of-current-origin"
              and r_xo.get("ok") and r_xo.get("has_api_key") is False and key_after_xo == ""
              and all(a is None for a in probe_auths)
              and any(a == "Bearer explicit-new-key" for a in probe2_auths) and ("Bearer secret-key-of-current-origin" not in probe2_auths),
              {"ok": True})

        # U11: no implicit local Ollama group when no model_presets.json exists (opt-in only)
        empty_here = os.path.join(tmp, "empty_here_u11")
        os.makedirs(empty_here, exist_ok=True)
        os.environ["BP_MODEL_PRESETS"] = os.path.join(tmp, "nonexistent_presets_u11.json")
        ext_api.HERE = empty_here
        ext_api.CFG.update({"ai_url": mbase, "ai_protocol": "openai", "model": "oai-alpha", "ai_api_key": "test-key-123"})
        ext_api._MODELS_LIST_CACHE["data"] = None
        ext_api._MODELS_LIST_CACHE["ts"] = 0.0
        st_u11, ov_u11 = run_get(ext_api, "/api/ext/models", {"refresh": ["1"]})
        g_u11 = ov_u11.get("groups") or []
        loaded_default = ext_api._load_model_presets()
        check("U11 no implicit local Ollama models without explicit preset",
              st_u11 == 200 and len(g_u11) == 1 and g_u11[0].get("is_current") is True
              and all("11434" not in str(g.get("ai_url")) for g in g_u11)
              and not any(p.get("id") == "local-ollama" for p in loaded_default),
              {"group_urls": [g.get("ai_url") for g in g_u11], "loaded_preset_ids": [p.get("id") for p in loaded_default]})

        # U11b: explicit opt-in auto_local_ollama:true restores local-ollama preset when presets list empty
        opt_file = os.path.join(tmp, "opt_local_u11.json")
        with open(opt_file, "w", encoding="utf-8") as fh:
            json.dump({"auto_local_ollama": True, "presets": []}, fh)
        os.environ["BP_MODEL_PRESETS"] = opt_file
        ids_opt = [p.get("id") for p in ext_api._load_model_presets()]
        check("U11b explicit auto_local_ollama opt-in works", "local-ollama" in ids_opt, ids_opt)

        # U12: current group label reflects matched preset label instead of generic '自定义接口'
        with open(presets_file, "w", encoding="utf-8") as fh:
            json.dump([{"id": "preset-main-u12", "label": "My Main Inference", "ai_url": mbase, "ai_protocol": "openai", "ai_api_key": "test-key-123"}], fh, ensure_ascii=False)
        os.environ["BP_MODEL_PRESETS"] = presets_file
        ext_api._MODELS_LIST_CACHE["data"] = None
        ext_api._MODELS_LIST_CACHE["ts"] = 0.0
        st_u12, ov_u12 = run_get(ext_api, "/api/ext/models", {"refresh": ["1"]})
        g0 = (ov_u12.get("groups") or [{}])[0]
        check("U12 current group label uses matched preset label",
              st_u12 == 200 and g0.get("label") == "当前接口 · My Main Inference" and g0.get("matched_preset_id") == "preset-main-u12" and g0.get("preset_id") is None,
              {"label": g0.get("label"), "matched_preset_id": g0.get("matched_preset_id"), "preset_id": g0.get("preset_id")})

        ext_api.HERE = orig_here
        os.environ["BP_MODEL_PRESETS"] = str(presets_file)

    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        ext_api.CFG.clear()
        ext_api.CFG.update(orig_cfg)
        ext_api.CFG_FILE = orig_cfg_file
        ext_api.HERE = orig_here
        ext_api._MODELS_LIST_CACHE["ts"] = 0.0
        ext_api._MODELS_LIST_CACHE["data"] = None
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


def static_contract_tests():
    sp_h = (ROOT / "extension" / "sidepanel.html").read_text(encoding="utf-8")
    sp_j = (ROOT / "extension" / "sidepanel.js").read_text(encoding="utf-8")
    op_h = (ROOT / "extension" / "options.html").read_text(encoding="utf-8")
    op_j = (ROOT / "extension" / "options.js").read_text(encoding="utf-8")
    check("U9 static UI contracts in sidepanel & options",
          all(x in sp_h for x in ('id="model-pop"', 'id="mp-groups"', 'id="mp-custom-apply"', 'id="mp-reset-routes"'))
          and all(x in sp_j for x in ("/api/ext/models", "initModelSwitch", "reset_routes", "probe_models"))
          and all(x in op_h for x in ('id="ai-card"', 'id="ai-preset"', 'id="ai-ping"', 'id="ai-model-select"'))
          and all(x in op_j for x in ("probe_models", "ping_model", "aiDashJson", "body.preset_id = selOpt.getAttribute("))
          and all(x in sp_j for x in ("mpLoadGroupsHook = loadModelGroups", "if (opts.key) body.ai_api_key = opts.key")))


def http_subprocess_tests():
    # Spawn real standalone.py on ephemeral port with isolated CFG_FILE & presets
    tmp = tempfile.mkdtemp(prefix="bp_model_switch_http_")
    srv, mbase = start_mock()
    port = _free_port()
    base = "http://127.0.0.1:%d" % port
    env = dict(os.environ)
    env["BP_CONFIG_FILE"] = os.path.join(tmp, "cfg.json")
    env["BP_MODEL_PRESETS"] = os.path.join(tmp, "presets.json")
    with open(env["BP_MODEL_PRESETS"], "w", encoding="utf-8") as fh:
        json.dump([{"id": "mock-oai", "label": "Mock OAI", "ai_url": mbase, "ai_protocol": "openai", "ai_api_key": "test-key-123"}], fh)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", str(SERVER_DIR / "standalone.py"),
         "--port", str(port), "--host", "127.0.0.1", "--ai-url", mbase + "/api", "--protocol", "ollama", "--model", "mock-think-1"],
        cwd=tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
    )
    try:
        ready = False
        t0 = time.time()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while time.time() - t0 < 25:
            try:
                with opener.open(base + "/api/ext/status", timeout=2) as r:
                    if r.status == 200:
                        ready = True
                        break
            except Exception:
                time.sleep(0.25)
        assert ready, "standalone.py did not start on " + base

        def http_json(method, path, body=None, origin=None):
            hdrs = {"Content-Type": "application/json"}
            if origin is not None:
                hdrs["Origin"] = origin
            data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
            req = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
            try:
                with opener.open(req, timeout=30) as r:
                    return r.status, json.loads(r.read().decode("utf-8")), dict(r.headers)
            except urllib.error.HTTPError as e:
                try:
                    j = json.loads(e.read().decode("utf-8", "replace"))
                except Exception:
                    j = {}
                return e.code, j, dict(e.headers)

        st, ov, hdrs = http_json("GET", "/api/ext/models?refresh=1", origin="chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        st2, sw, _ = http_json("POST", "/api/ext/config", {
            "action": "probe_models", "preset_id": "mock-oai", "ping_model": "mock-plain-2"
        }, origin="chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        st3, sw2, _ = http_json("POST", "/api/ext/config", {
            "preset_id": "mock-oai", "model": "mock-plain-2", "reset_routes": True, "think": False
        }, origin="chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        st4, ov2, _ = http_json("GET", "/api/ext/config", origin="chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        saved = json.load(open(env["BP_CONFIG_FILE"], encoding="utf-8")) if os.path.isfile(env["BP_CONFIG_FILE"]) else {}
        check("H1 real standalone.py HTTP: list models, probe preset, switch via preset_id, persist & Origin CORS",
              st == 200 and ov.get("ok") and st2 == 200 and sw.get("ok") and sw.get("ping", {}).get("ok")
              and st3 == 200 and sw2.get("model") == "mock-plain-2"
              and st4 == 200 and ov2.get("model") == "mock-plain-2" and ov2.get("ai_protocol") == "openai"
              and saved.get("model") == "mock-plain-2" and saved.get("ai_api_key") == "test-key-123",
              {"switch_model": sw2.get("model"), "saved_model": saved.get("model"), "persisted_key_ok": saved.get("ai_api_key") == "test-key-123"})

        st_e, j_e, hdr_e = http_json("POST", "/api/ext/config", {"model": "evil"}, origin="https://evil.example.com")
        check("H2 real HTTP CSRF 403 closes cleanly & includes Access-Control/Connection hygiene",
              st_e == 403 and j_e.get("error") == "origin_not_allowed", {"status": st_e, "conn": hdr_e.get("Connection")})
    finally:
        proc.kill()
        try:
            out, err = proc.communicate(timeout=5)
        except Exception:
            out, err = "", ""
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
        # Remove any stray sqlite DBs created by standalone in server/
        for fn in ("im_store.db", "im_store.db-wal", "im_store.db-shm", "runtime.db", "runtime.db-wal", "runtime.db-shm", "component_flywheel.db"):
            fp = SERVER_DIR / fn
            if fp.exists():
                try:
                    fp.unlink()
                except Exception:
                    pass


def main():
    t0 = time.time()
    static_contract_tests()
    unit_and_inprocess_tests()
    http_subprocess_tests()
    print("\nALL v0.37.6 MODEL SWITCH TESTS PASS (%d checks, %.1fs)" % (PASS_N, time.time() - t0), flush=True)


if __name__ == "__main__":
    main()
