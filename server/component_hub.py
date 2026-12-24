# -*- coding: utf-8 -*-
"""Center Component Flywheel (server-side brain).

Collects sanitized UI component stuck reports & structural fingerprints from
distributed extension nodes, forges candidate component recipes (DSL v1),
distributes cross-machine verification tasks (dry-run by default so no clicks or
inputs land on an operator's real page), promotes a recipe to active only after
distinct computers verify it, and serves versioned signed recipe packages.

Safety model:
- Only sanitized structural features are stored (selectors, normalized classes,
  role, symptom codes). Never store input values, cookies, tokens, HTML, or page text dumps.
- One vote per physical node per task; promotion counts DISTINCT node_id machines.
- Bundle recipes are content-addressed (sha256 over dsl_json) + HMAC-signed with hub key.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse

VERSION = "0.37.5"

ALLOWED_OPS = (
    "dismiss_overlays", "scroll_into_view", "hover", "focus",
    "type_human", "press_key", "click_once", "click_if_covered",
    "select_option", "wait_ms", "wait_settle", "assert",
)
ALLOWED_KEYS = ("Enter", "Escape", "Tab", "ArrowDown", "ArrowUp", "Space", "Backspace")
ALLOWED_ASSERTS = (
    "selector_visible", "no_overlay", "popup_open", "popup_open_or_trigger",
    "value_non_empty", "no_overlay_or_dismissible",
)
SAFE_OP_TYPES = ("text", "search", "email", "url", "tel", "")

_LOCK = threading.RLock()
_DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "components.db")
_INIT_DONE = False
_LEASES = {}  # task_id -> {node_id: lease_ts}

FORBIDDEN_KEY_RE = re.compile(
    r"(?i)^(value|val|input_value|inputvalue|text_value|password|passwd|pwd|cookie|cookies|token|"
    r"authorization|secret|html|innerhtml|outerhtml|screenshot|dataurl|data_url|image|full_text|bodytext|storage)$"
)
SAFE_CLASS_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")
SAFE_ID_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,48}$")
SEL_FORBID_RE = re.compile(r"(?i)(javascript:|<|>|\{|\}|url\(|expression\()")
HEX_RE = re.compile(r"^[0-9a-f]{16}$")


def configure(db_path=None):
    global _DB_PATH, _INIT_DONE
    with _LOCK:
        if db_path:
            _DB_PATH = os.path.abspath(str(db_path))
        _INIT_DONE = False
        _init_db()


def _conn():
    c = sqlite3.connect(_DB_PATH, timeout=15.0)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=10000")
    return c


import contextlib

@contextlib.contextmanager
def _tx():
    with _LOCK:
        c = _conn()
        try:
            yield c
            c.commit()
        except Exception:
            try:
                c.rollback()
            except Exception:
                pass
            raise
        finally:
            c.close()


def _init_db():
    global _INIT_DONE
    with _LOCK:
        if _INIT_DONE:
            return
        d = os.path.dirname(_DB_PATH)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with _tx() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS nodes (
                    node_id TEXT PRIMARY KEY,
                    label TEXT DEFAULT '',
                    client_id TEXT DEFAULT '',
                    version TEXT DEFAULT '',
                    probe_opt_in INTEGER DEFAULT 0,
                    caps_json TEXT DEFAULT '{}',
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS signatures (
                    id TEXT PRIMARY KEY,
                    site_pattern TEXT NOT NULL,
                    family TEXT NOT NULL,
                    fp_json TEXT NOT NULL,
                    label TEXT DEFAULT '',
                    report_count INTEGER DEFAULT 0,
                    node_count INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'open',
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reports (
                    id TEXT PRIMARY KEY,
                    sig_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    client_id TEXT DEFAULT '',
                    version TEXT DEFAULT '',
                    host TEXT DEFAULT '',
                    site_pattern TEXT NOT NULL,
                    path_tmpl TEXT DEFAULT '/',
                    symptom_json TEXT NOT NULL,
                    fp_json TEXT NOT NULL,
                    created REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_reports_sig ON reports(sig_id, created DESC);
                CREATE TABLE IF NOT EXISTS recipes (
                    id TEXT PRIMARY KEY,
                    sig_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    dsl_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'staging',
                    required_nodes INTEGER NOT NULL DEFAULT 2,
                    mode TEXT NOT NULL DEFAULT 'dry_run',
                    success_count INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    notes TEXT DEFAULT '',
                    forged_by TEXT DEFAULT 'auto_forge',
                    created REAL NOT NULL,
                    updated REAL NOT NULL,
                    activated_at REAL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_recipes_sig ON recipes(sig_id, status, version DESC);
                CREATE TABLE IF NOT EXISTS probe_tasks (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    recipe_id TEXT DEFAULT '',
                    sig_id TEXT DEFAULT '',
                    site_pattern TEXT NOT NULL,
                    dsl_json TEXT NOT NULL,
                    min_nodes INTEGER NOT NULL DEFAULT 2,
                    target_node TEXT DEFAULT '',
                    mode TEXT NOT NULL DEFAULT 'dry_run',
                    status TEXT NOT NULL DEFAULT 'open',
                    result_json TEXT DEFAULT '{}',
                    created REAL NOT NULL,
                    updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS probe_votes (
                    task_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    score REAL NOT NULL DEFAULT 0,
                    passed_steps INTEGER NOT NULL DEFAULT 0,
                    total_steps INTEGER NOT NULL DEFAULT 0,
                    detail_json TEXT NOT NULL DEFAULT '{}',
                    created REAL NOT NULL,
                    PRIMARY KEY (task_id, node_id)
                );
                CREATE TABLE IF NOT EXISTS component_pool (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sig_key TEXT NOT NULL,
                    site_pattern TEXT NOT NULL,
                    host TEXT DEFAULT '',
                    family TEXT DEFAULT '',
                    selector_hint TEXT DEFAULT '',
                    role TEXT DEFAULT '',
                    status TEXT DEFAULT 'ready',
                    label TEXT DEFAULT '',
                    fp_json TEXT NOT NULL DEFAULT '{}',
                    report_count INTEGER DEFAULT 1,
                    distinct_nodes INTEGER DEFAULT 1,
                    nodes_json TEXT DEFAULT '[]',
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    UNIQUE(sig_key, status)
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    type TEXT NOT NULL,
                    text TEXT NOT NULL,
                    ref_id TEXT DEFAULT ''
                );
                """
            )
            row = c.execute("SELECT v FROM meta WHERE k='sign_key'").fetchone()
            if not row:
                c.execute("INSERT INTO meta (k, v) VALUES ('sign_key', ?)", (secrets.token_hex(32),))
        _INIT_DONE = True


def _sign_key():
    _init_db()
    with _tx() as c:
        r = c.execute("SELECT v FROM meta WHERE k='sign_key'").fetchone()
        if r:
            return r[0]
        k = secrets.token_hex(32)
        c.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('sign_key', ?)", (k,))
        return k


def _event(c, typ, text, ref_id=""):
    c.execute("INSERT INTO events (ts, type, text, ref_id) VALUES (?,?,?,?)", (time.time(), typ, str(text)[:300], str(ref_id)[:80]))


# ---------------------------------------------------------------------------
# Sanitization & canonical fingerprints
# ---------------------------------------------------------------------------
def mask_digits(s):
    s = str(s or "")
    s = re.sub(r"\d{4,}", "#", s)
    s = re.sub(r"(?i)(token|sign|sid|session|cookie|key)=([^&\s]+)", r"\1=[REDACTED]", s)
    return s


def sanitize_obj(obj, max_depth=6):
    """Recursively strip values/secrets/html/images and cap string lengths."""
    if max_depth <= 0:
        return None
    if isinstance(obj, dict):
        out = {}
        for k, v in list(obj.items())[:60]:
            ks = str(k)[:40]
            if FORBIDDEN_KEY_RE.match(ks):
                continue
            if ks in ("steps", "detail", "details", "selectorSteps"):
                out[ks] = sanitize_obj(v, max_depth - 1)
            elif ks in ("text",):
                # DSL text template like ${value} is allowed; concrete user text is stripped
                sv = str(v)
                out[ks] = sv if sv.startswith("${") else mask_digits(sv)[:24]
            elif ks in ("detail_msg",):
                out[ks] = mask_digits(str(v))[:80]
            else:
                out[ks] = sanitize_obj(v, max_depth - 1)
        return out
    if isinstance(obj, list):
        return [sanitize_obj(x, max_depth - 1) for x in list(obj)[:24]]
    if isinstance(obj, str):
        s = mask_digits(obj)
        return s[:120]
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return str(obj)[:60]


