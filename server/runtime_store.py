# -*- coding: utf-8 -*-
"""Environment registry (v0.33.0, SPEC-001) — the center's only authority for "which browser identities exist".

Pure standard library. One SQLite file (runtime.db) holds envs / connections / env_events; it is deliberately
separate from component_flywheel.db (structure fingerprints) and from im_store.db (M3+). Nothing here ever stores
page text, cookies or credentials: the registry only knows identity, capabilities, labels and liveness.

Public surface used by ext_api.py:
    configure(db_path)                         re-point the store (tests / multi-instance)
    register(body) -> dict                     SPEC-001 §3.1
    heartbeat_effect(client_id, gen, conn)     liveness + revocation check for jobs/next (§3.2)
    touch(client_id)                           bump last_seen (legacy clients without gen/conn)
    list_envs() / get_env(env_id) / env_action(env_id, body)
    gate(env, op, spec_id=None) -> None|dict   the version-gate matrix (§4.2); returns an error payload or None
    resolve_target(target) -> (env|None, err)  routing (§5)
    mark(env_id, status)                       state transitions used by the scheduler (§6)
    note_job(env_id)                           op counter
    handle_get / handle_post                   routing

v0.35.0 (SPEC-002 fault matrix) — durable step ledger + idempotency ledger in the same runtime.db:
    step_create / step_transition / step_get / list_steps / steps_summary
    idem_key / idem_begin / idem_finish / idem_lookup        five-tuple idempotency (centre gate)
    recover_on_startup()                          pending→expired, delivered→unknown, inflight→unknown
    check_connection(client_id, gen, conn)        F6: reject results from a superseded connection
    terminal_events(env_id, events)               F7: companion forwards buffered /v1/event batches
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
import time

PROTOCOL_VERSION = 3
LEASE_MS_DEFAULT = 60_000
_ENV_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{3,63}$")
_CLIENT_RE = re.compile(r"^[A-Za-z0-9:._-]{3,96}$")
_MODES = ("focus", "background")
# Only these ops reach a terminal whose env is offline / cooldown / human (SPEC-001 §4.2 row 4).
_READONLY_OPS = frozenset(["status", "snapshot", "extract", "tabs", "vision", "im_list", "im_read", "im_map",
                           "im_sync", "im_open", "mine_components", "flywheel_status", "flywheel_pull", "wait", "scroll"])   # v0.36.0：im_open 只读（SPEC-003 M3）
_V3_OPS_PREFIX = ("im_", "env_")
_LOCK = threading.RLock()
_DB = {"path": None, "conn": None, "ident": 0}


def configure(db_path):
    """(Re)open the store. A different path or process identity closes the previous connection."""
    ident = os.getpid()
    with _LOCK:
        if _DB["path"] == db_path and _DB["conn"] is not None and _DB["ident"] == ident:
            return
        if _DB["conn"] is not None:
            with contextlib.suppress(Exception):
                _DB["conn"].close()
        _DB["path"] = db_path
        _DB["ident"] = ident
        _DB["conn"] = None


def _conn():
    ident = os.getpid()
    if _DB["conn"] is None or _DB["ident"] != ident:
        if not _DB["path"]:
            raise RuntimeError("runtime_store.configure() was never called")
        os.makedirs(os.path.dirname(os.path.abspath(_DB["path"])), exist_ok=True)
        c = sqlite3.connect(_DB["path"], check_same_thread=False, timeout=10)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS envs (
                env_id TEXT PRIMARY KEY,
                client_id TEXT UNIQUE NOT NULL,
                label TEXT DEFAULT '',
                tags_json TEXT DEFAULT '{}',
                mode TEXT DEFAULT 'focus',
                status TEXT DEFAULT 'offline',
                generation INTEGER DEFAULT 0,
                caps_json TEXT DEFAULT '{}',
                node_id TEXT DEFAULT '',
                watch_json TEXT DEFAULT '{}',
                first_seen REAL, last_seen REAL,
                lease_ms INTEGER DEFAULT 60000,
                op_count INTEGER DEFAULT 0,
                cooldown_until REAL,
                current_task TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS connections (
                connection_id TEXT PRIMARY KEY,
                env_id TEXT, client_id TEXT, generation INTEGER, transport TEXT,
                started REAL, ended REAL, end_reason TEXT
            );
            CREATE TABLE IF NOT EXISTS env_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL, env_id TEXT, kind TEXT, detail_json TEXT
            );
            CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
            -- v0.35.0 (SPEC-002): durable step ledger + idempotency ledger. Result JSON is the trimmed tool result
            -- (no page bodies beyond what the tool already returned); never cookies or credentials.
            CREATE TABLE IF NOT EXISTS steps (
                job_id TEXT PRIMARY KEY,
                env_id TEXT, client_id TEXT, kind TEXT, op TEXT, task_id TEXT,
                status TEXT, created REAL, updated REAL, leased_at REAL, finished_at REAL,
                cancel_requested INTEGER DEFAULT 0, late_by_s REAL, dedupe TEXT, idem_key TEXT,
                result_ok INTEGER, result_json TEXT, error TEXT, receipt_json TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_steps_status ON steps(status, updated);
            CREATE INDEX IF NOT EXISTS idx_steps_env ON steps(env_id, updated);
            CREATE TABLE IF NOT EXISTS idempotency (
                env_id TEXT, account_id TEXT, operation TEXT, peer_id TEXT, dedupe_key TEXT,
                status TEXT, job_id TEXT, result_json TEXT, created REAL, expires_at REAL,
                PRIMARY KEY (env_id, account_id, operation, peer_id, dedupe_key)
            );
            """
        )
        c.commit()
        _DB["conn"] = c
        _DB["ident"] = ident
    return _DB["conn"]


@contextlib.contextmanager
def _tx():
    with _LOCK:
        c = _conn()
        try:
            yield c
            c.commit()
        except Exception:
            with contextlib.suppress(Exception):
                c.rollback()
            raise


