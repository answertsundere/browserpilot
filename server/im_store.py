# -*- coding: utf-8 -*-
"""im_store.py — SPEC-003 read-only IM event store, spec registry, facts and watch subscriptions (v0.36.0 / M3).

Owns its own SQLite database (default `im_store.db` next to this file, overridable via `BP_IM_STORE_DB`).
Hard boundaries (SPEC-003 §7–§8, CONTEXT.md §5):
- `im_store.db` never receives message bodies (`text`), `raw_hint`, HTML or screenshots; only redacted `summary` (<=60 chars).
- `events.event_id` is PRIMARY KEY and inserted with INSERT OR IGNORE (dedupe layer 2); ack covers all valid ids.
- `facts` always carry `source_event_id`; `context` is strictly SQL-scoped by `(env_id, peer_key)` (V6 isolation).
- Platform differences come only from JSON specs (+ optional locally bundled adapters, never remote JS).
- M3 is read-only: `im_send` is refused everywhere; `im_watch` goes through `/api/ext/im/watch` (watch_set, not a job slot).
"""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
import threading
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_DB_PATH = None
_DB = None
_LOCK = threading.RLock()
_JOBS = None
_RS = None

EVENT_RETENTION_S = 30 * 86400
FACT_RETENTION_S = 180 * 86400
MAX_EVENTS_PER_BATCH = 50
SPEC_ID_RE = re.compile(r"^im_[a-z0-9_]{1,40}$")

EVENT_KINDS = ("msg_in", "msg_out", "unread", "peer_added", "peer_removed", "system", "error")
READ_OPS = ("im_map", "im_list", "im_open", "im_read", "im_sync")

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_IDCARD_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_WS_RE = re.compile(r"\s+")


def redact_text(s):
    t = str(s or "")
    t = _PHONE_RE.sub("[PHONE]", t)
    t = _EMAIL_RE.sub("[EMAIL]", t)
    t = _IDCARD_RE.sub("[ID]", t)
    return t


def summary_text(s, limit=60):
    t = _WS_RE.sub(" ", redact_text(s)).strip()
    return t[:limit]


