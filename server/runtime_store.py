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
                           "im_sync", "mine_components", "flywheel_status", "flywheel_pull", "wait", "scroll"])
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
            # client_id was re-bound to a different env (profile copy, re-install on another dir): oldest binding loses.
            revoked_other = other["env_id"]
            c.execute("UPDATE envs SET status='offline' WHERE env_id=?", (other["env_id"],))
            _event(c, other["env_id"], "client_id_rebound", by=env_id)
        if row is None:
            generation = 1
            c.execute(
                "INSERT INTO envs (env_id, client_id, label, tags_json, mode, status, generation, caps_json, node_id,"
                " watch_json, first_seen, last_seen, lease_ms, op_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (env_id, client_id, label, json.dumps(tags, ensure_ascii=False), mode, "online", generation,
                 json.dumps(caps, ensure_ascii=False), str(body.get("node_id") or "")[:80],
                 json.dumps(watch, ensure_ascii=False), now, now, int(body.get("lease_ms") or LEASE_MS_DEFAULT)))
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
                c.execute("UPDATE envs SET last_seen=?, status=?, label=?, tags_json=?, mode=?, caps_json=?, watch_json=? WHERE env_id=?",
                          (now, status, label or row["label"], json.dumps(tags, ensure_ascii=False) if tags else row["tags_json"],
                           mode, json.dumps(caps, ensure_ascii=False), json.dumps(watch, ensure_ascii=False) if watch else row["watch_json"], env_id))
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
                          " caps_json=?, watch_json=? WHERE env_id=?",
                          (client_id, now, status, generation, label or row["label"],
                           json.dumps(tags, ensure_ascii=False) if tags else row["tags_json"], mode,
                           json.dumps(caps, ensure_ascii=False),
                           json.dumps(watch, ensure_ascii=False) if watch else row["watch_json"], env_id))
                _event(c, env_id, "generation_bump", generation=generation, connection_id=connection_id)
    return {"ok": True, "env_id": env_id, "generation": generation, "server_time": now,
            "lease_ms": int(body.get("lease_ms") or LEASE_MS_DEFAULT),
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
        c.execute("UPDATE envs SET last_seen=? WHERE env_id=?", (now, env_id))
        if gen is not None and int(gen) != int(row["generation"]):
            _event(c, env_id, "stale_generation_poll", gen=int(gen), current=int(row["generation"]))
            return _row_env(row), {"revoked": True, "reason": "E_STALE_GENERATION", "gen": int(row["generation"])}, True
        if conn:
            cr = c.execute("SELECT * FROM connections WHERE connection_id=?", (conn,)).fetchone()
            if cr is not None and (cr["env_id"] != env_id or cr["ended"] is not None):
                _event(c, env_id, "stale_connection_poll", connection_id=conn)
                return _row_env(row), {"revoked": True, "reason": "E_STALE_CONNECTION", "gen": int(row["generation"])}, True
        row = c.execute("SELECT * FROM envs WHERE env_id=?", (env_id,)).fetchone()
    return _row_env(row), {}, False


def touch(client_id):
    heartbeat_effect(client_id, None, None)


def env_by_client(client_id):
    if not client_id:
        return None
    with _tx() as c:
        r = _env_by_client(c, client_id)
    return _row_env(r)


def list_envs():
    now = time.time()
    with _tx() as c:
        rows = c.execute("SELECT * FROM envs ORDER BY last_seen DESC").fetchall()
    out = []
    for r in rows:
        e = _row_env(r)
        if e["status"] == "online" and now - float(e.get("last_seen") or 0) > float(e.get("lease_ms") or LEASE_MS_DEFAULT) / 1000.0 * 2:
            e["status"] = "offline"      # lease expired: shown stale, never silently dropped (fleet-protocol rule)
        out.append(e)
    return out


def get_env(env_id):
    with _tx() as c:
        r = c.execute("SELECT * FROM envs WHERE env_id=?", (env_id,)).fetchone()
        if r is None:
            return None
        conns = c.execute("SELECT * FROM connections WHERE env_id=? ORDER BY started DESC LIMIT 20", (env_id,)).fetchall()
        evs = c.execute("SELECT ts, kind, detail_json FROM env_events WHERE env_id=? ORDER BY id DESC LIMIT 30", (env_id,)).fetchall()
    e = _row_env(r)
    e["connections"] = [dict(x) for x in conns]
    e["events"] = [{"ts": x["ts"], "kind": x["kind"], "detail": json.loads(x["detail_json"] or "{}")} for x in evs]
    return e


def _set_status(c, env_id, status, **detail):
    c.execute("UPDATE envs SET status=? WHERE env_id=?", (status, env_id))
    _event(c, env_id, "status", to=status, **detail)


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


_CONTROLS = {}          # env_id -> {"cancels": [job_id...], "hints": [...]}  (in-memory, drained by jobs/next)


def queue_cancel(env_id, jid):
    if not env_id:
        return 0
    with _LOCK:
        slot = _CONTROLS.setdefault(env_id, {"cancels": [], "hints": []})
        if jid not in slot["cancels"]:
            slot["cancels"].append(jid)
        return len(slot["cancels"])


def queue_hint(env_id, hint):
    if not env_id:
        return
    with _LOCK:
        _CONTROLS.setdefault(env_id, {"cancels": [], "hints": []})["hints"].append(hint)


def pop_controls(env_id):
    """Drain queued control items for one env. Called on every successful jobs/next poll of a registered env."""
    with _LOCK:
        slot = _CONTROLS.pop(env_id, None)
    if not slot:
        return {}
    out = {}
    if slot["cancels"]:
        out["cancels"] = [{"id": j} for j in slot["cancels"]]
    if slot["hints"]:
        out["watch_set"] = slot["hints"]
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
        if target.get("env_id"):
            r = c.execute("SELECT * FROM envs WHERE env_id=?", (str(target["env_id"]).lower(),)).fetchone()
            return (_row_env(r), None) if r else (None, {"ok": False, "error": "E_TARGET_UNKNOWN", "env_id": target["env_id"]})
        if target.get("client_id"):
            r = c.execute("SELECT * FROM envs WHERE client_id=?", (str(target["client_id"]),)).fetchone()
            return (_row_env(r), None) if r else (None, {"ok": False, "error": "E_TARGET_UNKNOWN", "client_id": target["client_id"]})
        tags = target.get("tags") if isinstance(target.get("tags"), dict) else {}
        if not tags:
            return None, {"ok": False, "error": "E_TARGET_REQUIRED", "message": "target.env_id | target.client_id | target.tags required"}
        rows = [_row_env(x) for x in c.execute("SELECT * FROM envs").fetchall()]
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
        data, code = register(body)
    elif p.startswith("/api/ext/envs/") and p.endswith("/action"):
        env_id = p[len("/api/ext/envs/"):-len("/action")].strip("/")
        r = env_action(env_id, body)
        data, code = (r, 200) if isinstance(r, dict) else r
    handler._json(data, code=code)
    return True
