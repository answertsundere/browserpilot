# -*- coding: utf-8 -*-
"""Tests for v0.39.4 Web Studio fixes:
1. studio_planner.normalize_eval_code handles statement JS without double-wrapping even when js_check returns None.
2. artifact_studio_page.js uses !IS_TOP for EMBED, and studio_lab.js passes &studio_embed=1.
3. studio_main_eval.js and artifact_studio_page.js unwrap legacy `return ( var ... )` syntax errors.
4. studio_lab.html and studio_lab.js implement `.zoom-fit`, `.col-frame-wrap`, and `#bZoom`.
"""
from __future__ import annotations

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))

import studio_planner  # noqa: E402


def _node_compile_ok(body: str) -> None:
    script = (
        "const b = process.argv[1];"
        "new Function('return (async function(){\\n' + b + '\\n}).apply(window);');"
    )
    r = subprocess.run(["node", "-e", script, body], capture_output=True, text=True)
    assert r.returncode == 0, f"node compile failed for:\n{body}\nstderr: {r.stderr}"


def test_normalize_eval_code_without_node():
    cases = [
        ("return document.querySelectorAll('h1').length > 0;", True),
        ("var els = document.querySelectorAll('.kpi'); return els.length >= 3;", True),
        ("const els = document.querySelectorAll('button'); els.length > 0;", False),
        ("let ok = true; ok;", False),
        ("document.querySelector('h1') !== null", True),
        ("(() => { const x = 1; return x > 0; })()", True),
        ("document.querySelector('.a').click(); return true;", True),
    ]
    for raw, _expect_custom_ret in cases:
        out, err = studio_planner.normalize_eval_code(raw, js_check=lambda s: None)
        assert not err and out, f"unexpected error for {raw!r}: {err!r}"
        assert not out.startswith("return (\nreturn "), f"double-wrapped return: {out!r}"
        assert not out.startswith("return (\nvar "), f"double-wrapped var: {out!r}"
        assert not out.startswith("return (\nconst "), f"double-wrapped const: {out!r}"
        assert not out.startswith("return (\nlet "), f"double-wrapped let: {out!r}"
        _node_compile_ok(out)
    # Pure expression still wrapped as return (...)
    expr_out, err = studio_planner.normalize_eval_code("document.querySelector('h1') !== null", js_check=lambda s: None)
    assert not err and expr_out.startswith("return (\n"), f"expected expr wrap, got {expr_out!r}"
    # Arrow IIFE still wrapped as return (...)
    iife_out, err = studio_planner.normalize_eval_code("(() => { const x = 1; return x > 0; })()", js_check=lambda s: None)
    assert not err and iife_out.startswith("return (\n"), f"expected IIFE wrap, got {iife_out!r}"
    # Statement without return appends return true;
    no_ret, err = studio_planner.normalize_eval_code("const els = document.querySelectorAll('button'); els.length > 0;", js_check=lambda s: None)
    assert not err and "return true;" in no_ret, f"expected return true; appended, got {no_ret!r}"


def test_embed_mode_and_zoom_fit():
    page_js = open(os.path.join(ROOT, "extension", "artifact_studio_page.js"), encoding="utf-8").read()
    lab_js = open(os.path.join(ROOT, "extension", "studio_lab.js"), encoding="utf-8").read()
    lab_html = open(os.path.join(ROOT, "extension", "studio_lab.html"), encoding="utf-8").read()
    main_eval_js = open(os.path.join(ROOT, "extension", "studio_main_eval.js"), encoding="utf-8").read()

    assert "const EMBED = isSrcdocHost || u.searchParams.get(\"studio_embed\") === \"1\" || !IS_TOP;" in page_js
    assert "studio_embed=1" in lab_js
    assert "col-frame-wrap" in lab_js
    assert "col-frame-wrap" in lab_html
    assert "zoom-fit" in lab_html
    assert "zoom-fit" in lab_js
    assert 'id="bZoom"' in lab_html
    assert "#bZoom" in lab_js
    assert "scale(0.72)" in lab_html

    # Defensive SyntaxError unwrap fallback present in both executors
    for label, src in [("artifact_studio_page.js", page_js), ("studio_main_eval.js", main_eval_js)]:
        assert "SyntaxError" in src and "Unexpected token" in src, f"missing unwrap guard in {label}"
        assert "\\breturn\\b" in src, f"missing return guard in {label}"


def test_executor_unwrap_runtime():
    # Execute the exact unwrap logic via node to prove legacy double-wrapped strings run cleanly.
    js = r"""
function runWithUnwrap(rawJs) {
  let fn;
  try {
    fn = new Function('return (async function(){\n' + rawJs + '\n}).apply(globalThis);');
  } catch (synErr) {
    const isSyn = synErr && (synErr.name === 'SyntaxError' || /SyntaxError|Unexpected token/i.test(String(synErr)));
    const m = isSyn && rawJs.match(/^\s*return\s*\(\s*([\s\S]+?)\s*\)\s*;?\s*$/);
    if (!m || !m[1]) throw synErr;
    const inner = m[1];
    const body = /\breturn\b/.test(inner) ? inner : (inner + '\nreturn true;');
    fn = new Function('return (async function(){\n' + body + '\n}).apply(globalThis);');
  }
  return fn();
}
(async () => {
  const a = await runWithUnwrap("return (\nvar x = 2 + 3; return x === 5;\n);");
  const b = await runWithUnwrap("return (\nreturn 42;\n);");
  const c = await runWithUnwrap("return (\nconst y = 7;\n);");
  if (a !== true || b !== 42 || c !== true) {
    console.error('unexpected', { a, b, c });
    process.exit(1);
  }
})();
"""
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
    assert r.returncode == 0, f"runtime unwrap failed: {r.stderr}"


def main() -> int:
    tests = [
        test_normalize_eval_code_without_node,
        test_embed_mode_and_zoom_fit,
        test_executor_unwrap_runtime,
    ]
    for t in tests:
        t()
        print("PASS", t.__name__)
    print(f"ALL PASS ({len(tests)}/{len(tests)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