def _event(c, env_id, kind, **detail):
    c.execute("INSERT INTO env_events (ts, env_id, kind, detail_json) VALUES (?,?,?,?)",
              (time.time(), env_id, kind, json.dumps(detail, ensure_ascii=False, default=str)[:2000]))


def _row_env(r):
    if r is None:
        return None
    d = dict(r)
    for k in ("tags", "caps", "watch"):
        try:
            d[k] = json.loads(d.pop(k + "_json") or "{}")
        except Exception:
            d[k] = {}
    return d


def _lease_ms(body):
    """Lease in ms; clamped to [4000, 600000] so a misconfigured caller cannot lease an env for 1 ms or forever."""
    try:
        v = int((body or {}).get("lease_ms") or LEASE_MS_DEFAULT)
    except Exception:
        v = LEASE_MS_DEFAULT
    return max(4000, min(v, 600000))


def _normalize_caps(caps):
    caps = caps if isinstance(caps, dict) else {}
    tools = [str(t)[:40] for t in (caps.get("tools") or []) if isinstance(t, str)][:120]
    spec_versions = {}
    for k, v in (caps.get("spec_versions") or {}).items():
        try:
            spec_versions[str(k)[:40]] = int(v)
        except Exception:
            pass
    transports = [str(t)[:24] for t in (caps.get("transports") or ["extension"]) if isinstance(t, str)][:4]
    try:
        pv = int(caps.get("protocol_version") or 1)
    except Exception:
        pv = 1
    return {
        "extension_version": str(caps.get("extension_version") or "")[:24],
        "protocol_version": max(1, min(pv, PROTOCOL_VERSION)),
        "tools": sorted(set(tools)),
        "spec_versions": spec_versions,
        "background_capture": bool(caps.get("background_capture")),
        "persistent_outbox": bool(caps.get("persistent_outbox")),
        "transports": transports or ["extension"],
    }


def register(body):
    """Idempotent per connection_id; a new connection_id for the same env bumps generation and revokes the old one."""
    if not isinstance(body, dict):
        return {"ok": False, "error": "body must be object"}, 400
    env_id = str(body.get("env_id") or "").strip().lower()
    connection_id = str(body.get("connection_id") or "").strip()
    client_id = str(body.get("client_id") or "").strip()
    if not _ENV_ID_RE.match(env_id):
        return {"ok": False, "error": "E_ENV_ID: env_id must match [a-z0-9][a-z0-9_-]{3,63}"}, 400
    if not _CLIENT_RE.match(client_id):
        return {"ok": False, "error": "E_CLIENT_ID: client_id must match [A-Za-z0-9:._-]{3,96}"}, 400
    if not connection_id or len(connection_id) > 96:
        return {"ok": False, "error": "E_CONN_ID: connection_id required (<=96 chars)"}, 400
    mode = str(body.get("mode") or "focus").strip().lower()
    if mode not in _MODES:
        return {"ok": False, "error": "E_MODE: mode must be focus|background"}, 400
    label = str(body.get("label") or "").strip()[:80]
    tags = body.get("tags") if isinstance(body.get("tags"), dict) else {}
    tags = {str(k)[:24]: str(v)[:60] for k, v in tags.items() if isinstance(v, (str, int))}
    caps = _normalize_caps(body.get("caps"))
    watch = body.get("watch") if isinstance(body.get("watch"), dict) else {}
    watch = {str(k)[:40]: (v if isinstance(v, dict) else {}) for k, v in list(watch.items())[:20]}
    now = time.time()
    revoked_other = None
    with _tx() as c:
        row = c.execute("SELECT * FROM envs WHERE env_id=?", (env_id,)).fetchone()
        other = c.execute("SELECT env_id FROM envs WHERE client_id=? AND env_id<>?", (client_id, env_id)).fetchone()
        if other:
            # client_id was re-bound to a different env (profile copy, options label change / env_id rename):
            # oldest binding loses AND must release the UNIQUE client_id claim, otherwise INSERT below raises
            # sqlite3.IntegrityError (UNIQUE constraint failed: envs.client_id) and drops the TCP connection.
            revoked_other = other["env_id"]
            c.execute("UPDATE envs SET status='offline', client_id=? WHERE env_id=?",
                      (other["env_id"], other["env_id"]))
            c.execute("UPDATE connections SET ended=?, end_reason='client_id_rebound' WHERE env_id=? AND ended IS NULL",
                      (now, other["env_id"]))
            _event(c, other["env_id"], "client_id_rebound", by=env_id)
        if row is None:
            generation = 1
            c.execute(
                "INSERT INTO envs (env_id, client_id, label, tags_json, mode, status, generation, caps_json, node_id,"
                " watch_json, first_seen, last_seen, lease_ms, op_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (env_id, client_id, label, json.dumps(tags, ensure_ascii=False), mode, "online", generation,
                 json.dumps(caps, ensure_ascii=False), str(body.get("node_id") or "")[:80],
                 json.dumps(watch, ensure_ascii=False), now, now, _lease_ms(body)))
            _event(c, env_id, "registered", generation=generation, transport=",".join(caps["transports"]))
            c.execute(
                "INSERT OR REPLACE INTO connections (connection_id, env_id, client_id, generation, transport, started)"
                " VALUES (?,?,?,?,?,?)",
                (connection_id, env_id, client_id, generation, ",".join(caps["transports"]), now))
        else:
            conn = c.execute("SELECT * FROM connections WHERE connection_id=?", (connection_id,)).fetchone()
            if conn and conn["env_id"] == env_id and conn["ended"] is None:
                generation = int(row["generation"])
                status = "online" if row["status"] not in ("human", "cooldown") else row["status"]
                c.execute("UPDATE envs SET last_seen=?, status=?, label=?, tags_json=?, mode=?, caps_json=?, watch_json=?, lease_ms=? WHERE env_id=?",
                          (now, status, label or row["label"], json.dumps(tags, ensure_ascii=False) if tags else row["tags_json"],
                           mode, json.dumps(caps, ensure_ascii=False), json.dumps(watch, ensure_ascii=False) if watch else row["watch_json"], _lease_ms(body), env_id))
                c.execute("UPDATE connections SET generation=?, transport=?, ended=NULL, end_reason=NULL WHERE connection_id=?",
                          (generation, ",".join(caps["transports"]), connection_id))
            else:
                generation = int(row["generation"]) + 1
                c.execute("UPDATE connections SET ended=?, end_reason='superseded' WHERE env_id=? AND ended IS NULL",
                          (now, env_id))
                c.execute(
                    "INSERT OR REPLACE INTO connections (connection_id, env_id, client_id, generation, transport, started)"
                    " VALUES (?,?,?,?,?,?)",
                    (connection_id, env_id, client_id, generation, ",".join(caps["transports"]), now))
                status = "online" if row["status"] not in ("human", "cooldown") else row["status"]
                c.execute("UPDATE envs SET client_id=?, last_seen=?, status=?, generation=?, label=?, tags_json=?, mode=?,"
                          " caps_json=?, watch_json=?, lease_ms=? WHERE env_id=?",
                          (client_id, now, status, generation, label or row["label"],
                           json.dumps(tags, ensure_ascii=False) if tags else row["tags_json"], mode,
                           json.dumps(caps, ensure_ascii=False),
                           json.dumps(watch, ensure_ascii=False) if watch else row["watch_json"], _lease_ms(body), env_id))
                _event(c, env_id, "generation_bump", generation=generation, connection_id=connection_id)
    return {"ok": True, "env_id": env_id, "generation": generation, "server_time": now,
            "lease_ms": _lease_ms(body),
            "control": {"cancels": [], "watch_set": []},
            "policy": {"min_protocol": PROTOCOL_VERSION, "protocol_version": PROTOCOL_VERSION},
            "revoked_env": revoked_other}, 200


