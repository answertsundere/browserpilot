# -*- coding: utf-8 -*-
"""BrowserPilot v0.30.0 Event Sentinel（事件哨兵 / 7×24 后台定时巡检）。

- 纯标准库实现，无外部依赖；默认无规则时守护线程完全休眠，零网络/零 Token 消耗。
- 巡检通过现有 `_Jobs` 队列定向发给规则指定的浏览器 `client_id`（严格 owner 匹配，绝不串到别的同事电脑）。
- 后台非激活标签页静默读取页面/指定 selector 文本，不抢用户前台焦点；若为新开的临时标签页读取完自动关闭。
- 触发条件支持：`change`（内容哈希变化）、`contains`（包含关键词，上升沿触发）、`not_contains`（消失告警，上升沿）、`regex`。
- 触发后动作：
  1. 落盘告警日志（`sentinels/alerts.jsonl`）并推送给该浏览器（角标 + 桌面通知降级 badge）；
  2. 可选 `auto_run=True` + `action_prompt`：后台调 `run_chat`（内置 Trace-to-Skill 确定性优先，0 Token 回放或局部自愈）执行预案。
"""
import datetime as dt
import hashlib
import io
import json
import os
import re
import threading
import time
import uuid

_LOCK = threading.RLock()
_CACHE = {"ts": 0.0, "data": None}
_STATE = {"thread": None, "stop": threading.Event(), "sem": threading.BoundedSemaphore(2), "ticks": 0, "last_tick": 0.0}

COND_TYPES = ("change", "contains", "not_contains", "regex")


def _api():
    import ext_api as api
    return api


def _dir():
    api = _api()
    d = os.path.join(api._trace_dir(), "sentinels")
    if not os.path.isdir(d):
        try:
            os.makedirs(d)
        except Exception:
            pass
    return d


def _rules_path():
    return os.path.join(_dir(), "rules.json")


def _alerts_path():
    return os.path.join(_dir(), "alerts.jsonl")


def _now_iso():
    return dt.datetime.now().isoformat(timespec="seconds")


def load_rules(force=False):
    with _LOCK:
        if not force and _CACHE["data"] is not None and time.time() - _CACHE["ts"] < 2.0:
            return list(_CACHE["data"])
        rules = []
        try:
            if os.path.isfile(_rules_path()):
                raw = json.loads(io.open(_rules_path(), encoding="utf-8").read() or "[]")
                if isinstance(raw, list):
                    rules = [r for r in raw if isinstance(r, dict)]
        except Exception:
            rules = []
        _CACHE["ts"] = time.time()
        _CACHE["data"] = list(rules)
        return rules


def save_rules(rules):
    with _LOCK:
        rules = list(rules)[:200]
        tmp = _rules_path() + ".tmp"
        with io.open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rules, ensure_ascii=False, indent=2))
        os.replace(tmp, _rules_path())
        _CACHE["ts"] = time.time()
        _CACHE["data"] = list(rules)