def sha256_hex(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def canonical_json(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def configure(db_path=None):
    global _DB, _DB_PATH
    with _LOCK:
        if _DB is not None:
            try:
                _DB.close()
            except Exception:
                pass
            _DB = None
        _DB_PATH = db_path or os.environ.get("BP_IM_STORE_DB") or os.path.join(_HERE, "im_store.db")
        d = os.path.dirname(os.path.abspath(_DB_PATH))
        if d:
            os.makedirs(d, exist_ok=True)
    _conn()
    return _DB_PATH


def bind(jobs=None, runtime_store=None):
    global _JOBS, _RS
    if jobs is not None:
        _JOBS = jobs
    if runtime_store is not None:
        _RS = runtime_store


def _conn():
    global _DB, _DB_PATH
    with _LOCK:
        if _DB is None:
            if not _DB_PATH:
                configure()
            _DB = sqlite3.connect(_DB_PATH, check_same_thread=False, timeout=15)
            _DB.row_factory = sqlite3.Row
            _DB.execute("PRAGMA journal_mode=WAL")
            _DB.execute("PRAGMA busy_timeout=5000")
            _DB.execute("PRAGMA synchronous=NORMAL")
            _init_schema(_DB)
        return _DB


def _tx():
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
        with _LOCK:
            c = _conn()
            try:
                yield c
                c.commit()
            except Exception:
                c.rollback()
                raise
    return _ctx()


def _init_schema(c):
    c.executescript("""
CREATE TABLE IF NOT EXISTS peers (
  env_id TEXT NOT NULL, peer_key TEXT NOT NULL, name TEXT NOT NULL DEFAULT '',
  first_seen REAL NOT NULL, last_seen REAL NOT NULL, facts_json TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY(env_id, peer_key)
);
CREATE TABLE IF NOT EXISTS facts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, env_id TEXT NOT NULL, peer_key TEXT NOT NULL,
  kind TEXT NOT NULL, value TEXT NOT NULL, source_event_id TEXT NOT NULL,
  confidence REAL NOT NULL DEFAULT 1.0, created REAL NOT NULL, updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_im_facts_peer ON facts(env_id, peer_key, updated);
CREATE TABLE IF NOT EXISTS events (
  event_id TEXT PRIMARY KEY, env_id TEXT NOT NULL, spec_id TEXT NOT NULL DEFAULT '',
  peer_key TEXT NOT NULL, kind TEXT NOT NULL, message_id TEXT,
  ts REAL NOT NULL, observed_at REAL NOT NULL, summary TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_im_events_env_rowid ON events(env_id, ts, observed_at);
CREATE INDEX IF NOT EXISTS idx_im_events_peer ON events(env_id, peer_key, ts);
CREATE TABLE IF NOT EXISTS streams (
  env_id TEXT NOT NULL, spec_id TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 0,
  updated REAL NOT NULL, PRIMARY KEY(env_id, spec_id)
);
CREATE TABLE IF NOT EXISTS todos (
  id INTEGER PRIMARY KEY AUTOINCREMENT, env_id TEXT NOT NULL, peer_key TEXT NOT NULL,
  reason TEXT NOT NULL DEFAULT '', question TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS specs (
  id TEXT PRIMARY KEY, spec_json TEXT NOT NULL, sha256 TEXT NOT NULL,
  version INTEGER NOT NULL, min_version INTEGER NOT NULL DEFAULT 1,
  source TEXT NOT NULL DEFAULT 'upload', updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS subscriptions (
  env_id TEXT NOT NULL, spec_id TEXT NOT NULL, peers_json TEXT NOT NULL DEFAULT '"*"',
  kinds_json TEXT NOT NULL DEFAULT '[]', updated REAL NOT NULL,
  PRIMARY KEY(env_id, spec_id)
);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
""")


# ---------------------------------------------------------------------------
# Spec registry (SPEC-003 §4)
# ---------------------------------------------------------------------------

def _spec_dirs():
    dirs = []
    env_d = os.environ.get("BP_IM_SPEC_DIR")
    if env_d:
        dirs.append(env_d)
    dirs.append(os.path.join(_HERE, "page_specs"))
    dirs.append(os.path.join(os.path.dirname(_HERE), "extension", "page_specs"))
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        dirs.append(os.path.join(meipass, "page_specs"))
    if getattr(sys, "frozen", False):
        exe_d = os.path.dirname(os.path.abspath(sys.executable))
        dirs.append(os.path.join(exe_d, "page_specs"))
        dirs.append(os.path.join(exe_d, "extension", "page_specs"))
    seen, out = set(), []
    for d in dirs:
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return out


_BUILTIN_CACHE = {}


def _builtin_specs():
    now_t = time.time()
    if _BUILTIN_CACHE.get("_t") and now_t - _BUILTIN_CACHE["_t"] < 3.0:
        return _BUILTIN_CACHE.get("items", {})
    items = {}
    for d in _spec_dirs():
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not (fn.startswith("im_") and fn.endswith(".json")):
                continue
            fp = os.path.join(d, fn)
            try:
                with open(fp, "r", encoding="utf-8") as f:
                    sp = json.load(f)
                if isinstance(sp, dict) and sp.get("kind") == "im" and SPEC_ID_RE.match(str(sp.get("id") or "")):
                    items.setdefault(sp["id"], sp)
            except Exception:
                continue
    _BUILTIN_CACHE["items"] = items
    _BUILTIN_CACHE["_t"] = now_t
    return items


def _sign_key_bytes():
    try:
        import component_hub
        return bytes.fromhex(component_hub._sign_key())
    except Exception:
        with _LOCK:
            c = _conn()
            row = c.execute("SELECT v FROM meta WHERE k='spec_sign_key'").fetchone()
            if row:
                return bytes.fromhex(row["v"])
            kb = os.urandom(32).hex()
            with _tx() as tc:
                tc.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('spec_sign_key',?)", (kb,))
            return bytes.fromhex(kb)


def validate_spec(spec):
    """Returns (cleaned_spec, error_message)."""
    if not isinstance(spec, dict):
        return None, "spec must be a JSON object"
    sid = str(spec.get("id") or "")
    if not SPEC_ID_RE.match(sid):
        return None, "invalid im spec id (expected im_<slug>): %r" % sid
    if spec.get("kind") != "im":
        return None, "spec.kind must be 'im'"
    lst = spec.get("list")
    th = spec.get("thread")
    if not isinstance(lst, dict) or not lst.get("item"):
        return None, "spec.list.item selector is required"
    if not isinstance(th, dict) or not th.get("bubble"):
        return None, "spec.thread.bubble selector is required"
    up = str(spec.get("urlPattern") or "")
    if up:
        try:
            re.compile(up)
        except Exception as e:
            return None, "invalid urlPattern regex: %s" % e
    clean = json.loads(canonical_json(spec))
    clean["version"] = max(1, int(clean.get("version") or 1))
    clean["min_version"] = max(1, int(clean.get("min_version") if clean.get("min_version") is not None else clean["version"]))
    clean["min_extension"] = str(clean.get("min_extension") or "0.36.0")
    lim = clean.get("limits")
    if lim is not None and not isinstance(lim, dict):
        return None, "spec.limits must be an object"
    priv = clean.get("privacy")
    if priv is not None and not isinstance(priv, dict):
        return None, "spec.privacy must be an object"
    inp = clean.get("input")
    if inp is not None:
        if not isinstance(inp, dict):
            return None, "spec.input must be an object"
        if inp.get("selector") is not None and not str(inp.get("selector") or "").strip():
            return None, "spec.input.selector must be a non-empty string when set"
        if inp.get("mode") is not None and inp.get("mode") not in ("auto", "contenteditable", "input", "textarea"):
            return None, "spec.input.mode must be auto|contenteditable|input|textarea"
        if inp.get("send") is not None:
            sv = str(inp.get("send") or "")
            if sv != "enter" and not sv.startswith("button:"):
                return None, "spec.input.send must be 'enter' or 'button:<selector>'"
            if sv.startswith("button:") and not sv[7:].strip():
                return None, "spec.input.send button selector is empty"
        cf = inp.get("confirm")
        if cf is not None:
            if not isinstance(cf, dict):
                return None, "spec.input.confirm must be an object"
            if cf.get("strategy") is not None and cf.get("strategy") not in ("last_outgoing_contains", "composer_cleared"):
                return None, "spec.input.confirm.strategy must be last_outgoing_contains|composer_cleared"
            for nk in ("stableMs", "timeoutMs"):
                if cf.get(nk) is not None:
                    try:
                        if float(cf[nk]) < 0:
                            return None, "spec.input.confirm.%s must be >= 0" % nk
                    except Exception:
                        return None, "spec.input.confirm.%s must be a number" % nk
    return clean, None


def pack_spec(clean_spec, source="builtin", updated=None):
    sj = canonical_json(clean_spec)
    return {
        "id": clean_spec["id"],
        "version": int(clean_spec.get("version") or 1),
        "min_version": int(clean_spec.get("min_version") if clean_spec.get("min_version") is not None else clean_spec.get("version") or 1),
        "min_extension": str(clean_spec.get("min_extension") or "0.36.0"),
        "label": str(clean_spec.get("label") or clean_spec["id"]),
        "spec": clean_spec,
        "spec_json": sj,
        "sha256": sha256_hex(sj),
        "source": source,
        "updated": float(updated if updated is not None else time.time()),
    }


def get_spec_record(spec_id):
    if not spec_id:
        return None
    sid = str(spec_id)
    with _LOCK:
        c = _conn()
        row = c.execute("SELECT * FROM specs WHERE id=?", (sid,)).fetchone()
    if row is not None:
        try:
            sp = json.loads(row["spec_json"])
            rec = pack_spec(sp, source=row["source"], updated=row["updated"])
            rec["min_version"] = int(row["min_version"] or rec["min_version"])
            return rec
        except Exception:
            pass
    b = _builtin_specs().get(sid)
    if b is not None:
        clean, err = validate_spec(b)
        if clean is not None:
            rec = pack_spec(clean, source="builtin", updated=0.0)
            rec["sig"] = hmac.new(_sign_key_bytes(), rec["spec_json"].encode("utf-8"), hashlib.sha256).hexdigest()
            return rec
    return None


def list_specs():
    out = {}
    for sid, b in _builtin_specs().items():
        clean, _ = validate_spec(b)
        if clean is not None:
            rec = pack_spec(clean, source="builtin", updated=0.0)
            rec["sig"] = hmac.new(_sign_key_bytes(), rec["spec_json"].encode("utf-8"), hashlib.sha256).hexdigest()
            out[sid] = rec
    with _LOCK:
        c = _conn()
        rows = [dict(r) for r in c.execute("SELECT * FROM specs ORDER BY id").fetchall()]
    for r in rows:
        try:
            sp = json.loads(r["spec_json"])
            rec = pack_spec(sp, source=r["source"], updated=r["updated"])
            rec["min_version"] = int(r["min_version"] or rec["min_version"])
            rec["sig"] = hmac.new(_sign_key_bytes(), rec["spec_json"].encode("utf-8"), hashlib.sha256).hexdigest()
            out[rec["id"]] = rec
        except Exception:
            continue
    return [out[k] for k in sorted(out.keys())]


def min_spec_version(spec_id):
    if not spec_id:
        return None
    rec = get_spec_record(spec_id)
    return rec["min_version"] if rec else None


def save_spec(spec, source="upload"):
    clean, err = validate_spec(spec)
    if err:
        return None, err
    sid = clean["id"]
    sj = canonical_json(clean)
    sh = sha256_hex(sj)
    with _LOCK:
        c = _conn()
        prev = c.execute("SELECT * FROM specs WHERE id=?", (sid,)).fetchone()
        b = _builtin_specs().get(sid)
        ref_ver = int(prev["version"]) if prev is not None else (int(b.get("version") or 1) if b else 0)
        ref_min = int(prev["min_version"] or prev["version"]) if prev is not None else 1
        if prev is not None and prev["sha256"] == sh:
            # Identical content re-upload: keep stored row (bump nothing).
            pass
        else:
            if int(clean["version"]) <= ref_ver:
                clean["version"] = ref_ver + 1
            if int(clean["min_version"]) < ref_min:
                clean["min_version"] = ref_min
            sj = canonical_json(clean)
            sh = sha256_hex(sj)
            now_t = time.time()
            with _tx() as tc:
                tc.execute(
                    "INSERT OR REPLACE INTO specs(id,spec_json,sha256,version,min_version,source,updated) VALUES(?,?,?,?,?,?,?)",
                    (sid, sj, sh, int(clean["version"]), int(clean["min_version"]), source, now_t),
                )
    rec = get_spec_record(sid)
    rec["sig"] = hmac.new(_sign_key_bytes(), rec["spec_json"].encode("utf-8"), hashlib.sha256).hexdigest()
    return rec, None


# ---------------------------------------------------------------------------
# Events (SPEC-003 §6, §8)
# ---------------------------------------------------------------------------

def _sanitize_event(raw, env_id, now_t):
    if not isinstance(raw, dict):
        return None
    eid = str(raw.get("event_id") or "")
    if not (1 <= len(eid) <= 128) or not re.match(r"^[A-Za-z0-9_-]+$", eid):
        return None
    pk = str(raw.get("peer_key") or "")[:200]
    if not pk:
        return None
    kind = str(raw.get("kind") or "")
    if kind not in EVENT_KINDS:
        return None
    spec_id = str(raw.get("spec_id") or "")[:60]
    mid = raw.get("message_id")
    mid = (str(mid)[:200] if mid is not None and str(mid) != "" else None)
    try:
        ts = float(raw.get("ts") if raw.get("ts") is not None else raw.get("observed_at") or now_t)
    except Exception:
        ts = now_t
    if ts > 1e12:
        ts = ts / 1000.0  # accept epoch-ms or epoch-seconds, store seconds
    try:
        obs = float(raw.get("observed_at") or now_t)
    except Exception:
        obs = now_t
    if obs > 1e12:
        obs = obs / 1000.0
    # Whitelist ONLY summary text — never text/body/raw_hint/html/shot.
    summ = summary_text(raw.get("summary") or "", 60)
    return (eid, env_id, spec_id, pk, kind, mid, ts, obs, summ)


def ingest_events(body):
    if _RS is None:
        return {"ok": False, "error": "E_NOT_CONFIGURED"}, 503
    body = body if isinstance(body, dict) else {}
    env_id = str(body.get("env_id") or "")
    if not env_id:
        return {"ok": False, "error": "E_ENV_REQUIRED", "message": "env_id 必填"}, 400
    env = _RS.get_env(env_id)
    if env is None:
        return {"ok": False, "error": "E_ENV_UNKNOWN", "env_id": env_id}, 404
    gen = body.get("gen")
    if gen is not None and gen != "":
        try:
            if int(gen) != int(env.get("generation") or 0):
                return {"ok": False, "error": "E_STALE_GENERATION", "code": "E_STALE_GENERATION",
                        "generation": env.get("generation"), "sent_gen": gen}, 409
        except Exception:
            return {"ok": False, "error": "E_STALE_GENERATION", "generation": env.get("generation")}, 409
    raw_list = body.get("events")
    if not isinstance(raw_list, list):
        return {"ok": False, "error": "E_EVENTS_REQUIRED", "message": "events 必须是数组"}, 400
    if len(raw_list) > MAX_EVENTS_PER_BATCH:
        return {"ok": False, "error": "E_BATCH_TOO_LARGE", "message": "单批最多 %d 条" % MAX_EVENTS_PER_BATCH,
                "max": MAX_EVENTS_PER_BATCH}, 400
    now_t = time.time()
    clean = []
    seen_in_batch = set()
    for r in raw_list:
        ev = _sanitize_event(r, env_id, now_t)
        if ev is not None and ev[0] not in seen_in_batch:
            seen_in_batch.add(ev[0])
            clean.append(ev)
    ack = [ev[0] for ev in clean]
    spec_ids_touched = set()
    peer_last = {}
    inserted = 0
    with _tx() as tc:
        for ev in clean:
            cur = tc.execute(
                "INSERT OR IGNORE INTO events(event_id,env_id,spec_id,peer_key,kind,message_id,ts,observed_at,summary) "
                "VALUES(?,?,?,?,?,?,?,?,?)", ev)
            inserted += (cur.rowcount or 0)
            spec_ids_touched.add((env_id, ev[2]))
            pk = ev[3]
            if pk not in peer_last or ev[7] >= peer_last[pk][1]:
                peer_last[pk] = (ev[8], ev[7], ev[6])
        max_row = tc.execute("SELECT COALESCE(MAX(rowid),0) AS m FROM events WHERE env_id=?", (env_id,)).fetchone()["m"]
        for (eid, sid) in spec_ids_touched:
            if not sid:
                continue
            rmax = tc.execute("SELECT COALESCE(MAX(rowid),0) AS m FROM events WHERE env_id=? AND spec_id=?",
                              (eid, sid)).fetchone()["m"]
            tc.execute("INSERT OR REPLACE INTO streams(env_id,spec_id,cursor,updated) VALUES(?,?,?,?)",
                       (eid, sid, rmax, now_t))
        for pk, (summ, obs, ts) in peer_last.items():
            nm = summary_text(summ, 80) if summ else ""
            existing = tc.execute("SELECT first_seen, name FROM peers WHERE env_id=? AND peer_key=?",
                                  (env_id, pk)).fetchone()
            fs = existing["first_seen"] if existing else ts
            keep_name = existing["name"] if existing and existing["name"] and not nm.startswith("未读") else (nm or (existing["name"] if existing else ""))
            tc.execute("INSERT OR REPLACE INTO peers(env_id,peer_key,name,first_seen,last_seen,facts_json) VALUES(?,?,?,?,?,"
                       "COALESCE((SELECT facts_json FROM peers WHERE env_id=? AND peer_key=?),'{}'))",
                       (env_id, pk, keep_name, fs, obs, env_id, pk))
        # Retention GC (SPEC §8: events 30d, facts 180d). Probabilistic so hot path stays O(1)-ish.
        if (int(now_t * 1000) % 25) == 0:
            tc.execute("DELETE FROM events WHERE observed_at < ?", (now_t - EVENT_RETENTION_S,))
            tc.execute("DELETE FROM facts WHERE updated < ?", (now_t - FACT_RETENTION_S,))
        row_c = tc.execute("SELECT COUNT(*) AS c, COUNT(DISTINCT event_id) AS d FROM events WHERE env_id=?",
                           (env_id,)).fetchone()
        env_total, env_distinct = int(row_c["c"]), int(row_c["d"])
    return {"ok": True, "ack": ack, "cursor": int(max_row), "received": len(raw_list), "valid": len(clean),
            "inserted": inserted, "deduped": len(clean) - inserted, "env_total": env_total,
            "env_distinct": env_distinct}, 200


def _row_to_event(r):
    d = dict(r)
    d.pop("_seq", None)
    return d


def query_events(env_id=None, since=0, limit=200, peer_key=None, kind=None, spec_id=None):
    since_i = max(0, int(since or 0))
    lim = max(1, min(1000, int(limit or 200)))
    sql = "SELECT rowid AS _seq, event_id,env_id,spec_id,peer_key,kind,message_id,ts,observed_at,summary FROM events WHERE rowid > ?"
    args = [since_i]
    if env_id:
        sql += " AND env_id=?"
        args.append(env_id)
    if peer_key:
        sql += " AND peer_key=?"
        args.append(peer_key)
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    if spec_id:
        sql += " AND spec_id=?"
        args.append(spec_id)
    sql += " ORDER BY rowid ASC LIMIT ?"
    args.append(lim)
    with _LOCK:
        c = _conn()
        rows = c.execute(sql, args).fetchall()
        out = []
        max_seq = since_i
        for r in rows:
            seq = int(r["_seq"])
            if seq > max_seq:
                max_seq = seq
            out.append(_row_to_event(r))
        resp = {"ok": True, "events": out, "cursor": max_seq, "count": len(out), "has_more": len(out) >= lim}
        if env_id:
            rc = c.execute("SELECT COUNT(*) AS c, COUNT(DISTINCT event_id) AS d, COALESCE(MAX(rowid),0) AS m FROM events WHERE env_id=?",
                           (env_id,)).fetchone()
            resp["env_total"] = int(rc["c"])
            resp["env_distinct"] = int(rc["d"])
            resp["env_max_cursor"] = int(rc["m"])
        return resp


def upsert_peers(body):
    env_id = str(body.get("env_id") or "")
    if not env_id:
        return {"ok": False, "error": "E_ENV_REQUIRED"}, 400
    items = body.get("peers")
    if not isinstance(items, list):
        return {"ok": False, "error": "E_PEERS_REQUIRED"}, 400
    now_t = time.time()
    n = 0
    with _tx() as tc:
        for p in items[:1000]:
            if not isinstance(p, dict):
                continue
            pk = str(p.get("peer_key") or "")[:200]
            if not pk:
                continue
            nm = summary_text(p.get("name") or "", 120)
            ls = p.get("last_ts")
            try:
                ts_v = float(ls) / 1000.0 if ls and float(ls) > 1e12 else (float(ls) if ls else now_t)
            except Exception:
                ts_v = now_t
            ex = tc.execute("SELECT first_seen, name, facts_json FROM peers WHERE env_id=? AND peer_key=?",
                            (env_id, pk)).fetchone()
            tc.execute(
                "INSERT OR REPLACE INTO peers(env_id,peer_key,name,first_seen,last_seen,facts_json) VALUES(?,?,?,?,?,?)",
                (env_id, pk, nm or (ex["name"] if ex else ""), ex["first_seen"] if ex else now_t,
                 max(now_t, ts_v), ex["facts_json"] if ex else "{}"))
            n += 1
    return {"ok": True, "count": n}, 200


def add_fact(body):
    env_id = str(body.get("env_id") or "")
    pk = str(body.get("peer_key") or "")
    kind = str(body.get("kind") or "")[:40]
    src = str(body.get("source_event_id") or "")
    if not (env_id and pk and kind):
        return {"ok": False, "error": "E_FACT_FIELDS", "message": "env_id, peer_key, kind 必填"}, 400
    if not src:
        return {"ok": False, "error": "E_FACT_SOURCE_REQUIRED", "message": "事实必须带 source_event_id"}, 400
    val = body.get("value")
    val_s = val if isinstance(val, str) else canonical_json(val)
    val_s = val_s[:500]
    conf = float(body.get("confidence") if body.get("confidence") is not None else 1.0)
    now_t = time.time()
    with _tx() as tc:
        cur = tc.execute(
            "INSERT INTO facts(env_id,peer_key,kind,value,source_event_id,confidence,created,updated) VALUES(?,?,?,?,?,?,?,?)",
            (env_id, pk, kind, val_s, src, conf, now_t, now_t))
        fid = cur.lastrowid
        ex = tc.execute("SELECT facts_json, first_seen FROM peers WHERE env_id=? AND peer_key=?",
                        (env_id, pk)).fetchone()
        fmap = {}
        if ex and ex["facts_json"]:
            try:
                fmap = json.loads(ex["facts_json"]) or {}
            except Exception:
                fmap = {}
        fmap[kind] = {"value": val, "source_event_id": src, "updated": now_t, "confidence": conf}
        tc.execute(
            "INSERT OR REPLACE INTO peers(env_id,peer_key,name,first_seen,last_seen,facts_json) VALUES(?,?,"
            "COALESCE((SELECT name FROM peers WHERE env_id=? AND peer_key=?),''),"
            "COALESCE((SELECT first_seen FROM peers WHERE env_id=? AND peer_key=?),?),"
            "?,?)",
            (env_id, pk, env_id, pk, env_id, pk, now_t, now_t, canonical_json(fmap)))
    return {"ok": True, "id": fid, "updated": now_t}, 200


def get_facts_map(env_id, peer_key):
    with _LOCK:
        c = _conn()
        rows = c.execute("SELECT kind,value,source_event_id,confidence,updated FROM facts WHERE env_id=? AND peer_key=? ORDER BY id",
                         (env_id, peer_key)).fetchall()
    fmap = {}
    flist = []
    for r in rows:
        fmap[r["kind"]] = {"value": r["value"], "source_event_id": r["source_event_id"],
                           "confidence": r["confidence"], "updated": r["updated"]}
        flist.append(dict(r))
    return fmap, flist


def get_context(env_id, peer_key, limit=30):
    limit = max(1, min(100, int(limit or 30)))
    fmap, flist = get_facts_map(env_id, peer_key)
    with _LOCK:
        c = _conn()
        ev_rows = c.execute(
            "SELECT event_id,env_id,spec_id,peer_key,kind,message_id,ts,observed_at,summary FROM events "
            "WHERE env_id=? AND peer_key=? ORDER BY rowid DESC LIMIT ?", (env_id, peer_key, limit)).fetchall()
        p_row = c.execute("SELECT peer_key,name,first_seen,last_seen FROM peers WHERE env_id=? AND peer_key=?",
                          (env_id, peer_key)).fetchone()
        t_rows = c.execute("SELECT id,reason,question,created,status FROM todos WHERE env_id=? AND peer_key=? AND status='open' "
                           "ORDER BY id DESC LIMIT 20", (env_id, peer_key)).fetchall()
    evs = [dict(r) for r in reversed(ev_rows)]
    peer_info = dict(p_row) if p_row else {"peer_key": peer_key, "name": ""}
    peer_info.pop("facts_json", None)
    return {"ok": True, "conversation_id": "im:%s:%s" % (env_id, peer_key), "env_id": env_id, "peer_key": peer_key,
            "peer": peer_info, "facts": fmap, "fact_list": flist, "events": evs,
            "todos": [dict(r) for r in t_rows]}


# ---------------------------------------------------------------------------
# Watch subscriptions (SPEC-003 §5, §6)
# ---------------------------------------------------------------------------

def list_watch(env_id=None):
    with _LOCK:
        c = _conn()
        if env_id:
            rows = c.execute("SELECT * FROM subscriptions WHERE env_id=? ORDER BY spec_id", (env_id,)).fetchall()
        else:
            rows = c.execute("SELECT * FROM subscriptions ORDER BY env_id, spec_id").fetchall()
    subs = []
    wmap = {}
    for r in rows:
        peers = json.loads(r["peers_json"] or '"*"')
        kinds = json.loads(r["kinds_json"] or "[]")
        sub = {"env_id": r["env_id"], "spec_id": r["spec_id"], "peers": peers, "kinds": kinds, "updated": r["updated"]}
        subs.append(sub)
        if r["env_id"] not in wmap:
            wmap[r["env_id"]] = {}
        wmap[r["env_id"]][r["spec_id"]] = {"peers": peers, "kinds": kinds}
    return subs, wmap


def set_watch(body):
    if _RS is None:
        return {"ok": False, "error": "E_NOT_CONFIGURED"}, 503
    body = body if isinstance(body, dict) else {}
    env = None
    target = body.get("target")
    if isinstance(target, dict) and target:
        env, err = _RS.resolve_target(target)
        if err or env is None:
            return err or {"ok": False, "error": "E_TARGET_UNKNOWN"}, 409
    else:
        env_id = str(body.get("env_id") or "")
        cid = str(body.get("client_id") or "")
        if env_id:
            env = _RS.get_env(env_id)
        elif cid:
            env = _RS.env_by_client(cid)
        if env is None:
            return {"ok": False, "error": "E_ENV_UNKNOWN", "env_id": env_id, "client_id": cid}, 404
    env_id = env.get("env_id")
    op = str(body.get("op") or "set")
    if op not in ("set", "clear"):
        return {"ok": False, "error": "E_WATCH_OP", "message": "op 只能是 set 或 clear"}, 400

    inline_spec = body.get("spec") if isinstance(body.get("spec"), dict) else None
    spec_id = str(body.get("spec_id") or (inline_spec or {}).get("id") or body.get("spec") or "")
    if inline_spec is not None and not body.get("spec_id"):
        rec, serr = save_spec(inline_spec, source="watch")
        if serr:
            return {"ok": False, "error": "E_SPEC_INVALID", "message": serr}, 400
        spec_id = rec["id"]
    if not spec_id:
        return {"ok": False, "error": "E_SPEC_REQUIRED"}, 400
    rec = get_spec_record(spec_id)
    if rec is None:
        return {"ok": False, "error": "E_NO_SPEC", "spec_id": spec_id}, 400

    peers = body.get("peers", "*")
    if peers != "*" and not isinstance(peers, list):
        return {"ok": False, "error": "E_PEERS_INVALID", "message": "peers 只能是 '*' 或数组"}, 400
    if isinstance(peers, list):
        peers = [str(p)[:200] for p in peers][:500]
    kinds = body.get("kinds")
    if kinds is not None and not isinstance(kinds, list):
        return {"ok": False, "error": "E_KINDS_INVALID"}, 400
    if isinstance(kinds, list):
        kinds = [str(k) for k in kinds if str(k) in EVENT_KINDS][:20]

    now_t = time.time()
    with _tx() as tc:
        if op == "clear":
            tc.execute("DELETE FROM subscriptions WHERE env_id=? AND spec_id=?", (env_id, spec_id))
        else:
            tc.execute("INSERT OR REPLACE INTO subscriptions(env_id,spec_id,peers_json,kinds_json,updated) VALUES(?,?,?,?,?)",
                       (env_id, spec_id, canonical_json(peers), canonical_json(kinds or []), now_t))

    hint = {"op": op, "spec": spec_id, "peers": peers, "kinds": kinds or []}
    _RS.queue_hint(env_id, hint)
    subs, wmap = list_watch(env_id)
    return {"ok": True, "env_id": env_id, "watch_set": [hint], "queued": True, "watch": wmap.get(env_id, {}),
            "subscriptions": subs}, 200


# ---------------------------------------------------------------------------
# Primitive invocation (read-only set only)
# ---------------------------------------------------------------------------

def invoke_primitive(body):
    body = body if isinstance(body, dict) else {}
    op = str(body.get("op") or "")
    if op == "im_send":
        # v0.37.0 SPEC-004：im_send 统一委托策略引擎（含策略四模式、黑名单、limits、接地、幂等五元组、对账）
        import im_policy
        return im_policy.handle_send(body)
    if op == "im_watch":
        return {"ok": False, "error": "E_USE_WATCH_ENDPOINT", "code": "E_USE_WATCH_ENDPOINT",
                "message": "im_watch 是订阅控制（走 watch_set），请调用 POST /api/ext/im/watch，不占任务槽。"}, 400
    if op not in READ_OPS:
        return {"ok": False, "error": "E_IM_OP_UNKNOWN", "code": "E_IM_OP_UNKNOWN", "op": op}, 400
    if _JOBS is None or _RS is None:
        return {"ok": False, "error": "E_NOT_CONFIGURED"}, 503

    env = None
    if isinstance(body.get("target"), dict) and body["target"]:
        env, err = _RS.resolve_target(body["target"])
        if err or env is None:
            out = dict(err or {"ok": False, "error": "E_TARGET_UNKNOWN"})
            out.setdefault("code", out.get("error"))
            return out, 409
    else:
        env_id_q = str(body.get("env_id") or "")
        cid_q = str(body.get("client_id") or "")
        if env_id_q:
            env = _RS.get_env(env_id_q)
        elif cid_q:
            env = _RS.env_by_client(cid_q)
        if env is None:
            return {"ok": False, "error": "E_ENV_UNKNOWN", "env_id": env_id_q, "client_id": cid_q}, 404

    spec_id = str(body.get("spec_id") or "")
    inline_spec = body.get("spec") if isinstance(body.get("spec"), dict) else None
    if not spec_id and inline_spec is not None:
        spec_id = str(inline_spec.get("id") or "")
    rec = get_spec_record(spec_id) if spec_id else None
    if inline_spec is not None and rec is None:
        # Inline spec JSON supplied by caller: validate and use directly (still subject to spec_id version gate).
        clean, serr = validate_spec(inline_spec)
        if serr:
            return {"ok": False, "error": "E_SPEC_INVALID", "message": serr}, 400
        rec = pack_spec(clean, source="inline")

    min_spec = body.get("spec_min_version")
    if min_spec is None and rec is not None:
        min_spec = rec["min_version"]
    elif min_spec is not None:
        try:
            min_spec = int(min_spec)
        except Exception:
            min_spec = None

    gerr = _RS.gate(env, op, spec_id=spec_id or None, spec_min_version=min_spec)
    if gerr:
        out = dict(gerr)
        out["code"] = out.get("error")
        out["env_id"] = env.get("env_id")
        return out, 409

    env_id_real = str(env.get("env_id") or "")
    client_id = str(env.get("client_id") or body.get("client_id") or "")
    if not client_id:
        return {"ok": False, "error": "E_ENV_NO_CLIENT", "env_id": env_id_real}, 409

    req = {"op": op}
    for k in ("spec_id", "peer_key", "search", "limit", "before_ts", "tab_id", "frame_id", "since",
              "timeout_ms", "find_timeout_ms", "reconcile", "include_raw_count"):
        if k in body and body[k] is not None:
            req[k] = body[k]
    if spec_id and "spec_id" not in req:
        req["spec_id"] = spec_id
    if spec_id and "peer_key" in ("", None):
        pass
    if rec is not None:
        req["spec"] = rec["spec"]
        req["spec_version"] = rec["version"]
        if min_spec is not None:
            req["spec_min_version"] = min_spec
    elif inline_spec is None and op != "im_sync":
        # Leave resolution to terminal cache first; if unknown there it returns E_NO_SPEC.
        pass

    j, _rep = _JOBS.create_ex(client_id, {"kind": "browser", "request": req}, env_id=env_id_real)
    if j is None:
        return {"ok": False, "error": "E_INTERNAL_CREATE", "job_id": None}, 500
    default_to = 35.0 if op == "im_list" else 15.0
    try:
        to_s = float(body.get("timeout") if body.get("timeout") is not None else default_to)
    except Exception:
        to_s = default_to
    to_s = max(2.0, min(45.0, to_s))
    res = _JOBS.wait(j["id"], timeout=to_s)
    out = dict(res) if isinstance(res, dict) else {"ok": False, "result": res}
    out.setdefault("job_id", j["id"])
    out.setdefault("step_id", j["id"])
    out.setdefault("env_id", env_id_real)
    if op in ("im_open", "im_read", "im_map") and isinstance(out.get("peer_key"), str):
        # Only event-derived summaries ever touch DB; im_read returns full Thread to caller for on-the-fly reasoning.
        pass
    return out, 200


# ---------------------------------------------------------------------------
# HTTP handlers (called from ext_api.handle_get / handle_post after origin guard)
# ---------------------------------------------------------------------------

def _send(handler, data, code=200):
    handler._json(data, code=code)
    return True


def _q1(qs, k, default=None):
    v = qs.get(k)
    if isinstance(v, (list, tuple)):
        return str(v[0]) if v else default
    return str(v) if v is not None else default


def _int_q(qs, k, default):
    try:
        return int(_q1(qs, k, default))
    except Exception:
        return default


def handle_get(handler, p, qs):
    if p == "/api/ext/im/specs":
        sp = list_specs()
        return _send(handler, {"ok": True, "specs": sp, "versions": {r["id"]: r["version"] for r in sp},
                               "min_versions": {r["id"]: r["min_version"] for r in sp}})
    if p == "/api/ext/im/specs/get":
        sid = _q1(qs, "id") or _q1(qs, "spec_id")
        rec = get_spec_record(sid) if sid else None
        if rec is None:
            return _send(handler, {"ok": False, "error": "E_NO_SPEC", "spec_id": sid}, 404)
        rec["sig"] = hmac.new(_sign_key_bytes(), rec["spec_json"].encode("utf-8"), hashlib.sha256).hexdigest()
        return _send(handler, {"ok": True, "record": rec, "spec": rec["spec"], "sha256": rec["sha256"]})
    if p == "/api/ext/im/events":
        since = _int_q(qs, "since", 0)
        lim = _int_q(qs, "limit", 200)
        return _send(handler, query_events(env_id=_q1(qs, "env_id"), since=since, limit=lim,
                                           peer_key=_q1(qs, "peer_key"), kind=_q1(qs, "kind"),
                                           spec_id=_q1(qs, "spec_id")))
    if p == "/api/ext/im/streams":
        env_id = _q1(qs, "env_id")
        with _LOCK:
            c = _conn()
            if env_id:
                rows = c.execute("SELECT * FROM streams WHERE env_id=? ORDER BY spec_id", (env_id,)).fetchall()
            else:
                rows = c.execute("SELECT * FROM streams ORDER BY env_id, spec_id").fetchall()
        return _send(handler, {"ok": True, "streams": [dict(r) for r in rows]})
    if p == "/api/ext/im/peers":
        env_id = _q1(qs, "env_id") or ""
        if not env_id:
            return _send(handler, {"ok": False, "error": "E_ENV_REQUIRED"}, 400)
        search = (_q1(qs, "search") or "").lower()
        lim = max(1, min(1000, _int_q(qs, "limit", 200)))
        with _LOCK:
            rows = [dict(r) for r in _conn().execute(
                "SELECT env_id,peer_key,name,first_seen,last_seen FROM peers WHERE env_id=? ORDER BY last_seen DESC LIMIT ?",
                (env_id, lim)).fetchall()]
        if search:
            rows = [r for r in rows if search in r["name"].lower() or search in r["peer_key"].lower()]
        return _send(handler, {"ok": True, "peers": rows, "count": len(rows)})
    if p == "/api/ext/im/facts":
        env_id = _q1(qs, "env_id") or ""
        pk = _q1(qs, "peer_key") or ""
        if not (env_id and pk):
            return _send(handler, {"ok": False, "error": "E_FACT_FIELDS"}, 400)
        fmap, flist = get_facts_map(env_id, pk)
        return _send(handler, {"ok": True, "env_id": env_id, "peer_key": pk, "facts": fmap, "fact_list": flist})
    if p == "/api/ext/im/context":
        env_id = _q1(qs, "env_id") or ""
        pk = _q1(qs, "peer_key") or ""
        if not (env_id and pk):
            return _send(handler, {"ok": False, "error": "E_FACT_FIELDS"}, 400)
        return _send(handler, get_context(env_id, pk, limit=_int_q(qs, "limit", 30)))
    if p == "/api/ext/im/watch":
        env_id = _q1(qs, "env_id")
        subs, wmap = list_watch(env_id)
        if env_id:
            return _send(handler, {"ok": True, "env_id": env_id, "watch": wmap.get(env_id, {}), "subscriptions": subs})
        return _send(handler, {"ok": True, "subscriptions": subs, "watch": wmap})
    if p == "/api/ext/im/status":
        with _LOCK:
            c = _conn()
            ev_c = c.execute("SELECT COUNT(*) AS c, COUNT(DISTINCT event_id) AS d FROM events").fetchone()
            pr_c = c.execute("SELECT COUNT(*) AS c FROM peers").fetchone()
            fa_c = c.execute("SELECT COUNT(*) AS c FROM facts").fetchone()
            su_c = c.execute("SELECT COUNT(*) AS c FROM subscriptions").fetchone()
        return _send(handler, {"ok": True, "events_total": int(ev_c["c"]), "events_distinct": int(ev_c["d"]),
                               "peers": int(pr_c["c"]), "facts": int(fa_c["c"]), "subscriptions": int(su_c["c"]),
                               "specs": [r["id"] for r in list_specs()], "read_only": True,
                               "retention_days": {"events": 30, "facts": 180}})
    return False


def handle_post(handler, p, body):
    if p == "/api/ext/im/events":
        data, code = ingest_events(body)
        return _send(handler, data, code)
    if p == "/api/ext/im/specs":
        sp = body.get("spec") if isinstance(body, dict) and isinstance(body.get("spec"), dict) else body
        rec, serr = save_spec(sp, source="upload")
        if serr:
            return _send(handler, {"ok": False, "error": "E_SPEC_INVALID", "message": serr}, 400)
        return _send(handler, {"ok": True, "record": rec, "spec": rec["spec"], "version": rec["version"]})
    if p == "/api/ext/im/watch":
        data, code = set_watch(body)
        return _send(handler, data, code)
    if p == "/api/ext/im/peers":
        data, code = upsert_peers(body)
        return _send(handler, data, code)
    if p == "/api/ext/im/facts":
        data, code = add_fact(body)
        return _send(handler, data, code)
    if p == "/api/ext/im/todos":
        if not isinstance(body, dict):
            return _send(handler, {"ok": False, "error": "E_BAD_BODY"}, 400)
        env_id, pk = str(body.get("env_id") or ""), str(body.get("peer_key") or "")
        if not (env_id and pk):
            return _send(handler, {"ok": False, "error": "E_FACT_FIELDS"}, 400)
        now_t = time.time()
        with _tx() as tc:
            cur = tc.execute("INSERT INTO todos(env_id,peer_key,reason,question,created,status) VALUES(?,?,?,?,?,'open')",
                             (env_id, pk, summary_text(body.get("reason") or "", 80),
                              summary_text(body.get("question") or "", 120), now_t))
            tid = cur.lastrowid
        return _send(handler, {"ok": True, "id": tid})
    if p == "/api/ext/im/invoke":
        data, code = invoke_primitive(body)
        return _send(handler, data, code)
    return False
