# -*- coding: utf-8 -*-
"""Tests for v0.39.5: raw HTML/CSS dump rescue, max_tokens=16384, finish_reason tracking, and reset_stream."""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

import ext_api  # noqa: E402


class _FakeResp:
    def __init__(self, body_bytes: bytes):
        self._bio = io.BytesIO(body_bytes)

    def read(self):
        return self._bio.read()

    def __iter__(self):
        return iter(self._bio)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_extract_raw_html_doc():
    complete = "<!DOCTYPE html>\n<html lang='zh-CN'><head><title>AI 雷达</title></head><body><h1>Hi</h1></body></html>"
    doc, is_ok, title = ext_api._extract_raw_html_doc(complete)
    assert doc.startswith("<!DOCTYPE html>") and is_ok is True and title == "AI 雷达", (doc[:40], is_ok, title)

    fenced = "好的，代码如下：\n```html\n<!DOCTYPE html><html><head><title>Fenced</title></head><body>ok</body></html>\n```"
    doc, is_ok, title = ext_api._extract_raw_html_doc(fenced)
    assert is_ok is True and title == "Fenced" and doc.endswith("</html>"), (doc, is_ok, title)

    truncated = (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"UTF-8\"/>\n"
        "<title>全球 AI 动态</title>\n<style>\n.item{\n  padding:10px 12px"
    )
    doc, is_ok, title = ext_api._extract_raw_html_doc(truncated)
    assert doc.startswith("<!DOCTYPE html>") and is_ok is False and title == "全球 AI 动态", (doc[:40], is_ok, title)

    prose = "HTML 文档通常以 `<html>` 标签开头，你可以在网页里查看它的结构。"
    doc, is_ok, title = ext_api._extract_raw_html_doc(prose)
    assert doc == "" and is_ok is False and title == "", (doc, is_ok, title)


def test_cfg_prompts_and_sidepanel():
    import re
    src = open(os.path.join(ROOT, "server", "ext_api.py"), encoding="utf-8").read()
    m = re.search(r'"max_tokens":\s*(\d+)', src)
    assert m and int(m.group(1)) >= 16384, f"default max_tokens too low: {m and m.group(1)}"
    assert "create_artifact" in ext_api.OPEN_SYSTEM_PROMPT and "MUST NEVER" in ext_api.OPEN_SYSTEM_PROMPT
    if hasattr(ext_api, "SYSTEM_PROMPT"):
        assert "create_artifact" in ext_api.SYSTEM_PROMPT and ("严禁" in ext_api.SYSTEM_PROMPT or "MUST NEVER" in ext_api.SYSTEM_PROMPT)
    sp = open(os.path.join(ROOT, "extension", "sidepanel.js"), encoding="utf-8").read()
    assert "data.reset_stream" in sp and 'streamTxt = ""' in sp


def test_openai_chat_finish_reason():
    old_fn = ext_api._openai_open_with_fallback
    old_stream = ext_api.CFG.get("stream")
    old_url = ext_api.CFG.get("ai_url")
    old_proto = ext_api.CFG.get("ai_protocol")
    try:
        ext_api.CFG["ai_url"] = "http://127.0.0.1:9999"
        ext_api.CFG["ai_protocol"] = "openai"

        # Non-streaming
        ext_api.CFG["stream"] = False
        payload = {
            "choices": [{"message": {"role": "assistant", "content": "partial"}, "finish_reason": "length"}],
            "usage": {"total_tokens": 100},
        }
        ext_api._openai_open_with_fallback = lambda *a, **k: _FakeResp(json.dumps(payload).encode("utf-8"))
        out = ext_api._openai_chat([{"role": "user", "content": "hi"}], tools=False)
        assert out.get("finish_reason") == "length", out

        # Streaming
        ext_api.CFG["stream"] = True
        sse = (
            'data: {"choices":[{"delta":{"content":"hel"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{"content":"lo"},"finish_reason":"length"}]}\n\n'
            'data: [DONE]\n\n'
        ).encode("utf-8")
        ext_api._openai_open_with_fallback = lambda *a, **k: _FakeResp(sse)
        out_s = ext_api._openai_chat([{"role": "user", "content": "hi"}], tools=False)
        assert out_s.get("finish_reason") == "length" and out_s["message"]["content"] == "hello", out_s
    finally:
        ext_api._openai_open_with_fallback = old_fn
        ext_api.CFG["stream"] = old_stream
        ext_api.CFG["ai_url"] = old_url
        ext_api.CFG["ai_protocol"] = old_proto


