# -*- coding: utf-8 -*-
"""SPEC-004 · IM 受控发送与策略引擎（M4 / v0.37.0）。

范围：
- 策略四模式（auto / approve / draft / off，默认 approve）与策略持久化（send_policies 表）
- 草稿与审批（send_drafts 表：pending → approve/edit/reject → dispatched/sent/... / rejected / expired）
- limits 四项（maxMsgLen / minSendGapMs / dailyMaxPerPeer / burstMergeMs）与内容黑名单
- 数字硬值接地（grounding + 当前 (env_id, peer_key) facts，严格隔离）
- im_sends 账本、与 steps / idempotency 状态联动、msg_out 事件补写（INSERT OR IGNORE 精确一次）
- 对账 reconcile（精确命中 / 相似不一致 needs_reconcile / 超窗 failed / 未定 unknown）
- 纯函数 norm_for_hash / text_hash / evaluate_reconcile 与页面 im_engine.js 完全对齐

本模块绝不进入 LLM t_browser_* 工具表；所有调用方必须经过 env gate。
"""
import difflib
import hashlib
import json
import re
import time
import uuid
from decimal import Decimal, InvalidOperation

import im_store

_JOBS = None
_RS = None
_SCHEMA_READY = False
_SCHEMA_DB = None

POLICY_MODES = ("auto", "approve", "draft", "off")
READ_OPS_EXTRA = ()
DEFAULT_LIMITS = {"maxMsgLen": 500, "minSendGapMs": 8000, "dailyMaxPerPeer": 40, "burstMergeMs": 15000}
DEFAULT_POLICY = {
    "mode": "approve",
    "forbid_words": [],
    "forbid_regex": [],
    "allowed_numbers": [],
    "ungrounded_action": "draft",
    "needs_human_ttl_s": 3600,
    "limits": {},
}
# 明确零副作用错误码：取消/这些错误发生后可安全释放 failed 的幂等占位
_ZERO_SIDE_EFFECT_CODES = {
    "E_FORBIDDEN_TEXT", "E_LIMIT", "E_NO_INPUT", "E_SEND_BUTTON_NOT_FOUND",
    "E_NO_SPEC", "E_SPEC_STALE", "E_CAP_MISSING", "E_INPUT_REJECTED",
    "E_DEDUPE_REQUIRED", "E_TEXT_REQUIRED", "E_PEER_REQUIRED", "E_ENV_STATE",
    "E_PEER_MISMATCH", "E_DRAFT_REJECTED",
    # BP_STUCK_GUARD_V1
    "E_SEND_TYPED_NOT_SENT", "E_COMPOSER_CHANGED", "E_SEND_BUTTON_DISABLED", "E_COPY_BUTTON_UNAVAILABLE", "E_MANUAL_COPY_ONLY",
}
DRAFT_STATUS_MAP = {
    "confirmed": "sent",
    "unknown": "unknown",
    "cancelled": "cancelled",
    "failed": "failed",
    "typed": "typed",
    "copied": "copied",
}

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_SPACE_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# Pure helpers (JS-identical redaction & normalization)
# ---------------------------------------------------------------------------

def redact_text(s, rules=None):
    """与 im_engine.js redactText 同正则、同顺序（idcard → phone → email）。"""
    out = str(s if s is not None else "")
    lst = list(rules) if (isinstance(rules, (list, tuple)) and len(rules)) else ["phone", "email"]
    if "idcard" in lst:
        out = re.sub(r"(?<![0-9])[1-9][0-9]{16}[0-9Xx](?![0-9A-Za-z])", "[IDCARD]", out)
    if "phone" in lst:
        out = re.sub(r"(?<![0-9])(?:\+?86[-\s]?)?1[3-9][0-9]{9}(?![0-9])", "[PHONE]", out)
    if "email" in lst:
        out = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[EMAIL]", out)
    return out


def redact_rules_of(spec):
    if isinstance(spec, dict):
        priv = spec.get("privacy")
        if isinstance(priv, dict) and isinstance(priv.get("redact"), list) and priv["redact"]:
            return priv["redact"]
    return ["phone", "email"]


def norm_for_hash(text, spec=None):
    return _SPACE_RE.sub(" ", redact_text(text, redact_rules_of(spec))).strip()


def text_hash(text, spec=None):
    return "sha256:" + hashlib.sha256(norm_for_hash(text, spec).encode("utf-8")).hexdigest()


def summary_text(s, limit=60):
    return im_store.summary_text(s, limit)


def _err(code, http=400, message="", **extra):
    out = {"ok": False, "error": code, "code": code}
    if message:
        out["message"] = message
    out.update(extra)
    return out, int(http)


def _loads(s, default):
    try:
        v = json.loads(s) if isinstance(s, str) and s else default
        return v if isinstance(v, type(default)) else default
    except Exception:
        return default


# ---------------------------------------------------------------------------
# Schema & binding
# ---------------------------------------------------------------------------

def bind(jobs=None, runtime_store=None):
    global _JOBS, _RS
    if jobs is not None:
        _JOBS = jobs
    if runtime_store is not None:
        _RS = runtime_store
    _ensure_schema()


