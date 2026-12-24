# -*- coding: utf-8 -*-
"""BrowserPilot Standalone Server (Zero-dependency Python 3.9+ HTTP + SSE gateway).

Usage:
    python standalone.py --ai-url http://127.0.0.1:11434 --protocol ollama --model qwen2.5:14b
    python standalone.py --ai-url https://api.openai.com --api-key sk-... --model gpt-4o
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

os.environ.setdefault("AGENT_PROFILE", "open")

import ext_api  # noqa: E402

AUTH_TOKEN = os.environ.get("BP_TOKEN", "") or ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if os.environ.get("BP_QUIET") == "1":
            return
        sys.stderr.write("[BrowserPilot] " + (fmt % args) + "\n")

    def _cors(self):
        origin = str(self.headers.get("Origin") or "").strip()
        if origin and ext_api.origin_allowed(self):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, Accept")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")

    def _common_headers(self):
        self._cors()

    def _auth_ok(self):
        if not AUTH_TOKEN:
            return True
        auth = str(self.headers.get("Authorization") or "")
        if auth == ("Bearer " + AUTH_TOKEN):
            return True
        try:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            tok = (q.get("token") or [""])[0]
            if tok and tok == AUTH_TOKEN:
                return True
        except Exception:
            pass
        return False

    def _drain_and_close(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if 0 < length <= 16 * 1024 * 1024:
                remain = length
                while remain > 0:
                    chunk = self.rfile.read(min(remain, 65536))
                    if not chunk:
                        break
                    remain -= len(chunk)
        except Exception:
            pass
        self.close_connection = True

    def _json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        try:
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
            self.close_connection = True
        return True

    def do_OPTIONS(self):
        if not ext_api.origin_allowed(self):
            self._drain_and_close()
            return self._json({"ok": False, "error": "origin_not_allowed"}, code=403)
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not ext_api.origin_allowed(self):
            self._drain_and_close()
            return self._json({"ok": False, "error": "origin_not_allowed"}, code=403)
        if not self._auth_ok():
            self._drain_and_close()
            return self._json({"ok": False, "error": "unauthorized"}, code=401)
        parsed = urllib.parse.urlsplit(self.path)
        p = parsed.path
        qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        if p in ("/", "/health"):
            return self._json({"ok": True, "service": "browserpilot", "profile": ext_api.CFG.get("profile"), "version": ext_api.VERSION})
        if p.startswith("/api/ext/"):
            if ext_api.handle_get(self, p, qs):
                return
        return self._json({"ok": False, "error": "not found"}, code=404)

    def do_POST(self):
        if not ext_api.origin_allowed(self):
            self._drain_and_close()
            return self._json({"ok": False, "error": "origin_not_allowed"}, code=403)
        if not self._auth_ok():
            self._drain_and_close()
            return self._json({"ok": False, "error": "unauthorized"}, code=401)
        parsed = urllib.parse.urlsplit(self.path)
        p = parsed.path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8", "replace")) if raw else {}
        except Exception:
            return self._json({"ok": False, "error": "invalid json"}, code=400)
        if p.startswith("/api/ext/"):
            if ext_api.handle_post(self, p, body):
                return
        return self._json({"ok": False, "error": "not found"}, code=404)


def main():
    global AUTH_TOKEN
    ap = argparse.ArgumentParser(description="BrowserPilot standalone backend server")
    ap.add_argument("--host", default=os.environ.get("BP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("BP_PORT", "18765")))
    ap.add_argument("--profile", default=os.environ.get("AGENT_PROFILE", "open"))
    ap.add_argument("--ai-url", default=os.environ.get("OPENAI_BASE_URL") or os.environ.get("AI_URL") or "")
    ap.add_argument("--api-key", default=os.environ.get("OPENAI_API_KEY") or "")
    ap.add_argument("--model", default=os.environ.get("OPENAI_MODEL") or os.environ.get("AI_MODEL") or "")
    ap.add_argument("--protocol", default=os.environ.get("AI_PROTOCOL") or "")
    ap.add_argument("--token", default=os.environ.get("BP_TOKEN") or "")
    ap.add_argument("--confirm-mode", default=os.environ.get("BP_CONFIRM_MODE") or "")
    args = ap.parse_args()

    ext_api.CFG["profile"] = str(args.profile or "open").strip().lower()
    if args.ai_url:
        ext_api.CFG["ai_url"] = args.ai_url.rstrip("/")
    if args.api_key:
        ext_api.CFG["ai_api_key"] = args.api_key
    if args.model:
        ext_api.CFG["model"] = args.model
    if args.protocol:
        ext_api.CFG["ai_protocol"] = args.protocol
    if args.confirm_mode:
        ext_api.CFG["confirm_mode"] = args.confirm_mode
    AUTH_TOKEN = args.token.strip()

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"BrowserPilot listening on http://{args.host}:{args.port} (profile={ext_api.CFG['profile']}, model={ext_api.CFG['model']}, version={ext_api.VERSION})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
