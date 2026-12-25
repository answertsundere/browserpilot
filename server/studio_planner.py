# -*- coding: utf-8 -*-
"""Artifact Studio Live (v0.39.0): LLM edit & test plan generator for multi-cursor page studio.

Pure stdlib module. Network calls are injected by ext_api via `llm_call(messages, timeout=...) -> str`
so unit tests can run offline with scripted responses.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

TASK_OPS = {"cursor_to", "css", "text", "attr", "html", "remove", "js", "wait", "full_html"}
POSITIONS = {"outer", "inner", "before", "after"}
TEST_KINDS = {
    "click", "fill", "press", "wait", "assert_text", "assert_visible", "assert_hidden",
    "assert_value", "assert_no_hscroll", "assert_no_errors", "eval",
}
ROLE_COLORS = ["#a855f7", "#f59e0b", "#10b981", "#38bdf8"]
ROLE_PRESETS = [
    ("layout", "布局视觉师", "#a855f7"),
    ("content", "内容结构师", "#f59e0b"),
    ("interact", "交互逻辑师", "#10b981"),
]
_ID_RE = re.compile(r"^[a-f0-9]{16}$")
_SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)
SEL_BAD_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def default_js_check(js: Any) -> str | None:
    """Bracket/quote/template/regex-literal syntax precheck (deterministic errors only; returns None when OK)."""
    if not isinstance(js, str) or not js.strip():
        return "js 为空"
    s = js
    i, n = 0, len(s)
    stack: list[tuple[str, int, int]] = []
    pairs = {")": "(", "]": "[", "}": "{"}
    line, col = 1, 1
    prev_nonspace = ""

    def adv(k: int = 1) -> None:
        nonlocal i, line, col
        for _ in range(k):
            if i < n and s[i] == "\n":
                line += 1
                col = 1
            else:
                col += 1
            i += 1

    while i < n:
        ch = s[i]
        if ch == "/" and i + 1 < n and s[i + 1] == "/":
            while i < n and s[i] != "\n":
                adv()
            continue
        if ch == "/" and i + 1 < n and s[i + 1] == "*":
            sl, sc = line, col
            adv(2)
            closed = False
            while i + 1 < n:
                if s[i] == "*" and s[i + 1] == "/":
                    adv(2)
                    closed = True
                    break
                adv()
            if not closed:
                return "第 %d 行第 %d 列块注释未闭合" % (sl, sc)
            continue
        if ch in ("'", '"'):
            q, sl, sc = ch, line, col
            adv()
            closed = False
            while i < n:
                if s[i] == "\\":
                    adv(2)
                    continue
                if s[i] == q:
                    adv()
                    closed = True
                    break
                if s[i] == "\n":
                    return "第 %d 行第 %d 列字符串未闭合" % (sl, sc)
                adv()
            if not closed:
                return "第 %d 行第 %d 列字符串未闭合" % (sl, sc)
            prev_nonspace = '"'
            continue
        if ch == "`":
            sl, sc = line, col
            adv()
            closed = False
            depth = 0
            while i < n:
                if s[i] == "\\":
                    adv(2)
                    continue
                if s[i] == "`" and depth == 0:
                    adv()
                    closed = True
                    break
                if s[i] == "$" and i + 1 < n and s[i + 1] == "{":
                    depth += 1
                    stack.append(("{", line, col))
                    adv(2)
                    continue
                if s[i] == "{" and depth > 0:
                    depth += 1
                    stack.append(("{", line, col))
                elif s[i] == "}" and depth > 0:
                    if stack:
                        stack.pop()
                    depth -= 1
                adv()
            if not closed:
                return "第 %d 行模板字符串未闭合" % sl
            prev_nonspace = "`"
            continue
        if ch == "/" and prev_nonspace in ("", "(", ",", "=", ":", "[", "!", "&", "|", "?", "{", ";", ">", "\n"):
            # regex literal (best effort)
            adv()
            in_cls = False
            while i < n and s[i] != "\n":
                if s[i] == "\\":
                    adv(2)
                    continue
                if s[i] == "[":
                    in_cls = True
                elif s[i] == "]":
                    in_cls = False
                elif s[i] == "/" and not in_cls:
                    adv()
                    while i < n and (s[i].isalpha()):
                        adv()
                    prev_nonspace = "r"
                    break
                adv()
            else:
                return "正则字面量未闭合"
            continue
        if ch in "([{":
            stack.append((ch, line, col))
        elif ch in ")]}":
            if not stack:
                return "第 %d 行第 %d 列多余的 '%s'" % (line, col, ch)
            o, ol, oc = stack.pop()
            if o != pairs[ch]:
                return "第 %d 行 '%s' 与第 %d 行 '%s' 不配对" % (line, ch, ol, o)
        if not ch.isspace():
            prev_nonspace = ch
        adv()
    if stack:
        o, ol, oc = stack[-1]
        return "第 %d 行第 %d 列的 '%s' 未闭合" % (ol, oc, o)
    return None


def _clean_selector(sel: Any) -> str:
    s = str(sel or "").strip()
    if not s or len(s) > 240 or SEL_BAD_RE.search(s):
        return ""
    return s


def _clip(s: Any, n: int) -> str:
    return str(s or "")[:n]


def sanitize_html_scripts(html_str: str, js_check: Callable[[str], str | None] | None = None) -> tuple[str, list[str]]:
    """Remove only inline <script> bodies that fail syntax check; keep markup and valid scripts."""
    warnings: list[str] = []
    js_check = js_check or default_js_check

    def _sub(m: re.Match) -> str:
        attrs, body = m.group(1) or "", m.group(2) or ""
        if re.search(r"\bsrc\s*=", attrs, re.I) or not body.strip():
            return m.group(0)
        t = str(body)
        if re.search(r"\b(srcdoc|type)\s*=", attrs, re.I) and not re.search(r"type\s*=\s*['\"]?(?:text/javascript|application/javascript|module)", attrs, re.I):
            # non-js script blocks (e.g. application/json templates)
            if not re.search(r"type\s*=\s*['\"]?module", attrs, re.I):
                return m.group(0)
        err = js_check(t)
        if err:
            warnings.append("已剔除一段语法错误的脚本：" + str(err)[:120])
            return "<script" + attrs + ">\n/* removed by studio syntax guard */\n</script>"
        return m.group(0)

    return _SCRIPT_RE.sub(_sub, html_str), warnings


_STMT_START_RE = re.compile(
    r"^\s*(?://[^\n]*\n\s*|/\*[\s\S]*?\*/\s*)*(?:return|var|let|const|if|for|while|switch|try|throw|function|async\s+function|class)\b"
)


def normalize_eval_code(code: Any, js_check: Callable[[str], str | None] | None = None) -> tuple[str, str]:
    """Return executable statement body for async wrapper, or ('', error)."""
    js_check = js_check or default_js_check
    c = str(code or "").strip()
    if not c or len(c) > 8000:
        return "", "eval code empty or too long"
    as_stmt = c if re.search(r"\breturn\b", c) else (c + "\nreturn true;")
    as_expr = "return (\n" + c + "\n);"
    looks_stmt = bool(_STMT_START_RE.match(c)) or (";" in c and not re.match(r"^\s*\(", c))
    if looks_stmt:
        if not js_check(as_stmt):
            return as_stmt, ""
        if not js_check(as_expr):
            return as_expr, ""
        return "", "eval syntax error"
    if not js_check(as_expr):
        return as_expr, ""
    if not js_check(as_stmt):
        return as_stmt, ""
    return "", "eval syntax error"


def default_smoke_tests(dom_map: list[dict] | None = None) -> list[dict]:
    tests = [
        {"id": "t_smoke_hscroll", "name": "无横向溢出", "kind": "assert_no_hscroll"},
        {"id": "t_smoke_err", "name": "页面无脚本报错", "kind": "assert_no_errors"},
    ]
    btn_sel = ""
    for it in dom_map or []:
        tag = str(it.get("tag") or "").lower()
        txt = str(it.get("text") or "").strip()
        if (tag == "button" or "btn" in str(it.get("cls") or "").lower()) and txt and len(txt) <= 20:
            sel = _clean_selector(it.get("sel") or it.get("selector"))
            if sel:
                btn_sel = sel
                break
    if btn_sel:
        tests.append({"id": "t_smoke_btn", "name": "主按钮可见可用", "kind": "assert_visible", "selector": btn_sel})
    return tests


def _sanitize_task(t: Any, js_check, dropped: list[str]) -> dict | None:
    if not isinstance(t, dict):
        return None
    op = str(t.get("action") or t.get("op") or t.get("type") or "").strip().lower()
    if op not in TASK_OPS:
        dropped.append("未知动作 " + op[:30])
        return None
    out: dict[str, Any] = {"action": op}
    sel = _clean_selector(t.get("selector"))
    if op in ("cursor_to", "text", "attr", "html", "remove"):
        if not sel:
            dropped.append(op + " 缺少有效 selector")
            return None
        out["selector"] = sel
    if op == "cursor_to":
        out["label"] = _clip(t.get("label"), 40) or "定位元素"
        return out
    if op == "wait":
        try:
            out["ms"] = max(100, min(int(t.get("ms") or 500), 5000))
        except Exception:
            out["ms"] = 500
        out["label"] = _clip(t.get("label"), 40) or "等待页面稳定"
        return out
    if op == "css":
        css = str(t.get("css") or "").strip()
        if not css or len(css) > 60000:
            dropped.append("css 为空或超长")
            return None
        if "</style" in css.lower():
            css = re.sub(r"</style", r"<\\/style", css, flags=re.I)
        out["css"] = css
        out["label"] = _clip(t.get("label"), 40) or "调整样式"
        return out
    if op == "text":
        out["text"] = _clip(t.get("text"), 20000)
        out["label"] = _clip(t.get("label"), 40) or ("修改文案「" + out["text"][:14] + "」")
        return out
    if op == "attr":
        attrs = t.get("attrs")
        if not isinstance(attrs, dict) or not attrs:
            dropped.append("attr 缺少 attrs")
            return None
        clean_attrs = {}
        for k, v in list(attrs.items())[:20]:
            ks = re.sub(r"[^A-Za-z0-9_:\-]", "", str(k))[:60]
            if ks and not ks.lower().startswith("on") and ks.lower() not in ("srcdoc",):
                clean_attrs[ks] = _clip(v, 4000)
        if not clean_attrs:
            dropped.append("attr attrs 全被过滤")
            return None
        out["attrs"] = clean_attrs
        out["label"] = _clip(t.get("label"), 40) or "修改属性"
        return out
    if op == "html":
        pos = str(t.get("position") or "inner").strip().lower()
        if pos not in POSITIONS:
            pos = "inner"
        h = str(t.get("html") or "")
        if not h.strip() or len(h) > 120000:
            dropped.append("html 为空或超长")
            return None
        h, warns = sanitize_html_scripts(h, js_check)
        dropped.extend(warns[:3])
        out["position"] = pos
        out["html"] = h
        out["label"] = _clip(t.get("label"), 40) or "更新局部结构"
        return out
    if op == "remove":
        out["label"] = _clip(t.get("label"), 40) or "移除多余元素"
        return out
    if op == "js":
        js = str(t.get("js") or "").strip()
        if not js or len(js) > 40000:
            dropped.append("js 为空或超长")
            return None
        if js_check:
            err = js_check(js)
            if err:
                dropped.append("js 语法错误已拦截：" + str(err)[:100])
                return None
        out["js"] = js
        out["label"] = _clip(t.get("label"), 40) or "修复交互逻辑"
        return out
    if op == "full_html":
        h = str(t.get("html") or "").strip()
        if not h or len(h) > 450000 or "<" not in h:
            dropped.append("full_html 非法")
            return None
        h, warns = sanitize_html_scripts(h, js_check)
        dropped.extend(warns[:3])
        out["html"] = h
        out["label"] = _clip(t.get("label"), 40) or "重构页面结构"
        return out
    return None


def _sanitize_test(t: Any, js_check, idx: int, dropped: list[str]) -> dict | None:
    if not isinstance(t, dict):
        return None
    kind = str(t.get("kind") or t.get("type") or "").strip().lower()
    if kind not in TEST_KINDS:
        dropped.append("未知测试类型 " + kind[:30])
        return None
    out: dict[str, Any] = {"kind": kind}
    sel = _clean_selector(t.get("selector"))
    if sel:
        out["selector"] = sel
    name = _clip(t.get("name"), 60)
    if kind in ("click", "fill", "press", "assert_visible", "assert_hidden", "assert_value") and not sel:
        dropped.append(kind + " 测试缺 selector")
        return None
    if kind == "click":
        out["name"] = name or ("点击 " + sel)
    elif kind == "fill":
        out["name"] = name or ("填写 " + sel)
        out["value"] = _clip(t.get("value"), 500)
        out["submit"] = bool(t.get("submit"))
    elif kind == "press":
        out["name"] = name or ("按键 " + str(t.get("key") or "Enter"))
        out["key"] = _clip(t.get("key") or "Enter", 30)
    elif kind == "wait":
        try:
            out["ms"] = max(100, min(int(t.get("ms") or 800), 8000))
        except Exception:
            out["ms"] = 800
        out["name"] = name or ("等待 %dms" % out["ms"])
    elif kind == "assert_text":
        txt = str(t.get("text") if t.get("text") is not None else (t.get("expect_text") or ""))
        if not txt:
            dropped.append("assert_text 缺 text")
            return None
        out["text"] = _clip(txt, 300)
        out["name"] = name or ("文案包含「" + out["text"][:20] + "」")
    elif kind == "assert_visible":
        out["name"] = name or ("元素可见 " + sel)
    elif kind == "assert_hidden":
        out["name"] = name or ("元素隐藏 " + sel)
    elif kind == "assert_value":
        out["value"] = _clip(t.get("value"), 300)
        out["name"] = name or ("输入值匹配 " + sel)
    elif kind == "assert_no_hscroll":
        out["name"] = name or "无横向滚动条"
    elif kind == "assert_no_errors":
        out["name"] = name or "无新增页面脚本报错"
    elif kind == "eval":
        norm, err = normalize_eval_code(t.get("code"), js_check)
        if err:
            dropped.append("eval 测试被拦截：" + err)
            return None
        out["code"] = norm
        out["name"] = name or "自定义断言"
    try:
        out["timeout_ms"] = max(300, min(int(t.get("timeout_ms") or 3000), 12000))
    except Exception:
        out["timeout_ms"] = 3000
    exp = t.get("expect")
    if isinstance(exp, dict):
        ce: dict[str, Any] = {}
        for k in ("visible_selector", "hidden_selector"):
            v = _clean_selector(exp.get(k))
            if v:
                ce[k] = v
        if exp.get("text_contains") is not None and str(exp.get("text_contains")) != "":
            ce["text_contains"] = _clip(exp.get("text_contains"), 200)
        if exp.get("value") is not None:
            ce["value"] = _clip(exp.get("value"), 200)
        if ce:
            out["expect"] = ce
    if t.get("wait_ms") is not None:
        try:
            out["wait_ms"] = max(0, min(int(t.get("wait_ms")), 5000))
        except Exception:
            pass
    out["trusted"] = bool(t.get("trusted"))
    out["id"] = _clip(t.get("id"), 40) or ("t%d" % (idx + 1))
    return out


def sanitize_plan(raw: Any, mode: str = "multi", js_check=None, dom_map: list[dict] | None = None) -> dict:
    js_check = js_check or default_js_check
    dropped: list[str] = []
    if not isinstance(raw, dict):
        raw = {}
    raw_roles = raw.get("roles")
    if not isinstance(raw_roles, list):
        raw_roles = []
    if not raw_roles and isinstance(raw.get("tasks"), list):
        raw_roles = [{"name": "主修改师", "tasks": raw.get("tasks")}]

    clean_roles: list[dict] = []
    for ri, r in enumerate(raw_roles[:4]):
        if not isinstance(r, dict):
            continue
        tasks_raw = r.get("tasks")
        if not isinstance(tasks_raw, list):
            tasks_raw = []
        tasks = []
        for t in tasks_raw[:22]:
            ct = _sanitize_task(t, js_check, dropped)
            if ct:
                tasks.append(ct)
        if tasks:
            pr = ROLE_PRESETS[min(ri, len(ROLE_PRESETS) - 1)]
            clean_roles.append({
                "id": _clip(r.get("id"), 24) or ("role_%d" % (ri + 1)),
                "name": _clip(r.get("name"), 20) or pr[1],
                "color": (str(r.get("color") or "").strip() if re.match(r"^#[0-9a-fA-F]{6}$", str(r.get("color") or "")) else ROLE_COLORS[ri % len(ROLE_COLORS)]),
                "tasks": tasks,
            })

    mode = (mode or "multi").lower()
    if mode == "solo":
        merged: list[dict] = []
        name = clean_roles[0]["name"] if clean_roles else "主修改师"
        for r in clean_roles:
            merged.extend(r["tasks"])
        clean_roles = [{"id": "main", "name": name, "color": "#6366f1", "tasks": merged[:24]}] if merged else []
    else:
        clean_roles = clean_roles[:3]
        # If model returned only one role with many tasks in multi mode, split by domain so multi-cursor parallelism is real.
        if len(clean_roles) == 1 and len(clean_roles[0]["tasks"]) >= 4:
            buckets: dict[int, list[dict]] = {0: [], 1: [], 2: []}
            for t in clean_roles[0]["tasks"]:
                op = t["action"]
                b = 0 if op in ("css", "cursor_to") else (2 if op == "js" else 1)
                buckets[b].append(t)
            non_empty = [b for b in buckets.values() if b]
            if len(non_empty) >= 2:
                rebuilt = []
                for bi, btasks in enumerate(non_empty[:3]):
                    pr = ROLE_PRESETS[bi]
                    rebuilt.append({"id": "role_%d" % (bi + 1), "name": pr[1], "color": pr[2], "tasks": btasks[:14]})
                clean_roles = rebuilt

    raw_tests = raw.get("tests") if isinstance(raw.get("tests"), list) else []
    tests: list[dict] = []
    for i, t in enumerate(raw_tests[:16]):
        ct = _sanitize_test(t, js_check, i, dropped)
        if ct:
            tests.append(ct)
        if len(tests) >= 12:
            break
    for smoke in default_smoke_tests(dom_map):
        if not any(t["kind"] == smoke["kind"] for t in tests) and len(tests) < 12:
            tests.append(smoke)

    summary = _clip(raw.get("summary") or raw.get("description") or "", 300)
    if not summary:
        summary = ("已规划 %d 个角色共 %d 项修改" % (len(clean_roles), sum(len(r["tasks"]) for r in clean_roles))) if clean_roles else "本轮无需修改页面，仅执行测试验收"
    return {
        "summary": summary,
        "roles": clean_roles,
        "tests": tests,
        "dropped": dropped[:20],
    }


def extract_json_obj(text: str) -> dict | None:
    s = str(text or "").strip()
    if not s:
        return None
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    try:
        v = json.loads(s)
        if isinstance(v, dict):
            return v
    except Exception:
        pass
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", s):
        try:
            v, _ = dec.raw_decode(s[m.start():])
            if isinstance(v, dict) and any(k in v for k in ("roles", "tasks", "tests", "summary")):
                return v
        except Exception:
            continue
    return None


SYSTEM_PROMPT = """你是「网页工作室（Artifact Studio）」的总设计师与 QA 负责人，负责实时改造当前网页并给出可自动执行的功能测试用例。
用户可以在页面上看到你指挥的多支彩色光标移动、点击、修改元素、运行测试。你只输出一个严格合法的 JSON 对象（不要输出 Markdown 代码围栏，不要输出任何解释文字）。

