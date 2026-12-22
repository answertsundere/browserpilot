# -*- coding: utf-8 -*-
"""Package BrowserPilot Chrome/Edge extension zip + full-repo zero-leak audit."""
import hashlib, io, json, os, re, sys, zipfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.join(ROOT, "extension")
DIST = os.path.join(ROOT, "dist")

FORBIDDEN = [
    "target site", "qwen4-35b",
    "\x31\x39\x32.168.110.",
    "\u82f1\u79be",
    "babypods",
    "\u8d1d\u591a\u559c",
    "\u8d1d\u9645",
    "sycm.taobao.com",
    "\u805a\u6c34\u6f6d",
    "duckAI",
    "kb-shadow",
    "fleet.js",
    "sycm_bridge.js",
    "market_lookup",
    "jst_bridge",
    "duck_bridge",
    "\x69nhe-171",
    "\x69nhe-12",
    "\x69nhe4090",
    "sycm_",
    "duckai",
    "pdd-shop",
]

SCAN_EXTS = (".py", ".js", ".html", ".css", ".json", ".md", ".yml", ".yaml", ".example")


def leak_audit():
    leaks = []
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "dist", "__pycache__", "logs", "artifacts") and not d.startswith("_profile")]
        for fn in names:
            if not fn.endswith(SCAN_EXTS):
                continue
            fp = os.path.join(base, fn)
            rel = os.path.relpath(fp, ROOT).replace(os.sep, "/")
            if rel in ("build.py", "tests/test_suite.py"):
                continue
            txt = io.open(fp, encoding="utf-8", errors="replace").read()
            txt_low = txt.lower()
            for tok in FORBIDDEN:
                if tok.lower() in txt_low:
                    leaks.append((rel, tok))
    if leaks:
        raise SystemExit("LEAK AUDIT FAILED: %s" % (leaks[:20],))


def main():
    leak_audit()
    ver = json.load(io.open(os.path.join(EXT, "manifest.json"), encoding="utf-8"))["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", ver), ver
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, "browserpilot-extension-%s.zip" % ver)
    files = []
    for base, dirs, names in os.walk(EXT):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for f in sorted(names):
            if f.startswith("."):
                continue
            files.append(os.path.relpath(os.path.join(base, f), EXT).replace(os.sep, "/"))
    files.sort()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in files:
            z.write(os.path.join(EXT, f), arcname=f)
    b = io.open(out, "rb").read()
    print(json.dumps({
        "zip": out, "version": ver, "files": files,
        "size": len(b), "size_kb": round(len(b) / 1024, 1),
        "sha256": hashlib.sha256(b).hexdigest(), "leak_audit": "PASS",
    }, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