def _env_by_client(c, client_id):
    return c.execute("SELECT * FROM envs WHERE client_id=?", (client_id,)).fetchone()


def heartbeat_effect(client_id, gen=None, conn=None):
    """Called on every jobs/next long-poll. Returns (env_row|None, response_extra, revoked)."""
    now = time.time()
    with _tx() as c:
        row = _env_by_client(c, client_id)
        if row is None:
            if gen is None and conn is None:
                return None, {}, False            # legacy client, never registered: untouched behaviour
            return None, {"revoked": True, "reason": "E_ENV_UNKNOWN"}, True
        env_id = row["env_id"]
        # 先判吊销再更新 last_seen / 复活 offline：被取代的旧连接即使还在轮询，也不得把 env 刷成 online（F6 根因修复）
        if gen is not None and int(gen) != int(row["generation"]):
            _event(c, env_id, "stale_generation_poll", gen=int(gen), current=int(row["generation"]))
            return _row_env(row), {"revoked": True, "reason": "E_STALE_GENERATION", "gen": int(row["generation"])}, True
        if conn:
            cr = c.execute("SELECT * FROM connections WHERE connection_id=?", (conn,)).fetchone()
            if cr is not None and (cr["env_id"] != env_id or cr["ended"] is not None):
                _event(c, env_id, "stale_connection_poll", connection_id=conn)
                return _row_env(row), {"revoked": True, "reason": "E_STALE_CONNECTION", "gen": int(row["generation"])}, True
        if row["status"] == "offline":
            _set_status(c, env_id, "online", reason="heartbeat_resumed", **{"from": "offline"})
        c.execute("UPDATE envs SET last_seen=? WHERE env_id=?", (now, env_id))
        row = c.execute("SELECT * FROM envs WHERE env_id=?", (env_id,)).fetchone()
    return _row_env(row), {}, False


def touch(client_id):
    heartbeat_effect(client_id, None, None)


def env_by_client(client_id):
    if not client_id:
        return None
    with _tx() as c:
        r = _env_by_client(c, client_id)
        r = _reap_leases(c, [r], time.time())[0] if r is not None else None
    return _row_env(r)


def list_envs():
    now = time.time()
    with _tx() as c:
        rows = c.execute("SELECT * FROM envs ORDER BY last_seen DESC").fetchall()
        rows = _reap_leases(c, rows, now)
    return [_row_env(r) for r in rows]


def get_env(env_id):
    with _tx() as c:
        r = c.execute("SELECT * FROM envs WHERE env_id=?", (env_id,)).fetchone()
        if r is None:
            return None
        r = _reap_leases(c, [r], time.time())[0]
        conns = c.execute("SELECT * FROM connections WHERE env_id=? ORDER BY started DESC LIMIT 20", (env_id,)).fetchall()
        evs = c.execute("SELECT ts, kind, detail_json FROM env_events WHERE env_id=? ORDER BY id DESC LIMIT 30", (env_id,)).fetchall()
    e = _row_env(r)
    e["connections"] = [dict(x) for x in conns]
    e["events"] = [{"ts": x["ts"], "kind": x["kind"], "detail": json.loads(x["detail_json"] or "{}")} for x in evs]
    return e


def _set_status(c, env_id, status, **detail):
    c.execute("UPDATE envs SET status=? WHERE env_id=?", (status, env_id))
    _event(c, env_id, "status", to=status, **detail)


def _reap_leases(c, rows, now):
    """Mark online/idle/running envs whose lease (2x lease_ms without heartbeat) expired as offline. Mutates sqlite3.Row -> re-read."""
    changed = []
    for r in rows:
        if r is not None and r["status"] in ("online", "idle", "running") and now - float(r["last_seen"] or 0) > float(r["lease_ms"] or LEASE_MS_DEFAULT) / 1000.0 * 2:
            _set_status(c, r["env_id"], "offline", reason="lease_expired", **{"from": r["status"]})
            changed.append(r["env_id"])
    if changed:
        fresh = {}
        for eid in changed:
            rr = c.execute("SELECT * FROM envs WHERE env_id=?", (eid,)).fetchone()
            if rr is not None:
                fresh[eid] = rr
        rows = [fresh.get(r["env_id"], r) if r is not None else None for r in rows]
    return rows