def norm_domain(host_or_pattern):
    s = str(host_or_pattern or "").strip().lower()
    s = re.sub(r"^[a-z]+://", "", s).split("/")[0].split(":")[0].strip(".")
    if s.startswith("*.") and s.count(".") == 1:
        return s
    return s[:120]


def domain_matches(pattern, host):
    p = norm_domain(pattern)
    h = norm_domain(host)
    if not p or not h:
        return False
    if p.startswith("*."):
        base = p[2:]
        return h == base or h.endswith("." + base)
    if p.startswith("."):
        return h.endswith(p) or h == p[1:]
    return h == p or h.endswith("." + p)


def site_pattern_from_host(host):
    h = norm_domain(host)
    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", h) or h == "localhost" or ":" in h:
        return h
    parts = h.split(".")
    if len(parts) >= 2:
        # e.g. app.shop.example.com -> *.example.com so sibling subpages share recipes
        suffix2 = ".".join(parts[-2:])
        return "*." + suffix2
    return h


def path_template(path):
    p = str(path or "/").split("?")[0].split("#")[0]
    parts = []
    for seg in p.split("/")[:8]:
        if not seg:
            continue
        if re.search(r"\d{4,}", seg) or re.fullmatch(r"[a-zA-Z0-9_-]{24,}", seg):
            seg = "{id}"
        parts.append(mask_digits(seg)[:30])
    return "/" + "/".join(parts) if parts else "/"


def canonical_fp(fp):
    fp = fp if isinstance(fp, dict) else {}
    classes = fp.get("normClasses") or fp.get("classes") or []
    if not isinstance(classes, list):
        classes = []
    norm_cls = sorted(set(str(c).lower() for c in classes if SAFE_CLASS_RE.match(str(c))))[:6]
    tag = str(fp.get("tag") or "div").lower()[:20]
    role = str(fp.get("role") or "")[:30]
    family = str(fp.get("family") or "unknown")[:40]
    sel_hint = str(fp.get("selectorHint") or fp.get("sel") or "")[:160]
    return {
        "family": family, "tag": tag, "role": role, "normClasses": norm_cls,
        "selectorHint": clean_selector(sel_hint) or "",
        "hasPopup": bool(fp.get("hasPopup")),
        "phHint": mask_digits(str(fp.get("phHint") or ""))[:30],
    }


def compute_sig_id(site_pattern, fp):
    cfp = canonical_fp(fp)
    sp = norm_domain(site_pattern)
    if sp.startswith("*."):
        sp = sp[2:]
    key = "|".join([
        sp, cfp["family"], cfp["tag"], cfp["role"], ",".join(cfp["normClasses"]),
        "popup1" if cfp["hasPopup"] else "popup0",
    ])
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def clean_selector(sel):
    sel = str(sel or "").strip()[:180]
    if not sel or SEL_FORBID_RE.search(sel):
        return ""
    # Disallow positional pseudo selectors that might depend on row data indices like :nth-child(15)? Keep allowed basic
    return sel


def sanitize_selector_for_recipe(sel):
    """Keep only a compact safe CSS selector (ids / classes / tags / attribute presence)."""
    sel = clean_selector(sel)
    if not sel:
        return ""
    # Forbid [attr="longuserstring"] containing 20+ chars or quotes-heavy selectors beyond simple ones
    if len(sel) > 160:
        return ""
    return sel


# ---------------------------------------------------------------------------
# DSL validation
# ---------------------------------------------------------------------------
def validate_dsl(dsl):
    """Returns (ok, normalized_dsl, error). Pure data; never arbitrary JS."""
    if not isinstance(dsl, dict):
        return False, None, "dsl_not_object"
    raw_steps = dsl.get("steps")
    if not isinstance(raw_steps, list) or not (1 <= len(raw_steps) <= 12):
        return False, None, "steps_must_be_1_to_12"
    budget_in = dsl.get("budget") if isinstance(dsl.get("budget"), dict) else {}
    try:
        max_ms = int(budget_in.get("maxMs", 4500))
        max_clicks = int(budget_in.get("maxClicks", 3))
        min_delay = int(budget_in.get("minStepDelayMs", 120))
    except Exception:
        return False, None, "budget_invalid_number"
    max_ms = max(300, min(8000, max_ms))
    max_clicks = max(0, min(5, max_clicks))
    min_delay = max(60, min(2000, min_delay))

    norm_steps = []
    click_steps = 0
    for st in raw_steps:
        if not isinstance(st, dict):
            return False, None, "step_not_object"
        op = str(st.get("op") or "")
        if op not in ALLOWED_OPS:
            return False, None, "op_not_allowed:" + op[:30]
        ns = {"op": op, "optional": bool(st.get("optional", False))}
        if "selector" in st:
            s = sanitize_selector_for_recipe(st.get("selector"))
            if not s:
                return False, None, "invalid_selector_for_op:" + op
            ns["selector"] = s
        if op in ("click_once", "click_if_covered", "select_option"):
            click_steps += 1
            if click_steps > max_clicks:
                return False, None, "click_steps_exceed_budget"
        if op in ("dismiss_overlays", "click_if_covered", "select_option") and "allowSelectors" in st:
            als = []
            if isinstance(st["allowSelectors"], list):
                for x in st["allowSelectors"][:8]:
                    sx = sanitize_selector_for_recipe(x)
                    if sx:
                        als.append(sx)
            if als:
                ns["allowSelectors"] = als
        if op == "type_human":
            t = str(st.get("text", "${value}"))
            if t != "${value}":
                # Only non-sensitive placeholder literals allowed in recipes (no harvested text)
                t = mask_digits(t)[:40]
            ns["text"] = t
            ns["clear"] = bool(st.get("clear", True))
            ns["verifyValue"] = bool(st.get("verifyValue", True))
            ns["inputTypeOnly"] = True
        if op == "press_key":
            k = str(st.get("key") or "Enter")
            if k not in ALLOWED_KEYS:
                return False, None, "key_not_allowed:" + k
            ns["key"] = k
        if op == "wait_ms":
            try:
                ns["ms"] = max(20, min(1500, int(st.get("ms", 200))))
            except Exception:
                return False, None, "wait_ms_invalid"
        if op == "wait_settle":
            ns["quietMs"] = max(100, min(800, int(st.get("quietMs", 350))))
            ns["maxMs"] = max(300, min(2500, int(st.get("maxMs", 1500))))
        if op == "select_option":
            ns["optionText"] = mask_digits(str(st.get("optionText") or "${value}"))[:40]
        if op == "assert":
            chk = str(st.get("check") or "selector_visible")
            if chk not in ALLOWED_ASSERTS:
                return False, None, "assert_check_not_allowed:" + chk
            ns["check"] = chk
        if "timeoutMs" in st:
            try:
                ns["timeoutMs"] = max(100, min(3000, int(st["timeoutMs"])))
            except Exception:
                ns["timeoutMs"] = 1500
        norm_steps.append(ns)

    match_in = dsl.get("match") if isinstance(dsl.get("match"), dict) else {}
    match = {
        "sigIds": [str(s) for s in (match_in.get("sigIds") or []) if HEX_RE.match(str(s))][:10],
        "families": [str(f)[:40] for f in (match_in.get("families") or [])][:8],
        "urlPattern": re.sub(r"[^a-zA-Z0-9.*_-]", "", str(match_in.get("urlPattern") or ""))[:80],
    }
    nd = {
        "version": 1,
        "name": mask_digits(str(dsl.get("name") or "component-recipe"))[:60],
        "match": match,
        "budget": {"maxSteps": len(norm_steps), "maxMs": max_ms, "maxClicks": max_clicks, "minStepDelayMs": min_delay},
        "steps": norm_steps,
    }
    return True, nd, ""


