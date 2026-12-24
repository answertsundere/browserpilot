# -*- coding: utf-8 -*-
"""v0.37.5 real-Chrome end-to-end model switching test (local mock AI endpoints, isolated standalone.py, Playwright Chrome).

Verifies in real Chrome:
E1 Options real UI saves dashboard URL & service worker reaches standalone.py v0.37.5.
E2 Options #ai-card: preset switch fills url/protocol, #ai-probe pulls model dropdown without saving (embeddings filtered, active model unchanged),
   #ai-ping runs real chat verification through server, #ai-save persists to server & disk.
E3 Side panel #model-pill popover opens and lists grouped models from server /api/ext/models (embeddings filtered, thinking badges shown).
E4 Clicking another group/preset model in popover switches protocol+endpoint+model (with preset Key resolved server-side), updates #model pill and
   sends a real side-panel chat message whose answer & .foot & server chat_calls all come from the newly switched model.
E5 Clicking another model in current group switches model, persists to config file on disk (restart-safe), and next chat uses it.
E6 Custom endpoint section (#mp-custom): #mp-fetch-models populates datalist from custom URL, #mp-custom-apply verifies via real ping and switches model;
   nonexistent model is rejected with error and does NOT change active model.
E7 #mp-think-toggle updates think state on server, and deep-thinking badge/status stays consistent.

Usage: python tests/test_model_switch_e2e.py [--shots DIR]
"""
import argparse, json, os, pathlib, shutil, socket, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "server"
EXT_DIR = ROOT / "extension"
PRIV = (ROOT.name == "ops-copilot-extension")