def env_action(env_id, body):
    act = str((body or {}).get("action") or "")[:40]
    now = time.time()
    with _tx() as c:
        r = c.execute("SELECT * FROM envs WHERE env_id=?", (env_id,)).fetchone()
        if r is None:
            return {"ok": False, "error": "E_ENV_UNKNOWN"}, 404
        cur = r["status"]
        if act == "pause_ai":
            if cur in ("online", "idle", "running"):
                _set_status(c, env_id, "human", reason="pause_ai", by=str(body.get("by") or "operator")[:40])
        elif act == "resume_ai":
            if cur == "human":
                _set_status(c, env_id, "idle", reason="resume_ai")
        elif act == "handover":          # operator takes the mouse: identical to pause_ai, explicit wording for the UI
            if cur in ("online", "idle", "running"):
                _set_status(c, env_id, "human", reason="handover")
        elif act == "handback":
            if cur == "human":
                _set_status(c, env_id, "idle", reason="handback")
        elif act == "cooldown":
            until = now + max(0.0, float(body.get("seconds") or 0))
            c.execute("UPDATE envs SET status='cooldown', cooldown_until=? WHERE env_id=?", (until, env_id))
            _event(c, env_id, "status", to="cooldown", until=until)
        elif act == "clear_cooldown":
            if cur == "cooldown":
                c.execute("UPDATE envs SET status='idle', cooldown_until=NULL WHERE env_id=?", (env_id,))
                _event(c, env_id, "status", to="idle", reason="clear_cooldown")
        elif act == "sync_bundle":
            # M1: no push channel yet; the extension picks this up as a control hint on its next poll
            queue_hint(env_id, {"op": "sync_bundle"})
            _event(c, env_id, "hint", op="sync_bundle")
        else:
            return {"ok": False, "error": "E_ACTION: unknown action %r" % act}, 400
    return {"ok": True, "env_id": env_id, "action": act, "server_time": now}


def mark(env_id, status):
    with _tx() as c:
        c.execute("UPDATE envs SET status=? WHERE env_id=?", (status, env_id))


def note_job(env_id):
    if not env_id:
        return
    with _tx() as c:
        c.execute("UPDATE envs SET op_count=op_count+1, last_seen=? WHERE env_id=?", (time.time(), env_id))


_CONTROLS = {}          # env_id -> {"cancels": {jid: expire_ts}, "hints": [...]}  (cancels non-destructive 30s TTL)


_CONTROL_HOOKS = []


def register_control_hook(fn):
    """Register a zero-arg callback fired whenever cancels/hints are queued (wakes sleeping jobs/next long-polls)."""
    if callable(fn) and fn not in _CONTROL_HOOKS:
        _CONTROL_HOOKS.append(fn)


def _fire_control_hooks():
    for fn in list(_CONTROL_HOOKS):
        try:
            fn()
        except Exception:
            pass


def _prune_cancels_locked(slot, now=None):
    now = time.time() if now is None else now
    c = slot.get("cancels")
    if isinstance(c, list):  # migrate legacy list
        slot["cancels"] = {str(j): now + 30.0 for j in c[-200:] if j}
        c = slot["cancels"]
    if isinstance(c, dict):
        for k in [k for k, exp in list(c.items()) if float(exp or 0) <= now]:
            c.pop(k, None)
        while len(c) > 200:
            c.pop(next(iter(c)), None)


def has_controls(env_id):
    """Only hints force an immediate main jobs/next wake-up; cancels are delivered by fast ctrl_only polls + ride along."""
    if not env_id:
        return False
    with _LOCK:
        slot = _CONTROLS.get(env_id)
        if not slot:
            return False
        return bool(slot.get("hints"))


def queue_cancel(env_id, jid):
    if not env_id or not str(jid or ""):
        return 0
    with _LOCK:
        slot = _CONTROLS.setdefault(env_id, {"cancels": {}, "hints": []})
        _prune_cancels_locked(slot)
        slot["cancels"][str(jid)] = time.time() + 30.0
        n = len(slot["cancels"])
    _fire_control_hooks()
    return n


def queue_hint(env_id, hint):
    if not env_id:
        return
    with _LOCK:
        _CONTROLS.setdefault(env_id, {"cancels": {}, "hints": []})["hints"].append(hint)
    _fire_control_hooks()


def pop_controls(env_id):
    """Read queued control items for one env without losing cancels on client-side HTTP abort.

    Cancels are idempotent per job_id and remain in _CONTROLS for 30s TTL (non-destructive), so even if
    wfile.write() aborts after read (SW _relayAbort / closed fetch), subsequent polls still receive them.
    hints (watch_set) remain one-shot drained and trigger has_controls long-poll wake-up.
    """
    with _LOCK:
        slot = _CONTROLS.get(env_id)
        if not slot:
            return {}
        _prune_cancels_locked(slot)
        cancels = list((slot.get("cancels") or {}).keys())
        hints = slot.get("hints") or []
        slot["hints"] = []
        if not cancels and not hints:
            _CONTROLS.pop(env_id, None)
    out = {}
    if cancels:
        out["cancels"] = [{"id": j} for j in cancels]
    if hints:
        out["watch_set"] = hints
    return out