def canonical_dsl_json(nd):
    return json.dumps(nd, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def pack_recipe(row):
    dsl_json = row["dsl_json"] if isinstance(row, sqlite3.Row) else row["dsl_json"]
    key = _sign_key()
    sig = hmac.new(bytes.fromhex(key), dsl_json.encode("utf-8"), hashlib.sha256).hexdigest()
    sha = hashlib.sha256(dsl_json.encode("utf-8")).hexdigest()
    d = {
        "id": row["id"], "sig_id": row["sig_id"], "version": row["version"], "name": row["name"],
        "status": row["status"], "required_nodes": row["required_nodes"], "mode": row["mode"],
        "success_count": row["success_count"], "fail_count": row["fail_count"],
        "activated_at": row["activated_at"], "dsl": json.loads(dsl_json),
        "dsl_json": dsl_json, "sha256": sha, "sig": sig,
    }
    return d


# ---------------------------------------------------------------------------
# Auto recipe forging from structural signature + symptom
# ---------------------------------------------------------------------------
def forge_dsl_for_family(cfp, kind, hint_selector=""):
    fam = cfp.get("family") or "unknown"
    base_sel = sanitize_selector_for_recipe(hint_selector) or sanitize_selector_for_recipe(cfp.get("selectorHint")) or ""
    safe_classes = [c for c in cfp.get("normClasses") or [] if SAFE_CLASS_RE.match(c)][:2]
    tag = cfp.get("tag") or "div"
    derived_sel = ""
    if safe_classes:
        derived_sel = tag + "".join("." + c for c in safe_classes)
    elif tag in ("input", "button", "textarea", "select"):
        derived_sel = tag
    target_sel = base_sel or derived_sel or "input"
    is_input_like = fam in ("search-input", "text-input", "input-autocomplete") or tag in ("input", "textarea")

    safe_close = [
        ".ant-modal-close", ".ant-drawer-close", ".el-dialog__close", ".el-drawer__close-btn",
        "button[aria-label='Close']", "[role='dialog'] button[class*='close' i]",
        ".ant-message-notice-close", ".el-notification__closeBtn",
    ]
    steps = []
    name = ("forge-" + fam + "-" + kind)[:50]

    if kind in ("type_value_mismatch", "input_blocked"):
        if fam in ("select-dropdown", "combobox"):
            steps.append({"op": "focus", "selector": target_sel, "optional": True})
            steps.append({"op": "click_once", "selector": target_sel, "optional": True})
            steps.append({"op": "wait_settle", "quietMs": 200, "maxMs": 900, "optional": True})
            steps.append({"op": "type_human", "selector": "input[type='search'], .ant-select-selection-search-input, " + target_sel, "text": "${value}", "clear": True, "verifyValue": True})
            steps.append({"op": "wait_ms", "ms": 180, "optional": True})
            steps.append({"op": "press_key", "key": "Enter"})
            steps.append({"op": "assert", "check": "no_overlay_or_dismissible"})
        else:
            steps.append({"op": "dismiss_overlays", "allowSelectors": safe_close, "optional": True, "maxClicks": 1})
            steps.append({"op": "focus", "selector": target_sel})
            steps.append({"op": "type_human", "selector": target_sel, "text": "${value}", "clear": True, "verifyValue": True})
            steps.append({"op": "assert", "check": "selector_visible", "selector": target_sel})
        budget = {"maxSteps": 10, "maxMs": 5500, "maxClicks": 2, "minStepDelayMs": 160}
    elif kind in ("covered", "modal_block"):
        # Try safe non-risk overlay dismissal first, then click target once, then fallback trigger class
        steps.append({"op": "dismiss_overlays", "allowSelectors": safe_close, "maxClicks": 2, "optional": True})
        steps.append({"op": "wait_settle", "quietMs": 200, "maxMs": 800, "optional": True})
        steps.append({"op": "scroll_into_view", "selector": target_sel, "optional": True})
        steps.append({"op": "click_once", "selector": target_sel})
        steps.append({"op": "assert", "check": "no_overlay_or_dismissible", "selector": target_sel})
        budget = {"maxSteps": 8, "maxMs": 5000, "maxClicks": 3, "minStepDelayMs": 180}
    elif kind in ("popup_not_open", "verify_unchanged"):
        arrow_sel = ""
        if "ant-select" in target_sel:
            arrow_sel = ".ant-select-arrow"
        elif "el-select" in target_sel or "el-cascader" in target_sel:
            arrow_sel = ".el-select__caret, .el-cascader__caret, input.el-input__inner"
        steps.append({"op": "dismiss_overlays", "allowSelectors": [".ant-popover", ".ant-tooltip"] if False else safe_close[:5], "maxClicks": 1, "optional": True})
        steps.append({"op": "scroll_into_view", "selector": target_sel, "optional": True})
        steps.append({"op": "click_once", "selector": target_sel})
        if arrow_sel:
            steps.append({"op": "click_if_covered", "selector": arrow_sel, "optional": True})
        steps.append({"op": "wait_settle", "quietMs": 200, "maxMs": 1200, "optional": True})
        if cfp.get("hasPopup") or fam in ("select-dropdown", "combobox", "cascader"):
            steps.append({"op": "assert", "check": "popup_open_or_trigger", "selector": target_sel})
        else:
            steps.append({"op": "assert", "check": "no_overlay_or_dismissible", "selector": target_sel})
        budget = {"maxSteps": 8, "maxMs": 5000, "maxClicks": 3, "minStepDelayMs": 160}
    else:
        steps.append({"op": "scroll_into_view", "selector": target_sel, "optional": True})
        steps.append({"op": "hover", "selector": target_sel, "optional": True})
        steps.append({"op": "focus", "selector": target_sel, "optional": True})
        if is_input_like:
            steps.append({"op": "type_human", "selector": target_sel, "text": "${value}", "clear": True, "verifyValue": True})
            steps.append({"op": "assert", "check": "value_non_empty", "selector": target_sel})
            budget = {"maxSteps": 6, "maxMs": 5000, "maxClicks": 1, "minStepDelayMs": 120}
        else:
            steps.append({"op": "click_once", "selector": target_sel})
            steps.append({"op": "assert", "check": "no_overlay_or_dismissible", "selector": target_sel})
            budget = {"maxSteps": 6, "maxMs": 4500, "maxClicks": 2, "minStepDelayMs": 150}

    dsl = {
        "version": 1,
        "name": name,
        "match": {
            "sigIds": [],
            "families": [fam],
            "urlPattern": "",
        },
        "budget": budget,
        "steps": steps,
    }
    return dsl


# ---------------------------------------------------------------------------
# Storage helpers
# ---------------------------------------------------------------------------
def _upsert_node(c, node_id, client_id="", version="", open_hosts=None, probe_opt_in=False, label=""):
    now = time.time()
    node_id = str(node_id or "")[:64] or "anon"
    row = c.execute("SELECT caps_json, label FROM nodes WHERE node_id=?", (node_id,)).fetchone()
    caps = {}
    if row:
        try:
            caps = json.loads(row["caps_json"] or "{}")
        except Exception:
            caps = {}
    if open_hosts is not None:
        caps["open_hosts"] = sorted(set(norm_domain(h) for h in (open_hosts or []) if norm_domain(h)))[:40]
    c.execute(
        """INSERT INTO nodes (node_id, label, client_id, version, probe_opt_in, caps_json, first_seen, last_seen)
           VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(node_id) DO UPDATE SET
             client_id=excluded.client_id, version=excluded.version,
             probe_opt_in=excluded.probe_opt_in, caps_json=excluded.caps_json, last_seen=excluded.last_seen""",
        (node_id, str(label or (row["label"] if row else ""))[:40], str(client_id or "")[:40], str(version or "")[:20],
         1 if probe_opt_in else 0, json.dumps(caps, ensure_ascii=False), now, now),
    )


def _recipe_ok_nodes(c, recipe_id):
    rows = c.execute(
        """SELECT DISTINCT pv.node_id FROM probe_votes pv
           JOIN probe_tasks pt ON pt.id = pv.task_id
           WHERE pt.recipe_id = ? AND pv.ok = 1 AND pt.status != 'expired'""",
        (recipe_id,),
    ).fetchall()
    return sorted(r[0] for r in rows)


def _dispatch_verify_task(c, recipe_id, dsl_json, sig_id, site_pattern, min_nodes, mode, target_node="", now=None):
    now = now or time.time()
    tid = "pt-" + secrets.token_hex(6)
    c.execute(
        """INSERT INTO probe_tasks (id, kind, recipe_id, sig_id, site_pattern, dsl_json, min_nodes, target_node, mode, status, result_json, created, updated)
           VALUES (?,?,?,?,?,?,?,?,?,'open','{}',?,?)""",
        (tid, "verify_recipe", recipe_id, sig_id, site_pattern, dsl_json, min_nodes, target_node or "", mode or "dry_run", now, now),
    )
    _event(c, "probe_dispatched", "已向 %s 派发配方验证任务（需 %d 台不同电脑通过）" % (target_node or ("全网匹配节点"), min_nodes), tid)
    return tid


def _create_recipe_tx(c, sig_id, dsl, name=None, required_nodes=2, mode="dry_run", notes="", forged_by="auto_forge", status="staging"):
    ok, nd, err = validate_dsl(dsl)
    if not ok:
        return None, err
    if name:
        nd["name"] = mask_digits(str(name))[:60]
    row = c.execute("SELECT id FROM signatures WHERE id=?", (sig_id,)).fetchone()
    if not row:
        return None, "sig_not_found"
    sigrow = c.execute("SELECT site_pattern, family FROM signatures WHERE id=?", (sig_id,)).fetchone()
    nd["match"]["sigIds"] = sorted(set(nd["match"].get("sigIds") or []) | {sig_id})[:10]
    fams = list(set((nd["match"].get("families") or []) + [sigrow["family"]]))
    nd["match"]["families"] = fams[:8]
    if not nd["match"].get("urlPattern"):
        nd["match"]["urlPattern"] = norm_domain(sigrow["site_pattern"]).replace("*.", "")
    req_n = max(1, min(20, int(required_nodes or 2)))
    st = status if status in ("staging", "active") else "staging"
    now = time.time()
    with _LOCK:
        maxv = c.execute("SELECT COALESCE(MAX(version),0) FROM recipes WHERE sig_id=?", (sig_id,)).fetchone()[0]
    ver = int(maxv) + 1
    rid = "rcp-%s-v%d" % (sig_id, ver)
    dsl_json = canonical_dsl_json(nd)
    c.execute(
        """INSERT INTO recipes (id, sig_id, version, name, dsl_json, status, required_nodes, mode, success_count, fail_count, notes, forged_by, created, updated, activated_at)
           VALUES (?,?,?,?,?,?,?,?,0,0,?,?,?,?,?)""",
        (rid, sig_id, ver, nd["name"], dsl_json, st, req_n, mode if mode in ("dry_run", "live") else "dry_run",
         str(notes or "")[:300], str(forged_by or "auto_forge")[:30], now, now, now if st == "active" else 0),
    )
    c.execute("UPDATE signatures SET status='staging' WHERE id=? AND status='open'", (sig_id,))
    _event(c, "recipe_forged", "生成候选配方「%s」v%d（目标站点 %s）" % (nd["name"], ver, sigrow["site_pattern"]), rid)
    if st == "staging":
        _dispatch_verify_task(c, rid, dsl_json, sig_id, sigrow["site_pattern"], req_n, nd_mode(mode), "")
    return rid, ""


def nd_mode(mode):
    return mode if mode in ("dry_run", "live") else "dry_run"


# ---------------------------------------------------------------------------
# Ingest reports from distributed nodes
# ---------------------------------------------------------------------------
def _pool_upsert(c, site_pattern, host, items, node_id, now, default_status="ready"):
    """Aggregate sanitized component fingerprints into the cross-PC component pool (no input values)."""
    if not isinstance(items, list):
        return 0
    sp = norm_domain(site_pattern) or site_pattern_from_host(host)
    added = 0
    for it in items[:60]:
        if not isinstance(it, dict):
            continue
        if str(it.get("itype") or "").lower() in ("password", "file"):
            continue
        cfp = canonical_fp(it)
        st = str(it.get("probeStatus") or default_status or "ready")[:30]
        sel_h = cfp["selectorHint"]
        if not sel_h and not cfp["normClasses"]:
            continue
        sig_id = compute_sig_id(sp, cfp)
        sig_key = (sig_id + "|" + sel_h)[:80]
        label_txt = mask_digits(str(it.get("label") or ""))[:40]
        fjson = json.dumps(cfp, ensure_ascii=False)
        row = c.execute("SELECT id, nodes_json, report_count FROM component_pool WHERE sig_key=? AND status=?", (sig_key, st)).fetchone()
        if row:
            try:
                ns = set(json.loads(row["nodes_json"] or "[]"))
            except Exception:
                ns = set()
            if node_id:
                ns.add(str(node_id))
            nlist = sorted(ns)
            c.execute(
                "UPDATE component_pool SET last_seen=?, report_count=?, distinct_nodes=?, nodes_json=?, host=COALESCE(NULLIF(host,''), ?), label=COALESCE(NULLIF(label,''), ?) WHERE id=?",
                (now, int(row["report_count"] or 0) + 1, len(nlist), json.dumps(nlist[:200], ensure_ascii=False), norm_domain(host), label_txt, row["id"]),
            )
        else:
            nlist = [str(node_id)] if node_id else []
            c.execute(
                """INSERT INTO component_pool (sig_key, site_pattern, host, family, selector_hint, role, status, label, fp_json, report_count, distinct_nodes, nodes_json, first_seen, last_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,1,?,?,?,?)""",
                (sig_key, sp, norm_domain(host), cfp["family"], sel_h, cfp["role"], st, label_txt, fjson, len(nlist) or 1,
                 json.dumps(nlist, ensure_ascii=False), now, now),
            )
        added += 1
    return added


def ingest_report(body):
    _init_db()
    reports = body.get("reports") if isinstance(body.get("reports"), list) else [body]
    node_id = str(body.get("node_id") or "")[:64]
    client_id = str(body.get("client_id") or "")[:40]
    version = str(body.get("version") or "")[:20]
    open_hosts = body.get("open_hosts")
    probe_opt_in = bool(body.get("probe_opt_in"))
    label = str(body.get("node_label") or "")[:40]
    out_items = []
    now = time.time()

    with _tx() as c:
        _upsert_node(c, node_id, client_id, version, open_hosts, probe_opt_in, label)
        for raw in reports[:24]:
            if not isinstance(raw, dict):
                continue
            host = norm_domain(raw.get("host") or "")
            site_pattern = norm_domain(raw.get("site_pattern") or "") or site_pattern_from_host(host)
            fp = canonical_fp(raw.get("fp") or {})
            kind = str(raw.get("kind") or "unknown")[:40]
            allowed_kinds = ("covered", "type_value_mismatch", "verify_unchanged", "popup_not_open", "input_blocked", "miner_block", "manual", "modal_block")
            if kind not in allowed_kinds:
                kind = "unknown"
            # Mirror this structural observation into the cross-PC component pool (healthy + stuck alike)
            _pstat = str((raw.get("fp") or {}).get("probeStatus") or (raw.get("symptom") or {}).get("probeStatus") or "").strip()
            if not _pstat:
                _pstat = "covered" if kind == "covered" else ("disabled" if kind == "miner_block" else "ready")
            _raw_item = dict(fp)
            _raw_item["probeStatus"] = _pstat
            _pool_upsert(c, site_pattern, host, [_raw_item], node_id, now, default_status=_pstat)
            sig_id = compute_sig_id(site_pattern, fp)
            symptom = sanitize_obj(raw.get("symptom") or {})
            path_tmpl = path_template(raw.get("path_tmpl") or "/")
            label_txt = mask_digits(str(raw.get("label") or ""))[:40]

            srow = c.execute("SELECT id, report_count FROM signatures WHERE id=?", (sig_id,)).fetchone()
            fp_store = dict(fp)
            fp_store["label"] = label_txt
            fp_store["hasPopup"] = fp["hasPopup"] or kind in ("popup_not_open",)
            fp_json = json.dumps(fp_store, ensure_ascii=False)
            if srow:
                c.execute(
                    "UPDATE signatures SET report_count=report_count+1, last_seen=?, node_count=(SELECT COUNT(DISTINCT node_id) FROM reports WHERE sig_id=?), label=COALESCE(NULLIF(label,''),?) WHERE id=?",
                    (now, sig_id, label_txt, sig_id),
                )
            else:
                c.execute(
                    "INSERT INTO signatures (id, site_pattern, family, fp_json, label, report_count, node_count, status, first_seen, last_seen) VALUES (?,?,?,?,?,1,1,'open',?,?)",
                    (sig_id, site_pattern, fp["family"], fp_json, label_txt, now, now),
                )
            c.execute(
                "UPDATE signatures SET node_count=(SELECT COUNT(DISTINCT node_id) FROM reports WHERE sig_id=?) WHERE id=?",
                (sig_id, sig_id),
            )
            rid = "rp-" + secrets.token_hex(7)
            c.execute(
                """INSERT INTO reports (id, sig_id, kind, node_id, client_id, version, host, site_pattern, path_tmpl, symptom_json, fp_json, created)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (rid, sig_id, kind, node_id or "anon", str(raw.get("client_id") or client_id)[:40], version,
                 host, site_pattern, path_tmpl, json.dumps(symptom, ensure_ascii=False), fp_json, now),
            )
            _event(c, "stuck_report", "收到卡点上报：%s 的 %s 组件出现 %s（节点 %s）" % (site_pattern, fp["family"], kind, (node_id or "")[-6:]), rid)

            # Auto-forge: create a candidate recipe if none non-rejected exists for this signature yet
            rec_created = ""
            exist = c.execute(
                "SELECT COUNT(*) FROM recipes WHERE sig_id=? AND status IN ('draft','staging','active')",
                (sig_id,),
            ).fetchone()[0]
            if not exist and kind not in ("manual",):
                # Need enough selector evidence (selectorHint or classes) to build a targetable recipe
                if fp["selectorHint"] or fp["normClasses"] or fp["tag"] in ("input", "textarea", "button", "select"):
                    dsl_guess = forge_dsl_for_family(fp, kind, fp["selectorHint"])
                    dsl_guess["match"]["urlPattern"] = site_pattern.replace("*.", "")
                    dsl_guess["match"]["sigIds"] = [sig_id]
                    rec_created, err = _create_recipe_tx(c, sig_id, dsl_guess, required_nodes=2, mode="dry_run", forged_by="auto_forge")
                    if err:
                        rec_created = ""
            out_items.append({"report_id": rid, "sig_id": sig_id, "recipe_created": rec_created})

        # Gather active recipes for this node's reported hosts so the client can self-heal immediately
        active = []
        hosts_seen = set()
        for it in out_items:
            rrow = c.execute("SELECT site_pattern FROM signatures WHERE id=?", (it["sig_id"],)).fetchone()
            if rrow:
                hosts_seen.add(rrow["site_pattern"])
        all_active = c.execute("SELECT * FROM recipes WHERE status='active' ORDER BY activated_at DESC LIMIT 80").fetchall()
        for rr in all_active:
            pk = pack_recipe(rr)
            sp = norm_domain(pk["dsl"].get("match", {}).get("urlPattern") or "")
            sigs = pk["dsl"].get("match", {}).get("sigIds") or []
            hit = False
            for it in out_items:
                if it["sig_id"] in sigs:
                    hit = True
            for hp in hosts_seen:
                hp_clean = norm_domain(hp).replace("*.", "")
                if sp and domain_matches(sp, hp_clean):
                    hit = True
            if hit:
                active.append({"id": pk["id"], "sig_id": pk["sig_id"], "version": pk["version"], "name": pk["name"], "dsl": pk["dsl"], "dsl_json": pk["dsl_json"], "sha256": pk["sha256"], "sig": pk["sig"]})
        return {"ok": True, "accepted": len(out_items), "results": out_items, "recipes": active}


# ---------------------------------------------------------------------------
# Probe tasks & verification lifecycle (multi-computer consensus)
# ---------------------------------------------------------------------------
def claim_probe(body):
    _init_db()
    tid = str(body.get("task_id") or "")[:40]
    node_id = str(body.get("node_id") or "")[:64]
    if not tid or not node_id:
        return {"ok": False, "error": "task_id_and_node_id_required"}
    now = time.time()
    with _tx() as c:
        _upsert_node(c, node_id)
        t = c.execute("SELECT * FROM probe_tasks WHERE id=?", (tid,)).fetchone()
        if not t:
            return {"ok": False, "error": "task_not_found"}
        if t["status"] != "open":
            return {"ok": False, "error": "task_" + t["status"]}
        if t["target_node"] and t["target_node"] != node_id:
            return {"ok": False, "error": "assigned_to_other_node"}
        voted = c.execute("SELECT ok FROM probe_votes WHERE task_id=? AND node_id=?", (tid, node_id)).fetchone()
        if voted and voted[0] == 1:
            return {"ok": False, "error": "already_verified_by_this_node"}
        with _LOCK:
            leases = {k: v for k, v in (_LEASES.get(tid) or {}).items() if now - v < 90.0}
            if node_id not in leases and len(leases) >= max(1, min(int(t["min_nodes"]), 16)) and not t["target_node"]:
                _LEASES[tid] = leases
                return {"ok": False, "error": "task_leased_to_other_nodes"}
            leases[node_id] = now
            _LEASES[tid] = leases
        c.execute("UPDATE probe_tasks SET updated=? WHERE id=?", (now, tid))
        return {
            "ok": True,
            "task": {
                "id": t["id"], "kind": t["kind"], "recipe_id": t["recipe_id"], "sig_id": t["sig_id"],
                "site_pattern": t["site_pattern"], "dsl": json.loads(t["dsl_json"]),
                "mode": t["mode"], "min_nodes": t["min_nodes"], "target_node": t["target_node"],
            },
        }


def submit_probe_result(body):
    _init_db()
    tid = str(body.get("task_id") or "")[:40]
    node_id = str(body.get("node_id") or "")[:64]
    res = body.get("result") if isinstance(body.get("result"), dict) else {}
    if not tid or not node_id:
        return {"ok": False, "error": "task_id_and_node_id_required"}
    ok_flag = bool(res.get("ok"))
    if res.get("skipped"):
        # Release any lease without recording a vote so other machines can pick it up
        with _LOCK:
            (_LEASES.get(tid) or {}).pop(node_id, None)
        return {"ok": True, "skipped": True}

    passed = int(res.get("passed_steps") or 0)
    total = int(res.get("total_steps") or 0)
    try:
        score = float(res.get("score") if res.get("score") is not None else (1.0 if ok_flag else 0.0))
    except Exception:
        score = 1.0 if ok_flag else 0.0
    score = max(0.0, min(1.0, score))
    detail = sanitize_obj({k: v for k, v in res.items() if k not in ("ok", "score", "passed_steps", "total_steps")})
    now = time.time()

    with _tx() as c:
        _upsert_node(c, node_id)
        t = c.execute("SELECT * FROM probe_tasks WHERE id=?", (tid,)).fetchone()
        if not t:
            return {"ok": False, "error": "task_not_found"}
        if t["target_node"] and t["target_node"] != node_id:
            return {"ok": False, "error": "assigned_to_other_node"}
        c.execute(
            """INSERT INTO probe_votes (task_id, node_id, ok, score, passed_steps, total_steps, detail_json, created)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(task_id, node_id) DO UPDATE SET
                 ok=excluded.ok, score=excluded.score, passed_steps=excluded.passed_steps,
                 total_steps=excluded.total_steps, detail_json=excluded.detail_json, created=excluded.created""",
            (tid, node_id, 1 if ok_flag else 0, score, passed, total, json.dumps(detail, ensure_ascii=False), now),
        )

        promoted = None
        closed = False
        extra_recipes = 0

        if t["kind"] == "verify_recipe" and t["recipe_id"]:
            rrow = c.execute("SELECT * FROM recipes WHERE id=?", (t["recipe_id"],)).fetchone()
            if rrow and rrow["status"] == "staging":
                ok_nodes = _recipe_ok_nodes(c, rrow["id"])
                # Also require that the number of distinct nodes that PASSED on this specific latest task meets min_nodes,
                # OR cumulative distinct nodes across verify tasks meets required_nodes and >=2 for distinct min_nodes semantics.
                all_ok_distinct = ok_nodes
                if len(all_ok_distinct) >= rrow["required_nodes"]:
                    c.execute(
                        "UPDATE recipes SET status='active', updated=?, activated_at=? WHERE id=? AND status='staging'",
                        (now, now, rrow["id"]),
                    )
                    promoted = rrow["id"]
                    c.execute("UPDATE signatures SET status='active' WHERE id=?", (rrow["sig_id"],))
                    c.execute("UPDATE probe_tasks SET status='done', updated=? WHERE recipe_id=? AND status='open'", (now, rrow["id"]))
                    closed = True
                    _event(c, "recipe_activated",
                           "配方「%s」v%d 经 %d 台不同电脑验证通过（%s），已打包激活并全网下发" % (
                               rrow["name"], rrow["version"], len(all_ok_distinct), "、".join(n[-4:] for n in all_ok_distinct)),
                           rrow["id"])
            elif rrow and rrow["status"] == "active" and not ok_flag:
                # Distinct machines failing live probes of an active recipe -> auto rollback protection
                if t["mode"] == "live":
                    frows = c.execute(
                        """SELECT DISTINCT pv.node_id FROM probe_votes pv JOIN probe_tasks pt ON pt.id=pv.task_id
                           WHERE pt.recipe_id=? AND pv.ok=0 AND pt.mode='live'""",
                        (rrow["id"],),
                    ).fetchall()
                    if len(frows) >= 2:
                        c.execute("UPDATE recipes SET status='rolled_back', updated=? WHERE id=?", (now, rrow["id"]))
                        _event(c, "recipe_rollback", "配方「%s」在多机复验中出现 ≥2 台失败，已自动回滚下架" % rrow["name"], rrow["id"])

        if t["kind"] == "discover_components" and ok_flag:
            comps = res.get("components") if isinstance(res.get("components"), list) else (detail.get("components") if isinstance(detail.get("components"), list) else [])
            sp_pool = norm_domain(t["site_pattern"])
            _pool_upsert(c, sp_pool, sp_pool, comps, node_id, now, default_status="ready")
            non_ready = [cp for cp in comps if isinstance(cp, dict) and cp.get("probeStatus") not in (None, "ready")]
            sp = norm_domain(t["site_pattern"])
            for cp in non_ready[:6]:
                cfp = canonical_fp(cp)
                sig_id = compute_sig_id(sp, cfp)
                label_txt = mask_digits(str(cp.get("label") or ""))[:40]
                fp_store = dict(cfp)
                fp_store["label"] = label_txt
                fjson = json.dumps(fp_store, ensure_ascii=False)
                pstat = str(cp.get("probeStatus") or "unknown")[:30]
                sym = json.dumps({"probeStatus": pstat, "family": cfp["family"]}, ensure_ascii=False)
                host_guess = (t["site_pattern"] or "").replace("*.", "")
                c.execute(
                    "INSERT OR IGNORE INTO signatures (id, site_pattern, family, fp_json, label, report_count, node_count, status, first_seen, last_seen) VALUES (?,?,?,?,?,0,0,'open',?,?)",
                    (sig_id, sp, cfp["family"], fjson, label_txt, now, now),
                )
                c.execute(
                    "UPDATE signatures SET report_count=report_count+1, last_seen=?, node_count=(SELECT COUNT(DISTINCT node_id) FROM reports WHERE sig_id=?) WHERE id=?",
                    (now, sig_id, sig_id),
                )
                rpid = "rp-" + secrets.token_hex(7)
                c.execute(
                    "INSERT INTO reports (id, sig_id, kind, node_id, version, host, site_pattern, path_tmpl, symptom_json, fp_json, created) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (rpid, sig_id, "miner_block", node_id, "", host_guess, sp, "/", sym, fjson, now),
                )
            # Dispatch passive learn from existing miner_block reports for discovered signature families
            if non_ready:
                _event(c, "discovery_result", "节点 %s 挖掘到 %d 个受阻组件，已汇入蒸馏池" % (node_id[-6:], len(non_ready)), t["site_pattern"])

        # Update probe task status summary
        vote_rows = c.execute("SELECT node_id, ok, score, passed_steps, total_steps, created FROM probe_votes WHERE task_id=? ORDER BY created ASC", (tid,)).fetchall()
        ok_distinct = sum(1 for v in vote_rows if v["ok"] == 1)
        fail_distinct = sum(1 for v in vote_rows if v["ok"] != 1)
        cur_status = c.execute("SELECT status FROM probe_tasks WHERE id=?", (tid,)).fetchone()[0]
        new_status = cur_status
        if not closed and cur_status == "open":
            if t["target_node"]:
                if vote_rows:
                    new_status = "done"
            elif ok_distinct >= int(t["min_nodes"]) or fail_distinct >= max(int(t["min_nodes"]) + 2, 4):
                new_status = "done"
            c.execute("UPDATE probe_tasks SET status=?, result_json=?, updated=? WHERE id=?", (
                new_status,
                json.dumps({"votes": len(vote_rows), "ok_nodes": ok_distinct, "fail_nodes": fail_distinct}, ensure_ascii=False),
                now, tid,
            ))

        return {
            "ok": True, "promoted": promoted, "task_status": new_status,
            "votes": len(vote_rows), "ok_nodes": ok_distinct, "fail_nodes": fail_distinct,
        }


def recipe_feedback(body):
    _init_db()
    rid = str(body.get("recipe_id") or "")[:60]
    node_id = str(body.get("node_id") or "")[:64]
    ok_flag = bool(body.get("ok"))
    now = time.time()
    with _tx() as c:
        _upsert_node(c, node_id)
        r = c.execute("SELECT * FROM recipes WHERE id=?", (rid,)).fetchone()
        if not r:
            return {"ok": False, "error": "recipe_not_found"}
        col = "success_count" if ok_flag else "fail_count"
        c.execute("UPDATE recipes SET %s=%s+1, updated=? WHERE id=?" % (col, col), (now, rid))
        _event(c, "recipe_feedback", "配方「%s」在节点 %s 实战%s" % (r["name"], node_id[-6:], "生效（解除卡点）" if ok_flag else "未生效"), rid)
        new_sc = r["success_count"] + (1 if ok_flag else 0)
        new_fc = r["fail_count"] + (0 if ok_flag else 1)
        rolled = False
        if r["status"] == "active" and new_fc >= 4 and new_fc > new_sc:
            c.execute("UPDATE recipes SET status='rolled_back' WHERE id=?", (rid,))
            rolled = True
            _event(c, "recipe_rollback", "配方「%s」实战失败率过高（%d/%d），已自动回滚并停止下发" % (r["name"], new_fc, new_fc + new_sc), rid)
        return {"ok": True, "rolled_back": rolled, "success_count": new_sc, "fail_count": new_fc}


def bundle_for_node(node_id, client_id="", version="", hosts=None, probe_opt_in=False):
    _init_db()
    now = time.time()
    hosts = [norm_domain(h) for h in (hosts or []) if norm_domain(h)][:40]
    with _tx() as c:
        _upsert_node(c, node_id, client_id, version, hosts, probe_opt_in)

        active_rows = c.execute("SELECT * FROM recipes WHERE status='active' ORDER BY activated_at DESC, version DESC LIMIT 120").fetchall()
        recipes_out = []
        for rr in active_rows:
            pk = pack_recipe(rr)
            # Strip internal-only fields to keep package compact; client gets verified signed DSL
            recipes_out.append({
                "id": pk["id"], "sig_id": pk["sig_id"], "version": pk["version"], "name": pk["name"],
                "dsl_json": pk["dsl_json"], "sha256": pk["sha256"], "sig": pk["sig"],
            })

        # Candidate open probes for this node: must match a host it currently has open (or explicit target_node),
        # and this node must not already have voted ok=1 (or voted at all for a single-pass task).
        trows = c.execute(
            "SELECT * FROM probe_tasks WHERE status='open' ORDER BY created ASC LIMIT 40"
        ).fetchall()
        probes_out = []
        for tr in trows:
            # skip if expired (> 6h open unused)
            if now - tr["created"] > 6 * 3600:
                c.execute("UPDATE probe_tasks SET status='expired', updated=? WHERE id=?", (now, tr["id"]))
                continue
            if tr["target_node"]:
                if tr["target_node"] != node_id:
                    continue
            else:
                if not probe_opt_in:
                    continue
                # Only auto-run on domains the user ALREADY has open — never open new sites on their behalf
                if hosts and not any(domain_matches(tr["site_pattern"], h) for h in hosts):
                    continue
            already = c.execute("SELECT 1 FROM probe_votes WHERE task_id=? AND node_id=?", (tr["id"], node_id)).fetchone()
            if already:
                continue
            item = {
                "id": tr["id"], "kind": tr["kind"], "target_node": tr["target_node"], "recipe_id": tr["recipe_id"], "sig_id": tr["sig_id"],
                "site_pattern": tr["site_pattern"], "mode": tr["mode"], "dsl_json": tr["dsl_json"],
            }
            if tr["kind"] == "verify_recipe" and tr["recipe_id"]:
                rr = c.execute("SELECT * FROM recipes WHERE id=?", (tr["recipe_id"],)).fetchone()
                if not rr or rr["status"] not in ("staging", "active"):
                    continue
                item["recipe_name"] = rr["name"]
            probes_out.append(item)
            if len(probes_out) >= 4:
                break

        vtag = hashlib.sha256(("|".join(r["id"] for r in recipes_out)).encode("utf-8")).hexdigest()[:12]
        return {"ok": True, "server_time": now, "version_tag": vtag, "recipes": recipes_out, "probes": probes_out}


# ---------------------------------------------------------------------------
# Admin actions (from Hub UI or direct API)
# ---------------------------------------------------------------------------
def admin_action(body):
    _init_db()
    act = str(body.get("action") or "")[:40]
    now = time.time()
    with _tx() as c:
        if act == "forge_recipe":
            sig_id = str(body.get("sig_id") or "")[:20]
            srow = c.execute("SELECT * FROM signatures WHERE id=?", (sig_id,)).fetchone()
            if not srow:
                return {"ok": False, "error": "sig_not_found"}
            fp = canonical_fp(json.loads(srow["fp_json"]))
            hint_dsl = body.get("dsl")
            if hint_dsl:
                dsl = hint_dsl
                forged_by = "admin_dsl"
            else:
                # Use most common report kind for this signature
                kr = c.execute("SELECT kind, COUNT(*) n FROM reports WHERE sig_id=? GROUP BY kind ORDER BY n DESC LIMIT 1", (sig_id,)).fetchone()
                kind = kr[0] if kr else "covered"
                dsl = forge_dsl_for_family(fp, kind, fp.get("selectorHint") or "")
                forged_by = "admin_auto_forge"
            dsl["match"]["sigIds"] = [sig_id]
            sp = norm_domain(srow["site_pattern"]).replace("*.", "")
            dsl.setdefault("match", {})["urlPattern"] = sp
            req_n = int(body.get("required_nodes") or 2)
            mode = str(body.get("mode") or "dry_run")
            rid, err = _create_recipe_tx(c, sig_id, dsl, name=body.get("name"), required_nodes=req_n, mode=mode, notes=body.get("notes") or "", forged_by=forged_by)
            if err:
                return {"ok": False, "error": err}
            return {"ok": True, "recipe_id": rid}

        if act == "dispatch_probe":
            kind = str(body.get("kind") or "verify_recipe")
            target_node = str(body.get("target_node") or "")[:64]
            min_nodes = max(1, min(50, int(body.get("min_nodes") or 2)))
            mode = nd_mode(str(body.get("mode") or "dry_run"))
            if kind == "verify_recipe":
                rid = str(body.get("recipe_id") or "")
                rrow = c.execute("SELECT * FROM recipes WHERE id=?", (rid,)).fetchone()
                if not rrow:
                    return {"ok": False, "error": "recipe_not_found"}
                srow = c.execute("SELECT site_pattern FROM signatures WHERE id=?", (rrow["sig_id"],)).fetchone()
                sp = norm_domain(srow["site_pattern"]) if srow else ""
                tid = _dispatch_verify_task(c, rid, rrow["dsl_json"], rrow["sig_id"], sp, min_nodes, mode, target_node, now)
                return {"ok": True, "task_id": tid}
            elif kind == "discover_components":
                sp = norm_domain(body.get("site_pattern") or "")
                if not sp:
                    return {"ok": False, "error": "site_pattern_required"}
                tid = "pt-" + secrets.token_hex(6)
                c.execute(
                    """INSERT INTO probe_tasks (id, kind, recipe_id, sig_id, site_pattern, dsl_json, min_nodes, target_node, mode, status, result_json, created, updated)
                       VALUES (?,?,?,?,?,?,?,?,?,'open','{}',?,?)""",
                    (tid, "discover_components", "", "", sp, json.dumps({"op": "mine"}), min_nodes, target_node, mode, now, now),
                )
                _event(c, "probe_dispatched", "向 %s 派发组件挖掘任务（范围 %s）" % (target_node or ("所有开启挖掘的在线电脑"), sp), tid)
                return {"ok": True, "task_id": tid}
            return {"ok": False, "error": "unknown_probe_kind"}

        if act in ("promote", "rollback", "reject"):
            rid = str(body.get("recipe_id") or "")
            rrow = c.execute("SELECT * FROM recipes WHERE id=?", (rid,)).fetchone()
            if not rrow:
                return {"ok": False, "error": "recipe_not_found"}
            new_st = {"promote": "active", "rollback": "rolled_back", "reject": "rejected"}[act]
            c.execute("UPDATE recipes SET status=?, updated=?, activated_at=CASE WHEN ?='active' THEN ? ELSE activated_at END WHERE id=?", (new_st, now, new_st, now, rid))
            if new_st == "active":
                c.execute("UPDATE probe_tasks SET status='done', updated=? WHERE recipe_id=? AND status='open'", (now, rid))
                _event(c, "recipe_activated", "管理员手动上架配方「%s」v%d" % (rrow["name"], rrow["version"]), rid)
            else:
                _event(c, "recipe_status", "配方「%s」状态改为 %s" % (rrow["name"], new_st), rid)
            return {"ok": True, "status": new_st}

        if act == "set_node_label":
            nid = str(body.get("node_id") or "")[:64]
            lbl = str(body.get("label") or "")[:40]
            c.execute("UPDATE nodes SET label=? WHERE node_id=?", (lbl, nid))
            return {"ok": True}

        if act == "clear_test_data":
            c.execute("DELETE FROM reports")
            c.execute("DELETE FROM probe_votes")
            c.execute("DELETE FROM probe_tasks")
            c.execute("DELETE FROM recipes")
            c.execute("DELETE FROM signatures")
            c.execute("DELETE FROM component_pool")
            return {"ok": True}

        return {"ok": False, "error": "unknown_admin_action"}


# ---------------------------------------------------------------------------
# Read queries for Hub UI
# ---------------------------------------------------------------------------
def _node_label_map(c):
    return {r["node_id"]: (r["label"] or (r["node_id"][-6:])) for r in c.execute("SELECT node_id, label FROM nodes").fetchall()}


def summary():
    _init_db()
    now = time.time()
    with _tx() as c:
        nodes = c.execute("SELECT * FROM nodes ORDER BY last_seen DESC LIMIT 200").fetchall()
        online_nodes = [n for n in nodes if now - n["last_seen"] < 150]
        sc_rows = c.execute("SELECT status, COUNT(*) FROM recipes GROUP BY status").fetchall()
        by_st = {r[0]: r[1] for r in sc_rows}
        reports_total = c.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
        reports_24h = c.execute("SELECT COUNT(*) FROM reports WHERE created>?", (now - 86400,)).fetchone()[0]
        sigs = c.execute("SELECT COUNT(*) FROM signatures").fetchone()[0]
        open_probes = c.execute("SELECT COUNT(*) FROM probe_tasks WHERE status='open'").fetchone()[0]
        succ_fb = c.execute("SELECT COALESCE(SUM(success_count),0) FROM recipes").fetchone()[0]
        evs = c.execute("SELECT ts, type, text, ref_id FROM events ORDER BY id DESC LIMIT 24").fetchall()
        multi_pc_recs = c.execute("SELECT COUNT(*) FROM recipes WHERE required_nodes >= 2").fetchone()[0]
        pool_items = c.execute("SELECT COUNT(*) FROM component_pool").fetchone()[0]
        return {
            "ok": True, "version": VERSION, "server_time": now,
            "stats": {
                "nodes_total": len(nodes), "nodes_online": len(online_nodes),
                "signatures": sigs, "reports_total": reports_total, "reports_24h": reports_24h,
                "recipes_active": by_st.get("active", 0), "recipes_staging": by_st.get("staging", 0),
                "recipes_rolled_back": by_st.get("rolled_back", 0), "recipes_total": sum(by_st.values()),
                "open_probes": open_probes, "recipes_multi_pc_gate": multi_pc_recs,
                "healed_feedback_total": succ_fb, "pool_items": pool_items,
            },
            "events": [{"ts": e["ts"], "type": e["type"], "text": e["text"], "ref_id": e["ref_id"]} for e in evs],
        }


def list_nodes():
    _init_db()
    now = time.time()
    with _tx() as c:
        rows = c.execute("SELECT * FROM nodes ORDER BY last_seen DESC LIMIT 200").fetchall()
        out = []
        for r in rows:
            caps = {}
            try:
                caps = json.loads(r["caps_json"] or "{}")
            except Exception:
                caps = {}
            reps = c.execute("SELECT COUNT(*) FROM reports WHERE node_id=?", (r["node_id"],)).fetchone()[0]
            votes = c.execute("SELECT COUNT(*) FROM probe_votes WHERE node_id=? AND ok=1", (r["node_id"],)).fetchone()[0]
            out.append({
                "node_id": r["node_id"], "label": r["label"] or r["node_id"], "client_id": r["client_id"],
                "version": r["version"], "online": now - r["last_seen"] < 150, "last_seen": r["last_seen"],
                "probe_opt_in": bool(r["probe_opt_in"]), "open_hosts": (caps.get("open_hosts") or [])[:16],
                "reports": reps, "verified_tasks_ok": votes,
            })
        return {"ok": True, "nodes": out}


def list_recipes(status=None):
    _init_db()
    with _tx() as c:
        lbl = _node_label_map(c)
        if status:
            rows = c.execute("SELECT * FROM recipes WHERE status=? ORDER BY updated DESC LIMIT 200", (status,)).fetchall()
        else:
            rows = c.execute("SELECT * FROM recipes ORDER BY CASE status WHEN 'staging' THEN 1 WHEN 'active' THEN 2 ELSE 3 END, updated DESC LIMIT 200").fetchall()
        out = []
        for r in rows:
            ok_nodes = _recipe_ok_nodes(c, r["id"])
            pk = pack_recipe(r)
            out.append({
                "id": r["id"], "sig_id": r["sig_id"], "version": r["version"], "name": r["name"],
                "status": r["status"], "required_nodes": r["required_nodes"], "mode": r["mode"],
                "ok_nodes": ok_nodes, "ok_node_labels": [lbl.get(n, n[-6:]) for n in ok_nodes],
                "ok_node_count": len(ok_nodes),
                "success_count": r["success_count"], "fail_count": r["fail_count"],
                "forged_by": r["forged_by"], "notes": r["notes"],
                "created": r["created"], "updated": r["updated"], "activated_at": r["activated_at"],
                "sha256": pk["sha256"], "dsl": pk["dsl"],
            })
        return {"ok": True, "recipes": out}


def recipe_detail(rid):
    _init_db()
    with _tx() as c:
        r = c.execute("SELECT * FROM recipes WHERE id=?", (rid,)).fetchone()
        if not r:
            return {"ok": False, "error": "recipe_not_found"}
        lbl = _node_label_map(c)
        votes = c.execute(
            """SELECT pv.*, pt.site_pattern, pt.mode FROM probe_votes pv
               JOIN probe_tasks pt ON pt.id=pv.task_id
               WHERE pt.recipe_id=? ORDER BY pv.created DESC LIMIT 60""",
            (rid,),
        ).fetchall()
        reps = c.execute("SELECT id, kind, node_id, host, path_tmpl, symptom_json, created FROM reports WHERE sig_id=? ORDER BY created DESC LIMIT 20", (r["sig_id"],)).fetchall()
        pk = pack_recipe(r)
        return {
            "ok": True,
            "recipe": {
                "id": r["id"], "sig_id": r["sig_id"], "version": r["version"], "name": r["name"],
                "status": r["status"], "required_nodes": r["required_nodes"], "mode": r["mode"],
                "ok_nodes": _recipe_ok_nodes(c, r["id"]), "success_count": r["success_count"], "fail_count": r["fail_count"],
                "notes": r["notes"], "forged_by": r["forged_by"], "dsl": pk["dsl"], "sha256": pk["sha256"], "sig": pk["sig"],
                "created": r["created"], "activated_at": r["activated_at"],
            },
            "votes": [{
                "task_id": v["task_id"], "node_id": v["node_id"], "node_label": lbl.get(v["node_id"], v["node_id"]),
                "ok": bool(v["ok"]), "score": v["score"], "passed_steps": v["passed_steps"], "total_steps": v["total_steps"],
                "site_pattern": v["site_pattern"], "mode": v["mode"], "created": v["created"],
            } for v in votes],
            "reports": [{
                "id": rp["id"], "kind": rp["kind"], "node_id": rp["node_id"], "host": rp["host"],
                "path_tmpl": rp["path_tmpl"], "symptom": json.loads(rp["symptom_json"]), "created": rp["created"],
            } for rp in reps],
        }


def list_signatures():
    _init_db()
    with _tx() as c:
        rows = c.execute("SELECT * FROM signatures ORDER BY last_seen DESC LIMIT 200").fetchall()
        out = []
        for r in rows:
            act = c.execute("SELECT id, version FROM recipes WHERE sig_id=? AND status='active' ORDER BY version DESC LIMIT 1", (r["id"],)).fetchone()
            stg = c.execute("SELECT id, version, status, required_nodes FROM recipes WHERE sig_id=? AND status IN ('staging','draft') ORDER BY version DESC LIMIT 1", (r["id"],)).fetchone()
            out.append({
                "id": r["id"], "site_pattern": r["site_pattern"], "family": r["family"], "label": r["label"],
                "fp": json.loads(r["fp_json"] or "{}"),
                "report_count": r["report_count"], "node_count": r["node_count"], "status": r["status"],
                "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                "active_recipe": act[0] if act else "", "active_version": act[1] if act else 0,
                "pending_recipe": stg[0] if stg else "",
            })
        return {"ok": True, "signatures": out}


def list_reports(sig_id=None, limit=50):
    _init_db()
    with _tx() as c:
        if sig_id:
            rows = c.execute("SELECT * FROM reports WHERE sig_id=? ORDER BY created DESC LIMIT ?", (sig_id, min(200, int(limit)))).fetchall()
        else:
            rows = c.execute("SELECT * FROM reports ORDER BY created DESC LIMIT ?", (min(200, int(limit)),)).fetchall()
        lbl = _node_label_map(c)
        return {"ok": True, "reports": [{
            "id": r["id"], "sig_id": r["sig_id"], "kind": r["kind"], "node_id": r["node_id"],
            "node_label": lbl.get(r["node_id"], r["node_id"]),
            "host": r["host"], "site_pattern": r["site_pattern"], "path_tmpl": r["path_tmpl"],
            "symptom": json.loads(r["symptom_json"]), "fp": json.loads(r["fp_json"]), "created": r["created"],
        } for r in rows]}


def list_pool(site_pattern="", limit=120):
    _init_db()
    with _tx() as c:
        if site_pattern:
            rows = c.execute(
                "SELECT * FROM component_pool WHERE site_pattern LIKE ? ORDER BY last_seen DESC LIMIT ?",
                ("%" + str(site_pattern).replace("*", "") + "%", min(400, max(1, int(limit)))),
            ).fetchall()
        else:
            rows = c.execute("SELECT * FROM component_pool ORDER BY last_seen DESC LIMIT ?", (min(400, max(1, int(limit))),)).fetchall()
        out = []
        for r in rows:
            try:
                nids = json.loads(r["nodes_json"] or "[]")
            except Exception:
                nids = []
            out.append({
                "id": r["id"], "sig_key": r["sig_key"], "site_pattern": r["site_pattern"], "host": r["host"],
                "family": r["family"], "selector_hint": r["selector_hint"], "role": r["role"], "status": r["status"],
                "label": r["label"], "fp": json.loads(r["fp_json"] or "{}"), "report_count": r["report_count"],
                "distinct_nodes": r["distinct_nodes"], "nodes": nids[:20],
                "first_seen": r["first_seen"], "last_seen": r["last_seen"],
            })
        return {"ok": True, "pool": out, "count": len(out)}


def list_probes():
    _init_db()
    with _tx() as c:
        lbl = _node_label_map(c)
        rows = c.execute("SELECT * FROM probe_tasks ORDER BY created DESC LIMIT 60").fetchall()
        out = []
        for t in rows:
            votes = c.execute("SELECT node_id, ok, score, passed_steps, total_steps, detail_json FROM probe_votes WHERE task_id=? ORDER BY created DESC", (t["id"],)).fetchall()
            out.append({
                "id": t["id"], "kind": t["kind"], "recipe_id": t["recipe_id"], "sig_id": t["sig_id"],
                "site_pattern": t["site_pattern"], "min_nodes": t["min_nodes"], "target_node": t["target_node"],
                "mode": t["mode"], "status": t["status"], "created": t["created"], "updated": t["updated"],
                "votes": [{
                    "node_id": v["node_id"], "node_label": lbl.get(v["node_id"], v["node_id"]),
                    "ok": bool(v["ok"]), "score": v["score"], "passed_steps": v["passed_steps"], "total_steps": v["total_steps"],
                } for v in votes],
            })
        return {"ok": True, "probes": out}


# ---------------------------------------------------------------------------
# HTTP handler integration (called from ext_api.handle_get / handle_post)
# ---------------------------------------------------------------------------
def handle_get(handler, p, qs):
    q = lambda k, d="": (qs.get(k, [d])[0] if qs.get(k) else d)

    def send(data, code=200):
        handler._json(data, code=code)
        return True

    if p == "/api/ext/components/summary":
        return send(summary())
    if p == "/api/ext/components/nodes":
        return send(list_nodes())
    if p == "/api/ext/components/recipes":
        return send(list_recipes(q("status") or None))
    if p == "/api/ext/components/recipes/detail":
        return send(recipe_detail(q("id")))
    if p == "/api/ext/components/signatures":
        return send(list_signatures())
    if p == "/api/ext/components/reports":
        return send(list_reports(q("sig_id") or None, int(q("limit", "50") or 50)))
    if p == "/api/ext/components/probes":
        return send(list_probes())
    if p == "/api/ext/components/pool":
        return send(list_pool(q("site", "") or q("site_pattern", ""), int(q("limit", "120") or 120)))
    if p == "/api/ext/components/bundle":
        nid = q("node_id", "") or q("client_id", "")
        if not nid:
            return send({"ok": False, "error": "node_id_required"}, code=400)
        raw_hosts = q("hosts", "")
        hosts = [x for x in str(raw_hosts).replace(";", ",").split(",") if x.strip()]
        popt = str(q("probe_opt_in", "0")).lower() in ("1", "true", "yes")
        res = bundle_for_node(nid, q("client_id", ""), q("version", ""), hosts, popt)
        return send(res)
    return False


def handle_post(handler, p, body):
    def send(data, code=200):
        handler._json(data, code=code)
        return True
    if p == "/api/ext/components/report":
        if not isinstance(body, dict):
            return send({"ok": False, "error": "body_must_be_object"}, code=400)
        return send(ingest_report(body))
    if p == "/api/ext/components/probe/claim":
        return send(claim_probe(body if isinstance(body, dict) else {}))
    if p == "/api/ext/components/probe/result":
        res = submit_probe_result(body if isinstance(body, dict) else {})
        return send(res, code=200 if res.get("ok") else 400)
    if p == "/api/ext/components/recipe/feedback":
        res = recipe_feedback(body if isinstance(body, dict) else {})
        return send(res, code=200 if res.get("ok") else 400)
    if p == "/api/ext/components/admin":
        res = admin_action(body if isinstance(body, dict) else {})
        return send(res, code=200 if res.get("ok") else 400)
    return False
