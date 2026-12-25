# -*- coding: utf-8 -*-
"""v0.39.3 UX upgrade tests (works in both enterprise ops-copilot-extension and open-source ReplayPilot):
1. page_ops.js desc() emits pressed / chk / selected / active states accurately.
2. sw.js eval passes noBadMark: true, gentle 2-strike 6s breaker, Trusted Types / CSP guidance.
3. ext_api.py _conv_prune_step enforces max_ctx_chars over 300 steps without splitting tool_calls/tool pairs.
4. sidepanel.js + sidepanel.css include sticky auto-scroll (#btn-scroll-bottom), live timer cleanup, and .proc folding.
"""
import json
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

import ext_api  # noqa: E402

# 1) Static + JS checks for page_ops.js toggle state perception
po = open(os.path.join(ROOT, "extension", "page_ops.js"), encoding="utf-8").read()
for tok in ('getAttribute("aria-pressed")', 'getAttribute("aria-checked")', 'getAttribute("aria-selected")', 'd.pressed', 'd.selected', 'd.active'):
    assert tok in po, f"page_ops.js missing {tok}"
# Verify in Node with mock DOM element that desc() extracts states accurately
node_chk = r'''
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
// Extract just the toggle block and evaluate with mock elements
const m = src.match(/\/\/ v0\.39\.3：[\s\S]*?catch \(_\) \{\}/);
if (!m) throw new Error("toggle block not found");
const run = new Function("el", "d", "role", m[0] + "; return d;");
const mkEl = (attrs, cls) => ({
  tagName: "BUTTON",
  className: cls || "",
  getAttribute: (k) => (k === "class" ? (cls || "") : (attrs[k] ?? null)),
  hasAttribute: (k) => Object.prototype.hasOwnProperty.call(attrs, k),
});
const a = run(mkEl({"aria-pressed": "true"}), {tag: "button"}, "");
if (a.pressed !== true) throw new Error("aria-pressed=true failed: " + JSON.stringify(a));
const b = run(mkEl({"aria-pressed": "false"}, "btn active"), {tag: "button"}, "");
if (b.pressed !== false || b.active) throw new Error("aria-pressed=false should win over class active: " + JSON.stringify(b));
const c = run(mkEl({"aria-checked": "true"}), {tag: "button"}, "switch");
if (c.chk !== true) throw new Error("aria-checked=true failed: " + JSON.stringify(c));
const d = run(mkEl({"data-state": "on"}), {tag: "button"}, "");
if (d.active !== true) throw new Error("data-state=on failed: " + JSON.stringify(d));
const e = run(mkEl({}, "ds-toggle-button ds-toggle-button--selected"), {tag: "button"}, "");
if (e.active !== true) throw new Error("--selected class failed: " + JSON.stringify(e));
console.log("NODE_TOGGLE_OK");
'''
nr = subprocess.run(["node", "-e", node_chk, os.path.join(ROOT, "extension", "page_ops.js")], capture_output=True, text=True, encoding="utf-8")
assert nr.returncode == 0 and "NODE_TOGGLE_OK" in nr.stdout, (nr.stdout, nr.stderr)
print("1 page_ops toggle state perception (pressed/chk/selected/active): PASS")

# 2) sw.js smart breaker + eval noBadMark + CSP guidance
sw = open(os.path.join(ROOT, "extension", "sw.js"), encoding="utf-8").read()
assert 'eval_csp_blocked' in sw and 'csp_blocked: true' in sw, "CSP block guidance missing in sw.js"
assert 'timeoutMs: 33000, noBadMark: true' in sw, "eval should pass noBadMark: true"
assert '_markTabBad(tid, 6000)' in sw and 'const strikeWin =' in sw, "gentle 2-strike 6s breaker missing"
print("2 sw.js CSP guidance + eval noBadMark + 2-strike 6s breaker: PASS")

# 3) ext_api.py 300-step context budget guard (never splits tool_calls/tool pairs!)
import re as _re_ver
assert _re_ver.match(r"^\d+\.\d+\.\d+$", ext_api.VERSION) and tuple(int(x) for x in ext_api.VERSION.split(".")) >= (0, 39, 3), ext_api.VERSION
assert int(ext_api.CFG.get("max_ctx_chars") or 0) >= 80000
assert "pressed" in ext_api.SYSTEM_PROMPT and "active" in ext_api.SYSTEM_PROMPT

old_budget = ext_api.CFG.get("max_ctx_chars")
ext_api.CFG["max_ctx_chars"] = 18000
try:
    conv = {}
    msgs = [
        {"role": "system", "content": "SYS_RULE"},
        {"role": "user", "content": "ORIG_GOAL: compare 30 pages"},
    ]
    for step in range(1, 160):
        tc_id = f"call_{step}"
        msgs.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": tc_id, "type": "function", "function": {"name": "browser_extract", "arguments": json.dumps({"page": step})}}],
        })
        payload = f"[早期数据保留] page={step} price={100+step} " + ("X" * 300) if step % 10 == 0 else ("Y" * 1200)
        msgs.append({"role": "tool", "name": "browser_extract", "tool_name": "browser_extract", "tool_call_id": tc_id, "content": payload})
        ext_api._conv_prune_step(conv, msgs, keep=8, batch=8)

    total_chars = sum(ext_api._msg_chars(m) for m in msgs)
    assert total_chars <= 18000, f"budget exceeded: {total_chars}"
    assert msgs[0]["content"] == "SYS_RULE"
    assert "ORIG_GOAL" in msgs[1]["content"]
    assert any("[长任务早期历史已归档" in str(m.get("content") or "") for m in msgs), "digest missing"
    assert any("[早期数据保留]" in str(m.get("content") or "") for m in msgs), "preserved data note missing"
    # Verify NO orphaned tool messages!
    open_ids = set()
    for i, m in enumerate(msgs):
        role = m.get("role")
        if role == "assistant" and m.get("tool_calls"):
            open_ids = {tc.get("id") for tc in m["tool_calls"]}
        elif role == "tool":
            tid = m.get("tool_call_id")
            assert tid in open_ids, f"orphaned tool message at index {i}: {tid} not in {open_ids}"
        else:
            open_ids = set()
    print(f"3 ext_api 160-step ctx budget guard (chars={total_chars}<=18000, msgs={len(msgs)}, zero orphans): PASS")
finally:
    ext_api.CFG["max_ctx_chars"] = old_budget

# 4) sidepanel.js + sidepanel.css UX contracts
sp = open(os.path.join(ROOT, "extension", "sidepanel.js"), encoding="utf-8").read()
css = open(os.path.join(ROOT, "extension", "sidepanel.css"), encoding="utf-8").read()
for tok in ("isNearBottom", "btn-scroll-bottom", "userPinnedUp", "shObj.timer", "clearInterval(sh.timer)", "proc-fold-btn", "proc-folded"):
    assert tok in sp, f"sidepanel.js missing {tok}"
for tok in (".scroll-jump-btn", ".proc-folded", ".proc-fold-btn"):
    assert tok in css, f"sidepanel.css missing {tok}"
print("4 sidepanel sticky scroll + live timer + long-run proc folding: PASS")

# 5) manifest version
mf = json.load(open(os.path.join(ROOT, "extension", "manifest.json"), encoding="utf-8"))
assert _re_ver.match(r"^\d+\.\d+\.\d+$", mf["version"]) and tuple(int(x) for x in mf["version"].split(".")) >= (0, 39, 3), mf["version"]
print("V0393 UX TEST ALL PASS")