def gate(env, op, spec_id=None, spec_min_version=None):
    """SPEC-001 §4.2. Returns None when allowed, else an error payload dict (with 'error' code in text)."""
    if env is None:
        return None
    caps = env.get("caps") or {}
    op = str(op or "")
    status = env.get("status") or "offline"
    if (caps.get("protocol_version") or 1) < PROTOCOL_VERSION and op.startswith(_V3_OPS_PREFIX):
        return {"ok": False, "error": "E_PROTOCOL", "message": "op %s needs protocol >= %d (have %d)" % (op, PROTOCOL_VERSION, caps.get("protocol_version") or 1),
                "op": op, "protocol_version": caps.get("protocol_version") or 1}
    tools = caps.get("tools") or []
    if tools and op not in tools:
        return {"ok": False, "error": "E_CAP_MISSING", "message": "terminal does not advertise op %s" % op, "op": op}
    if spec_id and spec_min_version is not None:
        have = int((caps.get("spec_versions") or {}).get(spec_id) or 0)
        if have < int(spec_min_version):
            return {"ok": False, "error": "E_SPEC_STALE", "message": "spec %s v%d needed, terminal has v%d" % (spec_id, int(spec_min_version), have),
                    "spec": spec_id, "have": have, "need": int(spec_min_version)}
    if status in ("offline", "cooldown", "human") and op not in _READONLY_OPS:
        return {"ok": False, "error": "E_ENV_STATE", "message": "env is %s; only read-only ops are allowed" % status, "status": status}
    return None


def resolve_target(target):
    """SPEC-001 §5: env_id > client_id > tags. Tags must hit exactly one online env."""
    target = target if isinstance(target, dict) else {}
    with _tx() as c:
        now = time.time()
        if target.get("env_id"):
            r = c.execute("SELECT * FROM envs WHERE env_id=?", (str(target["env_id"]).lower(),)).fetchone()
            r = _reap_leases(c, [r], now)[0] if r is not None else None
            return (_row_env(r), None) if r else (None, {"ok": False, "error": "E_TARGET_UNKNOWN", "env_id": target["env_id"]})
        if target.get("client_id"):
            r = c.execute("SELECT * FROM envs WHERE client_id=?", (str(target["client_id"]),)).fetchone()
            r = _reap_leases(c, [r], now)[0] if r is not None else None
            return (_row_env(r), None) if r else (None, {"ok": False, "error": "E_TARGET_UNKNOWN", "client_id": target["client_id"]})
        tags = target.get("tags") if isinstance(target.get("tags"), dict) else {}
        if not tags:
            return None, {"ok": False, "error": "E_TARGET_REQUIRED", "message": "target.env_id | target.client_id | target.tags required"}
        rows = [_row_env(x) for x in _reap_leases(c, c.execute("SELECT * FROM envs").fetchall(), now)]
    cands = [e for e in rows if all(str((e.get("tags") or {}).get(k)) == str(v) for k, v in tags.items())]
    if target.get("require") == "online":
        cands = [e for e in cands if e.get("status") in ("online", "idle", "running")]
    if len(cands) == 1:
        return cands[0], None
    if not cands:
        return None, {"ok": False, "error": "E_TARGET_UNKNOWN", "tags": tags}
    return None, {"ok": False, "error": "E_TARGET_AMBIGUOUS", "candidates": [{"env_id": e["env_id"], "label": e.get("label")} for e in cands]}


# ---- HTTP surface ---------------------------------------------------------