【输出 JSON 结构】
{
  "summary": "一句话总结本轮要做什么或修了什么（≤60字）",
  "roles": [
    {
      "id": "layout", "name": "布局视觉师", "color": "#a855f7",
      "tasks": [ 任务对象, ... ]
    }
  ],
  "tests": [ 测试对象, ... ]
}

【任务 task 类型（tasks 数组内）】
- {"action":"css","css":"要追加的 CSS 规则","label":"简短说明"}  —— 最安全首选，样式追加到 </head> 前，作用于真实页面
- {"action":"text","selector":"CSS选择器","text":"新文字","label":"..."} —— 修改匹配元素文本
- {"action":"html","selector":"CSS选择器","position":"inner|outer|before|after","html":"HTML片段","label":"..."} —— 修改局部结构
- {"action":"attr","selector":"CSS选择器","attrs":{"type":"number","placeholder":"..."},"label":"..."} —— 改属性（不要改 onclick 内联事件）
- {"action":"remove","selector":"CSS选择器","label":"..."} —— 移除指定元素
- {"action":"js","js":"JavaScript语句","label":"..."} —— 在页面主环境执行的交互逻辑修复（直接顶层语句即可，可用 document.querySelector 等；严禁写 </script>；会被包裹 try/catch）
- {"action":"wait","ms":500,"label":"..."} —— 短暂停顿让前序逻辑生效