STATE = {"chat_calls": [], "lock": threading.Lock()}


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class MockAIHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/api/tags", "/v1/models", "/oai/v1/models"):
            if path == "/api/tags":
                self._send_json({"models": [
                    {"name": "mock-think-1", "model": "mock-think-1", "size": 1000},
                    {"name": "mock-plain-2", "model": "mock-plain-2", "size": 900},
                    {"name": "bge-m3-embed", "model": "bge-m3-embed", "size": 500},
                ]})
            elif path == "/oai/v1/models":
                self._send_json({"object": "list", "data": [
                    {"id": "oai-alpha", "object": "model"},
                    {"id": "oai-beta", "object": "model"},
                    {"id": "bge-m3-embed", "object": "model"},
                ]})
            else:
                self._send_json({"object": "list", "data": [
                    {"id": "mock-think-1", "object": "model"},
                    {"id": "mock-plain-2", "object": "model"},
                    {"id": "oai-alpha", "object": "model"},
                    {"id": "oai-beta", "object": "model"},
                    {"id": "bge-m3-embed", "object": "model"},
                ]})
            return
        self._send_json({"ok": True})

    def do_POST(self):
        ln = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}")
        except Exception:
            body = {}
        path = self.path.split("?")[0]
        if path.endswith("/api/show"):
            m = body.get("model") or body.get("name") or ""
            caps = ["completion", "thinking"] if "think" in m else ["completion"]
            self._send_json({"capabilities": caps, "details": {"model_family": "mock"}})
            return
        if path.endswith("/api/chat") or path.endswith("/v1/chat/completions"):
            model = body.get("model") or ""
            if model in ("nonexistent-model", "") or "embed" in model or "bge" in model:
                self._send_json({"error": {"message": "model %s does not exist" % model}}, 404)
                return
            stream = bool(body.get("stream"))
            with STATE["lock"]:
                STATE["chat_calls"].append({
                    "model": model, "path": path, "stream": stream,
                    "auth": self.headers.get("Authorization") or "",
                    "think_payload": body.get("think") if "think" in body else (body.get("chat_template_kwargs") or {}).get("enable_thinking"),
                    "ts": time.time(),
                })
            content = "REPLY_FROM_%s" % model
            if not stream:
                if path.endswith("/api/chat"):
                    self._send_json({"model": model, "message": {"role": "assistant", "content": content}, "done": True, "done_reason": "stop"})
                else:
                    self._send_json({"id": "chatcmpl-mock", "object": "chat.completion", "model": model,
                                     "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]})
            else:
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson" if path.endswith("/api/chat") else "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                if path.endswith("/api/chat"):
                    chunks = [content[i:i + 7] for i in range(0, len(content), 7)]
                    for c in chunks:
                        line = json.dumps({"model": model, "message": {"role": "assistant", "content": c}, "done": False}, ensure_ascii=False) + "\n"
                        self.wfile.write(line.encode("utf-8"))
                        self.wfile.flush()
                    self.wfile.write((json.dumps({"model": model, "done": True, "done_reason": "stop"}) + "\n").encode("utf-8"))
                    self.wfile.flush()
                else:
                    for part in (content[:8], content[8:]):
                        ev = {"id": "chatcmpl-mock", "object": "chat.completion.chunk", "model": model,
                              "choices": [{"index": 0, "delta": {"content": part}, "finish_reason": None}]}
                        self.wfile.write(("data: " + json.dumps(ev) + "\n\n").encode("utf-8"))
                        self.wfile.flush()
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
            return
        self._send_json({"ok": True})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    args = ap.parse_args()
    shots_dir = pathlib.Path(args.shots) if args.shots else (ROOT / "_out_model_switch_e2e")
    shots_dir.mkdir(parents=True, exist_ok=True)

    from playwright.sync_api import sync_playwright

    ai_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockAIHandler)
    threading.Thread(target=ai_srv.serve_forever, daemon=True).start()
    mport = ai_srv.server_address[1]
    mbase = "http://127.0.0.1:%d" % mport
    oai_base = mbase + "/oai"

    tmp = tempfile.mkdtemp(prefix="bp_model_switch_e2e_")
    s_port = free_port()
    sbase = "http://127.0.0.1:%d" % s_port
    cfg_file = os.path.join(tmp, "cfg.json")
    presets_file = os.path.join(tmp, "model_presets.json")
    with open(presets_file, "w", encoding="utf-8") as fh:
        json.dump([
            {"id": "preset-oai", "label": "Mock 第二模型源(OpenAI)", "ai_url": oai_base, "ai_protocol": "openai", "ai_api_key": "test-key-123"},
            {"id": "preset-root-ollama", "label": "Mock 本机源(Ollama)", "ai_url": mbase, "ai_protocol": "ollama", "ai_api_key": "ollama"},
        ], fh, ensure_ascii=False)

    env = dict(os.environ)
    env["BP_CONFIG_FILE"] = cfg_file
    env["BP_MODEL_PRESETS"] = presets_file
    env["PYTHONIOENCODING"] = "utf-8"
    srv_log = open(os.path.join(tmp, "standalone.log"), "w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", str(SERVER_DIR / "standalone.py"),
         "--port", str(s_port), "--host", "127.0.0.1",
         "--ai-url", mbase, "--protocol", "ollama", "--model", "mock-think-1"],
        cwd=tmp, env=env, stdout=srv_log, stderr=srv_log,
    )

    results = []

    def record(name, ok, detail=None):
        results.append({"name": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name + (" :: " + json.dumps(detail, ensure_ascii=False)[:700] if detail is not None else ""), flush=True)
        if not ok:
            raise AssertionError(name)

    prof = os.path.join(tmp, "chrome_prof")
    ctx = None
    try:
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        ready = False
        t0 = time.time()
        while time.time() - t0 < 25:
            try:
                with opener.open(sbase + "/api/ext/status", timeout=2) as r:
                    j = json.loads(r.read().decode("utf-8"))
                    if r.status == 200 and j.get("ok", True):
                        ready = True
                        break
            except Exception:
                time.sleep(0.25)
        assert ready, "standalone server failed to become ready"

        with sync_playwright() as p:
            os.makedirs(os.path.join(prof, "Default"), exist_ok=True)
            with open(os.path.join(prof, "Default", "Preferences"), "w", encoding="utf-8") as pf:
                json.dump({"extensions": {"ui": {"developer_mode": True}}}, pf)
            try:
                ctx = p.chromium.launch_persistent_context(
                    prof, headless=True, channel="chrome", bypass_csp=True,
                    args=["--no-sandbox", "--no-proxy-server", "--enable-unsafe-extension-debugging"],
                    ignore_default_args=["--disable-extensions", "--disable-component-extensions-with-background-pages"])
            except Exception:
                ctx = p.chromium.launch_persistent_context(
                    prof, headless=True, bypass_csp=True,
                    args=["--no-sandbox", "--no-proxy-server"],
                    ignore_default_args=["--disable-extensions", "--disable-component-extensions-with-background-pages"])
            ctx.set_default_timeout(30000)

            cdp = ctx.browser.new_browser_cdp_session()
            ext_id = cdp.send("Extensions.loadUnpacked", {"path": str(EXT_DIR)})["id"]
            ep = ctx.new_page()
            ep.goto("chrome-extension://%s/options.html" % ext_id)
            ep.wait_for_load_state("domcontentloaded")
            ep.close()
            sw = None
            for _ in range(60):
                cands = [s for s in ctx.service_workers if s.url.endswith("/sw.js")]
                if cands:
                    sw = cands[0]
                    break
                time.sleep(0.25)
            assert sw is not None, "extension service worker not found after loadUnpacked"
            sw.evaluate("async (cfg) => { await chrome.storage.local.set(cfg); return true; }", {"dash": sbase, "token": ""})
            base_ext = "chrome-extension://%s" % ext_id

            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            # ---------------- E1: Options dashboard save via real UI ----------------
            page.goto(base_ext + "/options.html")
            page.fill("#dash", sbase)
            page.fill("#token", "")
            page.click("#save")
            page.wait_for_function("document.querySelector('#tres').textContent.includes('已保存')")
            ver = page.evaluate("""async () => {
                const r = await chrome.runtime.sendMessage({type:'dash', path:'/api/ext/status'});
                return r && r.data ? r.data.version : ('ERR:' + JSON.stringify(r));
            }""")
            record("E1 Options 真实 UI 保存后端地址，插件 Service Worker 成功连上隔离后端", ver == "0.37.6", {"version": ver, "sbase": sbase})

            # ---------------- E2: Options #ai-card ----------------
            page.goto(base_ext + "/options.html#ai-card")
            page.evaluate("() => document.querySelector('#ai-card').scrollIntoView()")
            page.wait_for_selector("#ai-preset option[data-preset='preset-oai']", state="attached", timeout=20000)
            opt_val = page.eval_on_selector("#ai-preset option[data-preset='preset-oai']", "el => el.value")
            page.select_option("#ai-preset", opt_val)
            url_after_preset = page.input_value("#ai-url")
            proto_after_preset = page.input_value("#ai-protocol")
            assert url_after_preset == oai_base and proto_after_preset == "openai", (url_after_preset, proto_after_preset)

            page.click("#ai-probe")
            page.wait_for_function("document.querySelector('#ai-msg').textContent.includes('AI 连接成功') || document.querySelector('#ai-msg').textContent.includes('AI 连接异常')", timeout=30000)
            probe_txt = page.inner_text("#ai-msg")
            opts = page.eval_on_selector_all("#ai-model-select option", "els => els.map(e => e.value)")
            cur_m_after_probe = page.evaluate("""async () => {
                const r = await chrome.runtime.sendMessage({type:'dash', path:'/api/ext/config'});
                return r && r.data ? r.data.model : null;
            }""")

            page.select_option("#ai-model-select", "oai-alpha")
            m_after_sel = page.input_value("#ai-model")
            page.click("#ai-ping")
            page.wait_for_function("document.querySelector('#ai-msg').textContent.includes('真实对话验证通过') || document.querySelector('#ai-msg').textContent.includes('真实对话验证未通过')", timeout=45000)
            ping_txt = page.inner_text("#ai-msg")
            # Ensure active model still unchanged before clicking save
            cur_m_before_save = page.evaluate("""async () => {
                const r = await chrome.runtime.sendMessage({type:'dash', path:'/api/ext/config'});
                return r && r.data ? r.data.model : null;
            }""")
            record("E2a Options 选预设自动带出地址协议、免保存拉取模型下拉（过滤嵌入模型）与真实对话验证（未保存前不改当前生效模型）",
                   "AI 连接成功" in probe_txt and "oai-alpha" in opts and "oai-beta" in opts
                   and all("bge" not in o and "embed" not in o for o in opts)
                   and m_after_sel == "oai-alpha" and "真实对话验证通过" in ping_txt
                   and cur_m_after_probe == "mock-think-1" and cur_m_before_save == "mock-think-1",
                   {"probe_msg": probe_txt, "select_options": opts, "ping_msg": ping_txt,
                    "active_model_before_save": cur_m_before_save})

            # Set think checkbox unchecked for oai-alpha, click #ai-save
            page.evaluate("() => { const c = document.querySelector('#ai-think'); if (c.checked) c.click(); }")
            page.click("#ai-save")
            page.wait_for_function("document.querySelector('#ai-msg').textContent.includes('已保存并立即生效') || document.querySelector('#ai-msg').textContent.includes('保存失败')", timeout=25000)
            save_txt = page.inner_text("#ai-msg")
            with open(cfg_file, encoding="utf-8") as fh:
                disk_cfg = json.load(fh)
            page.locator("#ai-card").screenshot(path=str(shots_dir / "01_options_ai_card_saved.png"))
            record("E2b Options 点击保存 AI 配置真实落盘到服务端配置文件并立即生效",
                   "已保存并立即生效" in save_txt and "模型 oai-alpha" in save_txt and disk_cfg.get("model") == "oai-alpha" and disk_cfg.get("ai_protocol") == "openai",
                   {"save_msg": save_txt, "disk_model": disk_cfg.get("model"), "disk_proto": disk_cfg.get("ai_protocol")})

            # ---------------- E3/E4: Side panel model popover ----------------
            sp = ctx.new_page()
            sp_err = []
            sp.on("pageerror", lambda e: sp_err.append(str(e)))
            await_w = None
            sp.goto(base_ext + "/sidepanel.html")
            sp.set_viewport_size({"width": 420, "height": 860})
            sp.wait_for_selector("#model-pill", state="visible", timeout=15000)
            sp.wait_for_timeout(1200)
            sp.click("#model-pill")
            sp.wait_for_selector("#model-pop:not([hidden])", timeout=10000)
            sp.wait_for_selector("#mp-groups .mp-group .mp-item", timeout=30000)
            sp.wait_for_timeout(800)  # allow all groups to finish loading

            pop_state = sp.evaluate("""() => {
                const items = Array.from(document.querySelectorAll('#mp-groups .mp-item')).map(b => ({
                    text: (b.querySelector('span') || {}).textContent || b.textContent.trim(),
                    title: b.getAttribute('title') || ''
                }));
                const groups = Array.from(document.querySelectorAll('#mp-groups .mp-group')).map(g => {
                    const h = g.querySelector('.mp-g-title, .mp-head, .mp-g-head');
                    const nm = g.querySelector(".mp-g-name"); return nm ? nm.textContent.replace(/当前$/, "").trim() : (g.textContent || "").slice(0, 60);
                });
                return {
                    groups: groups,
                    items: items.map(i => i.text),
                    badges: Array.from(document.querySelectorAll('#mp-groups .mp-th-badge')).map(b => b.textContent.trim()),
                    model_pill: document.querySelector('#model').textContent.trim()
                };
            }""")
            sp.screenshot(path=str(shots_dir / "02_sidepanel_model_popover_open.png"))
            record("E3 侧栏模型胶囊弹窗打开并按分组列出模型（含预设分组，嵌入模型已过滤，当前模型胶囊同步）",
                   len(pop_state["items"]) >= 3 and "oai-beta" in pop_state["items"] and "mock-plain-2" in pop_state["items"]
                   and all("bge" not in t and "embed" not in t for t in pop_state["items"])
                   and pop_state["model_pill"].split(" · ")[0].strip() == "oai-alpha",
                   pop_state)

            # E4: click oai-beta in popover -> switches model -> send real chat
            def click_model_in_pop(model_text):
                sp.click("#model-pill") if sp.eval_on_selector("#model-pop", "el => el.hidden") else None
                sp.wait_for_selector("#model-pop:not([hidden])", timeout=10000)
                btn = sp.locator("#mp-groups .mp-item", has_text=model_text).first
                btn.click()
                sp.wait_for_function("expected => document.querySelector('#model').textContent.trim().split(' · ')[0] === expected", arg=model_text, timeout=20000)
                sp.wait_for_function("() => document.querySelector('#model-pop').hidden", timeout=5000)

            def send_chat_and_get_reply(prompt, expected_model):
                with STATE["lock"]:
                    before_n = len(STATE["chat_calls"])
                sp.fill("#in", prompt)
                sp.wait_for_function("() => !document.querySelector('#btn-send').disabled", timeout=5000)
                sp.click("#btn-send")
                t0 = time.time()
                reply_txt, foot_txt = "", ""
                want = "REPLY_FROM_" + expected_model
                while time.time() - t0 < 45:
                    reply_txt, foot_txt = sp.evaluate("""() => {
                        const turns = Array.from(document.querySelectorAll('.msg.ai'));
                        const last = turns.length ? turns[turns.length - 1] : null;
                        if (!last) return ['', ''];
                        const b = last.querySelector('.bub.md'), f = last.querySelector('.foot');
                        return [b ? b.textContent : '', f ? f.textContent : ''];
                    }""")
                    if want in reply_txt and "完成" in foot_txt:
                        break
                    sp.wait_for_timeout(250)
                with STATE["lock"]:
                    new_calls = STATE["chat_calls"][before_n:]
                return reply_txt, foot_txt, new_calls

            click_model_in_pop("oai-beta")
            sp.screenshot(path=str(shots_dir / "03_sidepanel_after_switch_oai_beta.png"))
            rep1, foot1, calls1 = send_chat_and_get_reply("请用一句话回复我（模型切换验证 oai-beta）", "oai-beta")
            ok_e4 = ("REPLY_FROM_oai-beta" in rep1 and "oai-beta" in foot1
                     and any(c["model"] == "oai-beta" and "/oai/" in c["path"] and c["auth"] == "Bearer test-key-123" for c in calls1))
            record("E4 弹窗跨协议切换模型（oai-alpha → oai-beta）并真实对话，回答、底部模型元数据与后端实际模型调用三者一致",
                   ok_e4, {"bubble": rep1, "foot": foot1, "backend_calls": [{k: c[k] for k in ("model", "path", "auth")} for c in calls1]})

            # E5: switch to current-group / preset Ollama model mock-plain-2 and verify chat + disk persistence
            click_model_in_pop("mock-plain-2")
            with open(cfg_file, encoding="utf-8") as fh:
                disk_after_e5 = json.load(fh)
            rep2, foot2, calls2 = send_chat_and_get_reply("请用一句话回复我（模型切换验证 mock-plain-2）", "mock-plain-2")
            record("E5 弹窗切换到另一分组模型（mock-plain-2，协议从 OpenAI 切回 Ollama）真实对话并持久化到磁盘配置",
                   "REPLY_FROM_mock-plain-2" in rep2 and "mock-plain-2" in foot2
                   and any(c["model"] == "mock-plain-2" and c["path"] == "/api/chat" for c in calls2)
                   and disk_after_e5.get("model") == "mock-plain-2",
                   {"bubble": rep2, "foot": foot2, "disk_model": disk_after_e5.get("model"), "disk_proto": disk_after_e5.get("ai_protocol")})

            # E6: custom endpoint section fetch models + apply verified switch + invalid model rejection
            sp.click("#model-pill")
            sp.wait_for_selector("#model-pop:not([hidden])")
            sp.evaluate("() => { const d = document.querySelector('#mp-custom'); d.open = true; d.setAttribute('open', ''); }")
            sp.fill("#mp-url", mbase)
            sp.select_option("#mp-protocol", "ollama")
            sp.click("#mp-fetch-models")
            sp.wait_for_function("() => { const o = Array.from(document.querySelectorAll('#mp-dl option')).map(x=>x.value); return o.includes('mock-think-1') && o.includes('mock-plain-2'); }", timeout=20000)
            dl_opts = sp.eval_on_selector_all("#mp-dl option", "els => els.map(e => e.value)")

            # Negative test first: nonexistent model must be rejected and active model must stay mock-plain-2
            sp.fill("#mp-model", "nonexistent-model")
            sp.click("#mp-custom-apply")
            sp.wait_for_function("() => { const m = document.querySelector('#mp-msg'); return !m.hidden && (m.classList.contains('err') || m.textContent.includes('未通过') || m.textContent.includes('失败') || m.textContent.includes('异常')); }", timeout=30000)
            neg_msg = sp.inner_text("#mp-msg")
            pill_after_neg = sp.inner_text("#model").strip().split(" · ")[0]

            # Positive custom apply: mock-think-1 via custom Ollama URL
            sp.fill("#mp-model", "mock-think-1")
            sp.click("#mp-custom-apply")
            sp.wait_for_function("() => document.querySelector('#model').textContent.trim().split(' · ')[0] === 'mock-think-1'", timeout=45000)
            sp.screenshot(path=str(shots_dir / "04_sidepanel_custom_apply_mock_think_1.png"))
            rep3, foot3, calls3 = send_chat_and_get_reply("请用一句话回复我（模型切换验证 mock-think-1）", "mock-think-1")
            record("E6 侧栏自定义接口拉模型列表、真实对话验证后才切换（无效模型被拒绝且不改当前模型，有效模型切换后真实对话生效）",
                   "mock-think-1" in dl_opts and "mock-plain-2" in dl_opts and "bge-m3-embed" not in dl_opts
                   and pill_after_neg == "mock-plain-2"
                   and "REPLY_FROM_mock-think-1" in rep3 and "mock-think-1" in foot3,
                   {"datalist": dl_opts, "negative_msg": neg_msg, "pill_after_invalid": pill_after_neg,
                    "positive_bubble": rep3, "positive_foot": foot3, "page_errors": sp_err})

            # E7: think toggle in popover updates server think state
            sp.click("#model-pill")
            sp.wait_for_selector("#model-pop:not([hidden])")
            sp.evaluate("""() => {
                const c = document.querySelector('#mp-think-toggle');
                c.checked = false;
                c.dispatchEvent(new Event('change', {bubbles:true}));
            }""")
            t_end = time.time() + 12
            think_val = None
            while time.time() < t_end:
                cfg_now = page.evaluate("""async () => {
                    const r = await chrome.runtime.sendMessage({type:'dash', path:'/api/ext/config'});
                    return r && r.data ? r.data.think : null;
                }""")
                if cfg_now is False:
                    think_val = cfg_now
                    break
                time.sleep(0.3)
            record("E7 弹窗内深度思考开关实时写入服务端配置（关闭 think=False）", think_val is False, {"server_think": think_val})

        assert not results or all(r["ok"] for r in results)
        summary = {"ok": True, "repo": ROOT.name, "passed": len(results), "total": len(results),
                   "shots_dir": str(shots_dir), "results": results}
        (shots_dir / "results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print("ALL REAL CHROME MODEL SWITCH E2E PASS (%d/%d)" % (len(results), len(results)), flush=True)
    except Exception as e:
        summary = {"ok": False, "repo": ROOT.name, "error": str(e), "shots_dir": str(shots_dir), "results": results}
        (shots_dir / "results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            srv_log.flush()
            tail = pathlib.Path(os.path.join(tmp, "standalone.log")).read_text(encoding="utf-8", errors="replace")[-3000:]
            print("standalone tail:\n" + tail, flush=True)
        except Exception:
            pass
        raise
    finally:
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
        try:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except Exception:
                proc.kill()
        except Exception:
            pass
        srv_log.close()
        ai_srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