def test_chat_rescue_cases():
    old_chat = ext_api._ollama_chat
    old_art = ext_api.LOCAL_TOOLS.get("create_artifact")
    old_art_dir = ext_api._artifact_dir
    tmp = tempfile.mkdtemp(prefix="bp_v0395_")
    ext_api._artifact_dir = lambda: tmp
    try:
        # Case A: complete raw HTML dumped in chat -> auto-rescued to create_artifact
        events_a = []
        complete_html = "<!DOCTYPE html><html><head><title>Rescue Demo</title></head><body><main><h1>OK</h1></main></body></html>"
        ext_api._ollama_chat = lambda msgs, tools=True: {
            "message": {"role": "assistant", "content": complete_html},
            "finish_reason": "stop",
            "_ms": 10,
            "_model": "mock",
        }
        ans_a, _msgs_a, steps_a = ext_api.run_chat(
            "cli-a", "设计一个网页", {"mode": "chat"}, "conv-v0395-a",
            lambda ev, data: events_a.append((ev, data)), confirm=False, reset=True,
        )
        assert any(ev == "artifact" and data.get("ok") for ev, data in events_a), events_a
        assert any(ev == "step" and data.get("reset_stream") for ev, data in events_a), events_a
        assert "<!DOCTYPE html>" not in ans_a and "Rescue Demo" in ans_a, ans_a
        assert any(s.get("tool") == "create_artifact" for s in steps_a), steps_a

        # Case B: truncated raw HTML -> guard nudge once -> second call uses create_artifact
        events_b = []
        calls_b = {"n": 0}
        trunc_html = "<!DOCTYPE html><html><head><title>Cut Page</title><style>.item{padding:10px 12px"

        def _mock_b(msgs, tools=True):
            calls_b["n"] += 1
            if calls_b["n"] == 1:
                return {"message": {"role": "assistant", "content": trunc_html}, "finish_reason": "length", "_ms": 10, "_model": "mock"}
            if calls_b["n"] == 2:
                return {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "tc_rescue_1",
                            "type": "function",
                            "function": {
                                "name": "create_artifact",
                                "arguments": json.dumps({"kind": "html", "title": "Cut Page Fixed", "html_content": complete_html}),
                            },
                        }],
                    },
                    "finish_reason": "tool_calls",
                    "_ms": 10,
                    "_model": "mock",
                }
            return {"message": {"role": "assistant", "content": "已通过交付物工坊生成「Cut Page Fixed」。"}, "finish_reason": "stop", "_ms": 10, "_model": "mock"}

        ext_api._ollama_chat = _mock_b
        ans_b, _msgs_b, steps_b = ext_api.run_chat(
            "cli-b", "帮我设计一个实时看板网页", {"mode": "chat"}, "conv-v0395-b",
            lambda ev, data: events_b.append((ev, data)), confirm=False, reset=True,
        )
        assert calls_b["n"] >= 2, calls_b
        assert any(ev == "step" and data.get("tool") == "guard" and data.get("reset_stream") for ev, data in events_b), events_b
        assert any(ev == "artifact" and data.get("ok") for ev, data in events_b), events_b
        assert "Cut Page Fixed" in ans_b, ans_b

        # Case C: non-HTML reply truncated by finish_reason=length -> appends warning
        events_c = []
        ext_api._ollama_chat = lambda msgs, tools=True: {
            "message": {"role": "assistant", "content": "这是一段很长的分析内容，但还没说完……"},
            "finish_reason": "length",
            "_ms": 10,
            "_model": "mock",
        }
        ans_c, _msgs_c, _steps_c = ext_api.run_chat(
            "cli-c", "写一份超长分析", {"mode": "chat"}, "conv-v0395-c",
            lambda ev, data: events_c.append((ev, data)), confirm=False, reset=True,
        )
        assert "max_tokens" in ans_c and "被截断" in ans_c, ans_c
    finally:
        ext_api._ollama_chat = old_chat
        ext_api._artifact_dir = old_art_dir
        if old_art is not None:
            ext_api.LOCAL_TOOLS["create_artifact"] = old_art


def main() -> int:
    tests = [
        test_extract_raw_html_doc,
        test_cfg_prompts_and_sidepanel,
        test_openai_chat_finish_reason,
        test_chat_rescue_cases,
    ]
    for t in tests:
        t()
        print("PASS", t.__name__)
    print(f"ALL PASS ({len(tests)}/{len(tests)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