def handle_get(handler, p, qs):
    q = lambda k, d=None: (qs.get(k, [d])[0] if qs.get(k) else d)  # noqa: E731
    data, code = {"ok": False, "error": "not found"}, 404
    if p == "/api/ext/envs":
        data, code = {"ok": True, "envs": list_envs(), "server_time": time.time()}, 200
    elif p == "/api/ext/envs/events":
        lim = max(1, min(int(q("limit", "60") or 60), 300))
        with _tx() as c:
            rows = c.execute("SELECT ts, env_id, kind, detail_json FROM env_events ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        data, code = {"ok": True, "events": [{"ts": x["ts"], "env_id": x["env_id"], "kind": x["kind"], "detail": json.loads(x["detail_json"] or "{}")} for x in rows]}, 200
    elif p == "/api/ext/envs/caps":
        data, code = {"ok": True, "policy": {"min_protocol": PROTOCOL_VERSION, "protocol_version": PROTOCOL_VERSION},
                      "server_time": time.time()}, 200
    elif p == "/api/ext/steps":
        data, code = {"ok": True, "steps": list_steps(status=q("status"), env_id=q("env_id"), limit=q("limit", "50")),
                      "server_time": time.time()}, 200
    elif p == "/api/ext/steps/summary":
        data, code = {"ok": True, "summary": steps_summary(), "server_time": time.time()}, 200
    elif p.startswith("/api/ext/steps/"):
        sid = p[len("/api/ext/steps/"):].strip("/")
        st = step_get(sid) if sid and "/" not in sid else None
        data, code = ({"ok": True, "step": st}, 200) if st else ({"ok": False, "error": "E_STEP_UNKNOWN"}, 404)
    elif p.startswith("/api/ext/envs/"):
        env_id = p[len("/api/ext/envs/"):].strip("/")
        if env_id and "/" not in env_id:
            e = get_env(env_id)
            data, code = ({"ok": True, "env": e}, 200) if e else ({"ok": False, "error": "E_ENV_UNKNOWN"}, 404)
    handler._json(data, code=code)
    return True


def handle_post(handler, p, body):
    data, code = {"ok": False, "error": "not found"}, 404
    if p == "/api/ext/envs/register":
        try:
            data, code = register(body)
        except Exception as _reg_exc:
            data, code = {"ok": False, "error": "E_REGISTER_FAILED", "message": str(_reg_exc)[:160]}, 500
    elif p.startswith("/api/ext/envs/") and p.endswith("/events"):
        env_id = p[len("/api/ext/envs/"):-len("/events")].strip("/")
        data, code = terminal_events(env_id, body)
    elif p.startswith("/api/ext/envs/") and p.endswith("/action"):
        env_id = p[len("/api/ext/envs/"):-len("/action")].strip("/")
        r = env_action(env_id, body)
        data, code = (r, 200) if isinstance(r, dict) else r
    handler._json(data, code=code)
    return True

# --------------------------------------------------------------------------
# v0.35.0 — SPEC-002 fault matrix: durable step ledger, five-tuple idempotency,
# crash recovery, stale-connection result guard, companion event batches.
# --------------------------------------------------------------------------
STEP_ACTIVE = ("pending", "delivered", "running", "cancel_requested")
STEP_FINAL = ("completed", "confirmed", "failed", "cancelled", "expired")
IDEM_TTL_S = 7 * 24 * 3600


def idem_key(env_id, account_id, operation, peer_id, dedupe_key):
    """Normalised five-tuple (SPEC-002 §2). account_id falls back to env_id (Q2)."""
    if not str(dedupe_key or "").strip():
        return None
    env = str(env_id or "").strip().lower()[:64] or "-"
    acct = str(account_id or "").strip()[:96] or env
    op = str(operation or "").strip().lower()[:48] or "-"
    peer = str(peer_id or "").strip()[:96] or "-"
    return (env, acct, op, peer, str(dedupe_key).strip()[:120])


def idem_sha(key):
    import hashlib
    return "idem-" + hashlib.sha256("\x1f".join(key).encode("utf-8")).hexdigest()[:32]


def idem_begin(key, job_id):
    """Reserve the key. Returns (row|None, created:bool). row is the *existing* row when not created."""
    if key is None:
        return None, False
    now = time.time()
    with _tx() as c:
        c.execute("DELETE FROM idempotency WHERE status IN ('done','failed') AND expires_at IS NOT NULL AND expires_at < ?", (now,))
        cur = c.execute("INSERT OR IGNORE INTO idempotency (env_id, account_id, operation, peer_id, dedupe_key, status, job_id, created)"
                        " VALUES (?,?,?,?,?,'inflight',?,?)", (key + (job_id, now)))
        if cur.rowcount == 1:
            return None, True
        r = c.execute("SELECT * FROM idempotency WHERE env_id=? AND account_id=? AND operation=? AND peer_id=? AND dedupe_key=?", key).fetchone()
    return (dict(r) if r else None), False


def idem_lookup(key):
    if key is None:
        return None
    with _tx() as c:
        r = c.execute("SELECT * FROM idempotency WHERE env_id=? AND account_id=? AND operation=? AND peer_id=? AND dedupe_key=?", key).fetchone()
    return dict(r) if r else None


def idem_by_job(job_id):
    """v0.38.1：按 job_id 取幂等行（账本终态但幂等行仍 inflight/unknown 时，对账接口用它收尾）。"""
    if not job_id:
        return None
    with _tx() as c:
        r = c.execute("SELECT * FROM idempotency WHERE job_id=? ORDER BY created DESC LIMIT 1", (job_id,)).fetchone()
    return dict(r) if r else None


def receipt_state(res):
    """Normalize SendReceipt which may arrive as a dict {state:...} (SPEC-003) or a bare state string (legacy)."""
    r = res.get("receipt") if isinstance(res, dict) else None
    if isinstance(r, dict):
        v = r.get("state")
        return str(v) if v is not None else None
    if r is not None and r != "":
        return str(r)
    return None


def idem_finish(key, job_id, result, ok):
    """Store the first result so replays can return it (I2). Unknown outcomes keep the key reserved (I3)."""
    if key is None:
        return
    now = time.time()
    status = "done" if ok else ("unknown" if receipt_state(result) == "unknown" else "failed")
    with _tx() as c:
        c.execute("UPDATE idempotency SET status=?, result_json=?, expires_at=? WHERE env_id=? AND account_id=? AND operation=? AND peer_id=? AND dedupe_key=? AND job_id=?",
                  (status, json.dumps(_idem_trim(result), ensure_ascii=False, default=str)[:60000] if status in ("done", "failed") else None,
                   now + IDEM_TTL_S if status in ("done", "failed") else None, key[0], key[1], key[2], key[3], key[4], job_id))


def _idem_trim(result):
    if isinstance(result, dict):
        return {k: v for k, v in result.items() if k not in ("shot", "image", "html", "telemetry")}
    return result


def step_create(job_id, env_id, client_id, kind, op, dedupe="", idem_hash="", task_id=""):
    now = time.time()
    with _tx() as c:
        c.execute("INSERT OR REPLACE INTO steps (job_id, env_id, client_id, kind, op, task_id, status, created, updated, dedupe, idem_key)"
                  " VALUES (?,?,?,?,?,?,'pending',?,?,?,?)",
                  (job_id, env_id or "", client_id or "", kind or "", op or "", task_id or job_id, now, now, dedupe or "", idem_hash or ""))
        if env_id:
            _event(c, env_id, "step", job_id=job_id, to="pending", op=op)


def step_get(job_id):
    with _tx() as c:
        r = c.execute("SELECT * FROM steps WHERE job_id=?", (job_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    for k in ("result", "receipt"):
        try:
            d[k] = json.loads(d.pop(k + "_json") or "null")
        except Exception:
            d[k] = None
    return d


def step_transition(job_id, status, **fields):
    """Move a step; returns the previous status (None when the step does not exist). Writes an env_event per move."""
    now = time.time()
    with _tx() as c:
        r = c.execute("SELECT * FROM steps WHERE job_id=?", (job_id,)).fetchone()
        if r is None:
            return None
        prev = r["status"]
        if prev == status and not fields:
            return prev
        sets = ["status=?", "updated=?"]
        vals = [status, now]
        if status == "delivered":
            sets.append("leased_at=?"); vals.append(now)
        if status in STEP_FINAL or status == "unknown":
            sets.append("finished_at=?"); vals.append(now)
            if status == "confirmed" or status == "completed":
                sets.append("cancel_requested=0")
        if "cancel_requested" in fields:
            sets.append("cancel_requested=?"); vals.append(1 if fields["cancel_requested"] else 0)
        if "result" in fields:
            res = fields["result"] if isinstance(fields["result"], dict) else {}
            ok = bool(res.get("ok"))
            sets += ["result_ok=?", "result_json=?", "error=?"]
            vals += [1 if ok else 0, json.dumps(_idem_trim(res), ensure_ascii=False, default=str)[:120000], (str(res.get("error") or "")[:200] if not ok else "")]
            if isinstance(res.get("receipt"), dict):
                sets.append("receipt_json=?"); vals.append(json.dumps(res["receipt"], ensure_ascii=False, default=str)[:2000])
            elif isinstance(res.get("receipt"), str) and res.get("receipt"):
                sets.append("receipt_json=?"); vals.append(json.dumps({"state": res["receipt"]}, ensure_ascii=False))
        if fields.get("late_by_s") is not None:
            sets.append("late_by_s=?"); vals.append(float(fields["late_by_s"]))
        c.execute("UPDATE steps SET " + ",".join(sets) + " WHERE job_id=?", tuple(vals) + (job_id,))
        if r["env_id"]:
            _event(c, r["env_id"], "step", job_id=job_id, op=r["op"], **{"from": prev, "to": status}, late_by_s=fields.get("late_by_s"), reason=fields.get("reason"))
    return prev


def env_event(env_id, kind, **detail):
    """Append one env_event from the job layer (late_result / cancel_ignored / ...). No-op without env."""
    if not env_id:
        return
    with _tx() as c:
        _event(c, env_id, kind, **detail)


def is_write_op(op):
    """SPEC-002 I1: everything not in the read-only whitelist is a write for ledger purposes."""
    return str(op or "") not in _READONLY_OPS


def idem_finish_by_job(job_id, result, ok):
    """Finish the idempotency row that belongs to job_id (used when the five-tuple itself is no longer in memory)."""
    now = time.time()
    status = "done" if ok else ("unknown" if receipt_state(result) == "unknown" else "failed")
    with _tx() as c:
        c.execute("UPDATE idempotency SET status=?, result_json=?, expires_at=? WHERE job_id=? AND status IN ('inflight','unknown')",
                  (status, json.dumps(_idem_trim(result), ensure_ascii=False, default=str)[:60000] if status in ("done", "failed") else None,
                   now + IDEM_TTL_S if status in ("done", "failed") else None, job_id))


def idem_release(key):
    """v0.38.0：释放一个已经结束（done/failed）的幂等行，让同参写操作可以重新发起；inflight/unknown 行不动。"""
    if key is None:
        return False
    with _tx() as c:
        cur = c.execute("DELETE FROM idempotency WHERE env_id=? AND account_id=? AND operation=? AND peer_id=? AND dedupe_key=? AND status IN ('done','failed')", key)
        return bool(cur.rowcount > 0)


def step_reconcile(job_id, final, result=None, note=""):
    """v0.38.0 人工对账：把账本里 unknown 的步骤裁定为 confirmed / completed / failed / cancelled，
    并同步结束其幂等行（confirmed/completed → done；failed/cancelled → failed；均带 TTL，之后同参可重发）。
    v0.38.1：账本已是终态但幂等行仍卡在 inflight/unknown（扩展已回传、中心落账，但幂等行收尾失败）时，允许只收尾幂等行。"""
    final = str(final or "").strip().lower()
    if final not in ("confirmed", "completed", "failed", "cancelled"):
        return {"ok": False, "error": "E_RECONCILE_FINAL", "message": "final 只能是 confirmed / completed / failed / cancelled"}
    st = step_get(job_id)
    if not st:
        return {"ok": False, "error": "E_STEP_UNKNOWN", "message": "步骤不存在"}
    if st.get("status") != "unknown":
        # 账本已有终态：只能按账本终态收尾幂等行，调用方给的 final 必须与账本一致（防止把 confirmed 改口成 cancelled）
        ledger_final = str(st.get("status"))
        if ledger_final not in ("confirmed", "completed", "failed", "cancelled"):
            return {"ok": False, "error": "E_RECONCILE_STATE", "message": "步骤当前状态为 %s，只有 unknown 需要对账" % ledger_final}
        row = idem_by_job(job_id)
        if row is None or str(row.get("status") or "") not in ("inflight", "unknown"):
            return {"ok": False, "error": "E_RECONCILE_STATE", "message": "步骤当前状态为 %s，只有 unknown 需要对账" % ledger_final}
        if final != ledger_final:
            return {"ok": False, "error": "E_RECONCILE_FINAL_MISMATCH", "message": "账本终态为 %s，不能改口为 %s；请按 %s 收尾" % (ledger_final, final, ledger_final)}
        idem_finish_by_job(job_id, {"ok": final in ("confirmed", "completed"), "error": None if final in ("confirmed", "completed") else ("reconciled:%s" % final), "reconciled": True}, final in ("confirmed", "completed"))
        try:
            env_event(st.get("env_id"), "reconciled", job_id=job_id, final=final, note="idem-only " + str(note)[:180])
        except Exception:
            pass
        return {"ok": True, "job_id": job_id, "prev_status": ledger_final, "final": final, "idem_only": True}
    ok = final in ("confirmed", "completed")
    res = dict(result) if isinstance(result, dict) else {}
    res.setdefault("ok", ok)
    res.setdefault("error", None if ok else ("reconciled:%s" % final))
    res["reconciled"] = True
    res["reconcile_note"] = str(note or "")[:200]
    prev = step_transition(job_id, final, result=res, reason="reconcile")
    idem_finish_by_job(job_id, res, ok)
    try:
        env_event(st.get("env_id"), "reconciled", job_id=job_id, final=final, note=str(note)[:200])
    except Exception:
        pass
    return {"ok": True, "job_id": job_id, "prev_status": prev, "final": final}


def list_steps(status=None, env_id=None, limit=50):
    lim = max(1, min(int(limit or 50), 300))
    sql, args = "SELECT * FROM steps", []
    conds = []
    if status:
        conds.append("status=?"); args.append(status)
    if env_id:
        conds.append("env_id=?"); args.append(env_id)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY updated DESC LIMIT ?"
    args.append(lim)
    with _tx() as c:
        rows = c.execute(sql, tuple(args)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["result"] = json.loads(d.pop("result_json") or "null")
        except Exception:
            d["result"] = None
            d.pop("result_json", None)
        if isinstance(d.get("result"), dict):
            d["result"] = {k: d["result"].get(k) for k in ("ok", "error", "code", "cancelled", "replayed", "receipt", "ms") if k in d["result"]}
        d.pop("receipt_json", None)
        d.pop("idem_key", None)
        out.append(d)
    return out


def steps_summary():
    with _tx() as c:
        rows = c.execute("SELECT status, COUNT(*) AS n FROM steps GROUP BY status").fetchall()
        unk = c.execute("SELECT COUNT(*) AS n FROM steps WHERE status='unknown' AND updated < ?", (time.time() - 24 * 3600,)).fetchone()
    s = {r["status"]: int(r["n"]) for r in rows}
    s["needs_reconcile"] = int(unk["n"] if unk else 0)
    s["total"] = sum(v for k, v in s.items() if k != "needs_reconcile")
    return s


def recover_on_startup():
    """SPEC-002 §3.2 / F2: after a centre restart the in-memory _Jobs is gone; the ledger decides.
    pending (never leased) → expired (caller may resubmit with the same idempotency key);
    delivered/running/cancel_requested → unknown (the browser may still post a late result);
    inflight idempotency rows whose job is gone → unknown so a resubmit gets E_UNKNOWN instead of E_INFLIGHT forever."""
    now = time.time()
    out = {"expired": 0, "unknown": 0, "idem_unknown": 0}
    with _tx() as c:
        for st in ("pending",):
            n = c.execute("SELECT COUNT(*) AS n FROM steps WHERE status=?", (st,)).fetchone()["n"]
            c.execute("DELETE FROM idempotency WHERE job_id IN (SELECT job_id FROM steps WHERE status=?)", (st,))
            c.execute("UPDATE steps SET status='expired', updated=?, finished_at=? WHERE status=?", (now, now, st))
            out["expired"] += int(n)
        for st in ("delivered", "running", "cancel_requested"):
            rows = c.execute("SELECT job_id, env_id, op FROM steps WHERE status=?", (st,)).fetchall()
            for r in rows:
                c.execute("UPDATE steps SET status='unknown', updated=?, finished_at=? WHERE job_id=?", (now, now, r["job_id"]))
                if r["env_id"]:
                    _event(c, r["env_id"], "step", job_id=r["job_id"], op=r["op"], **{"from": st, "to": "unknown"}, reason="centre_restart")
            out["unknown"] += len(rows)
        n = c.execute("UPDATE idempotency SET status='unknown' WHERE status='inflight' AND job_id IN (SELECT job_id FROM steps WHERE status='unknown')").rowcount
        out["idem_unknown"] = int(n or 0)
        c.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('recovered_at', ?)", (str(now),))
    return out


def check_connection(client_id, gen=None, conn=None):
    """F6: a result posted under a superseded connection / stale generation is rejected before it touches the ledger.
    Returns (env_row|None, err|None). Legacy clients (no gen/conn) pass through untouched."""
    with _tx() as c:
        row = _env_by_client(c, client_id) if client_id else None
        if row is None or (gen is None and not conn):
            return _row_env(row), None
        env_id = row["env_id"]
        if gen is not None and str(gen) != "" and int(gen) != int(row["generation"]):
            _event(c, env_id, "stale_connection_result", gen=int(gen), current=int(row["generation"]), connection_id=conn or "")
            return _row_env(row), {"ok": False, "error": "E_STALE_GENERATION", "gen": int(row["generation"])}
        if conn:
            cr = c.execute("SELECT * FROM connections WHERE connection_id=?", (conn,)).fetchone()
            if cr is None or cr["env_id"] != env_id or cr["ended"] is not None:
                _event(c, env_id, "stale_connection_result", connection_id=conn, gen=gen, current=int(row["generation"]))
                return _row_env(row), {"ok": False, "error": "E_STALE_CONNECTION", "gen": int(row["generation"])}
        if conn:
            c.execute("UPDATE connections SET started=started WHERE connection_id=?", (conn,))
    return _row_env(row), None


def terminal_events(env_id, body):
    """F7: companion forwards its buffered /v1/event batch (already ordered). Stored as env_events, never as page text."""
    if not isinstance(body, dict):
        return {"ok": False, "error": "body must be object"}, 400
    evs = body.get("events") if isinstance(body.get("events"), list) else []
    now = time.time()
    with _tx() as c:
        r = c.execute("SELECT env_id FROM envs WHERE env_id=?", (env_id,)).fetchone()
        if r is None:
            return {"ok": False, "error": "E_ENV_UNKNOWN"}, 404
        full = c.execute("SELECT status, last_seen, lease_ms FROM envs WHERE env_id=?", (env_id,)).fetchone()
        if full and (full["status"] == "offline" or (full["status"] in ("online", "idle", "running") and now - float(full["last_seen"] or 0) > float(full["lease_ms"] or LEASE_MS_DEFAULT) / 1000.0 * 2)):
            _set_status(c, env_id, "idle", reason="upstream_reconnected", **{"from": "offline"})
        stored = 0
        for e in evs[:200]:
            if not isinstance(e, dict):
                continue
            d = {k: (str(v)[:200] if v is not None else None) for k, v in e.items() if k in ("id", "state", "progress", "line", "tier", "needsHuman", "error", "profileId")}
            _event(c, env_id, "terminal_event", **d)
            stored += 1
        c.execute("UPDATE envs SET last_seen=? WHERE env_id=?", (now, env_id))
    return {"ok": True, "env_id": env_id, "stored": stored, "server_time": now}, 200