【测试 test 类型（tests 数组内）】
- {"kind":"click","selector":"...","name":"...","expect":{"visible_selector":"..."} ,"wait_ms":500} —— 点击元素；expect 可选字段：visible_selector / hidden_selector / text_contains / value
- {"kind":"fill","selector":"...","value":"...","name":"...","expect":{...}}
- {"kind":"press","selector":"...","key":"Enter","name":"..."}
- {"kind":"wait","ms":500}
- {"kind":"assert_text","selector":"...（可空=整页）","text":"期望包含的文字"}
- {"kind":"assert_visible","selector":"..."} / {"kind":"assert_hidden","selector":"..."}
- {"kind":"assert_value","selector":"...","value":"..."}
- {"kind":"assert_no_hscroll"} / {"kind":"assert_no_errors"}
- {"kind":"eval","code":"return document.querySelector('#count').textContent === '10'","name":"断言描述"} —— code 必须 return 布尔值

【严格规则】
1. selector 必须来自用户提供的「页面真实 DOM 选择器清单 dom_map」「用户点选元素 selections」，或你本轮新增元素的真实选择器；严禁凭空编造不存在的 #id。
2. 优先用 css / text / attr / html / js 小步精准修改，不要用整页重写给碎片任务；只有用户要求彻底重做页面结构时才用少量 html 替换。
3. 不得覆盖或撤销用户在 manual_edits 中手动改过的文案（用户手改最高优先级）。
4. mode=multi 时：把任务按互不冲突的职责拆成 2~3 个不同 role 并行（例如布局视觉师管配色卡片样式、内容结构师管文案与模块、交互逻辑师管 JS 行为），同一 selector 不要分给两个 role 改不同内容。若只是纯测试请求，roles 返回 []。
5. mode=solo 时：roles 只给 1 个角色即可。
6. tests 给 3~8 条高价值测试，紧扣用户本次修改目标和页面真实功能（例如用户让改计算器，就测填入数字点击计算后结果正确；用户让改按钮样式，就测按钮仍可点击且页面无报错、无横向溢出）。点击按钮测试不要触发不可逆外部动作，优先测页面内交互。上一轮失败的测试（test_feedback 中列出）必须包含在 tests 里以便复测验证修复效果！
7. 若 test_feedback 非空，说明上一轮有测试没过：分析失败原因（selector 不对、选择器遮挡、JS 报错、断言条件与实际文案不符等）针对性修复代码或修正错误断言，不要原样重复。
8. 精简快速输出：summary ≤40 字；每个 role 的 tasks ≤8 条（只做本次要求必需的最小修改集，不要顺手改写无关模块）；tests 只写 4~6 条最核心断言（系统会自动追加无报错/无横滚检查）。严禁把整页 HTML 包进 full_html/html 除非用户明确要求整页重做，局部 html 片段控制在 1500 字内。整个 JSON 必须控制在约 1500 token 内一次性完整输出，严禁 Markdown 围栏、注释与省略号。"""


def build_messages(*, body: dict, html: str, version: int) -> list[dict]:
    instruction = str(body.get("instruction") or "").strip()[:4000] or "优化页面细节并测试核心交互"
    branch_hint = str(body.get("branch_hint") or "").strip()[:300]
    mode = str(body.get("mode") or "multi").lower()
    dom_map = body.get("dom_map") if isinstance(body.get("dom_map"), list) else []
    selections = body.get("selections") if isinstance(body.get("selections"), list) else []
    manual_edits = body.get("manual_edits") if isinstance(body.get("manual_edits"), list) else []
    test_feedback = body.get("test_feedback")
    css_info = _clip(body.get("css_info"), 2000)

    html_view = html if len(html) <= 48000 else (html[:34000] + "\n<!-- ... 中间部分因长度省略，请基于 dom_map 精确选择器做小步修改 ... -->\n" + html[-12000:])

    user_obj = {
        "任务背景": {
            "artifact_id": body.get("artifact_id"),
            "current_version": version,
            "mode": mode,
            "round": int(body.get("round") or 1),
            "max_rounds": int(body.get("max_rounds") or 3),
            "本方案方向(branch_hint)": branch_hint or None,
        },
        "用户本次要求": instruction,
        "用户点选的元素(selections)": selections[:8],
        "用户手动修改(manual_edits)": manual_edits[:20],
        "页面真实 DOM 选择器清单(dom_map)": dom_map[:140],
        "页面主题与 CSS 变量(css_info)": css_info,
        "上一轮测试/执行失败反馈(test_feedback)": (json.dumps(test_feedback, ensure_ascii=False)[:6000] if test_feedback else None),
        "当前网页完整 HTML": html_view,
    }
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(user_obj, ensure_ascii=False)},
    ]


def plan_request(body: dict, *, llm_call: Callable, js_check=None, get_state: Callable) -> dict:
    js_check = js_check or default_js_check
    t0 = time.time()
    aid = str((body or {}).get("artifact_id") or "").strip()
    if not _ID_RE.match(aid):
        return {"ok": False, "error": "E_BAD_ID", "detail": "artifact_id 必须是 16 位小写十六进制"}
    try:
        version, html = get_state(aid)
    except KeyError:
        return {"ok": False, "error": "E_NOT_FOUND", "detail": "网页不存在或已被清理"}
    except Exception as exc:
        return {"ok": False, "error": "E_READ_FAIL", "detail": str(exc)[:200]}

    mode = str(body.get("mode") or "multi").lower()
    if mode not in ("solo", "multi"):
        mode = "multi"
    dom_map = body.get("dom_map") if isinstance(body.get("dom_map"), list) else []

    msgs = build_messages(body=body, html=html, version=version)
    raw_text = ""
    parsed = None
    last_err = ""
    for attempt in range(2):
        try:
            raw_text = llm_call(msgs, timeout=120) or ""
        except Exception as exc:
            last_err = str(exc)[:300]
            break
        parsed = extract_json_obj(raw_text)
        if parsed is not None:
            break
        last_err = "LLM 输出非合法 JSON：" + raw_text[:200]
        msgs = msgs + [
            {"role": "assistant", "content": raw_text[:8000]},
            {"role": "user", "content": "你刚才的输出不是合法 JSON。请只输出一个符合要求的 JSON 对象（含 roles 与 tests 字段），不要任何解释或 Markdown 围栏。"},
        ]

    if parsed is None:
        return {"ok": False, "error": "E_PLAN_INVALID_JSON", "detail": last_err, "raw_head": raw_text[:400], "ms": int((time.time() - t0) * 1000)}

    clean = sanitize_plan(parsed, mode, js_check, dom_map)
    return {
        "ok": True,
        "artifact_id": aid,
        "version": version,
        "mode": mode,
        "summary": clean["summary"],
        "roles": clean["roles"],
        "tests": clean["tests"],
        "dropped": clean["dropped"],
        "ms": int((time.time() - t0) * 1000),
        "edit_task_count": sum(len(r["tasks"]) for r in clean["roles"]),
    }