def _append_alert(rec):
    try:
        with io.open(_alerts_path(), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def load_alerts(limit=50):
    rows = []
    try:
        if os.path.isfile(_alerts_path()):
            with io.open(_alerts_path(), encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        rows.append(json.loads(ln))
                    except Exception:
                        continue
    except Exception:
        pass
    return rows[-max(1, min(int(limit), 500)):][::-1]


def _hash_text(s):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return hashlib.sha256(s[:60000].encode("utf-8", "ignore")).hexdigest()[:16]


def _eval_condition(rule, text):
    cond = str(rule.get("condition") or "change")
    kw = str(rule.get("keyword") or "")
    text = str(text or "")
    t = text[:60000]
    h = _hash_text(t)
    prev_h = rule.get("last_hash") or ""
    prev_state = bool(rule.get("last_state"))

    if cond == "change":
        if not prev_h:
            return False, "baseline_set", h, prev_state
        if h != prev_h:
            return True, "changed", h, prev_state
        return False, "unchanged", h, prev_state

    if cond == "contains":
        ok = bool(kw) and (kw.lower() in t.lower())
    elif cond == "not_contains":
        ok = bool(kw) and (kw.lower() not in t.lower())
    elif cond == "regex":
        try:
            ok = bool(kw) and bool(re.search(kw, t, re.S))
        except Exception as exc:
            return False, "bad_regex:%s" % str(exc)[:40], h, prev_state
    else:
        return False, "bad_condition", h, prev_state
    # Edge-triggered: fire only when condition transitions False -> True (prevents alert spam on steady states)
    triggered = ok and not prev_state
    reason = "matched" if triggered else ("steady_true" if ok else "not_matched")
    return triggered, reason, h, ok


def create_rule(data):
    api = _api()
    title = api.redact(str(data.get("title") or "")).strip()[:80]
    if not title:
        return {"ok": False, "error": "title 必填"}
    client_id = str(data.get("client_id") or "").strip()[:64]
    if not client_id:
        return {"ok": False, "error": "client_id 必填（指定用哪台浏览器巡检，严禁广播）"}
    cond = str(data.get("condition") or "change")
    if cond not in COND_TYPES:
        return {"ok": False, "error": "condition 只能是 %s" % ("/".join(COND_TYPES))}
    kw = str(data.get("keyword") or "").strip()[:200]
    if cond != "change" and not kw:
        return {"ok": False, "error": "condition 为 %s 时 keyword 必填" % cond}
    try:
        interval = int(data.get("interval_sec") or 1800)
    except Exception:
        interval = 1800
    interval = max(30, min(interval, 86400 * 7))
    url = str(data.get("url") or "").strip()[:500]
    if url and not re.match(r"^https?://", url, re.I):
        return {"ok": False, "error": "url 必须以 http:// 或 https:// 开头"}
    rule = {
        "id": "sen_" + uuid.uuid4().hex[:8],
        "title": title,
        "client_id": client_id,
        "url": url,
        "selector": str(data.get("selector") or "").strip()[:200],
        "condition": cond,
        "keyword": kw,
        "interval_sec": interval,
        "enabled": bool(data.get("enabled", True)),
        "action_prompt": api.redact(str(data.get("action_prompt") or "")).strip()[:600],
        "auto_run": bool(data.get("auto_run", False)),
        "created_at": _now_iso(),
        "next_run_at": time.time() + (10 if interval <= 60 else 30),
        "last_run_at": "",
        "last_status": "pending",
        "last_hash": "",
        "last_state": False,
        "last_excerpt": "",
        "run_count": 0,
        "alert_count": 0,
    }
    rules = load_rules(force=True)
    rules.insert(0, rule)
    save_rules(rules)
    ensure_started()
    return {"ok": True, "rule": rule}


def update_rule(rid, patch):
    rules = load_rules(force=True)
    for r in rules:
        if r.get("id") == rid:
            for k in ("title", "url", "selector", "keyword", "action_prompt"):
                if k in patch and patch[k] is not None:
                    r[k] = str(patch[k]).strip()[:500]
            if "condition" in patch and patch["condition"] in COND_TYPES:
                r["condition"] = patch["condition"]
            if "interval_sec" in patch and patch["interval_sec"] is not None:
                r["interval_sec"] = max(30, min(int(patch["interval_sec"]), 86400 * 7))
            for k in ("enabled", "auto_run"):
                if k in patch and patch[k] is not None:
                    r[k] = bool(patch[k])
            r["next_run_at"] = time.time() + 5
            save_rules(rules)
            return {"ok": True, "rule": r}
    return {"ok": False, "error": "哨兵规则不存在"}


def _fire_actions(rule, reason, excerpt):
    api = _api()
    now = _now_iso()
    arec = {
        "id": "alt_" + uuid.uuid4().hex[:8],
        "ts": now,
        "rule_id": rule.get("id"),
        "title": rule.get("title"),
        "client_id": rule.get("client_id"),
        "url": rule.get("url"),
        "condition": rule.get("condition"),
        "keyword": rule.get("keyword"),
        "reason": reason,
        "excerpt": str(excerpt or "")[:400],
    }
    _append_alert(arec)
    # Notify target browser badge / storage (non-blocking background job)
    try:
        api.JOBS.create(str(rule.get("client_id") or ""), {
            "kind": "browser",
            "request": {"op": "sentinel_notify", "title": "哨兵告警 · %s" % rule.get("title"), "body": str(excerpt or "")[:120]},
        })
    except Exception:
        pass
    # Optional automated playbook / compiled skill via run_chat (deterministic-first)
    if rule.get("auto_run") and str(rule.get("action_prompt") or "").strip():
        prompt = str(rule.get("action_prompt")).strip()
        cid_target = str(rule.get("client_id") or "")
        conv_id = "sentinel-%s" % str(rule.get("id"))[-8:]

        def _run():
            try:
                events = []

                def emit(ev, d):
                    if len(events) < 200:
                        events.append((ev, d))

                api.run_chat(cid_target, prompt, {"url": rule.get("url") or "", "mode": "browser"}, conv_id, emit, reset=False, confirm=False)
            except Exception as exc:
                _append_alert({"id": "alt_" + uuid.uuid4().hex[:8], "ts": _now_iso(), "rule_id": rule.get("id"),
                               "title": rule.get("title") + "（自动预案执行失败）", "client_id": cid_target,
                               "reason": "auto_run_error", "excerpt": str(exc)[:300]})

        threading.Thread(target=_run, daemon=True, name="bp-sentinel-act").start()


def probe_rule(rule):
    """Execute a single probe synchronously (used by run_now and scheduler)."""
    api = _api()
    req = {
        "op": "sentinel_probe",
        "url": rule.get("url") or "",
        "selector": rule.get("selector") or "",
        "timeout_ms": 15000,
    }
    job = api.JOBS.create(str(rule.get("client_id") or ""), {"kind": "browser", "request": req})
    res = api.JOBS.wait(job["id"], timeout=35)
    ok = bool(isinstance(res, dict) and res.get("ok"))
    text = str((res or {}).get("text") or "") if ok else ""
    err = "" if ok else str((res or {}).get("error") or "probe_failed")[:200]
    triggered, reason, new_hash, new_state = (False, "error", rule.get("last_hash") or "", bool(rule.get("last_state")))
    if ok:
        triggered, reason, new_hash, new_state = _eval_condition(rule, text)
        rule["last_hash"] = new_hash
        rule["last_state"] = new_state
        rule["last_excerpt"] = re.sub(r"\s+", " ", text)[:260]
    rule["last_run_at"] = _now_iso()
    rule["last_status"] = ("triggered" if triggered else reason) if ok else ("error:" + err)
    rule["run_count"] = int(rule.get("run_count") or 0) + 1
    rule["next_run_at"] = time.time() + max(30, int(rule.get("interval_sec") or 1800))
    if triggered:
        rule["alert_count"] = int(rule.get("alert_count") or 0) + 1
        _fire_actions(rule, reason, text)
    return {"ok": ok, "triggered": triggered, "reason": reason, "error": err,
            "excerpt": rule["last_excerpt"], "status": rule["last_status"], "ts": rule["last_run_at"]}


def run_now(rid):
    rules = load_rules(force=True)
    for idx, r in enumerate(rules):
        if r.get("id") == rid:
            if not _STATE["sem"].acquire(blocking=False):
                return {"ok": False, "error": "并发探测槽已满，请稍后重试"}
            try:
                out = probe_rule(r)
            finally:
                _STATE["sem"].release()
            # Refresh & merge so concurrent updates are preserved
            fresh = load_rules(force=True)
            for fr in fresh:
                if fr.get("id") == rid:
                    keep_next = min(fr.get("next_run_at") or time.time(), time.time() + max(30, int(fr.get("interval_sec") or 1800)))
                    fr.update(r)
                    fr["next_run_at"] = keep_next
            save_rules(fresh)
            out["rule"] = r
            return out
    return {"ok": False, "error": "哨兵规则不存在"}


def _loop():
    while not _STATE["stop"].is_set():
        _STATE["stop"].wait(5.0)
        if _STATE["stop"].is_set():
            break
        _STATE["ticks"] += 1
        _STATE["last_tick"] = time.time()
        try:
            rules = load_rules(force=True)
            now = time.time()
            due = [r for r in rules if r.get("enabled") and float(r.get("next_run_at") or 0) <= now]
            for r in due:
                # Claim next_run_at first to avoid duplicate triggers
                with _LOCK:
                    cur = load_rules(force=True)
                    changed = False
                    for x in cur:
                        if x.get("id") == r.get("id") and x.get("enabled") and float(x.get("next_run_at") or 0) <= now:
                            x["next_run_at"] = now + max(30, int(x.get("interval_sec") or 1800))
                            r["next_run_at"] = x["next_run_at"]
                            changed = True
                    if changed:
                        save_rules(cur)
                if not r.get("enabled"):
                    continue
                if _STATE["sem"].acquire(timeout=0.1):
                    def _bg(rr=r):
                        try:
                            out = probe_rule(rr)
                            cur2 = load_rules(force=True)
                            for x in cur2:
                                if x.get("id") == rr.get("id"):
                                    keep_next = x.get("next_run_at")
                                    x.update(rr)
                                    x["next_run_at"] = keep_next
                            save_rules(cur2)
                        except Exception:
                            pass
                        finally:
                            _STATE["sem"].release()
                    threading.Thread(target=_bg, daemon=True, name="bp-sentinel-probe").start()
        except Exception:
            continue


def ensure_started():
    with _LOCK:
        th = _STATE.get("thread")
        if th is not None and th.is_alive():
            return
        _STATE["stop"].clear()
        th = threading.Thread(target=_loop, daemon=True, name="bp-sentinel-loop")
        _STATE["thread"] = th
        th.start()


def handle_get(handler, p, qs):
    ensure_started()
    api = _api()
    q = lambda k, d=None: (qs.get(k, [d])[0] if qs.get(k) else d)
    return api._send_json(handler, {
        "ok": True,
        "rules": load_rules(force=True),
        "alerts": load_alerts(int(q("limit", "40") or 40)),
        "daemon": {"running": bool(_STATE["thread"] and _STATE["thread"].is_alive()), "ticks": _STATE["ticks"], "last_tick": _STATE["last_tick"]},
    })


def handle_post(handler, p, body):
    ensure_started()
    api = _api()
    act = str((body or {}).get("action") or "create").lower()
    if act == "create":
        res = create_rule(body or {})
        return api._send_json(handler, res, code=200 if res.get("ok") else 400)
    if act in ("update", "toggle"):
        rid = str(body.get("id") or "")
        patch = dict(body.get("patch") or {})
        if act == "toggle" and "enabled" not in patch:
            for r in load_rules(force=True):
                if r.get("id") == rid:
                    patch["enabled"] = not bool(r.get("enabled", True))
                    break
        res = update_rule(rid, patch)
        return api._send_json(handler, res, code=200 if res.get("ok") else 400)
    if act == "delete":
        rid = str(body.get("id") or "")
        rules = load_rules(force=True)
        new_rules = [r for r in rules if r.get("id") != rid]
        if len(new_rules) == len(rules):
            return api._send_json(handler, {"ok": False, "error": "哨兵规则不存在"}, code=404)
        save_rules(new_rules)
        return api._send_json(handler, {"ok": True, "deleted": rid})
    if act == "run_now":
        res = run_now(str(body.get("id") or ""))
        return api._send_json(handler, res, code=200 if res.get("ok") else 400)
    if act == "clear_alerts":
        try:
            io.open(_alerts_path(), "w", encoding="utf-8").close()
        except Exception:
            pass
        return api._send_json(handler, {"ok": True})
    return api._send_json(handler, {"ok": False, "error": "未知 action: %s" % act}, code=400)