def _ensure_schema():
    global _SCHEMA_READY, _SCHEMA_DB
    im_store._conn()  # opens sqlite connection and ensures im_store tables exist
    if _SCHEMA_READY and _SCHEMA_DB is im_store._DB and im_store._DB is not None:
        return
    with im_store._tx() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS send_policies (
                env_id TEXT PRIMARY KEY,
                policy_json TEXT NOT NULL,
                updated REAL NOT NULL
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS send_drafts (
                draft_id TEXT PRIMARY KEY,
                env_id TEXT NOT NULL,
                peer_key TEXT NOT NULL,
                spec_id TEXT,
                text TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,
                source TEXT,
                reason TEXT,
                mode TEXT,
                grounding_json TEXT,
                allow_burst INTEGER DEFAULT 0,
                created REAL NOT NULL,
                updated REAL NOT NULL,
                decided_by TEXT,
                decided_at REAL,
                expires_at REAL,
                status TEXT NOT NULL,
                job_id TEXT,
                result_json TEXT
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_send_drafts_env_status ON send_drafts(env_id, status, created)")
        c.execute("""
            CREATE TABLE IF NOT EXISTS im_sends (
                send_id TEXT PRIMARY KEY,
                draft_id TEXT,
                job_id TEXT,
                env_id TEXT NOT NULL,
                client_id TEXT,
                peer_key TEXT NOT NULL,
                spec_id TEXT,
                spec_version INTEGER,
                text TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,
                idem_json TEXT,
                status TEXT NOT NULL,
                receipt_json TEXT,
                error TEXT,
                created REAL NOT NULL,
                updated REAL NOT NULL,
                finished_at REAL
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_im_sends_env_peer_time ON im_sends(env_id, peer_key, created)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_im_sends_job ON im_sends(job_id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_im_sends_dedupe ON im_sends(env_id, peer_key, dedupe_key, created)")
    _SCHEMA_READY = True
    _SCHEMA_DB = im_store._DB


# ---------------------------------------------------------------------------
# Policy CRUD & validation
# ---------------------------------------------------------------------------

def clean_policy_patch(body, base=None):
    body = body if isinstance(body, dict) else {}
    cur = dict(base) if isinstance(base, dict) else json.loads(json.dumps(DEFAULT_POLICY))
    if "mode" in body and body["mode"] is not None:
        m = str(body["mode"]).strip().lower()
        if m not in POLICY_MODES:
            return None, "mode must be one of auto|approve|draft|off"
        cur["mode"] = m
    if "forbid_words" in body and body["forbid_words"] is not None:
        fw = body["forbid_words"]
        if not isinstance(fw, list) or any(not isinstance(x, str) for x in fw):
            return None, "forbid_words must be a list of strings"
        cur["forbid_words"] = [x for x in fw if x][:200]
    if "forbid_regex" in body and body["forbid_regex"] is not None:
        fr = body["forbid_regex"]
        if not isinstance(fr, list) or any(not isinstance(x, str) for x in fr):
            return None, "forbid_regex must be a list of strings"
        cur["forbid_regex"] = [x for x in fr if x][:200]
    if "allowed_numbers" in body and body["allowed_numbers"] is not None:
        an = body["allowed_numbers"]
        if not isinstance(an, list):
            return None, "allowed_numbers must be a list"
        cur["allowed_numbers"] = [str(x) for x in an if str(x).strip()][:200]
    if "ungrounded_action" in body and body["ungrounded_action"] is not None:
        ua = str(body["ungrounded_action"]).strip().lower()
        if ua not in ("draft", "reject"):
            return None, "ungrounded_action must be draft or reject"
        cur["ungrounded_action"] = ua
    if "needs_human_ttl_s" in body and body["needs_human_ttl_s"] is not None:
        try:
            ttl = float(body["needs_human_ttl_s"])
            if ttl <= 0:
                return None, "needs_human_ttl_s must be > 0"
            cur["needs_human_ttl_s"] = max(1.0, min(7 * 86400.0, ttl))
        except Exception:
            return None, "needs_human_ttl_s must be a number"
    if "limits" in body and body["limits"] is not None:
        lm = body["limits"]
        if not isinstance(lm, dict):
            return None, "limits must be an object"
        base_lm = dict(cur.get("limits") or {})
        for k in DEFAULT_LIMITS:
            if k in lm and lm[k] is not None:
                try:
                    v = float(lm[k])
                    if v < 0:
                        return None, "limit %s must be >= 0" % k
                    base_lm[k] = int(v) if v.is_integer() else v
                except Exception:
                    return None, "limit %s must be a number" % k
        cur["limits"] = base_lm
    return cur, None


def get_policy(env_id):
    _ensure_schema()
    stored = None
    if env_id:
        with im_store._LOCK:
            row = im_store._conn().execute("SELECT policy_json FROM send_policies WHERE env_id=?", (str(env_id),)).fetchone()
        if row:
            stored = _loads(row["policy_json"], {})
    pol, _ = clean_policy_patch(stored or {}, base=DEFAULT_POLICY)
    return pol or dict(DEFAULT_POLICY)


def set_policy(env_id, patch):
    pol, err = clean_policy_patch(patch, base=get_policy(env_id))
    if err:
        return None, err
    now = time.time()
    with im_store._tx() as c:
        c.execute("INSERT INTO send_policies(env_id, policy_json, updated) VALUES(?,?,?) "
                  "ON CONFLICT(env_id) DO UPDATE SET policy_json=excluded.policy_json, updated=excluded.updated",
                  (str(env_id), im_store.canonical_json(pol), now))
    return pol, None


def effective_limits(spec, policy):
    out = dict(DEFAULT_LIMITS)
    for src in ((spec or {}).get("limits"), (policy or {}).get("limits")):
        if isinstance(src, dict):
            for k in DEFAULT_LIMITS:
                if k in src and src[k] is not None:
                    try:
                        v = float(src[k])
                        if v >= 0:
                            out[k] = int(v) if v.is_integer() else v
                    except Exception:
                        pass
    return out


# ---------------------------------------------------------------------------
# Limits, blacklist, grounding
# ---------------------------------------------------------------------------

def check_limits(env_id, peer_key, text, limits, exclude_send_id=None, now=None):
    """返回 None（通过）或 {code, http, limit, ...}。limits 值为 0 或负数表示关闭该限制（burstMergeMs <=0 关闭合并）。"""
    now = float(now if now is not None else time.time())
    _ensure_schema()
    mx = limits.get("maxMsgLen", 500)
    if mx and mx > 0 and len(str(text).strip()) > int(mx):
        return {"code": "E_LIMIT", "http": 429, "limit": "maxMsgLen", "max": mx, "actual": len(str(text).strip())}

    gap = limits.get("minSendGapMs", 8000)
    day_max = limits.get("dailyMaxPerPeer", 40)
    burst = limits.get("burstMergeMs", 15000)
    with im_store._LOCK:
        c = im_store._conn()
        if (gap and gap > 0) or (day_max and day_max > 0) or (burst and burst > 0):
            q = ("SELECT send_id, status, created, finished_at FROM im_sends "
                 "WHERE env_id=? AND peer_key=? AND status IN ('dispatched','sent','confirmed','unknown')")
            rows = c.execute(q, (env_id, peer_key)).fetchall()

    if gap and gap > 0:
        last_fin = 0.0
        for r in rows:
            if exclude_send_id and r["send_id"] == exclude_send_id:
                continue
            ft = float(r["finished_at"] or 0)
            # 仍在执行（dispatched 未 finished）也算占用间隔（保守防并发）
            if not ft and r["status"] == "dispatched":
                ft = now
            if ft > last_fin:
                last_fin = ft
        gap_ms = (now - last_fin) * 1000.0
        if last_fin and gap_ms < float(gap):
            return {"code": "E_LIMIT", "http": 429, "limit": "minSendGapMs", "max": gap,
                    "retry_after_ms": int(float(gap) - gap_ms)}

    if day_max and day_max > 0:
        cutoff = now - 86400.0
        cnt = 0
        for r in rows:
            if exclude_send_id and r["send_id"] == exclude_send_id:
                continue
            if float(r["created"] or 0) >= cutoff:
                cnt += 1
        # 草稿 pending 不占已发送配额，只计已进入发送流程的条目（dispatched/sent/confirmed/unknown）
        if cnt >= int(day_max):
            return {"code": "E_LIMIT", "http": 429, "limit": "dailyMaxPerPeer", "max": day_max, "actual": cnt}

    burst_forced = False
    if burst and burst > 0:
        last_ok = 0.0
        for r in rows:
            if exclude_send_id and r["send_id"] == exclude_send_id:
                continue
            if r["status"] == "confirmed":
                ft = float(r["finished_at"] or r["created"] or 0)
                if ft > last_ok:
                    last_ok = ft
        if last_ok and (now - last_ok) * 1000.0 < float(burst):
            burst_forced = True
    return {"code": None, "burst_forced": burst_forced} if burst_forced else None


def check_blacklist(text, policy):
    t = str(text or "")
    low = t.lower()
    for w in (policy.get("forbid_words") or []):
        w = str(w)
        if w and w.lower() in low:
            return {"word": summary_text(w, 30)}
    for rx in (policy.get("forbid_regex") or []):
        try:
            m = re.search(str(rx), t)
            if m:
                return {"regex": summary_text(str(rx), 60)}
        except Exception:
            continue
    return None


def _collect_numbers(v, out):
    if v is None:
        return
    if isinstance(v, (int, float)):
        out.add(Decimal(str(v)))
        return
    if isinstance(v, dict):
        for vv in v.values():
            _collect_numbers(vv, out)
        return
    if isinstance(v, (list, tuple, set)):
        for vv in v:
            _collect_numbers(vv, out)
        return
    for tok in _NUM_RE.findall(str(v)):
        try:
            out.add(Decimal(tok))
        except InvalidOperation:
            pass


def grounding_info(text, grounding, policy, env_id, peer_key):
    allowed = set()
    _collect_numbers(grounding, allowed)
    _collect_numbers(policy.get("allowed_numbers") or [], allowed)
    try:
        fmap, _flist = im_store.get_facts_map(env_id, peer_key)
        for kind, entry in (fmap or {}).items():
            _collect_numbers(kind, allowed)
            if isinstance(entry, dict):
                _collect_numbers(entry.get("value"), allowed)
            else:
                _collect_numbers(entry, allowed)
    except Exception:
        pass
    toks = _NUM_RE.findall(str(text or ""))
    ung = []
    seen = set()
    for tok in toks:
        try:
            d = Decimal(tok)
        except InvalidOperation:
            continue
        if d not in allowed and tok not in seen:
            ung.append(tok)
            seen.add(tok)
    return {"grounded": not ung, "ungrounded_numbers": ung}


# ---------------------------------------------------------------------------
# DB rows: im_sends & send_drafts
# ---------------------------------------------------------------------------

def _public_send(row, include_text=False):
    if row is None:
        return None
    d = dict(row)
    out = {
        "send_id": d["send_id"], "draft_id": d.get("draft_id"), "job_id": d.get("job_id"),
        "env_id": d["env_id"], "peer_key": d["peer_key"], "spec_id": d.get("spec_id"),
        "text_hash": d.get("text_hash"), "preview": summary_text(d.get("text") or "", 40),
        "dedupe_key": d.get("dedupe_key"), "status": d.get("status"),
        "receipt": _loads(d.get("receipt_json"), {}), "error": d.get("error") or "",
        "created": d.get("created"), "updated": d.get("updated"), "finished_at": d.get("finished_at"),
    }
    if include_text:
        out["text"] = d.get("text") or ""
    return out


def _public_draft(row):
    if row is None:
        return None
    d = dict(row)
    return {
        "draft_id": d["draft_id"], "env_id": d["env_id"], "peer_key": d["peer_key"],
        "spec_id": d.get("spec_id"), "text": d.get("text") or "", "text_hash": d.get("text_hash"),
        "summary": summary_text(d.get("text") or "", 60),
        "dedupe_key": d.get("dedupe_key"), "source": d.get("source"), "reason": d.get("reason"),
        "mode": d.get("mode"), "grounding": _loads(d.get("grounding_json"), []),
        "allow_burst": bool(d.get("allow_burst")), "created": d.get("created"), "updated": d.get("updated"),
        "decided_by": d.get("decided_by"), "decided_at": d.get("decided_at"), "expires_at": d.get("expires_at"),
        "status": d.get("status"), "job_id": d.get("job_id"),
        "result": _loads(d.get("result_json"), {}),
    }


def _draft_row(draft_id):
    with im_store._LOCK:
        return im_store._conn().execute("SELECT * FROM send_drafts WHERE draft_id=?", (str(draft_id),)).fetchone()


def _send_row_by(where_sql, args):
    with im_store._LOCK:
        r = im_store._conn().execute("SELECT * FROM im_sends WHERE " + where_sql + " LIMIT 1", tuple(args)).fetchone()
    return dict(r) if r else None


def _get_draft(draft_id, sync=True):
    _ensure_schema()
    r = _draft_row(draft_id)
    if r is None:
        return None
    d = dict(r)
    now = time.time()
    if sync:
        if d["status"] == "pending" and d.get("expires_at") and now > float(d["expires_at"]):
            with im_store._tx() as c:
                c.execute("UPDATE send_drafts SET status='expired', updated=? WHERE draft_id=? AND status='pending'", (now, d["draft_id"]))
            d["status"] = "expired"
        elif d.get("job_id") and d["status"] in ("dispatched", "sent", "unknown", "typed", "copied", "failed") and not (_sg_loads(d.get("result_json"), {}).get("reopened")):
            sr = _send_row_by("job_id=?", (d["job_id"],))
            if sr:
                st = sr["status"]
                if st != d["status"]:
                    new_dstat = DRAFT_STATUS_MAP.get(st, "dispatched")
                    with im_store._tx() as c:
                        c.execute("UPDATE send_drafts SET status=?, updated=? WHERE draft_id=? AND status<>?",
                                  (new_dstat, now, d["draft_id"], "rejected"))
                    d["status"] = new_dstat
    return d


def get_send(send_id=None, job_id=None, sync=True):
    _ensure_schema()
    row = _send_row_by("send_id=?", (send_id,)) if send_id else _send_row_by("job_id=?", (job_id,))
    if row is None:
        return None
    if sync and row["status"] in ("pending", "dispatched") and row.get("job_id") and _RS is not None:
        try:
            st = _RS.step_get(row["job_id"])
            if st and (st.get("status") in ("confirmed", "completed", "failed", "cancelled", "unknown")):
                res = st.get("result") if isinstance(st.get("result"), dict) else {}
                if not res and st.get("receipt"):
                    res = {"ok": st.get("status") in ("confirmed", "completed"), "receipt": st.get("receipt")}
                outcome, receipt, err_s = derive_outcome(res, st.get("status"))
                _apply_send_outcome(row, outcome, receipt, err_s, res)
                row = _send_row_by("send_id=?", (row["send_id"],))
        except Exception:
            pass
    return row


def add_todo_im(env_id, peer_key, reason, question):
    with im_store._tx() as c:
        c.execute("INSERT INTO todos(env_id,peer_key,reason,question,created,status) VALUES(?,?,?,?,?,'open')",
                  (env_id, peer_key, summary_text(reason, 80), summary_text(question, 120), time.time()))


# ---------------------------------------------------------------------------
# Result mapping & ledger hooks (called from ext_api)
# ---------------------------------------------------------------------------

def _receipt_state_of(res):
    if _RS is not None:
        try:
            return _RS.receipt_state(res)
        except Exception:
            pass
    rc = (res or {}).get("receipt")
    if isinstance(rc, dict):
        return rc.get("state")
    if isinstance(rc, str) and rc:
        return rc
    return None


def derive_outcome(res, step_status=None):
    """返回 (im_sends_status, receipt_dict, error_str)。与 SPEC-004 §5.1 对齐。"""
    res = res if isinstance(res, dict) else {}
    rc = _receipt_state_of(res)
    rc_d = res.get("receipt") if isinstance(res.get("receipt"), dict) else ({"state": rc} if rc else {})
    err_s = str(res.get("error") or res.get("code") or "")
    # BP_STUCK_GUARD_V1: manual_copy / typed 优先精确归类
    if res.get("manual_copy") or rc == "copied":
        rc_d.setdefault("state", "copied")
        return "copied", rc_d, ""
    if not res.get("ok") and (rc == "typed" or err_s == "E_SEND_TYPED_NOT_SENT" or str(res.get("code") or "") == "E_SEND_TYPED_NOT_SENT") and not res.get("cancelled_after_send"):
        rc_d["state"] = "typed"
        rc_d.setdefault("evidence", "composer_still_contains_text")
        return "typed", rc_d, (err_s or "E_SEND_TYPED_NOT_SENT")
    is_cancelled_after = (res.get("error") == "cancelled_after_send") or (res.get("cancelled") and rc in ("unknown", "typed"))
    if is_cancelled_after:
        rc_d.setdefault("state", "unknown")
        return "unknown", rc_d, "cancelled_after_send"
    if (res.get("cancelled") or res.get("error") in ("cancelled", "E_CANCELLED") or step_status == "cancelled") and not res.get("ok"):
        return "cancelled", rc_d, err_s or "cancelled"
    if res.get("ok") and rc not in ("unknown", "typed") and not res.get("unknown"):
        if not rc_d:
            rc_d = {"state": "sent"}
        return "confirmed", rc_d, ""
    if res.get("unknown") or rc == "unknown":
        rc_d.setdefault("state", rc or "unknown")
        return "unknown", rc_d, err_s or "E_UNKNOWN"
    _timeout_codes = {"job_timeout", "im_send_timeout", "im_op_timeout", "browser_op_timeout", "job_hard_timeout", "timeout", "TimeoutError", "E_TIMEOUT"}
    if (step_status == "unknown" or res.get("code") in _timeout_codes or str(res.get("error") or "") in _timeout_codes
            or res.get("timeout_scope") or res.get("code") == "E_UNKNOWN" or err_s == "E_UNKNOWN"):
        rc_d.setdefault("state", "unknown")
        return "unknown", rc_d, err_s or "job_timeout"
    return "failed", rc_d, err_s or "failed"


def _cleanup_idem_if_zero_side_effect(row, outcome, res, error_code):
    """未产生页面副作用的取消/明确零副作用错误/typed（输入框仍原样残留未发）：释放幂等占位。"""
    if outcome not in ("cancelled", "failed", "typed") or _RS is None or not row.get("idem_json"):
        return
    if outcome != "cancelled" and outcome != "typed" and str(error_code or "") not in _ZERO_SIDE_EFFECT_CODES:
        return
    rc = _receipt_state_of(res)
    if outcome == "typed":
        # typed 已确认文字仍在输入框、未发出；释放本 job 的 failed 或 unknown 幂等行，允许安全补发/重开
        if isinstance(res, dict) and (res.get("ok") or res.get("cancelled_after_send")):
            return
        try:
            key = tuple(json.loads(row["idem_json"]))
            if len(key) == 5:
                with _RS._tx() as c:
                    c.execute("DELETE FROM idempotency WHERE env_id=? AND account_id=? AND operation=? AND peer_id=? AND dedupe_key=? "
                              "AND job_id=? AND status IN ('failed','unknown')", tuple(key) + (row.get("job_id") or "",))
            with _RS._tx() as c:
                c.execute("DELETE FROM idempotency WHERE job_id=? AND status IN ('failed','unknown')", (row.get("job_id") or "",))
        except Exception:
            pass
        return
    if rc in ("sent", "unknown"):
        return
    try:
        key = tuple(json.loads(row["idem_json"]))
        if len(key) != 5:
            return
        with _RS._tx() as c:
            c.execute("DELETE FROM idempotency WHERE env_id=? AND account_id=? AND operation=? AND peer_id=? AND dedupe_key=? "
                      "AND job_id=? AND status='failed'", tuple(key) + (row.get("job_id") or "",))
    except Exception:
        pass


def emit_msg_out_im_sends(row, receipt, spec=None):
    """把已确认的我方发送补写进 events（与 watch 的 msg_out 共用 event_id 公式，INSERT OR IGNORE 三层去重）。"""
    env_id = str(row.get("env_id") or "")
    peer_key = str(row.get("peer_key") or "")
    text = str(row.get("text") or "")
    message_id = receipt.get("message_id") or None
    id_for_hash = str(message_id) if message_id else im_store.sha256_hex(redact_text(text, redact_rules_of(spec)))
    ev_id = hashlib.sha256("\x1f".join([env_id, peer_key, id_for_hash, "msg_out"]).encode("utf-8")).hexdigest()
    now = time.time()
    ts = receipt.get("at")
    try:
        ts = int(float(ts)) if ts else int(now)
    except Exception:
        ts = int(now)
    spec_id = str(row.get("spec_id") or "")
    with im_store._tx() as c:
        c.execute(
            "INSERT OR IGNORE INTO events(event_id,env_id,spec_id,peer_key,kind,message_id,ts,observed_at,summary) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (ev_id, env_id, spec_id, peer_key, "msg_out", message_id, ts, now, summary_text(text, 60)))


def _apply_send_outcome(row, outcome, receipt, error_code, res):
    now = time.time()
    rc = dict(receipt or {})
    rc.setdefault("text_hash", row.get("text_hash"))
    rc.setdefault("chars", len(str(row.get("text") or "")))
    if not rc.get("preview"):
        rc["preview"] = summary_text(row.get("text") or "", 40)
    _skip_draft_upd = False
    if row.get("draft_id"):
        try:
            _dr0 = dict(_draft_row(row["draft_id"]) or {})
            if str(_dr0.get("job_id") or "") != str(row.get("job_id") or ""):
                _skip_draft_upd = True   # 草稿已被重开并派发新 job，旧 job 迟到结果绝不覆盖
            if rc.get("attention_dismissed") or rc.get("superseded_by"):
                _skip_draft_upd = True
        except Exception:
            pass
    with im_store._tx() as c:
        c.execute("UPDATE im_sends SET status=?, receipt_json=?, error=?, updated=?, finished_at=? WHERE send_id=?",
                  (outcome, im_store.canonical_json(rc), (error_code or "")[:200] if outcome not in ("confirmed", "copied") else "", now, now, row["send_id"]))
        if row.get("draft_id") and not _skip_draft_upd:
            dmap = {"confirmed": "sent", "unknown": "unknown", "cancelled": "cancelled", "failed": "failed", "typed": "typed", "copied": "copied"}
            ds = dmap.get(outcome, "dispatched")
            c.execute("UPDATE send_drafts SET status=?, updated=?, job_id=COALESCE(job_id, ?), result_json=? WHERE draft_id=? AND job_id=? AND status NOT IN ('rejected','expired')",
                      (ds, now, row.get("job_id"), im_store.canonical_json({"ok": outcome in ("confirmed", "copied"), "receipt": rc, "error": error_code or None}),
                       row["draft_id"], row.get("job_id")))
    out_row = dict(row, status=outcome, receipt_json=im_store.canonical_json(rc))
    if outcome == "confirmed":
        spec_rec = im_store.get_spec_record(row.get("spec_id")) if row.get("spec_id") else None
        spec = (spec_rec or {}).get("spec") or {}
        try:
            emit_msg_out_im_sends(out_row, rc, spec)
        except Exception:
            pass
    elif outcome in ("cancelled", "failed", "typed") and not (isinstance(res, dict) and res.get("cancelled_after_send")):
        if outcome in ("cancelled", "typed") or str(error_code or "") in _ZERO_SIDE_EFFECT_CODES:
            _cleanup_idem_if_zero_side_effect(out_row, outcome, res or {}, str(error_code or ""))


def on_job_finished(jid, res, step_status=None):
    """ext_api _finish / late 回调（同步执行；绝不调用 JOBS 方法，避免持锁嵌套）。"""
    try:
        _ensure_schema()
        row = _send_row_by("job_id=?", (str(jid),))
        if row is None:
            return
        # 幂等：已 confirmed 不被后续重复回调改写，但 late 迟到 ok:true 可以把 unknown 升级为 confirmed
        res = res if isinstance(res, dict) else {}
        cur_final = step_status
        outcome, receipt, err_s = derive_outcome(res, cur_final)
        if (row["status"] == "confirmed" and outcome != "confirmed") or (row["status"] in ("typed", "copied") and outcome in ("unknown", "failed")):
            return
        _apply_send_outcome(row, outcome, receipt, err_s, res)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Dispatch & reconcile
# ---------------------------------------------------------------------------

def _make_idem_key(env_id, account_id, peer_key, dedupe_key):
    if _RS is None:
        return None
    return _RS.idem_key(env_id, account_id, "im_send", peer_key, dedupe_key)


def _idem_lookup_by_key(key):
    if _RS is None or key is None:
        return None
    try:
        return _RS.idem_lookup(key)
    except Exception:
        return None


def _dispatch_send(env_id, env, body, spec_rec, limits, dedupe_key, grounding, draft_id=None, allow_burst=False, timeout_s=32.0, pol=None, commit_only=False):
    """实际创建中心 job 并同步等待回执（仅在模式/审批/突发窗口已决定发送后调用）。"""
    spec = spec_rec["spec"]
    client_id = str(env.get("client_id") or body.get("client_id") or "")
    peer_key = str(body["peer_key"])
    text = str(body["text"])
    now = time.time()
    send_id = "snd_" + uuid.uuid4().hex[:12]
    acct = str(body.get("account_id") or env.get("account_id") or env_id)
    ikey = _make_idem_key(env_id, acct, peer_key, dedupe_key)

    job_req = _build_job_req(env_id, spec_rec, body, limits, dedupe_key, pol)
    if commit_only or body.get("commit_only"):
        job_req["commit_only"] = True
    if commit_only:
        job_req["open_timeout_ms"] = min(int(job_req.get("open_timeout_ms") or 6000), 6000)
    if ikey is not None:
        j, meta = _JOBS.create_ex(client_id, {
            "kind": "browser",
            "request": job_req,
        }, idem=ikey, env_id=env_id, task_id=dedupe_key[:64])
        if j is None:
            m = meta if isinstance(meta, dict) else {}
            if m.get("replayed"):
                ex_res = m.get("first_result") if isinstance(m.get("first_result"), dict) else {}
                _rep_st, _rep_rc, _rep_err = derive_outcome(ex_res, "")
                _rep_ok = bool(_rep_st in ("confirmed", "copied") and m.get("first_ok", ex_res.get("ok", True)))
                if draft_id:
                    with im_store._tx() as c:
                        c.execute("UPDATE send_drafts SET updated=?, status=CASE WHEN status='pending' AND ? THEN 'sent' ELSE status END WHERE draft_id=?", (now, 1 if _rep_st == "confirmed" else 0, draft_id))
                return {"http": 200, "data": {
                    "ok": _rep_ok, "replayed": True, "typed": _rep_st == "typed",
                    "job_id": m.get("job_id"), "step_id": m.get("job_id"),
                    "result": ex_res, "receipt": ex_res.get("receipt") if isinstance(ex_res, dict) else None,
                    "status": _rep_st, "code": ("" if _rep_ok else (_rep_err or "E_UNKNOWN")),
                }}
            if m.get("error") == "E_INFLIGHT":
                return {"http": 409, "data": {
                    "ok": False, "error": "E_INFLIGHT", "code": "E_INFLIGHT",
                    "job_id": m.get("job_id"), "message": "相同五元组任务正在执行，禁止并发重发。",
                }}
            return {"http": 409, "data": {
                "ok": False, "error": "E_UNKNOWN", "code": "E_UNKNOWN", "needs_reconcile": True,
                "job_id": m.get("job_id"),
                "message": "相同五元组任务结果未知，请先调用 POST /api/ext/im/reconcile 对账，禁止盲目重发。",
            }}
    else:
        j, _meta0 = _JOBS.create_ex(client_id, {
            "kind": "browser",
            "request": job_req,
        }, env_id=env_id)
        if j is None:
            return {"http": 500, "data": {"ok": False, "error": "E_INTERNAL_CREATE", "code": "E_INTERNAL_CREATE"}}

    jid = j["id"]
    with im_store._tx() as c:
        c.execute(
            "INSERT INTO im_sends(send_id,draft_id,job_id,env_id,client_id,peer_key,spec_id,spec_version,text,text_hash,"
            "dedupe_key,idem_json,status,receipt_json,error,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (send_id, draft_id, jid, env_id, client_id, peer_key, spec_rec["id"], int(spec_rec["version"]), text,
             text_hash(text, spec), dedupe_key, (im_store.canonical_json(list(ikey)) if ikey is not None else None),
             "dispatched", None, "", now, now))
    if draft_id:
        with im_store._tx() as c:
            c.execute("UPDATE send_drafts SET status='dispatched', job_id=?, updated=?, decided_at=COALESCE(decided_at, ?) WHERE draft_id=?",
                      (jid, now, now, draft_id))

    res = _JOBS.wait(jid, timeout=timeout_s)
    row = get_send(job_id=jid, sync=False)
    _st_now = None
    try:
        _st_now = (_RS.step_get(jid) or {}).get("status") if _RS is not None else None
    except Exception:
        _st_now = None
    if row is not None:
        outcome, receipt, err_s = derive_outcome(res if isinstance(res, dict) else {}, _st_now)
        # JOBS.wait 超时 dict 带 code=job_timeout → unknown
        if isinstance(res, dict) and (res.get("code") == "job_timeout" or res.get("error") == "job_timeout") and not res.get("receipt"):
            outcome = "unknown"
            receipt = {"state": "unknown", "at": int(time.time()), "evidence": "center_wait_timeout"}
            err_s = "job_timeout"
        _apply_send_outcome(row, outcome, receipt, err_s, res)
        row = get_send(job_id=jid, sync=False)

    pub = _public_send(row) if row else {}
    res_d = res if isinstance(res, dict) else {}
    out = {
        "ok": outcome == "confirmed" and bool(res_d.get("ok", True)),
        "send_id": send_id,
        "job_id": jid,
        "step_id": jid,
        "env_id": env_id,
        "peer_key": peer_key,
        "status": outcome,
        "replayed": False,
        "draft_id": draft_id,
        "text_hash": pub.get("text_hash"),
        "receipt": pub.get("receipt") or {},
        "result": res_d,
    }
    if outcome == "copied":
        out["ok"] = True
        out["manual_copy"] = True
        out["message"] = "已点击复制按钮（manual_copy 模式）：请去目标 IM 客户端粘贴后手动发送，当前尚未确认送达买家。"
    if not out["ok"]:
        out["unknown"] = outcome == "unknown"
        out["typed"] = (outcome == "typed")
        out["code"] = "E_UNKNOWN" if outcome == "unknown" else ("E_SEND_TYPED_NOT_SENT" if outcome == "typed" else (res_d.get("code") or res_d.get("error") or ("E_CANCELLED" if outcome == "cancelled" else "E_SEND_FAILED")))
        out["error_code"] = out["code"]
        out["error"] = "cancelled_after_send" if err_s == "cancelled_after_send" else (res_d.get("error") or ("E_UNKNOWN" if outcome == "unknown" else "E_SEND_FAILED"))
        out["retryable"] = False
        _msg_im = {
            "typed": "文字已填入输入框，但最后一步没有发出去（发送按钮未生效/禁用/未点击或回车无效）。输入框原文已保留，可在未发送提醒面板一键安全补发，或重开草稿。",
            "unknown": "发送结果未知：确认窗口内没看到新的对方可见发送气泡。请先用「只读对账核实」查会话是否收到，切勿盲目重发。",
            "cancelled": "发送在点击前被取消，未发送。",
            "failed": "发送未执行/未发出（%s）。" % str(out["code"]),
        }
        out["message"] = _msg_im.get(outcome, "发送未完成：" + str(out["code"]))
    return {"http": 200, "data": out}


def _build_job_req(env_id, spec_rec, body, limits, dedupe_key, pol=None):
    spec = spec_rec["spec"]
    input_cfg = spec.get("input") or {}
    confirm_cfg = input_cfg.get("confirm") or {}
    confirm_timeout = body.get("confirm_timeout_ms")
    try:
        confirm_timeout = int(confirm_timeout) if confirm_timeout else int(confirm_cfg.get("timeoutMs") or 8000)
    except Exception:
        confirm_timeout = 8000
    confirm_timeout = max(500, min(12000, confirm_timeout))
    req = {
        "op": "im_send",
        "spec_id": spec_rec["id"],
        "spec_version": int(spec_rec["version"]),
        "spec": spec,
        "env_id": env_id,
        "peer_key": str(body["peer_key"]),
        "text": str(body["text"]),
        "dedupe_key": str(dedupe_key),
        "limits": limits,
        "confirm_timeout_ms": confirm_timeout,
        "open_timeout_ms": min(12000, max(2000, int(body.get("open_timeout_ms") or 10000))) if str(body.get("open_timeout_ms") or "").lstrip("-").isdigit() else 10000,
        "forbid_words": list((pol or {}).get("forbid_words") or []),
        "forbid_regex": list((pol or {}).get("forbid_regex") or []),
    }
    for k in ("tab_id", "frame_id"):
        if body.get(k) is not None:
            req[k] = body[k]
    return req


def _policy_view_body(body, policy):
    """请求内 policy 字符串/字典视图（请求显式 policy 字符串优先，但仍可通过 forbid_words 等附加）。"""
    pol = dict(policy)
    pol["limits"] = dict(policy.get("limits") or {})
    p = body.get("policy")
    if isinstance(p, str) and p.strip():
        m = p.strip().lower()
        if m in POLICY_MODES:
            pol["mode"] = m
        else:
            return None, "policy must be one of auto|approve|draft|off"
    elif isinstance(p, dict) and p:
        pol2, err = clean_policy_patch(p, base=pol)
        if err:
            return None, err
        pol = pol2
    return pol, None


def handle_send(body):
    body = body if isinstance(body, dict) else {}
    _ensure_schema()
    if _JOBS is None or _RS is None:
        return _err("E_NOT_CONFIGURED", 503)

    # 1. 先解析目标 env 与 policy 视图（off 在一切参数校验与 gate 之前短路）

    env = None
    if isinstance(body.get("target"), dict) and body["target"]:
        env, err = _RS.resolve_target(body["target"])
        if err or env is None:
            d = dict(err or {"ok": False, "error": "E_TARGET_UNKNOWN"})
            d["code"] = d.get("error")
            return d, (404 if d.get("error") == "E_TARGET_UNKNOWN" else 409)
    else:
        eid = str(body.get("env_id") or "")
        cid = str(body.get("client_id") or "")
        if eid:
            env = _RS.get_env(eid)
        elif cid:
            env = _RS.env_by_client(cid)
        if env is None:
            return _err("E_ENV_UNKNOWN", 404, "env not found", env_id=eid, client_id=cid)
    env_id = str(env.get("env_id") or "")

    pol_base = get_policy(env_id)
    pol, perr = _policy_view_body(body, pol_base)
    if perr:
        return _err("E_POLICY_INVALID", 400, perr)

    # 显式 off：不论后续参数如何一律拒绝发送（也拦草稿，因为策略已明确关闭 IM 写）
    if pol.get("mode") == "off":
        return _err("E_IM_SEND_DISABLED", 403, "policy mode is off; IM send disabled for this environment")

    # 2. 基础参数校验（在 off 短路之后）
    dk_raw = body.get("dedupe_key")
    dk = str(dk_raw).strip() if isinstance(dk_raw, str) else ""
    if not dk or len(dk) > 120:
        return _err("E_DEDUPE_REQUIRED", 400, "dedupe_key is required (1..120 chars non-blank)")
    pk = str(body.get("peer_key") or "").strip()
    if not pk:
        return _err("E_PEER_REQUIRED", 400, "peer_key is required")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return _err("E_TEXT_REQUIRED", 400, "text must be a non-empty string")

    # gate（含 im_send 在 caps.tools、spec_version、环境 online/idle/running）
    spec_id = str(body.get("spec_id") or (body.get("spec") or {}).get("id") or "")
    inline_spec = body.get("spec") if isinstance(body.get("spec"), dict) else None
    rec = im_store.get_spec_record(spec_id) if spec_id else None
    if inline_spec is not None and rec is None:
        clean, serr = im_store.validate_spec(inline_spec)
        if serr:
            return _err("E_SPEC_INVALID", 400, serr)
        if clean.get("kind") != "im":
            return _err("E_SPEC_INVALID", 400, "spec kind must be im")
        rec = im_store.pack_spec(clean, source="inline")
    min_spec = body.get("spec_min_version")
    if min_spec is None and rec is not None:
        min_spec = rec["min_version"]
    elif min_spec is not None:
        try:
            min_spec = int(min_spec)
        except Exception:
            min_spec = None

    gerr = _RS.gate(env, "im_send", spec_id=spec_id or None, spec_min_version=min_spec)
    if gerr:
        d = dict(gerr)
        d["ok"] = False
        d["code"] = d.get("error")
        d["env_id"] = env_id
        return d, 409

    if rec is None:
        return _err("E_NO_SPEC", 400, "spec_id not found and no inline spec supplied", spec_id=spec_id)
    spec = rec["spec"]
    input_cfg = spec.get("input") if isinstance(spec.get("input"), dict) else None
    if not input_cfg or not str(input_cfg.get("selector") or "").strip():
        return _err("E_NO_INPUT", 422, "spec.input.selector is required for im_send")

    # 4. 黑名单
    bh = check_blacklist(text, pol)
    if bh:
        return _err("E_FORBIDDEN_TEXT", 422, "text blocked by policy blacklist", detail=bh)

    # 5a. 幂等重放优先于 limits：同五元组已 done 的请求直接返回首次结果（不触发 minSendGapMs/日上限，不再入队）
    if dk:
        _ikey_pre = _make_idem_key(env_id, str(body.get("account_id") or env.get("account_id") or env_id), pk, dk)
        _irow_pre = _idem_lookup_by_key(_ikey_pre)
        _st_pre = str(_irow_pre.get("status") or "") if _irow_pre else ""
        if _st_pre == "unknown":
            # v0.37.4：unknown 防盲重发保护优先于 limits（只拒绝不发送，避免 409 E_UNKNOWN 被限速 429 E_LIMIT 掩盖诱导重试）
            d_u, h_u = _err("E_UNKNOWN", 409, "相同五元组任务结果未知，请先调用 POST /api/ext/im/reconcile 对账，禁止盲目重发。",
                            needs_reconcile=True, job_id=_irow_pre.get("job_id"))
            return d_u, h_u
        if _st_pre == "inflight":
            # v0.37.4：同五元组正在执行也优先于 limits 返回 409 E_INFLIGHT（只拒绝不发送）
            d_i, h_i = _err("E_INFLIGHT", 409, "相同五元组任务正在执行，禁止并发重发。", job_id=_irow_pre.get("job_id"))
            return d_i, h_i
        if _irow_pre and str(_irow_pre.get("status") or "") == "done":
            try:
                _first_pre = json.loads(_irow_pre.get("result_json") or "null") or {}
            except Exception:
                _first_pre = {}
            if not isinstance(_first_pre, dict):
                _first_pre = {}
            return {
                "ok": bool(_first_pre.get("ok", True)), "replayed": True,
                "job_id": _irow_pre.get("job_id"), "step_id": _irow_pre.get("job_id"),
                "result": _first_pre, "receipt": _first_pre.get("receipt") if isinstance(_first_pre, dict) else None,
                "status": "confirmed" if (_first_pre.get("ok") and not _first_pre.get("unknown")) else "unknown",
            }, 200

    # 5. limits（硬拒绝项 + burst 合并窗口）
    limits = effective_limits(spec, pol)
    lres = check_limits(env_id, pk, text, limits)
    if lres and lres.get("code") == "E_LIMIT":
        return _err("E_LIMIT", 429, "send limit exceeded", limit=lres.get("limit"),
                    detail={k: v for k, v in lres.items() if k not in ("code", "http")},
                    retry_after_ms=lres.get("retry_after_ms"))
    burst_forced = bool(lres and lres.get("burst_forced")) and not bool(body.get("allow_burst"))

    # 6. 数字硬值接地
    grounding = body.get("grounding")
    ginfo = grounding_info(text, grounding, pol, env_id, pk)
    ung_action = pol.get("ungrounded_action", "draft")

    def make_draft(reason, forced_by=None):
        now = time.time()
        ttl = float(pol.get("needs_human_ttl_s") or 3600.0)
        did = "drf_" + uuid.uuid4().hex[:12]
        with im_store._tx() as c:
            c.execute(
                "INSERT INTO send_drafts(draft_id,env_id,peer_key,spec_id,text,text_hash,dedupe_key,source,reason,mode,"
                "grounding_json,allow_burst,created,updated,expires_at,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending')",
                (did, env_id, pk, rec["id"], text, text_hash(text, spec), dk, str(body.get("source") or "api"),
                 reason, pol.get("mode"), im_store.canonical_json(grounding if grounding is not None else []),
                 1 if body.get("allow_burst") else 0, now, now, now + ttl))
        if ginfo["ungrounded_numbers"] and reason in ("number_ungrounded", "draft_mode"):
            add_todo_im(env_id, pk, "im_send_ungrounded",
                        "数字未接地 %s：%s" % (",".join(ginfo["ungrounded_numbers"]), summary_text(text, 80)))
        out = {
            "ok": True, "drafted": True, "draft_id": did, "status": "pending",
            "env_id": env_id, "peer_key": pk, "reason": reason,
            "grounded": ginfo["grounded"], "ungrounded_numbers": ginfo["ungrounded_numbers"],
            "text_hash": text_hash(text, spec), "expires_at": now + ttl,
        }
        if forced_by:
            out["forced_by"] = forced_by
        return out, 202

    mode = pol.get("mode", "approve")
    if mode == "draft":
        return make_draft("draft_mode")
    if not ginfo["grounded"]:
        if mode == "auto" and ung_action == "reject":
            return _err("E_NUMBER_UNGROUNDED", 422, "ungrounded numbers in text", ungrounded_numbers=ginfo["ungrounded_numbers"])
        # auto(draft) / approve / draft：都落成待审批草稿并写待办
        return make_draft("number_ungrounded")
    if burst_forced:
        return make_draft("burst_merge", forced_by="burst_merge")
    if mode == "approve":
        return make_draft("policy_approve")

    # mode == auto 且全部通过
    try:
        to_s = float(body.get("timeout") if body.get("timeout") is not None else 32.0)
    except Exception:
        to_s = 32.0
    to_s = max(2.0, min(60.0, to_s))
    dbody = dict(body, spec_id=rec["id"])
    res = _dispatch_send(env_id, env, dbody, rec, limits, dk, grounding, draft_id=None, timeout_s=to_s, pol=pol)
    return res["data"], res["http"]


def handle_approve(body):
    body = body if isinstance(body, dict) else {}
    _ensure_schema()
    did = str(body.get("draft_id") or "").strip()
    if not did:
        return _err("E_DRAFT_REQUIRED", 400)
    decision = str(body.get("decision") or "").strip().lower()
    if decision not in ("approve", "reject", "edit"):
        return _err("E_DECISION", 400, "decision must be approve|reject|edit")
    d = _get_draft(did, sync=True)
    if d is None:
        return _err("E_DRAFT_UNKNOWN", 404)
    if d["status"] != "pending":
        return _err("E_DRAFT_NOT_PENDING", 409, "draft is %s" % d["status"], status=d["status"])

    now = time.time()
    actor = str(body.get("actor") or "operator")[:80]
    if decision == "reject":
        with im_store._tx() as c:
            cur = c.execute("UPDATE send_drafts SET status='rejected', decided_by=?, decided_at=?, updated=? WHERE draft_id=? AND status='pending'",
                            (actor, now, now, did))
            if cur.rowcount != 1:
                return _err("E_DRAFT_NOT_PENDING", 409)
        return {"ok": True, "rejected": True, "draft_id": did, "status": "rejected"}, 200

    new_text = body.get("text")
    if new_text is not None and not isinstance(new_text, str):
        return _err("E_TEXT_REQUIRED", 400)
    eff_text = d["text"] if new_text is None else new_text
    if not eff_text or not str(eff_text).strip():
        return _err("E_TEXT_REQUIRED", 400, "approved text must not be empty")
    edited = decision == "edit" or (new_text is not None and new_text != d["text"])

    env = _RS.get_env(d["env_id"])
    if env is None:
        return _err("E_ENV_UNKNOWN", 404)
    env_id = d["env_id"]
    pk = d["peer_key"]
    pol_base = get_policy(env_id)
    pol, perr = _policy_view_body(body, pol_base)
    if perr:
        return _err("E_POLICY_INVALID", 400, perr)
    if pol.get("mode") == "off":
        return _err("E_IM_SEND_DISABLED", 403, "policy mode is off")

    rec = im_store.get_spec_record(d.get("spec_id")) if d.get("spec_id") else None
    if rec is None:
        # 退回查找终端 im_demo 或显式 spec_id
        sid = str(body.get("spec_id") or "")
        rec = im_store.get_spec_record(sid) if sid else None
    if rec is None:
        return _err("E_NO_SPEC", 400, "spec for draft not found")
    spec = rec["spec"]
    input_cfg = spec.get("input") if isinstance(spec.get("input"), dict) else None
    if not input_cfg or not str(input_cfg.get("selector") or "").strip():
        return _err("E_NO_INPUT", 422)

    bh = check_blacklist(eff_text, pol)
    if bh:
        # 黑名单拒绝：草稿保留 pending 供继续修改
        return _err("E_FORBIDDEN_TEXT", 422, "text blocked by policy blacklist", detail=bh)

    limits = effective_limits(spec, pol)
    lres = check_limits(env_id, pk, eff_text, limits)
    if lres and lres.get("code") == "E_LIMIT":
        return _err("E_LIMIT", 429, "send limit exceeded", limit=lres.get("limit"),
                    detail={k: v for k, v in lres.items() if k not in ("code", "http")},
                    retry_after_ms=lres.get("retry_after_ms"))
    burst_forced = bool(lres and lres.get("burst_forced")) and not (body.get("allow_burst") or d.get("allow_burst"))
    grounding = body.get("grounding") if body.get("grounding") is not None else d.get("grounding")
    ginfo = grounding_info(eff_text, grounding, pol, env_id, pk)
    if not ginfo["grounded"] and pol.get("ungrounded_action", "draft") == "reject":
        return _err("E_NUMBER_UNGROUNDED", 422, "ungrounded numbers in text", ungrounded_numbers=ginfo["ungrounded_numbers"])
    if (not ginfo["grounded"] or burst_forced) and not body.get("force_ungrounded"):
        # 仍未接地或仍在合并窗：保持 pending，并把最新修改文本/理由落盘，返回 drafted:true 202
        reason = "number_ungrounded" if not ginfo["grounded"] else "burst_merge"
        with im_store._tx() as c:
            c.execute("UPDATE send_drafts SET text=?, text_hash=?, reason=?, updated=? WHERE draft_id=? AND status='pending'",
                      (eff_text, text_hash(eff_text, spec), reason, now, did))
        if not ginfo["grounded"]:
            add_todo_im(env_id, pk, "im_send_ungrounded",
                        "数字未接地 %s：%s" % (",".join(ginfo["ungrounded_numbers"]), summary_text(eff_text, 80)))
        return {"ok": True, "drafted": True, "draft_id": did, "status": "pending", "reason": reason,
                "grounded": ginfo["grounded"], "ungrounded_numbers": ginfo["ungrounded_numbers"]}, 202

    # 文本更新与批准状态原子落盘（原子 claim pending → approved-dispatch 防并发双击）
    with im_store._tx() as c:
        cur = c.execute("UPDATE send_drafts SET text=?, text_hash=?, decided_by=?, decided_at=?, updated=? WHERE draft_id=? AND status='pending'",
                        (eff_text, text_hash(eff_text, spec), actor, now, now, did))
        if cur.rowcount != 1:
            return _err("E_DRAFT_NOT_PENDING", 409)

    # 审批门禁仍需过环境 gate（因 gate 可能已变）
    gerr = _RS.gate(env, "im_send", spec_id=rec["id"], spec_min_version=rec["min_version"])
    if gerr:
        with im_store._tx() as c:
            c.execute("UPDATE send_drafts SET status='pending', decided_at=NULL, updated=? WHERE draft_id=?", (time.time(), did))
        d2 = dict(gerr)
        d2["ok"] = False
        d2["code"] = d2.get("error")
        return d2, 409

    try:
        to_s = float(body.get("timeout") if body.get("timeout") is not None else 32.0)
    except Exception:
        to_s = 32.0
    to_s = max(2.0, min(60.0, to_s))
    send_body = {
        "env_id": env_id, "peer_key": pk, "text": eff_text, "dedupe_key": d["dedupe_key"],
        "spec_id": rec["id"], "allow_burst": bool(body.get("allow_burst") or d.get("allow_burst")),
        "confirm_timeout_ms": body.get("confirm_timeout_ms"),
    }
    if body.get("tab_id") is not None:
        send_body["tab_id"] = body.get("tab_id")
    res = _dispatch_send(env_id, env, send_body, rec, limits, d["dedupe_key"], grounding, draft_id=did, timeout_s=to_s, pol=pol)
    out = dict(res["data"])
    out["approved"] = True
    out["draft_id"] = did
    out["edited"] = bool(edited)
    out["status"] = out.get("status")
    return out, res["http"]


def handle_reconcile(body):
    body = body if isinstance(body, dict) else {}
    _ensure_schema()
    row = None
    if body.get("send_id"):
        row = get_send(send_id=str(body["send_id"]), sync=False)
    elif body.get("job_id"):
        row = get_send(job_id=str(body["job_id"]), sync=False)
    if row is None:
        return _err("E_SEND_UNKNOWN", 404)
    if row["status"] == "confirmed" and not body.get("force"):
        return {"ok": True, "state": "confirmed", "reconciled": False, "already_confirmed": True,
                "send_id": row["send_id"], "job_id": row["job_id"], "receipt": _loads(row.get("receipt_json"), {})}, 200

    spec_rec = im_store.get_spec_record(row.get("spec_id")) if row.get("spec_id") else None
    spec = (spec_rec or {}).get("spec") or None

    msgs = body.get("messages")
    if not isinstance(msgs, list):
        # 真只读 im_read 对账（重试一次处理刚唤醒的 SW 尚未完成注册的短暂窗口）
        timeout_s = float(body.get("timeout") or 25.0)
        rbody = {"op": "im_read", "env_id": row["env_id"], "peer_key": row["peer_key"],
                 "limit": int(body.get("limit") or 20), "timeout": max(4.0, min(40.0, timeout_s))}
        if row.get("spec_id"):
            rbody["spec_id"] = row["spec_id"]
        msgs = None
        last_err = None
        for attempt in range(2):
            d, code = im_store.invoke_primitive(rbody)
            if code == 200 and isinstance(d, dict) and d.get("ok") and isinstance(d.get("messages"), list):
                msgs = d["messages"]
                break
            last_err = {"code": code, "detail": d if isinstance(d, dict) else str(d)[:200]}
            if attempt == 0:
                time.sleep(1.2)
        if msgs is None:
            return _err("E_RECONCILE_READ_FAILED", 409, "im_read failed during reconcile",
                        detail=last_err or {})

    window_s = float(body.get("window_s") if body.get("window_s") is not None else 120.0)
    dec = evaluate_reconcile(row, msgs, spec=spec, window_s=window_s, final=bool(body.get("final")))
    now = time.time()
    state = dec["state"]
    jid = row.get("job_id")

    if state == "confirmed":
        m = dec.get("match") or {}
        mid = m.get("message_id") or None
        rc_old = _loads(row.get("receipt_json"), {})
        rc = {
            "state": "sent",
            "text_hash": row["text_hash"],
            "chars": len(str(row.get("text") or "")),
            "at": m.get("ts") or int(now),
            "message_id": mid,
            "preview": summary_text(m.get("text") or row.get("text") or "", 40),
            "evidence": "reconcile_im_read",
            "reconciled": True,
        }
        with im_store._tx() as c:
            c.execute("UPDATE im_sends SET status='confirmed', receipt_json=?, error='', updated=?, finished_at=? WHERE send_id=?",
                      (im_store.canonical_json(rc), now, now, row["send_id"]))
            if row.get("draft_id"):
                c.execute("UPDATE send_drafts SET status='sent', updated=?, result_json=? WHERE draft_id=?",
                          (now, im_store.canonical_json({"ok": True, "receipt": rc, "reconciled": True}), row["draft_id"]))
        # step 推进（cancelled 终态不覆盖，仅记录 note）
        note = None
        if _RS is not None and jid:
            try:
                st = _RS.step_get(jid) or {}
                sst = st.get("status")
                rjob = {"ok": True, "peer_key": row["peer_key"], "message_id": mid, "receipt": rc, "reconciled": True}
                if sst not in ("cancelled",):
                    _RS.step_transition(jid, "confirmed", result=rjob, reason="reconcile_confirmed")
                else:
                    note = "step_cancelled_but_message_found"
                if row.get("idem_json"):
                    _RS.idem_finish(tuple(json.loads(row["idem_json"])), jid, rjob, True)
                else:
                    _RS.idem_finish_by_job(jid, rjob, True)
            except Exception:
                pass
        emit_msg_out_im_sends(row, rc, spec)
        out = {"ok": True, "state": "confirmed", "reconciled": True, "message_id": mid, "receipt": rc,
               "send_id": row["send_id"], "job_id": jid}
        if note:
            out["note"] = note
        return out, 200

    if state == "needs_reconcile":
        cand = dec.get("candidate") or {}
        with im_store._tx() as c:
            c.execute("UPDATE im_sends SET status='needs_reconcile', error='E_NEEDS_RECONCILE', updated=? WHERE send_id=?",
                      (now, row["send_id"]))
        add_todo_im(row["env_id"], row["peer_key"], "im_send_needs_reconcile",
                    "发送结果疑似不一致，候选：%s" % summary_text(cand.get("text") or "", 50))
        return {"ok": True, "state": "needs_reconcile", "reconciled": False, "needs_human": True,
                "send_id": row["send_id"], "job_id": jid,
                "candidate_preview": summary_text(cand.get("text") or "", 40),
                "candidate_message_id": cand.get("message_id")}, 200

    if state == "failed":
        rc = {"state": "failed", "text_hash": row["text_hash"], "evidence": "reconcile_not_found_in_window"}
        rjob = {"ok": False, "error": "E_SEND_RECONCILE_NOT_FOUND", "code": "E_SEND_RECONCILE_NOT_FOUND",
                "retryable": False, "receipt": rc}
        with im_store._tx() as c:
            c.execute("UPDATE im_sends SET status='failed', receipt_json=?, error='E_SEND_RECONCILE_NOT_FOUND', updated=?, finished_at=? WHERE send_id=?",
                      (im_store.canonical_json(rc), now, now, row["send_id"]))
            if row.get("draft_id"):
                c.execute("UPDATE send_drafts SET status='failed', updated=? WHERE draft_id=? AND status<>'rejected'",
                          (now, row["draft_id"]))
        if _RS is not None and jid:
            try:
                st = _RS.step_get(jid) or {}
                if st.get("status") not in ("cancelled", "confirmed"):
                    _RS.step_transition(jid, "failed", result=rjob, reason="reconcile_not_found")
                if row.get("idem_json"):
                    _RS.idem_finish(tuple(json.loads(row["idem_json"])), jid, rjob, False)
                else:
                    _RS.idem_finish_by_job(jid, rjob, False)
                # 已确认未发出（not_found_in_thread）：释放 failed 幂等占位行，允许同 dedupe_key 干净重试（im_sends 记 failed 审计保留）
                if row.get("idem_json"):
                    _k = tuple(json.loads(row["idem_json"]))
                    if len(_k) == 5:
                        with _RS._tx() as _c:
                            _c.execute("DELETE FROM idempotency WHERE env_id=? AND account_id=? AND operation=? AND peer_id=? AND dedupe_key=? AND job_id=? AND status='failed'", _k + (jid,))
            except Exception:
                pass
        return {"ok": True, "state": "failed", "reconciled": True, "reason": "not_found_in_thread",
                "send_id": row["send_id"], "job_id": jid, "receipt": rc}, 200

    # unknown 保持
    return {"ok": True, "state": "unknown", "reconciled": False, "needs_more_time": True,
            "send_id": row["send_id"], "job_id": jid}, 200


def evaluate_reconcile(row, messages, spec=None, window_s=120.0, final=False, now=None):
    """纯函数：根据会话消息判断一条 im_send 行的对账结论。状态优先：confirmed > needs_reconcile > (超窗 final failed | unknown)。"""
    now = float(now if now is not None else time.time())
    row = row if isinstance(row, dict) else {}
    msgs = messages if isinstance(messages, list) else []
    created = float(row.get("created") or 0)
    target_norm = norm_for_hash(row.get("text"), spec)
    target_h = row.get("text_hash") or text_hash(row.get("text"), spec)
    target_norm_from_h = target_norm

    mine = []
    for m in msgs:
        if not isinstance(m, dict) or not m.get("from_me"):
            continue
        ts = m.get("ts")
        if ts:
            try:
                if float(ts) < created - 300.0:
                    continue
            except Exception:
                pass
        mine.append(m)

    for m in mine:
        t_norm = norm_for_hash(m.get("text"), spec)
        if t_norm and t_norm == target_norm_from_h:
            return {"state": "confirmed", "match": m}
        mh = m.get("text_hash")
        if mh and mh == target_h:
            return {"state": "confirmed", "match": m}

    # 相似但不一致（最新一条优先比较）
    cand_best = None
    cand_ratio = 0.0
    for m in reversed(mine):
        cand_norm = norm_for_hash(m.get("text"), spec)
        if not cand_norm or cand_norm == target_norm_from_h:
            continue
        ratio = difflib.SequenceMatcher(None, target_norm_from_h, cand_norm).ratio()
        cp = 0
        for a, b in zip(target_norm_from_h, cand_norm):
            if a != b:
                break
            cp += 1
        if ratio >= 0.65 or (cp >= 8 and ratio >= 0.35):
            cand_best = m
            cand_ratio = ratio
            break
    if cand_best is not None:
        return {"state": "needs_reconcile", "candidate": cand_best, "similarity": round(cand_ratio, 4)}

    if final or (now - created) > float(window_s):
        return {"state": "failed"}
    return {"state": "unknown"}


# ---------------------------------------------------------------------------
# GET / POST handlers for /api/ext/im/ (chained after im_store.handle_*)
# ---------------------------------------------------------------------------

# BP_STUCK_GUARD_V1 BEGIN —— 「填字未发送 / 结果未知 / 复制待发送」可见性与安全补发引擎
# 核心安全不变量：
# 1) typed（字在输入框、未产生新外发气泡）绝不伪装成 unknown，也不上永久幂等锁；
# 2) 补发前必须先过两道独立闸门（服务端只读 im_read 确认会话无原文 + 页面 commit_only 再次核对输入框仍是原文），否则绝不点击；
# 3) unknown / needs_reconcile 默认拒绝补发，必须先对账或由运营显式核实未发出，从结构上防止重复发消息。

import threading as _sg_threading

_SG_COMMIT_LOCK = _sg_threading.RLock()
_SG_COMMIT_INFLIGHT = set()


def _sg_loads(v, default=None):
    if isinstance(v, dict):
        return dict(v)
    try:
        r = json.loads(v or "")
        return r if isinstance(r, dict) else (default if default is not None else {})
    except Exception:
        return default if default is not None else {}


def _is_typed_row(row):
    if not row:
        return False
    st = str(row.get("status") or "")
    if st == "typed":
        return True
    rc = _sg_loads(row.get("receipt_json"), {})
    if rc.get("attention_dismissed") or rc.get("superseded_by"):
        return False
    err = str(row.get("error") or "")
    # 兼容旧库：历史上 imSend 已返回 E_SEND_TYPED_NOT_SENT / receipt.state="typed"，
    # 但被 derive_outcome 错误归并进 status='unknown' 的行，自动还原为 typed 显示出来，无需改库迁移。
    if st in ("unknown", "failed"):
        if err == "E_SEND_TYPED_NOT_SENT":
            return True
        if rc.get("state") == "typed" or rc.get("evidence") in ("composer_still_contains_text", "composer_still_contains_text_button_disabled", "composer_still_contains_text_not_clicked"):
            return True
    return False


def _effective_send_status(row):
    if _is_typed_row(row):
        return "typed"
    return str((row or {}).get("status") or "")


def _release_job_idem(row, statuses=("unknown", "failed")):
    """释放该 im_sends 对应任务的幂等占位（限定本任务 job_id / idem 五元组，绝不碰其它任务或 done）。"""
    if _RS is None or not row:
        return 0
    jid = str(row.get("job_id") or "")
    ph = ",".join("?" for _ in statuses)
    removed = 0
    try:
        with _RS._tx() as c:
            if row.get("idem_json"):
                k = json.loads(row["idem_json"])
                if isinstance(k, list) and len(k) == 5:
                    cur = c.execute(
                        "DELETE FROM idempotency WHERE env_id=? AND account_id=? AND operation=? AND peer_id=? AND dedupe_key=? "
                        "AND status IN (%s)" % ph,
                        tuple(k) + tuple(statuses))
                    removed += cur.rowcount or 0
            if jid:
                cur = c.execute(
                    "DELETE FROM idempotency WHERE job_id=? AND status IN (%s)" % ph,
                    tuple([jid] + list(statuses)))
                removed += cur.rowcount or 0
    except Exception:
        pass
    return removed


def _mark_superseded(old_send_id, new_send_id, note=""):
    try:
        with im_store._tx() as c:
            r = c.execute("SELECT receipt_json FROM im_sends WHERE send_id=?", (old_send_id,)).fetchone()
            rc = _sg_loads(r[0] if r else None, {})
            rc["attention_dismissed"] = True
            rc["superseded_by"] = str(new_send_id or "")
            if note:
                rc["superseded_note"] = str(note)[:160]
            c.execute("UPDATE im_sends SET receipt_json=?, updated=? WHERE send_id=?",
                      (im_store.canonical_json(rc), time.time(), old_send_id))
    except Exception:
        pass


def _can_commit_row(row, rc=None):
    if not row:
        return False, "记录不存在"
    st = _effective_send_status(row)
    rc = rc if rc is not None else _sg_loads(row.get("receipt_json"), {})
    if rc.get("operator_verified_unsent") and st in ("unknown", "failed", "needs_reconcile"):
        return True, "运营已核实未发出"
    if st == "typed":
        return True, "输入框留有原文"
    if st == "failed" and not rc.get("cancelled_after_send"):
        # 明确失败且非点击后取消：commit_only 仍会现场二次核对输入框原文，不匹配则一个像素都不点
        return True, "明确失败待补"
    return False, ("结果未知，必须先对账或核实未发出" if st in ("unknown", "needs_reconcile") else "当前状态不可直接补发")


def _sg_orphan_unknown_steps(im_jobs):
    """把 steps 表里状态为 unknown、但没有对应 im_sends 记录的 im_send 步骤也捞出来，避免账本孤岛不可见。"""
    out = []
    if _RS is None:
        return out
    try:
        steps = _RS.list_steps(status="unknown", limit=80)
    except Exception:
        return out
    now = time.time()
    for s in steps:
        if str(s.get("op") or "") != "im_send":
            continue
        jid = str(s.get("job_id") or "")
        if not jid or jid in im_jobs:
            continue
        if now - float(s.get("created") or now) > 7 * 86400:
            continue
        out.append({
            "item_type": "step_unknown", "send_id": "", "job_id": jid, "draft_id": "",
            "env_id": s.get("env_id") or "", "peer_key": s.get("peer_id") or "",
            "spec_id": "", "status": "unknown", "effective_status": "unknown",
            "kind_label": "结果未知·步骤账本",
            "preview": "im_send 步骤未知（账本行缺失），job=" + jid[:10],
            "error": "job_timeout_unknown", "created": s.get("created"), "updated": s.get("updated"),
            "age_s": round(max(0.0, now - float(s.get("created") or now)), 1),
            "can_commit": False, "commit_reason": "结果未知，须先对账",
            "can_reopen_draft": False, "can_mark_sent": True, "can_mark_failed": True,
            "can_reconcile": True, "hint": "步骤账本停在 unknown（扩展超时未回传）。请先核对会话消息后点「标为已发出」或「确认未发出」完成闭环。",
        })
    return out


def list_attention(limit=60):
    _ensure_schema()
    now = time.time()
    try:
        limit = max(1, min(200, int(limit or 60)))
    except Exception:
        limit = 60
    with im_store._LOCK:
        rows = [dict(r) for r in im_store._conn().execute(
            "SELECT * FROM im_sends WHERE status IN ('typed','unknown','failed','needs_reconcile','copied') "
            "ORDER BY updated DESC LIMIT 400").fetchall()]
    items = []
    copied_items = []
    im_jobs = set()
    for r in rows:
        if r.get("job_id"):
            im_jobs.add(str(r["job_id"]))
        rc = _sg_loads(r.get("receipt_json"), {})
        if rc.get("attention_dismissed") or rc.get("superseded_by"):
            continue
        eff = _effective_send_status(r)
        age = max(0.0, now - float(r.get("created") or now))
        # 时间窗口按严重度区分，避免远古失败永久占满徽标
        if eff == "typed" and age > 14 * 86400:
            continue
        if eff in ("unknown", "needs_reconcile") and age > 7 * 86400:
            continue
        if eff == "failed" and age > 48 * 3600:
            continue
        if eff == "copied" and age > 12 * 3600:
            continue

        can_c, c_reason = _can_commit_row(r, rc)
        draft_row = None
        if r.get("draft_id"):
            draft_row = _get_draft(r["draft_id"], sync=False)
        d_status = draft_row.get("status") if draft_row else ""
        reopenable = bool(r.get("draft_id")) and d_status in ("failed", "typed", "cancelled", "unknown", "dispatched", "copied") and eff != "copied"
        legacy_relabel = (str(r.get("status")) == "unknown" and eff == "typed")

        if eff == "typed":
            kind_label = "字在输入框·未发出"
            hint = ("文字已写进会话输入框，但没有出现新的我方消息气泡（错误码 E_SEND_TYPED_NOT_SENT）。"
                    "可直接点「安全补发」：系统会先只读核对会话没发过，再确认输入框仍是原文后才点发送，绝不重复发。")
            if legacy_relabel:
                hint = "（历史兼容识别）" + hint
        elif eff == "copied":
            kind_label = "已复制草稿·待去目标 IM 客户端发送"
            hint = ("该环境的按钮是「复制草稿」，消息还没有发给对方。请点击「复制全文」后到目标 IM 客户端 Ctrl+V 粘贴发送；"
                    "发完后点「已在页面发出」归档。若仍未发，不要关闭本提醒。")
        elif eff == "unknown":
            kind_label = "结果未知·待对账"
            hint = ("点击后超时且未能确认气泡（输入框内容已变化或扩展超时），消息可能已发也可能未发。"
                    "为防止重复发送已锁定自动重试：请先点「只读对账核实」查会话，再按对账结果处理。")
        elif eff == "needs_reconcile":
            kind_label = "疑似匹配·待人工确认"
            hint = "会话里出现了相似但不完全一致的回复（如被你改过字）。请核对候选内容后确认已发出，或核实未发出后重开草稿。"
        else:
            err = str(r.get("error") or rc.get("error") or "")
            kind_label = "明确失败·未发出"
            hint = "本次未确认发出（%s）。可「重开草稿」修改文案后重新审批发送，或在输入框仍有原文时点「安全补发」。" % (err or "未达发送条件")

        item = {
            "item_type": "im_send", "send_id": r["send_id"], "draft_id": r.get("draft_id") or "",
            "job_id": r.get("job_id") or "", "env_id": r.get("env_id") or "",
            "peer_key": r.get("peer_key") or "", "spec_id": r.get("spec_id") or "",
            "status": r.get("status"), "effective_status": eff,
            "kind_label": kind_label, "legacy_relabel": legacy_relabel,
            "text": r.get("text") or "", "preview": summary_text(r.get("text") or "", 80),
            "text_hash": r.get("text_hash"),
            "receipt_state": rc.get("state"), "receipt_evidence": rc.get("evidence") or "",
            "error": r.get("error") or rc.get("error") or "",
            "created": r.get("created"), "updated": r.get("updated"), "age_s": round(age, 1),
            "can_commit": can_c, "commit_reason": c_reason,
            "can_reopen_draft": reopenable, "draft_status": d_status,
            "can_reconcile": eff in ("unknown", "needs_reconcile", "typed", "failed"),
            "can_mark_sent": eff in ("unknown", "needs_reconcile", "copied", "typed"),
            "can_mark_failed": eff in ("unknown", "needs_reconcile"),
            "hint": hint,
        }
        if eff == "copied":
            copied_items.append(item)
        else:
            items.append(item)

    items.extend(_sg_orphan_unknown_steps(im_jobs))
    rank = {"typed": 0, "needs_reconcile": 1, "unknown": 2, "failed": 3}
    items.sort(key=lambda x: (rank.get(x["effective_status"], 9), -(float(x.get("updated") or 0))))
    typed_cnt = sum(1 for x in items if x["effective_status"] == "typed")
    unk_cnt = sum(1 for x in items if x["effective_status"] in ("unknown", "needs_reconcile"))
    fail_cnt = sum(1 for x in items if x["effective_status"] == "failed")
    return {
        "ok": True, "now": now,
        "badge_count": len(items),
        "count": len(items),
        "typed_count": typed_cnt,
        "unknown_count": unk_cnt,
        "failed_count": fail_cnt,
        "copied_count": len(copied_items),
        "items": items[:limit],
        "copied_items": copied_items[:10],
        "all_count": len(items) + len(copied_items),
    }


def _sg_precheck_thread(row, spec, timeout_s=25.0):
    """补发前服务端只读 im_read 对账：返回 ('confirmed'|'not_found'|'needs_reconcile'|'error', detail)。"""
    rbody = {"op": "im_read", "env_id": row["env_id"], "peer_key": row["peer_key"],
             "limit": 30, "timeout": max(4.0, min(35.0, float(timeout_s or 25.0)))}
    if row.get("spec_id"):
        rbody["spec_id"] = row["spec_id"]
    last = None
    for attempt in range(2):
        d, code = im_store.invoke_primitive(rbody)
        if code == 200 and isinstance(d, dict) and d.get("ok") and isinstance(d.get("messages"), list):
            dec = evaluate_reconcile(row, d["messages"], spec=spec, window_s=1e12, final=False)
            st = dec.get("state")
            if st == "confirmed":
                return "confirmed", dec
            if st == "needs_reconcile":
                return "needs_reconcile", dec
            return "not_found", {"count": len(d["messages"])}
        last = {"code": code, "detail": d if isinstance(d, dict) else str(d)[:200]}
        if attempt == 0:
            time.sleep(0.6)
    return "error", last or {}


def handle_commit_typed(body):
    body = body if isinstance(body, dict) else {}
    _ensure_schema()
    sid = str(body.get("send_id") or "")
    if not sid:
        return _err("E_SEND_ID_REQUIRED", 400, "缺少 send_id。")
    with _SG_COMMIT_LOCK:
        if sid in _SG_COMMIT_INFLIGHT:
            return _err("E_COMMIT_INFLIGHT", 409, "该条补发正在执行中，请勿重复点击。", retryable=True)
        _SG_COMMIT_INFLIGHT.add(sid)
    try:
        row = get_send(send_id=sid, sync=True)
        if row is None:
            return _err("E_SEND_UNKNOWN", 404, "未找到该发送记录。")
        if row.get("status") == "confirmed":
            return {"ok": True, "status": "confirmed", "send_id": sid, "already": True,
                    "message": "该条消息已是 confirmed（已确认发出），未执行任何点击。"}, 200
        can_c, c_reason = _can_commit_row(row)
        if not can_c:
            return _err("E_MUST_RECONCILE_FIRST", 409, c_reason,
                        status=row.get("status"), needs_reconcile=True, retryable=False)

        env_id = str(row.get("env_id") or "")
        env = _RS.get_env(env_id) if _RS is not None else None
        if not env:
            return _err("E_ENV_UNKNOWN", 404, "目标环境不存在，未执行补发。")
        spec_rec = im_store.get_spec_record(row.get("spec_id")) if row.get("spec_id") else None
        if not spec_rec or not spec_rec.get("spec"):
            return _err("E_NO_SPEC", 404, "未找到该消息对应的 IM 规格，未执行补发。")
        spec = spec_rec["spec"]
        if str((spec.get("input") or {}).get("sendMode") or "").lower() == "manual_copy":
            return _err("E_MANUAL_COPY_ONLY", 409, "该环境是人工复制模式，请复制全文到目标 IM 客户端粘贴发送，不能自动补点。")

        pol = get_policy(env_id)
        gerr = _RS.gate(env, "im_send", spec_id=spec_rec["id"], spec_min_version=spec_rec["min_version"]) if _RS is not None else None
        if gerr:
            return dict(gerr, ok=False, code=gerr.get("error") or "E_ENV_GATE"), 409

        text = str(row.get("text") or "")
        forbid = list(pol.get("forbid_words") or [])
        low = text.lower()
        if any(w and str(w).lower() in low for w in forbid):
            return _err("E_FORBIDDEN_TEXT", 403, "文案命中黑名单，拒绝补发。")
        limits = dict(DEFAULT_LIMITS)
        limits.update(pol.get("limits") or {})
        if limits.get("maxMsgLen") and len(text) > int(limits["maxMsgLen"]):
            return _err("E_LIMIT", 400, "文案超过 maxMsgLen 限制。", limit="maxMsgLen")

        # 闸门 1：服务端只读 im_read 预检（浏览器不在线 / 读不到会话 → 拒绝补发，绝不盲点）
        pc_state, pc_info = _sg_precheck_thread(row, spec, timeout_s=float(body.get("precheck_timeout") or 25.0))
        if pc_state == "confirmed":
            m = (pc_info.get("match") or {}) if isinstance(pc_info, dict) else {}
            rc = {"state": "sent", "text_hash": row["text_hash"], "chars": len(text), "at": m.get("ts") or int(time.time()),
                  "message_id": m.get("message_id") or None, "preview": summary_text(text, 40),
                  "evidence": "pre_commit_reconcile_im_read", "reconciled": True}
            now = time.time()
            with im_store._tx() as c:
                c.execute("UPDATE im_sends SET status='confirmed', receipt_json=?, error='', updated=?, finished_at=? WHERE send_id=?",
                          (im_store.canonical_json(rc), now, now, sid))
            if row.get("draft_id"):
                with im_store._tx() as c:
                    c.execute("UPDATE send_drafts SET status='sent', updated=?, result_json=? WHERE draft_id=? AND status<>'rejected'",
                              (now, im_store.canonical_json({"ok": True, "receipt": rc, "reconciled": True}), row["draft_id"]))
            _release_job_idem(row, statuses=("unknown", "failed"))
            return {"ok": True, "status": "confirmed", "send_id": sid, "precheck_already_sent": True,
                    "message_id": m.get("message_id") or None, "receipt": rc,
                    "message": "补发前只读核对发现该消息已经在会话里（此前已发出），已直接归档，未重复点击。"}, 200
        if pc_state == "needs_reconcile":
            cand = ((pc_info or {}).get("candidate") or {}) if isinstance(pc_info, dict) else {}
            return _err("E_NEEDS_RECONCILE", 409, "补发前核对发现会话里有相似候选回复，请先人工确认是否已发，拒绝盲目补发。",
                        candidate=cand.get("preview") or summary_text(cand.get("text") or "", 50))
        if pc_state != "not_found":
            return _err("E_PRECHECK_READ_FAILED", 409, "补发前只读核对会话未成功（环境可能离线或标签页未连接）。为防止重复发消息，本次未点击任何按钮。",
                        detail=pc_info)

        # 闸门 2 准备：用新 dedupe_key 派发 commit_only=True 任务（页面端再次核对输入框原文==草稿后才点击）
        acct = str(env.get("account_id") or env_id)
        base_dk = str(row.get("dedupe_key") or ("commit_" + sid))
        commit_dk = (base_dk[:100] + ":c" + hashlib.sha1(("%s|%s|%s" % (sid, time.time(), uuid.uuid4().hex)).encode("utf-8")).hexdigest()[:10])
        send_body = {
            "env_id": env_id, "peer_key": row["peer_key"], "text": text,
            "dedupe_key": commit_dk, "spec_id": spec_rec["id"],
            "account_id": acct, "allow_burst": True,
            "open_timeout_ms": 6000,
            "confirm_timeout_ms": body.get("confirm_timeout_ms") or 6500,
        }
        if body.get("tab_id") is not None:
            send_body["tab_id"] = body.get("tab_id")
        orig_did = str(row.get("draft_id") or body.get("draft_id") or "")
        if not orig_did:
            try:
                _drows = [dict(r) for r in im_store._conn().execute(
                    "SELECT draft_id FROM send_drafts WHERE env_id=? AND peer_key=? AND text_hash=? AND status IN ('typed','unknown','failed','dispatched') ORDER BY created DESC LIMIT 2",
                    (env_id, row.get("peer_key") or "", row.get("text_hash") or "")).fetchall()]
                if len(_drows) == 1:
                    orig_did = str(_drows[0].get("draft_id") or "")
            except Exception:
                pass
        res = _dispatch_send(env_id, env, send_body, spec_rec, limits, commit_dk,
                             grounding=[], draft_id=(orig_did or None), allow_burst=True, timeout_s=32.0, pol=pol, commit_only=True)
        out = dict(res.get("data") or {})
        new_sid = out.get("send_id") or ""
        new_row = get_send(send_id=new_sid, sync=False) if new_sid else None
        final_status = (new_row.get("status") if new_row else out.get("status")) or out.get("status") or "unknown"

        # 旧行标记已被本次补发取代（新行已继承 draft_id 与任务状态，统一承担后续提醒与操作入口）
        if new_row and final_status in ("confirmed", "typed", "copied", "failed", "unknown"):
            _mark_superseded(sid, new_sid, "replaced by commit_only")
        if final_status == "confirmed" and orig_did:
            with im_store._tx() as c:
                c.execute("UPDATE send_drafts SET status='sent', job_id=?, updated=? WHERE draft_id=? AND status NOT IN ('rejected','expired')",
                          (new_row.get("job_id") if new_row else None, time.time(), orig_did))

        msg_map = {
            "confirmed": ("补发成功：已在会话消息列表中确认到这条回复。", True),
            "copied": ("已复制草稿，请切换到目标 IM 客户端粘贴并发送。", False),
            "typed": ("补发后文字仍留在输入框未发出（可能按钮禁用、页面拦截或焦点不在输入框）。现场文字已原样保留，可再试一次或打开会话手动发送。", False),
            "failed": ("本次未点发送：输入框里的内容已不是原草稿（E_COMPOSER_CHANGED），或发送按钮不可用。未产生任何点击。", False),
            "unknown": ("补发结果未知（超时未回执）。已停止自动重试，请点「只读对账核实」查会话是否收到，切勿直接重复重发。", False),
            "cancelled": ("补发任务已被取消（动作前取消，未发送）。", False),
        }
        mtxt, ok_flag = msg_map.get(final_status, ("补发结束，状态：%s" % final_status, final_status == "confirmed"))
        out.update({
            "ok": bool(ok_flag), "status": final_status, "effective_status": final_status,
            "previous_send_id": sid, "send_id": new_sid or sid,
            "message": mtxt, "commit_only": True, "precheck": "not_found_in_thread",
            "receipt": ((new_row.get("receipt_json") and _sg_loads(new_row.get("receipt_json"), {})) if new_row else None) or out.get("receipt") or {},
        })
        if final_status == "failed":
            nr_err = str((new_row or {}).get("error") or out.get("code") or "")
            out["code"] = nr_err or "E_COMPOSER_CHANGED"
            out["error_code"] = out["code"]
            if nr_err == "E_COMPOSER_CHANGED":
                out["message"] = "现场核对发现输入框内容已被改动或清空（不是原草稿原文），为避免发错内容未点击任何按钮。可用「重开草稿改字」重新编辑发送。"
            elif nr_err == "E_SEND_BUTTON_DISABLED":
                out["message"] = "页面的发送按钮当前仍是禁用状态（disabled），没有执行点击。请检查是否有图片/附件正在上传或必填项未完成。"
        return out, 200
    finally:
        with _SG_COMMIT_LOCK:
            _SG_COMMIT_INFLIGHT.discard(sid)


def handle_reopen_draft(body):
    body = body if isinstance(body, dict) else {}
    _ensure_schema()
    did = str(body.get("draft_id") or "")
    sid = str(body.get("send_id") or "")
    row = get_send(send_id=sid, sync=False) if sid else None
    if row and not did:
        did = str(row.get("draft_id") or "")
    d = _get_draft(did, sync=False) if did else None
    if d is None:
        return _err("E_DRAFT_NOT_FOUND", 404, "未找到关联草稿（该消息可能为直发，无草稿记录）。可用「安全补发」或手动输入。")
    if d.get("status") == "pending":
        return {"ok": True, "draft": _public_draft(d), "reopened": False, "message": "该草稿已在待审列表中，可直接编辑并批准发送。"}, 200
    if d.get("status") == "sent":
        return _err("E_DRAFT_ALREADY_SENT", 409, "该草稿已确认发出（status=sent），不能重开。如需发新内容请新建草稿。")
    now = time.time()
    pol = get_policy(d.get("env_id")) if d.get("env_id") else DEFAULT_POLICY
    ttl = float(pol.get("needs_human_ttl_s") or 3600)
    new_dk = str(d.get("dedupe_key") or did)[:100] + ":r" + uuid.uuid4().hex[:8]
    with im_store._tx() as c:
        c.execute(
            "UPDATE send_drafts SET status='pending', job_id=NULL, dedupe_key=?, updated=?, decided_at=NULL, decided_by='reopen', "
            "expires_at=? WHERE draft_id=? AND status<>'rejected'",
            (new_dk, now, now + ttl, did))
        c.execute("UPDATE send_drafts SET result_json=? WHERE draft_id=?",
                  (im_store.canonical_json({"ok": False, "reopened_from": d.get("status"), "reopened_at": now}), did))
    # 释放该草稿历史所有未确认发送的幂等锁
    try:
        with im_store._LOCK:
            srows = [dict(r) for r in im_store._conn().execute(
                "SELECT * FROM im_sends WHERE draft_id=? AND status IN ('unknown','failed','typed')", (did,)).fetchall()]
        for sr in srows:
            _release_job_idem(sr, statuses=("unknown", "failed"))
    except Exception:
        pass
    if row:
        _release_job_idem(row, statuses=("unknown", "failed"))
        if row.get("send_id"):
            _mark_superseded(row["send_id"], "reopened_draft:" + did, "operator reopened draft for editing")
    d2 = _get_draft(did, sync=False)
    return {"ok": True, "draft": _public_draft(d2), "reopened": True,
            "message": "草稿已重开为「待审」并回到待审列表，可编辑文案后点「批准发送」。注意：若旧文字仍在页面输入框，正常发送会先清空再填入新文案。"}, 200


def _sg_update_receipt_flags(send_id, flags):
    with im_store._tx() as c:
        r = c.execute("SELECT receipt_json FROM im_sends WHERE send_id=?", (send_id,)).fetchone()
        rc = _sg_loads(r[0] if r else None, {})
        rc.update(flags)
        c.execute("UPDATE im_sends SET receipt_json=?, updated=? WHERE send_id=?",
                  (im_store.canonical_json(rc), time.time(), send_id))
        return rc


def handle_attention_action(body):
    """运营显式人工处置：dismiss / undismiss / mark_sent / mark_failed。全部写审计字段，绝不伪造会话证据。"""
    body = body if isinstance(body, dict) else {}
    _ensure_schema()
    act = str(body.get("action") or "").strip()
    sid = str(body.get("send_id") or body.get("id") or "")
    jid = str(body.get("job_id") or "")
    note = str(body.get("note") or body.get("reason") or "")[:200]
    now = time.time()

    # 支持只给 job_id 的 steps 账本孤岛行
    if not sid and jid:
        if act == "mark_failed":
            if _RS is not None:
                _RS.step_reconcile(jid, "failed", {"ok": False, "reconciled": True, "operator_note": note or "operator confirmed not sent"}, "operator_mark_failed")
            return {"ok": True, "action": act, "job_id": jid, "status": "failed",
                    "message": "已将该步骤标记为「明确失败·未发出」，幂等占位已释放。"}, 200
        if act == "mark_sent":
            if _RS is not None:
                _RS.step_reconcile(jid, "confirmed", {"ok": True, "reconciled": True, "receipt": {"state": "sent"}, "operator_note": note or "operator confirmed sent"}, "operator_mark_sent")
            return {"ok": True, "action": act, "job_id": jid, "status": "confirmed",
                    "message": "已将该步骤标记为「已发出」并归档。"}, 200

    row = get_send(send_id=sid, sync=False) if sid else None
    if row is None:
        return _err("E_SEND_UNKNOWN", 404, "未找到该发送记录。")
    sid = row["send_id"]

    if act == "dismiss":
        _sg_update_receipt_flags(sid, {"attention_dismissed": True, "dismissed_at": now, "dismiss_note": note})
        return {"ok": True, "action": "dismiss", "send_id": sid, "status": row.get("status"),
                "message": "已关闭本条提醒（账本真实状态仍为 %s，未伪造成已发送；仅不再显示在待处理提醒中）。" % row.get("status")}, 200
    if act == "undismiss":
        _sg_update_receipt_flags(sid, {"attention_dismissed": False})
        return {"ok": True, "action": "undismiss", "send_id": sid, "status": row.get("status"),
                "message": "已恢复提醒。"}, 200

    if act == "mark_sent":
        rc = {"state": "sent", "text_hash": row.get("text_hash"), "chars": len(str(row.get("text") or "")),
              "at": int(now), "message_id": None, "preview": summary_text(row.get("text") or "", 40),
              "evidence": "operator_manual_attest_sent", "manual_attest": True, "operator_note": note}
        with im_store._tx() as c:
            c.execute("UPDATE im_sends SET status='confirmed', receipt_json=?, error='', updated=?, finished_at=? WHERE send_id=?",
                      (im_store.canonical_json(rc), now, now, sid))
            if row.get("draft_id"):
                c.execute("UPDATE send_drafts SET status='sent', updated=?, result_json=? WHERE draft_id=? AND status<>'rejected'",
                          (now, im_store.canonical_json({"ok": True, "receipt": rc, "manual_attest": True}), row["draft_id"]))
        if _RS is not None and row.get("job_id"):
            try:
                st = _RS.step_get(row["job_id"]) or {}
                if st.get("status") not in ("cancelled", "confirmed", "completed"):
                    _RS.step_transition(row["job_id"], "confirmed", result={"ok": True, "receipt": rc, "manual_attest": True}, reason="operator_mark_sent")
            except Exception:
                pass
        _release_job_idem(row, statuses=("unknown", "failed"))
        return {"ok": True, "action": "mark_sent", "send_id": sid, "status": "confirmed",
                "message": "已按你的确认归档为「已发出」，账本证据标记为 operator_manual_attest_sent（运营人工确认）。"}, 200

    if act == "mark_failed":
        rc_old = _sg_loads(row.get("receipt_json"), {})
        rc = {"state": "failed", "text_hash": row.get("text_hash"), "evidence": "operator_confirmed_not_sent",
              "operator_verified_unsent": True, "operator_note": note, "prev_receipt_state": rc_old.get("state")}
        with im_store._tx() as c:
            c.execute("UPDATE im_sends SET status='failed', receipt_json=?, error='E_OPERATOR_CONFIRMED_NOT_SENT', updated=?, finished_at=? WHERE send_id=?",
                      (im_store.canonical_json(rc), now, now, sid))
            if row.get("draft_id"):
                c.execute("UPDATE send_drafts SET status='failed', updated=? WHERE draft_id=? AND status<>'rejected'",
                          (now, row["draft_id"]))
        if _RS is not None and row.get("job_id"):
            try:
                st = _RS.step_get(row["job_id"]) or {}
                if st.get("status") not in ("cancelled", "confirmed", "completed", "failed"):
                    _RS.step_transition(row["job_id"], "failed", result={"ok": False, "error": "E_OPERATOR_CONFIRMED_NOT_SENT", "receipt": rc}, reason="operator_mark_failed")
            except Exception:
                pass
        _release_job_idem(row, statuses=("unknown", "failed"))
        return {"ok": True, "action": "mark_failed", "send_id": sid, "status": "failed", "operator_verified_unsent": True,
                "message": "已标记为「确认未发出」，幂等锁已释放。现在可以直接点「安全补发」或「重开草稿改字」。"}, 200

    return _err("E_BAD_ACTION", 400, "action 必须是 dismiss/undismiss/mark_sent/mark_failed 之一。")


def handle_reconcile_step(body):
    """对发送结果做真只读 im_read 对账（走 handle_reconcile 完整账本逻辑），并支持只给 job_id 的步骤孤岛。"""
    body = body if isinstance(body, dict) else {}
    _ensure_schema()
    jid = str(body.get("job_id") or "")
    sid = str(body.get("send_id") or "")
    row = get_send(send_id=sid, sync=False) if sid else (get_send(job_id=jid, sync=False) if jid else None)
    if row is not None:
        dec_body = {"send_id": row["send_id"], "window_s": float(body.get("window_s") if body.get("window_s") is not None else 1.0),
                    "final": bool(body.get("final"))}
        hr_res = handle_reconcile(dec_body)
        d, code = hr_res if isinstance(hr_res, tuple) else (hr_res, 200)
        d = dict(d or {})
        st_out = str(d.get("state") or "")
        if st_out == "confirmed":
            d["message"] = "只读核对已在会话消息中找到原文，已更新为已确认发出。"
        elif st_out == "needs_reconcile":
            d["message"] = "会话里有相似候选回复，请人工确认是否已发出。"
        elif st_out == "failed":
            d["message"] = "只读核对在会话消息中未找到该原文，已更新为明确未发出并释放重发锁。"
            # typed 行若只读确认会话确实没有，且输入框已空或人工点了对账：标 failed 并释放锁（handle_reconcile 已处理 im_sends）
            r_after = get_send(send_id=row["send_id"], sync=False) or {}
            if r_after.get("status") in ("failed", "confirmed"):
                _release_job_idem(row, statuses=("unknown", "failed"))
        else:
            d["message"] = "本次只读核对暂未在会话里找到新回复（消息可能仍卡在输入框未发出，或刚发出尚未同步）。如确认没发出去，可点「安全补发」或「确认未发出」。"
            # 关键：对 typed 行做只读对账时，evaluate_reconcile 未找到气泡会返回 failed/unknown，
            # 绝不能把仍卡在输入框的 typed 覆盖成永久 unknown——若 im_sends 被写成 failed 但输入框仍有原文，安全补发照样可用。
        return d, code

    if not jid:
        return _err("E_JOB_ID_REQUIRED", 400, "缺少 job_id 或 send_id。")
    st = _RS.step_get(jid) if _RS is not None else None
    if not st:
        return _err("E_STEP_UNKNOWN", 404, "未找到该步骤。")
    return _err("E_STEP_ORPHAN_READ_HINT", 409, "该步骤没有 im_sends 账本行，请直接对照会话记录后点「标为已发出」或「确认未发出」闭环。")


def handle_get(handler, p, qs):
    def q1(k, default=None):
        v = qs.get(k)
        return (v[0] if isinstance(v, list) and v else v) if v is not None else default

    if p == "/api/ext/im/attention":
        _ensure_schema()
        try:
            _lim = max(1, min(200, int(q1("limit") or 60)))
        except Exception:
            _lim = 60
        return handler._json(list_attention(limit=_lim)) or True

    if p == "/api/ext/im/policies":
        _ensure_schema()
        eid = str(q1("env_id") or "")
        with im_store._LOCK:
            if eid:
                rows = im_store._conn().execute("SELECT env_id, policy_json, updated FROM send_policies WHERE env_id=?", (eid,)).fetchall()
            else:
                rows = im_store._conn().execute("SELECT env_id, policy_json, updated FROM send_policies ORDER BY updated DESC").fetchall()
        out = []
        for r in rows:
            pol = get_policy(r["env_id"])
            out.append({"env_id": r["env_id"], "policy": pol, "updated": r["updated"], "explicit": True})
        return handler._json({"ok": True, "policies": out, "default_mode": "approve", "default_policy": dict(DEFAULT_POLICY)}) or True

    if p == "/api/ext/im/drafts":
        _ensure_schema()
        _lazy_expire_all()
        status = str(q1("status") or "")
        eid = str(q1("env_id") or "")
        limit = max(1, min(200, int(q1("limit") or 50)))
        sql = "SELECT * FROM send_drafts"
        cond, args = [], []
        if status:
            _sts = [s.strip() for s in status.split(",") if s.strip()]
            if len(_sts) == 1:
                cond.append("status=?"); args.append(_sts[0])
            elif _sts:
                cond.append("status IN (" + ",".join("?" for _ in _sts) + ")"); args.extend(_sts)
        if eid:
            cond.append("env_id=?"); args.append(eid)
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY created DESC LIMIT ?"
        args.append(limit)
        with im_store._LOCK:
            rows = [dict(r) for r in im_store._conn().execute(sql, tuple(args)).fetchall()]
        return handler._json({"ok": True, "drafts": [_public_draft(r) for r in rows], "count": len(rows)}) or True

    if p == "/api/ext/im/sends":
        _ensure_schema()
        cond, args = [], []
        for col, k in (("env_id", "env_id"), ("peer_key", "peer_key"), ("status", "status")):
            v = str(q1(k) or "")
            if v:
                cond.append("%s=?" % col); args.append(v)
        limit = max(1, min(200, int(q1("limit") or 50)))
        sql = "SELECT * FROM im_sends"
        if cond:
            sql += " WHERE " + " AND ".join(cond)
        sql += " ORDER BY created DESC LIMIT ?"
        args.append(limit)
        with im_store._LOCK:
            rids = [r["send_id"] for r in im_store._conn().execute(sql, tuple(args)).fetchall()]
        sends = []
        for sid in rids:
            r = get_send(send_id=sid, sync=True)
            if r is not None:
                sends.append(_public_send(r))
        return handler._json({"ok": True, "sends": sends, "count": len(sends)}) or True

    if p == "/api/ext/im/send/get":
        sid = str(q1("send_id") or "")
        jid = str(q1("job_id") or "")
        r = get_send(send_id=sid or None, job_id=jid or None, sync=True)
        if r is None:
            return handler._json({"ok": False, "error": "E_SEND_UNKNOWN", "code": "E_SEND_UNKNOWN"}, code=404) or True
        out = _public_send(r, include_text=True)
        return handler._json({"ok": True, "send": out, "receipt": out["receipt"]}) or True

    return False


def _lazy_expire_all():
    now = time.time()
    with im_store._tx() as c:
        c.execute("UPDATE send_drafts SET status='expired', updated=? WHERE status='pending' AND expires_at IS NOT NULL AND expires_at<?", (now, now))


def handle_post(handler, p, body):
    body = body if isinstance(body, dict) else {}
    if p == "/api/ext/im/policy":
        _ensure_schema()
        # 解析 env
        env = None
        if isinstance(body.get("target"), dict) and body["target"]:
            env, err = _RS.resolve_target(body["target"])
            if err or env is None:
                d = dict(err or {"ok": False, "error": "E_TARGET_UNKNOWN"})
                d["code"] = d.get("error")
                return handler._json(d, code=(404 if d.get("error") == "E_TARGET_UNKNOWN" else 409)) or True
        else:
            eid = str(body.get("env_id") or "")
            cid = str(body.get("client_id") or "")
            if eid:
                env = _RS.get_env(eid)
            elif cid:
                env = _RS.env_by_client(cid)
            if env is None:
                return handler._json({"ok": False, "error": "E_ENV_UNKNOWN", "code": "E_ENV_UNKNOWN"}, code=404) or True
        pol, err = set_policy(env["env_id"], body)
        if err:
            return handler._json({"ok": False, "error": "E_POLICY_INVALID", "code": "E_POLICY_INVALID", "message": err}, code=400) or True
        return handler._json({"ok": True, "env_id": env["env_id"], "policy": pol}) or True

    if p in ("/api/ext/im/send", "/api/ext/im/invoke_send"):
        out, code = handle_send(body)
        return handler._json(out, code=code) or True

    if p == "/api/ext/im/approve":
        out, code = handle_approve(body)
        return handler._json(out, code=code) or True

    if p == "/api/ext/im/reconcile":
        out, code = handle_reconcile(body)
        return handler._json(out, code=code) or True

    if p in ("/api/ext/im/attention", "/api/ext/im/commit_typed", "/api/ext/im/reopen_draft", "/api/ext/im/reconcile_step"):
        _sg_fn = {
            "/api/ext/im/attention": handle_attention_action,
            "/api/ext/im/commit_typed": handle_commit_typed,
            "/api/ext/im/reopen_draft": handle_reopen_draft,
            "/api/ext/im/reconcile_step": handle_reconcile_step,
        }[p]
        out, code = _sg_fn(body)
        return handler._json(out, code=code) or True

    return False
