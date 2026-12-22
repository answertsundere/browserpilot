# -*- coding: utf-8 -*-
"""Productized AI Operations Console (Hub Studio): Activity Feed, Session Replay, Clustered Issues, Member Aliases & SOP Library."""
from __future__ import annotations

import csv
import datetime as dt
import html
import io
import json
import os
import re
from typing import Any

_EXT_ID_RE = re.compile(r"^ext-[a-z0-9]{4,}$", re.I)
_NORM_NUM_RE = re.compile(r"\d{2,}")
_AVATAR_COLORS = ["#c96442", "#2563eb", "#0f766e", "#7c3aed", "#b45309", "#db2777", "#0369a1", "#4f46e5"]


def _parse_ts(ts: str) -> dt.datetime | None:
    s = str(ts or "").strip()
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", ""))
    except Exception:
        return None


def _ver_tuple(v: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(v or ""))
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


def _ver_lt(v: str, latest: str) -> bool:
    if not v or not latest:
        return False
    return _ver_tuple(v) < _ver_tuple(latest)


def load_aliases(trace_dir: str) -> dict[str, dict[str, str]]:
    fp = os.path.join(trace_dir, "aliases.json")
    try:
        with open(fp, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return {}
        out: dict[str, dict[str, str]] = {}
        for k, v in data.items():
            ck = str(k or "").strip()[:64]
            if not ck:
                continue
            if isinstance(v, dict):
                nm = str(v.get("name") or "").strip()[:40]
                dp = str(v.get("dept") or "").strip()[:40]
                if nm or dp:
                    out[ck] = {"name": nm, "dept": dp}
            elif isinstance(v, str) and v.strip():
                out[ck] = {"name": v.strip()[:40], "dept": ""}
        return out
    except Exception:
        return {}


def save_alias(trace_dir: str, client_id: str, name: str, dept: str = "") -> dict[str, Any]:
    ck = str(client_id or "").strip()[:64]
    if not ck:
        return {"ok": False, "error": "client_id required"}
    nm = str(name or "").strip()[:40]
    dp = str(dept or "").strip()[:40]
    os.makedirs(trace_dir, exist_ok=True)
    aliases = load_aliases(trace_dir)
    if nm or dp:
        aliases[ck] = {"name": nm, "dept": dp}
    else:
        aliases.pop(ck, None)
    fp = os.path.join(trace_dir, "aliases.json")
    tmp = fp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(aliases, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, fp)
    return {"ok": True, "client_id": ck, "alias": aliases.get(ck), "aliases": aliases}


def resolve_display_name(aliases: dict[str, dict[str, str]], client_id: str, raw_operator: str = "") -> tuple[str, str]:
    ck = str(client_id or "").strip()
    op = str(raw_operator or "").strip()
    al = aliases.get(ck) or aliases.get(op) or {}
    al_name = str(al.get("name") or "").strip()
    al_dept = str(al.get("dept") or "").strip()
    if al_name:
        return al_name, al_dept
    if op and not _EXT_ID_RE.match(op):
        return op, al_dept
    return (ck or op or "匿名"), al_dept


def _iter_trace_records(trace_dir: str, days: int) -> list[dict[str, Any]]:
    if not os.path.isdir(trace_dir):
        return []
    keep = max(1, min(int(days or 7), 30))
    files = sorted(fn for fn in os.listdir(trace_dir) if fn.startswith("trace-") and fn.endswith(".jsonl"))[-keep:]
    recs: list[dict[str, Any]] = []
    for fn in files:
        fp = os.path.join(trace_dir, fn)
        try:
            with open(fp, encoding="utf-8", errors="replace") as fh:
                for ln in fh:
                    ln = ln.strip()
                    if not ln:
                        continue
                    try:
                        d = json.loads(ln)
                        if isinstance(d, dict):
                            recs.append(d)
                    except Exception:
                        continue
        except Exception:
            continue
    return recs


def _step_status(st: dict[str, Any]) -> str:
    oc = str(st.get("outcome") or "")
    if st.get("needs_human") or oc == "needs_human":
        return "needs_human"
    if st.get("blocked") or oc == "blocked":
        return "blocked"
    return "ok" if st.get("ok") else "fail"


def _pack_step(st: dict[str, Any]) -> dict[str, Any]:
    return {
        "seq": int(st.get("seq") or 0),
        "ts": str(st.get("ts") or ""),
        "tool": str(st.get("tool") or ""),
        "label": str(st.get("label") or st.get("tool") or "")[:100],
        "ok": bool(st.get("ok")),
        "status": _step_status(st),
        "ms": int(st.get("ms") or 0),
        "outcome": str(st.get("outcome") or ""),
        "error": str(st.get("error") or "")[:180],
        "head": str(st.get("head") or "")[:200],
        "host": str(st.get("host") or ""),
        "shot": str(st.get("shot") or ""),
    }


def build_activity(
    trace_dir: str,
    days: int = 7,
    limit: int = 80,
    operator: str = "",
    host: str = "",
    status: str = "",
    q: str = "",
    latest_ext_ver: str = "",
) -> dict[str, Any]:
    aliases = load_aliases(trace_dir)
    recs = _iter_trace_records(trace_dir, days)
    now = dt.datetime.now()
    today_prefix = now.date().isoformat()
    pending: dict[tuple[str, str], list[dict[str, Any]]] = {}
    items: list[dict[str, Any]] = []
    total_steps_all = 0
    step_ok_all = 0
    users_meta: dict[str, dict[str, Any]] = {}

    def _touch_user(cid: str, raw_op: str, ver: str, ts: str) -> tuple[str, str]:
        dname, dept = resolve_display_name(aliases, cid, raw_op)
        uk = cid or raw_op or dname
        u = users_meta.setdefault(uk, {"client_id": cid, "display_name": dname, "dept": dept, "ext_version": "", "last_seen": "", "turns": 0})
        if ver:
            u["ext_version"] = ver
        if ts > u["last_seen"]:
            u["last_seen"] = ts
        return dname, dept

    for r in recs:
        rtype = r.get("type")
        conv = str(r.get("conv") or "")
        cid = str(r.get("client_id") or "")
        raw_op = str(r.get("operator") or cid or "")
        ver = str(r.get("ext_version") or "")
        ts = str(r.get("ts") or "")
        key = (conv, cid)

        if rtype == "step":
            total_steps_all += 1
            st_kind = _step_status(r)
            if st_kind != "fail":
                step_ok_all += 1
            _touch_user(cid, raw_op, ver, ts)
            pending.setdefault(key, []).append(r)
        elif rtype == "turn":
            dname, dept = _touch_user(cid, raw_op, ver, ts)
            uk = cid or raw_op or dname
            users_meta[uk]["turns"] += 1
            raw_steps = pending.pop(key, [])
            packed = [_pack_step(s) for s in raw_steps[-60:]]
            needs_h = any(s["status"] == "needs_human" for s in packed)
            fails = int(r.get("fails") or sum(1 for s in packed if s["status"] == "fail"))
            stopped = bool(r.get("stopped"))
            if stopped:
                st = "stopped"
            elif needs_h:
                st = "needs_human"
            elif fails > 0:
                st = "fail"
            else:
                st = "ok"
            h_val = str(r.get("host") or "") or next((s["host"] for s in reversed(packed) if s["host"]), "")
            first_err = next((s["error"] for s in reversed(packed) if s["error"]), "")
            items.append({
                "id": f"{conv}_{ts}_{len(items)}",
                "conv": conv,
                "ts": ts,
                "client_id": cid,
                "operator": raw_op,
                "display_name": dname,
                "dept": dept,
                "ext_version": ver,
                "outdated": _ver_lt(ver, latest_ext_ver),
                "mode": str(r.get("mode") or "chat"),
                "host": h_val,
                "status": st,
                "q": str(r.get("q") or ""),
                "answer_head": str(r.get("answer_head") or ""),
                "steps_count": int(r.get("steps") or len(packed)),
                "fails": fails,
                "sec": float(r.get("sec") or 0.0),
                "error": first_err,
                "shots": [s["shot"] for s in packed if s["shot"]][:4],
                "steps": packed,
            })

    # Leftover unclosed steps -> live running (<=5m) or interrupted
    for (conv, cid), raw_steps in pending.items():
        if not raw_steps:
            continue
        last = raw_steps[-1]
        ts = str(last.get("ts") or "")
        raw_op = str(last.get("operator") or cid or "")
        ver = str(last.get("ext_version") or "")
        dname, dept = _touch_user(cid, raw_op, ver, ts)
        packed = [_pack_step(s) for s in raw_steps[-60:]]
        dt_last = _parse_ts(ts)
        age_s = (now - dt_last).total_seconds() if dt_last else 99999.0
        st = "running" if age_s <= 300 else "interrupted"
        h_val = next((s["host"] for s in reversed(packed) if s["host"]), "")
        first_err = next((s["error"] for s in reversed(packed) if s["error"]), "")
        total_ms = sum(s["ms"] for s in packed)
        items.append({
            "id": f"{conv}_open_{len(items)}",
            "conv": conv,
            "ts": ts,
            "client_id": cid,
            "operator": raw_op,
            "display_name": dname,
            "dept": dept,
            "ext_version": ver,
            "outdated": _ver_lt(ver, latest_ext_ver),
            "mode": "browser",
            "host": h_val,
            "status": st,
            "q": "执行中任务（最新：" + (packed[-1]["label"] if packed else "—") + "）" if st == "running" else "未完结任务（连接中断或已刷新）",
            "answer_head": (packed[-1]["head"] if packed else "")[:140],
            "steps_count": len(packed),
            "fails": sum(1 for s in packed if s["status"] == "fail"),
            "sec": round(total_ms / 1000.0, 1),
            "error": first_err,
            "shots": [s["shot"] for s in packed if s["shot"]][:4],
            "steps": packed,
        })

    items.sort(key=lambda x: x["ts"], reverse=True)

    # KPIs (computed before user filters)
    finished = [x for x in items if x["status"] != "running"]
    ok_finished = [x for x in finished if x["status"] == "ok"]
    today_items = [x for x in items if x["ts"].startswith(today_prefix)]
    active_now = []
    seen_active = set()
    for x in items:
        dt_x = _parse_ts(x["ts"])
        age_s = (now - dt_x).total_seconds() if dt_x else 99999.0
        if x["status"] == "running" or age_s <= 600:
            ak = x["client_id"] or x["display_name"]
            if ak not in seen_active:
                seen_active.add(ak)
                active_now.append({
                    "client_id": x["client_id"],
                    "display_name": x["display_name"],
                    "dept": x["dept"],
                    "status": x["status"],
                    "host": x["host"],
                    "ts": x["ts"],
                    "label": x["q"][:48],
                })
            if len(active_now) >= 6:
                break

    total_users = len(users_meta)
    up_to_date = sum(1 for u in users_meta.values() if latest_ext_ver and u["ext_version"] and not _ver_lt(u["ext_version"], latest_ext_ver))

    op_facets = sorted(
        [{"client_id": u["client_id"], "display_name": u["display_name"], "dept": u["dept"], "turns": u["turns"], "ext_version": u["ext_version"]} for u in users_meta.values()],
        key=lambda x: (-x["turns"], x["display_name"]),
    )
    host_facets = sorted({x["host"] for x in items if x["host"]})

    # Apply filters
    f_op = str(operator or "").strip().lower()
    f_host = str(host or "").strip().lower()
    f_status = str(status or "").strip().lower()
    f_q = str(q or "").strip().lower()

    filtered = []
    for x in items:
        if f_op and f_op not in (x["client_id"].lower(), x["operator"].lower(), x["display_name"].lower()):
            continue
        if f_host and f_host != x["host"].lower():
            continue
        if f_status and f_status != "all":
            if f_status == "fail" and x["status"] not in ("fail", "interrupted"):
                continue
            elif f_status != "fail" and x["status"] != f_status:
                continue
        if f_q:
            blob = " ".join([x["q"], x["answer_head"], x["host"], x["display_name"], x["client_id"], x["error"]] + [s["label"] for s in x["steps"][:15]]).lower()
            if f_q not in blob:
                continue
        filtered.append(x)

    cap = max(1, min(int(limit or 80), 200))
    return {
        "ok": True,
        "days": days,
        "latest_ext_version": latest_ext_ver,
        "kpis": {
            "total_turns": len(items),
            "today_turns": len(today_items),
            "task_ok_rate": round(len(ok_finished) * 100.0 / len(finished), 1) if finished else 100.0,
            "step_ok_rate": round(step_ok_all * 100.0 / total_steps_all, 1) if total_steps_all else 100.0,
            "total_steps": total_steps_all,
            "est_saved_min": round(total_steps_all * 0.45, 1),
            "total_users": total_users,
            "up_to_date_users": up_to_date,
            "running_count": sum(1 for x in items if x["status"] == "running"),
        },
        "active_now": active_now,
        "facets": {"operators": op_facets, "hosts": host_facets},
        "total_matched": len(filtered),
        "items": filtered[:cap],
    }


def _norm_err_pattern(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return "未知异常"
    if "遮挡" in s or "covered" in s.lower():
        return "弹窗或浮层遮挡目标"
    if "no_saved_account" in s or "未登录" in s or "login_required" in s:
        return "站点未登录或缺少保存账号"
    if "timeout" in s.lower() or "超时" in s:
        return "页面等待或请求超时"
    if "not_found" in s or "未找到" in s:
        return "目标元素未找到"
    if "page_unavailable" in s:
        return "输入框或页面节点不可用"
    if "max_steps" in s:
        return "达到最大执行步数"
    if "Failed to fetch" in s or "网络" in s:
        return "网络或接口请求失败"
    s = _NORM_NUM_RE.sub("#", s)
    return s[:64]


def cluster_issues(issues: list[dict[str, Any]], aliases: dict[str, dict[str, str]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for it in issues or []:
        if it.get("status", "open") != "open":
            continue
        h = str(it.get("host") or "").strip() or "(未识别站点)"
        err_src = " ".join([str(it.get("note") or ""), "；".join(str(x) for x in (it.get("errors") or []))])
        pat = _norm_err_pattern(err_src)
        gkey = (h, pat)
        g = groups.setdefault(gkey, {
            "key": f"{h}::{pat}",
            "host": h,
            "pattern": pat,
            "count": 0,
            "users_set": set(),
            "latest_ts": "",
            "shots": [],
            "issue_ids": [],
            "sample_q": str(it.get("q") or "")[:90],
            "sample_err": err_src.strip()[:160],
        })
        g["count"] += 1
        dname, _ = resolve_display_name(aliases, str(it.get("client_id") or ""), str(it.get("operator") or ""))
        g["users_set"].add(dname)
        ts = str(it.get("ts") or "")
        if ts > g["latest_ts"]:
            g["latest_ts"] = ts
            if it.get("q"):
                g["sample_q"] = str(it["q"])[:90]
        if it.get("id"):
            g["issue_ids"].append(str(it["id"]))
        for sh in (it.get("shots") or []):
            if sh and sh not in g["shots"] and len(g["shots"]) < 4:
                g["shots"].append(str(sh))
    out = []
    for g in groups.values():
        g["users"] = sorted(g.pop("users_set"))
        out.append(g)
    out.sort(key=lambda x: (-x["count"], x["latest_ts"]), reverse=False)
    out.sort(key=lambda x: -x["count"])
    return out


def export_activity_csv(trace_dir: str, days: int = 7) -> bytes:
    act = build_activity(trace_dir, days=days, limit=200)
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf)
    w.writerow(["时间", "成员", "部门", "设备ID", "版本", "站点", "状态", "步数", "耗时(秒)", "提问", "回答摘要", "主要报错"])
    for it in act["items"]:
        w.writerow([
            it["ts"].replace("T", " "),
            it["display_name"],
            it["dept"],
            it["client_id"],
            it["ext_version"],
            it["host"],
            it["status"],
            it["steps_count"],
            it["sec"],
            it["q"],
            it["answer_head"].replace("\n", " "),
            it["error"],
        ])
    return buf.getvalue().encode("utf-8")


def render_hub_html(brand_name: str = "BrowserPilot", brand_subtitle: str = "进化总控台", default_days: int = 7) -> str:
    b_esc = html.escape(brand_name)
    s_esc = html.escape(brand_subtitle)
    d_num = max(1, min(int(default_days or 7), 30))
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{b_esc} · {s_esc}</title>
<style>
:root{{
  --bg:#faf9f5;--surface:#ffffff;--sub:#f3f1eb;--hover:#efece4;
  --line:rgba(31,30,28,.08);--line-s:rgba(31,30,28,.16);
  --fg:#1f1e1c;--fg2:#5b5750;--fg3:#8b857b;
  --acc:#c96442;--acc-h:#b35333;--acc-s:rgba(201,100,66,.12);
  --ok:#1f7a55;--ok-s:rgba(31,122,85,.12);
  --warn:#b4690e;--warn-s:rgba(180,105,14,.13);
  --err:#c83b32;--err-s:rgba(200,59,50,.11);
  --info:#2563eb;--info-s:rgba(37,99,235,.11);
  --sh-sm:0 1px 2px rgba(31,30,28,.04),0 4px 14px -8px rgba(31,30,28,.10);
  --sh-lg:0 12px 42px -12px rgba(15,23,42,.26);
  --r:14px;--r-sm:9px;
}}
html[data-theme="dark"]{{
  --bg:#191815;--surface:#23211d;--sub:#2b2924;--hover:#34312b;
  --line:rgba(255,248,235,.08);--line-s:rgba(255,248,235,.16);
  --fg:#f3f0ea;--fg2:#b8b2a8;--fg3:#868075;
  --acc:#da7756;--acc-h:#e48a6b;--acc-s:rgba(218,119,86,.18);
  --ok:#4ade80;--ok-s:rgba(74,222,128,.15);
  --warn:#fbbf24;--warn-s:rgba(251,191,36,.16);
  --err:#f87171;--err-s:rgba(248,113,113,.16);
  --info:#60a5fa;--info-s:rgba(96,165,250,.16);
  --sh-sm:0 2px 10px rgba(0,0,0,.28);--sh-lg:0 18px 48px rgba(0,0,0,.55);
}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;-webkit-font-smoothing:antialiased}}
button,input,select,textarea{{font:inherit;color:inherit}}
.wrap{{max-width:1260px;margin:0 auto;padding:0 24px 72px}}
.topbar{{position:sticky;top:0;z-index:20;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(14px);border-bottom:1px solid var(--line);margin-bottom:20px}}
.topbar-in{{max-width:1260px;margin:0 auto;padding:14px 24px;display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap}}
.brand{{display:flex;align-items:center;gap:12px}}
.logo{{width:34px;height:34px;border-radius:10px;background:var(--acc-s);color:var(--acc);display:grid;place-items:center;font-weight:700;border:1px solid color-mix(in srgb,var(--acc) 26%,transparent)}}
h1{{margin:0;font-family:Georgia,"Songti SC","Microsoft YaHei",serif;font-size:20px;font-weight:600;letter-spacing:-.015em;line-height:1.2}}
.sub{{font-size:12px;color:var(--fg3);margin-top:2px}}
.actions{{display:flex;align-items:center;gap:8px;flex-wrap:wrap}}
.seg{{display:inline-flex;background:var(--sub);padding:3px;border-radius:10px;border:1px solid var(--line)}}
.seg button{{border:0;background:transparent;padding:5px 11px;border-radius:7px;font-size:12.5px;font-weight:500;color:var(--fg2);cursor:pointer;transition:.14s}}
.seg button.on{{background:var(--surface);color:var(--fg);box-shadow:var(--sh-sm)}}
.btn{{height:32px;padding:0 12px;border-radius:9px;border:1px solid var(--line-s);background:var(--surface);color:var(--fg);cursor:pointer;font-size:12.5px;font-weight:500;display:inline-flex;align-items:center;gap:6px;transition:.14s;white-space:nowrap}}
.btn:hover{{background:var(--hover)}}
.btn.pri{{background:var(--acc);border-color:var(--acc);color:#fff}}
.btn.pri:hover{{background:var(--acc-h)}}
.btn.live-on{{border-color:color-mix(in srgb,var(--ok) 45%,transparent);color:var(--ok);background:var(--ok-s)}}
.btn.sm{{height:26px;padding:0 9px;font-size:12px;border-radius:7px}}
.toast{{position:fixed;left:50%;bottom:24px;transform:translateX(-50%) translateY(12px);background:#1f1e1c;color:#fff;padding:9px 16px;border-radius:999px;font-size:13px;opacity:0;pointer-events:none;transition:.2s;z-index:90;box-shadow:var(--sh-lg)}}
.toast.on{{opacity:1;transform:translateX(-50%) translateY(0)}}
.pulse-bar{{display:flex;align-items:center;gap:10px;background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:9px 14px;margin-bottom:16px;box-shadow:var(--sh-sm);overflow-x:auto}}
.pulse-bar[hidden]{{display:none}}
.pdot{{width:8px;height:8px;border-radius:50%;background:var(--ok);flex:none;box-shadow:0 0 0 4px var(--ok-s);animation:p 1.8s ease-in-out infinite}}
@keyframes p{{50%{{opacity:.45;transform:scale(.9)}}}}
.pchip{{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;background:var(--sub);border:1px solid var(--line);font-size:12px;cursor:pointer;white-space:nowrap}}
.pchip:hover{{border-color:var(--line-s);background:var(--hover)}}
.kpis{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-bottom:18px}}
.kpi{{background:var(--surface);border:1px solid var(--line);border-radius:var(--r);padding:16px 18px;box-shadow:var(--sh-sm);cursor:pointer;transition:.14s}}
.kpi:hover{{border-color:var(--line-s)}}
.kpi .l{{font-size:12px;color:var(--fg3);font-weight:500}}
.kpi .v{{font-size:28px;font-weight:600;margin-top:6px;letter-spacing:-.025em;font-variant-numeric:tabular-nums;line-height:1.1}}
.kpi .m{{font-size:12px;color:var(--fg2);margin-top:6px}}
.nav-tabs{{display:flex;align-items:center;gap:6px;border-bottom:1px solid var(--line);margin-bottom:16px;overflow-x:auto}}
.nav-tab{{position:relative;border:0;background:transparent;padding:10px 14px;font-size:13.5px;font-weight:500;color:var(--fg2);cursor:pointer;white-space:nowrap;display:inline-flex;align-items:center;gap:6px}}
.nav-tab:hover{{color:var(--fg)}}
.nav-tab.on{{color:var(--fg);font-weight:600}}
.nav-tab.on::after{{content:"";position:absolute;left:10px;right:10px;bottom:-1px;height:2px;background:var(--acc);border-radius:2px}}
.cnt{{display:inline-block;padding:1px 7px;border-radius:999px;background:var(--sub);color:var(--fg2);font-size:11px;font-weight:600}}
.cnt.warn{{background:var(--warn-s);color:var(--warn)}}
.filters{{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:14px}}
.inp,.sel{{height:34px;padding:0 11px;border-radius:9px;border:1px solid var(--line-s);background:var(--surface);font-size:13px;outline:none}}
.inp:focus,.sel:focus{{border-color:var(--acc)}}
.inp.grow{{flex:1;min-width:190px}}
.feed{{display:flex;flex-direction:column;gap:9px}}
.tcard{{background:var(--surface);border:1px solid var(--line);border-radius:var(--r);padding:14px 16px;box-shadow:var(--sh-sm);display:grid;grid-template-columns:40px minmax(0,1fr) auto;gap:14px;align-items:start;cursor:pointer;transition:border-color .14s,transform .14s}}
.tcard:hover{{border-color:var(--line-s);transform:translateY(-1px)}}
.ava{{width:36px;height:36px;border-radius:11px;color:#fff;font-weight:600;font-size:14px;display:grid;place-items:center;flex:none}}
.tc-top{{display:flex;align-items:center;gap:7px;flex-wrap:wrap;font-size:12.5px}}
.tc-name{{font-weight:600;color:var(--fg)}}
.tc-meta{{color:var(--fg3);font-size:12px}}
.tc-q{{font-size:14.5px;font-weight:600;margin:4px 0 3px;color:var(--fg);line-height:1.4;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}}
.tc-a{{font-size:12.5px;color:var(--fg2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.tc-r{{display:flex;flex-direction:column;align-items:flex-end;gap:6px;white-space:nowrap}}
.badge{{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;font-size:11.5px;font-weight:600}}
.b-ok{{background:var(--ok-s);color:var(--ok)}}
.b-run{{background:var(--info-s);color:var(--info)}}
.b-fail,.b-interrupted{{background:var(--err-s);color:var(--err)}}
.b-warn,.b-needs_human,.b-stopped{{background:var(--warn-s);color:var(--warn)}}
.b-mute{{background:var(--sub);color:var(--fg2);font-weight:500}}
.b-old{{background:var(--warn-s);color:var(--warn);font-size:11px}}
.grid2{{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px}}
.card{{background:var(--surface);border:1px solid var(--line);border-radius:var(--r);padding:16px 18px;box-shadow:var(--sh-sm)}}
.card h3{{margin:0 0 6px;font-size:15px;font-weight:600}}
.shots{{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}}
.shots img{{width:108px;height:66px;object-fit:cover;border-radius:7px;border:1px solid var(--line);cursor:zoom-in}}
.step-chain{{display:flex;gap:5px;flex-wrap:wrap;margin:10px 0}}
.schip{{padding:2px 8px;border-radius:6px;background:var(--sub);font-size:11.5px;color:var(--fg2);border:1px solid var(--line)}}
.empty{{text-align:center;padding:48px 20px;color:var(--fg3);background:var(--surface);border:1px dashed var(--line-s);border-radius:var(--r)}}
/* Drawer */
.mask{{position:fixed;inset:0;background:rgba(15,23,42,.36);backdrop-filter:blur(3px);z-index:50;opacity:0;pointer-events:none;transition:.2s}}
.mask.on{{opacity:1;pointer-events:auto}}
.drawer{{position:fixed;top:0;right:0;bottom:0;width:min(580px,94vw);background:var(--surface);border-left:1px solid var(--line-s);z-index:60;box-shadow:var(--sh-lg);transform:translateX(100%);transition:transform .24s cubic-bezier(.22,1,.36,1);display:flex;flex-direction:column}}
.drawer.on{{transform:translateX(0)}}
.dr-hd{{padding:16px 20px;border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;gap:10px}}
.dr-bd{{flex:1;overflow-y:auto;padding:18px 20px}}
.dr-ft{{padding:14px 20px;border-top:1px solid var(--line);background:var(--sub);display:flex;flex-direction:column;gap:8px}}
.qa-box{{background:var(--sub);border:1px solid var(--line);border-radius:11px;padding:12px 14px;margin-bottom:14px}}
.qa-lbl{{font-size:11px;color:var(--fg3);font-weight:600;margin-bottom:4px;text-transform:uppercase;letter-spacing:.04em}}
.timeline{{display:flex;flex-direction:column;gap:7px}}
.st-row{{display:grid;grid-template-columns:22px minmax(0,1fr) auto;gap:9px;align-items:start;padding:8px 10px;border-radius:9px;border:1px solid var(--line);background:var(--bg)}}
.st-dot{{width:18px;height:18px;border-radius:50%;display:grid;place-items:center;font-size:10px;font-weight:700;margin-top:1px}}
.st-ok{{background:var(--ok-s);color:var(--ok)}}.st-fail{{background:var(--err-s);color:var(--err)}}.st-warn{{background:var(--warn-s);color:var(--warn)}}
.st-bar-wrap{{height:3px;background:var(--line);border-radius:99px;margin-top:5px;overflow:hidden}}
.st-bar{{height:100%;background:var(--acc);border-radius:99px}}
.lb{{position:fixed;inset:0;background:rgba(0,0,0,.84);z-index:100;display:none;place-items:center;padding:24px;cursor:zoom-out}}
.lb.on{{display:grid}}
.lb img{{max-width:96vw;max-height:92vh;border-radius:10px}}
@media(max-width:820px){{.kpis{{grid-template-columns:repeat(2,minmax(0,1fr))}}.tcard{{grid-template-columns:36px minmax(0,1fr)}}.tc-r{{grid-column:2;flex-direction:row;align-items:center;flex-wrap:wrap}}}}
</style></head><body>
<div class="topbar"><div class="topbar-in">
  <div class="brand">
    <div class="logo">✦</div>
    <div><h1>{b_esc} · {s_esc}</h1><div class="sub">任务动态 · Trace-to-Skill 轨迹编译 · 确定性技能回放 · 局部自愈热更新</div></div>
  </div>
  <div class="actions">
    <div class="seg" id="day-seg">
      <button data-days="1">今日</button><button data-days="7" class="on">7 天</button><button data-days="30">30 天</button>
    </div>
    <button class="btn live-on" id="btn-live" title="每 10 秒静默刷新">● 实时</button>
    <button class="btn" id="btn-exp">导出 CSV</button>
    <button class="btn pri" id="btn-distill">一键蒸馏</button>
    <button class="btn" id="btn-theme" title="切换浅/深色">◐</button>
  </div>
</div></div>

<div class="wrap">
  <div class="pulse-bar" id="pulse-bar" hidden><span class="pdot"></span><b style="font-size:12.5px">实时脉搏</b><div id="pulse-chips" style="display:flex;gap:6px;flex-wrap:nowrap"></div></div>
  <div class="kpis" id="kpis"></div>

  <div class="nav-tabs" role="tablist">
    <button class="nav-tab on" data-tab="feed">任务动态 <span class="cnt" id="cnt-feed">0</span></button>
    <button class="nav-tab" data-tab="issues">卡点诊断 <span class="cnt warn" id="cnt-issues">0</span></button>
    <button class="nav-tab" data-tab="members">成员与版本 <span class="cnt" id="cnt-members">0</span></button>
    <button class="nav-tab" data-tab="sops">共享流程库 <span class="cnt" id="cnt-sops">0</span></button>
    <button class="nav-tab" data-tab="skills" style="font-weight:600">⚡ 确定性技能库 <span class="cnt" id="cnt-skills">0</span></button>
    <button class="nav-tab" data-tab="sentinel" style="font-weight:600">📡 事件哨兵 <span class="cnt" id="cnt-sentinel">0</span></button>
  </div>

  <section id="pane-feed">
    <div class="filters">
      <input class="inp grow" id="f-q" placeholder="搜索提问、回答、站点、成员或报错…">
      <select class="sel" id="f-op"><option value="">全部成员</option></select>
      <select class="sel" id="f-host"><option value="">全部站点</option></select>
      <div class="seg" id="f-st">
        <button data-st="all" class="on">全部</button>
        <button data-st="running">进行中</button>
        <button data-st="ok">已完成</button>
        <button data-st="fail">失败</button>
        <button data-st="needs_human">需验证</button>
      </div>
    </div>
    <div class="feed" id="feed-list"></div>
  </section>

  <section id="pane-issues" hidden>
    <div class="filters" style="justify-content:space-between">
      <div class="seg" id="iss-mode"><button data-im="cluster" class="on">按问题聚类</button><button data-im="open">原始未解决</button><button data-im="all">全部工单</button></div>
      <span class="sub">写入一条避坑经验后，同站点后续对话自动生效</span>
    </div>
    <div id="issues-list"></div>
  </section>

  <section id="pane-members" hidden>
    <div class="sub" style="margin-bottom:12px">点「改实名」可直接给设备 ID 绑定真实姓名与部门（保存在服务端，全控制台即时生效）</div>
    <div class="grid2" id="members-list"></div>
  </section>

  <section id="pane-sops" hidden>
    <div class="grid2" id="sops-list"></div>
  </section>

  <section id="pane-skills" hidden>
    <div class="filters" style="justify-content:space-between;flex-wrap:wrap;gap:10px">
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;flex:1">
        <input class="inp" id="sk-search" placeholder="搜索技能名称 / 域名 / 关键词…" style="min-width:230px">
        <button class="btn sm" id="sk-refresh">刷新技能库</button>
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <span class="sub">指定任意浏览器 client_id 远程试运行：</span>
        <input class="inp" id="sk-cid" placeholder="client_id（在「成员与版本」查看）" style="min-width:190px;height:32px;font-size:12px">
      </div>
    </div>
    <div class="qa-box" style="margin-bottom:14px;font-size:12.5px;line-height:1.65">
      <b>Trace-to-Skill 2.0 工作流：</b>
      ① 完成一次任务 → 在「任务动态」点开该任务回放抽屉，点击「⚡ 编译为确定性技能」；
      ② 系统自动剔除误点/失败探索步、提炼可复用变量槽位（<code>{{{{slot}}}}</code>）与多候选定位选择器；
      ③ 下次相同指令直接走 <b>0 Token 确定性回放</b>（聊天里也可直接输入 <code>/skill 技能名 参数</code>）；
      ④ 网站改版导致某步失败时，自动在失败步局部唤醒 AI 视觉/语义自愈，新选择器<strong>热更新写回本技能</strong>，下次直接秒过。
    </div>
    <div class="grid2" id="skills-list"></div>
  </section><section id="pane-sentinel" hidden>
  <div class="toolbar" style="margin-bottom:12px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
    <b style="font-size:14px">📡 事件哨兵（7×24 后台静默值守）</b>
    <span class="muted" style="font-size:12px">在非激活后台标签页定时巡检页面或指定 CSS 选择器文本变化，触发告警并可自动执行预案；不抢前台焦点，0 配置时零开销。</span>
  </div>
  <details style="margin-bottom:14px;border:1px solid var(--line);border-radius:12px;padding:10px 14px;background:var(--card)">
    <summary style="cursor:pointer;font-weight:600;font-size:13px">＋ 新建哨兵规则</summary>
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;margin-top:12px">
      <label style="font-size:12px">规则名称<input id="sn-title" class="inp" placeholder="如：竞品价格异动 / 新工单出现" style="width:100%;margin-top:4px"></label>
      <label style="font-size:12px">指定浏览器 client_id<input id="sn-cid" class="inp" placeholder="ext-xxxxxxxx（下拉成员）" style="width:100%;margin-top:4px"></label>
      <label style="font-size:12px">巡检页面 URL<input id="sn-url" class="inp" placeholder="https://example.com/item/1" style="width:100%;margin-top:4px"></label>
      <label style="font-size:12px">CSS 选择器（选填，精确监控某模块）<input id="sn-sel" class="inp" placeholder=".price, #order-count" style="width:100%;margin-top:4px"></label>
      <label style="font-size:12px">触发条件<select id="sn-cond" class="inp" style="width:100%;margin-top:4px"><option value="change">内容发生变化</option><option value="contains">出现关键词（上升沿）</option><option value="not_contains">关键词消失（上升沿）</option><option value="regex">正则匹配（上升沿）</option></select></label>
      <label style="font-size:12px">关键词 / 正则<input id="sn-kw" class="inp" placeholder="condition 非 change 时必填" style="width:100%;margin-top:4px"></label>
      <label style="font-size:12px">巡检间隔（秒，最小 30）<input id="sn-int" type="number" class="inp" value="1800" min="30" style="width:100%;margin-top:4px"></label>
    </div>
    <div style="margin-top:10px;font-size:12px"><label><input type="checkbox" id="sn-autorun"> 触发后自动让浏览器执行预案（默认仅告警）</label><input id="sn-prompt" class="inp" placeholder="预案指令或 /skill 技能ID …" style="margin-left:8px;width:45%"></div>
    <div style="margin-top:10px;display:flex;gap:8px"><button class="btn pri sm" id="sn-create">创建并启动哨兵</button><span class="muted" style="font-size:12px" id="sn-msg"></span></div>
  </details>
  <div class="grid2" id="sentinel-list"></div>
  <h3 style="font-size:14px;margin:18px 0 8px">最近告警</h3>
  <div id="sentinel-alerts"></div>
</section>
</div>

<div class="mask" id="dr-mask"></div>
<aside class="drawer" id="drawer" aria-label="任务回放">
  <div class="dr-hd"><div style="min-width:0"><div id="dr-title" style="font-weight:600;font-size:15px">任务回放</div><div id="dr-sub" class="sub"></div></div><button class="btn sm" id="dr-close">关闭</button></div>
  <div class="dr-bd" id="dr-body"></div>
  <div class="dr-ft" id="dr-foot"></div>
</aside>
<div class="lb" id="lb"><img id="lb-img" alt=""></div>
<div class="toast" id="toast"></div>

<script>
const COLORS={json.dumps(_AVATAR_COLORS)};
const ST_LABEL={{ok:'已完成',running:'进行中',fail:'执行失败',interrupted:'中断未完',needs_human:'需人工验证',stopped:'已手动停止',blocked:'安全拦截'}};
let S={{days:{d_num},tab:'feed',live:true,st:'all',issMode:'cluster',timer:null,summary:null,act:null,issues:[],sops:[],curItem:null}};
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));
const avaColor=k=>{{let h=0;const s=String(k||'?');for(let i=0;i<s.length;i++)h=(h*31+s.charCodeAt(i))>>>0;return COLORS[h%COLORS.length];}};
const avaChar=s=>String(s||'?').replace(/^ext-/i,'').slice(0,1).toUpperCase()||'?';
const fmtTime=ts=>{{if(!ts)return '—';const t=ts.replace('T',' ');return t.slice(5,16);}};
function toast(m){{const el=$('#toast');el.textContent=m;el.classList.add('on');clearTimeout(el._t);el._t=setTimeout(()=>el.classList.remove('on'),2400);}}
function setTheme(t){{document.documentElement.dataset.theme=t;try{{localStorage.setItem('hub_theme',t);}}catch(_){{}}}}
try{{const saved=localStorage.getItem('hub_theme');if(saved)setTheme(saved);else if(window.matchMedia&&window.matchMedia('(prefers-color-scheme:dark)').matches)setTheme('dark');}}catch(_){{}}

async function jget(u){{const r=await fetch(u);if(!r.ok)throw new Error('HTTP '+r.status);return await r.json();}}
async function jpost(u,b){{const r=await fetch(u,{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(b||{{}})}});return await r.json();}}

function switchTab(t){{
  S.tab=t;
  document.querySelectorAll('.nav-tab').forEach(b=>b.classList.toggle('on',b.dataset.tab===t));
  ['feed','issues','members','sops','skills','sentinel'].forEach(k=>{{$('#pane-'+k).hidden=(k!==t);}});
  if(t==='skills')loadSkills().catch(e=>toast('加载技能失败：'+e.message));
}}

function renderKpis(){{
  const k=(S.act&&S.act.kpis)||{{}},r=S.summary||{{}};
  const outdatedN=(r.users||[]).filter(u=>u.outdated).length;
  $('#kpis').innerHTML=[
    ['任务总量 ('+S.days+'天)',k.total_turns||r.turns||0,'今日 '+(k.today_turns||0)+' 轮 · 约省 '+(k.est_saved_min||0)+' 分钟','feed'],
    ['任务完成率',(k.task_ok_rate!=null?k.task_ok_rate:100)+'%','工具成功率 '+(k.step_ok_rate!=null?k.step_ok_rate:(r.success_rate||100))+'% · '+(k.total_steps||r.steps||0)+' 步','feed'],
    ['活跃成员',(k.total_users||(r.users||[]).length),(k.latest_ext_version?'最新版 '+k.latest_ext_version+' · ':'')+(outdatedN?outdatedN+' 人待升级':'全部最新'),'members'],
    ['待处理卡点',r.open_issues||0,'已聚合 '+(r.clusters_count||0)+' 类问题 · 团队 SOP '+(r.sops_count||0)+' 个','issues'],
  ].map(([l,v,m,tab])=>'<div class="kpi" data-go="'+tab+'"><div class="l">'+esc(l)+'</div><div class="v">'+esc(v)+'</div><div class="m">'+esc(m)+'</div></div>').join('');
  $('#cnt-feed').textContent=(S.act&&S.act.total_matched!=null)?S.act.total_matched:(k.total_turns||0);
  $('#cnt-issues').textContent=r.open_issues||0;
  $('#cnt-members').textContent=(r.users||[]).length;
  $('#cnt-sops').textContent=r.sops_count||0;
}}

function renderPulse(){{
  const list=(S.act&&S.act.active_now)||[];
  const bar=$('#pulse-bar');
  if(!list.length){{bar.hidden=true;return;}}
  bar.hidden=false;
  $('#pulse-chips').innerHTML=list.map(x=>'<button type="button" class="pchip" data-filter-op="'+esc(x.client_id||x.display_name)+'"><span class="badge '+(x.status==='running'?'b-run':'b-ok')+'">'+(x.status==='running'?'执行中':'刚完成')+'</span><b>'+esc(x.display_name)+'</b><span class="sub">'+esc(x.host||'')+'</span></button>').join('');
}}

function syncFacets(){{
  const f=(S.act&&S.act.facets)||{{operators:[],hosts:[]}};
  const opEl=$('#f-op'),hEl=$('#f-host'),curOp=opEl.value,curH=hEl.value;
  opEl.innerHTML='<option value="">全部成员</option>'+(f.operators||[]).map(u=>'<option value="'+esc(u.client_id||u.display_name)+'">'+esc(u.display_name)+(u.dept?' · '+esc(u.dept):'')+' ('+u.turns+')</option>').join('');
  hEl.innerHTML='<option value="">全部站点</option>'+(f.hosts||[]).map(h=>'<option value="'+esc(h)+'">'+esc(h)+'</option>').join('');
  opEl.value=curOp;hEl.value=curH;
}}

function renderFeed(){{
  const items=(S.act&&S.act.items)||[];
  if(!items.length){{$('#feed-list').innerHTML='<div class="empty">当前筛选下暂无任务记录</div>';return;}}
  $('#feed-list').innerHTML=items.map((it,idx)=>{{
    const sc=it.status==='ok'?'b-ok':it.status==='running'?'b-run':(it.status==='fail'||it.status==='interrupted')?'b-fail':'b-warn';
    const verChip=it.ext_version?'<span class="badge '+(it.outdated?'b-old':'b-mute')+'">v'+esc(it.ext_version)+(it.outdated?' · 待升级':'')+'</span>':'';
    const deptChip=it.dept?'<span class="tc-meta">· '+esc(it.dept)+'</span>':'';
    const ans=it.answer_head||(it.error?'报错：'+it.error:'');
    return '<div class="tcard" data-idx="'+idx+'">'
      +'<div class="ava" style="background:'+avaColor(it.client_id||it.display_name)+'">'+esc(avaChar(it.display_name))+'</div>'
      +'<div style="min-width:0">'
        +'<div class="tc-top"><span class="tc-name">'+esc(it.display_name)+'</span>'+deptChip+verChip+'<span class="tc-meta">'+esc(fmtTime(it.ts))+'</span></div>'
        +'<div class="tc-q">'+esc(it.q||'（无标题提问）')+'</div>'
        +(ans?'<div class="tc-a">'+esc(ans.replace(/\\n/g,' '))+'</div>':'')
      +'</div>'
      +'<div class="tc-r"><span class="badge '+sc+'">'+esc(ST_LABEL[it.status]||it.status)+'</span>'
        +(it.host?'<span class="badge b-mute">'+esc(it.host)+'</span>':'')
        +'<span class="tc-meta">'+it.steps_count+' 步 · '+Number(it.sec||0).toFixed(1)+'s</span>'
      +'</div></div>';
  }}).join('');
}}

function renderIssues(){{
  const el=$('#issues-list');
  if(S.issMode==='cluster'){{
    const cl=(S.act&&S.act.clusters)||[];
    if(!cl.length){{el.innerHTML='<div class="empty">当前没有未解决的卡点聚类</div>';return;}}
    el.innerHTML='<div class="grid2">'+cl.map((c,i)=>{{
      const shots=(c.shots||[]).map(s=>'<img data-lb="/api/ext/trace/shot?id='+encodeURIComponent(s)+'" src="/api/ext/trace/shot?id='+encodeURIComponent(s)+'">').join('');
      return '<div class="card">'
        +'<div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start"><div><span class="badge b-warn">出现 '+c.count+' 次 · '+c.users.length+' 人受影响</span><h3 style="margin-top:8px">'+esc(c.host)+' · '+esc(c.pattern)+'</h3></div></div>'
        +'<div class="sub" style="margin:6px 0">典型问题：'+esc(c.sample_q||'—')+'</div>'
        +(c.sample_err?'<div class="sub" style="color:var(--err);margin-bottom:6px">'+esc(c.sample_err)+'</div>':'')
        +(shots?'<div class="shots">'+shots+'</div>':'')
        +'<div style="display:flex;gap:6px;margin-top:12px"><input class="inp" style="flex:1;height:30px;font-size:12px" id="ctip_'+i+'" placeholder="写一条给 AI 的避坑经验，自动生效"><button class="btn pri sm" data-cresolve="'+i+'">批量关闭</button></div>'
      +'</div>';
    }}).join('')+'</div>';
  }}else{{
    const list=S.issues||[];
    if(!list.length){{el.innerHTML='<div class="empty">暂无工单</div>';return;}}
    el.innerHTML='<div class="feed">'+list.map(it=>{{
      const shots=(it.shots||[]).map(s=>'<img data-lb="/api/ext/trace/shot?id='+encodeURIComponent(s)+'" src="/api/ext/trace/shot?id='+encodeURIComponent(s)+'">').join('');
      return '<div class="card"><div style="display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap">'
        +'<div><span class="badge '+(it.status==='open'?'b-warn':'b-ok')+'">'+(it.status==='open'?'未解决':'已解决')+'</span> <b>'+esc(it.host||'—')+'</b> <span class="sub">'+esc(fmtTime(it.ts))+' · '+esc(it.operator||it.client_id||'匿名')+'</span></div>'
        +(it.status==='open'?'<button class="btn sm" data-oresolve="'+esc(it.id)+'" data-host="'+esc(it.host||'')+'">关闭</button>':'')
      +'</div><div style="margin-top:6px;font-weight:500">'+esc(it.q||'—')+'</div>'
      +'<div class="sub" style="margin-top:4px">'+esc((it.note||'')+' '+(it.errors||[]).join('；'))+'</div>'
      +(shots?'<div class="shots">'+shots+'</div>':'')
      +'</div>';
    }}).join('')+'</div>';
  }}
}}

function renderMembers(){{
  const list=(S.summary&&S.summary.users)||[];
  if(!list.length){{$('#members-list').innerHTML='<div class="empty">暂无成员数据</div>';return;}}
  $('#members-list').innerHTML=list.map((u,i)=>{{
    const name=u.display_name||u.operator||u.client_id||'匿名';
    const rate=u.steps?Math.round((u.steps-u.fails)*1000/u.steps)/10:100;
    return '<div class="card">'
      +'<div style="display:flex;align-items:center;gap:12px">'
        +'<div class="ava" style="background:'+avaColor(u.client_id||name)+'">'+esc(avaChar(name))+'</div>'
        +'<div style="flex:1;min-width:0"><div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap"><b>'+esc(name)+'</b>'+(u.dept?'<span class="badge b-mute">'+esc(u.dept)+'</span>':'')+'</div><div class="sub">'+esc(u.client_id||'—')+' · 最近 '+esc(fmtTime(u.last_seen))+'</div></div>'
        +'<span class="badge '+(u.outdated?'b-old':'b-ok')+'">'+(u.ext_version?'v'+esc(u.ext_version):'未知')+(u.outdated?' 待升级':'')+'</span>'
      +'</div>'
      +'<div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:14px 0;padding:10px;border-radius:10px;background:var(--sub);text-align:center">'
        +'<div><div style="font-weight:700;font-size:17px">'+u.turns+'</div><div class="sub">轮次</div></div>'
        +'<div><div style="font-weight:700;font-size:17px">'+u.steps+'</div><div class="sub">步骤</div></div>'
        +'<div><div style="font-weight:700;font-size:17px">'+rate+'%</div><div class="sub">工具成功率</div></div>'
      +'</div>'
      +'<div class="sub" style="margin-bottom:10px">常用站点：'+esc((u.hosts||[]).slice(0,4).join('、')||'—')+'</div>'
      +'<div style="display:flex;gap:6px"><button class="btn sm" data-edit-alias="'+i+'">✎ 改实名</button><button class="btn sm" data-filter-op="'+esc(u.client_id||name)+'">查看 TA 的动态</button></div>'
      +'<div id="aedit_'+i+'" hidden style="margin-top:10px;display:none;gap:6px;flex-wrap:wrap">'
        +'<input class="inp" style="height:30px;flex:1;min-width:90px" id="aname_'+i+'" placeholder="真实姓名" value="'+esc(u.display_name||'')+'">'
        +'<input class="inp" style="height:30px;flex:1;min-width:80px" id="adept_'+i+'" placeholder="部门(可选)" value="'+esc(u.dept||'')+'">'
        +'<button class="btn pri sm" data-save-alias="'+i+'">保存</button>'
      +'</div></div>';
  }}).join('');
}}

function renderSops(){{
  const list=S.sops||[];
  if(!list.length){{$('#sops-list').innerHTML='<div class="empty">暂无共享流程（可在任意任务回放抽屉一键沉淀为 SOP）</div>';return;}}
  $('#sops-list').innerHTML=list.map(s=>{{
    const chain=(s.steps||[]).slice(0,6).map(x=>'<span class="schip">'+esc((x.label||x.tool||'').slice(0,18))+'</span>').join('');
    return '<div class="card">'
      +'<div style="display:flex;justify-content:space-between;gap:8px;align-items:start"><div><h3>'+esc(s.title)+'</h3><div class="sub">'+esc(s.host||'通用')+' · 作者 '+esc(s.author||'—')+'</div></div><span class="badge '+(s.enabled===false?'b-mute':'b-ok')+'">'+(s.enabled===false?'已停用':'启用中')+'</span></div>'
      +'<div class="step-chain">'+chain+'</div>'
      +'<div style="display:flex;gap:6px"><button class="btn sm" data-sop-op="toggle" data-id="'+esc(s.id)+'">'+(s.enabled===false?'启用':'停用')+'</button><button class="btn sm" data-sop-op="delete" data-id="'+esc(s.id)+'">删除</button></div>'
    +'</div>';
  }}).join('');
}}


function pct(n){{return Math.round(Number(n||0)*100);}}
function renderSkills(){{
  const kw=(($('#sk-search')||{{}}).value||'').trim().toLowerCase();
  const list=(S.skills||[]).filter(s=>!kw||((s.title||'')+' '+(s.host||'')+' '+(s.keywords||[]).join(' ')).toLowerCase().includes(kw));
  const box=$('#skills-list');if(!box)return;
  if(!list.length){{box.innerHTML='<div class="empty" style="grid-column:1/-1">还没有编译出确定性技能。<br>到「任务动态」点开任意已完成的任务回放，点击「⚡ 编译为确定性技能」即可生成；或在侧栏输入指令跑通后自动沉淀。</div>';return;}}
  box.innerHTML=list.map(s=>{{
    const sr=s.stats&&s.stats.runs?Math.round(100*(s.stats.ok||0)/s.stats.runs):null;
    const stBadge=s.enabled===false?'<span class="schip" style="color:var(--err)">已停用</span>':'<span class="schip" style="color:var(--ok)">已启用</span>';
    const slots=(s.slots||[]).length?'<div style="margin:6px 0">'+s.slots.map(x=>'<span class="schip" style="margin-right:4px">'+esc(typeof x==='string'?x:(x.name||x.key||''))+'</span>').join('')+'</div>':'';
    return '<div class="qa-box" style="margin:0;background:var(--surface);border:1px solid var(--line-s)">'
      +'<div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">'
      +'<div style="font-weight:600;font-size:14px;word-break:break-word">'+esc(s.title||s.id)+'</div>'+stBadge+'</div>'
      +'<div class="sub" style="margin:4px 0 6px;font-size:11.5px">'+esc(s.host||'通用')+' · '+((s.steps||[]).length)+' 步确定性脚本 · 调用 '+(s.stats?s.stats.runs||0:0)+' 次'
      +(sr!==null?' · 成功率 <b>'+sr+'%</b>':'')+' · 平均耗时 '+(s.stats&&s.stats.avg_ms?Math.round(s.stats.avg_ms)+'ms':'—')+'</div>'
      +slots
      +(s.sample_query?'<div class="sub" style="font-size:12px;margin-bottom:8px;word-break:break-all">触发示例：'+esc(s.sample_query)+'</div>':'')
      +'<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:8px">'
      +'<button class="btn pri sm" data-sk-act="view" data-sk-id="'+esc(s.id)+'">查看/编辑步骤</button>'
      +'<button class="btn sm" data-sk-act="run" data-sk-id="'+esc(s.id)+'">远程试运行</button>'
      +'<button class="btn sm" data-sk-act="toggle" data-sk-id="'+esc(s.id)+'">'+(s.enabled===false?'启用':'停用')+'</button>'
      +'<button class="btn sm" data-sk-act="del" data-sk-id="'+esc(s.id)+'" style="color:var(--err)">删除</button>'
      +'</div></div>';
  }}).join('');
}}

async function loadSkills(){{
  const r=await jget('/api/ext/skills');
  S.skills=r.skills||[];
  const c=$('#cnt-skills');if(c)c.textContent=S.skills.length;
  renderSkills();
}}

function openSkillEditor(sk){{
  if(!window._edSkill||window._edSkill.id!==sk.id){{window._edSkill=JSON.parse(JSON.stringify(sk));}}
  $('#dr-title').textContent='⚡ '+(sk.title||sk.id);
  const edSteps=window._edSkill.steps||[];
  $('#dr-sub').textContent='ID: '+sk.id+' · '+(sk.host||'通用')+' · '+edSteps.length+' 步';
  const opNames={{open:'打开页面',click:'点击元素',type:'输入文本',key:'按键',scroll:'滚动页面',wait:'智能等待',extract:'提取页面数据',hover:'悬停',snapshot:'读取快照'}};
  const rows=edSteps.map((s,i)=>{{
    const op=s.op||s.tool||'step';
    let detail='';
    if(op==='open')detail=esc(s.url||'');
    else if(op==='type')detail=(s.needs_password?'🔒 密码输入（执行时安全处理，不落明文）':'输入: '+esc(s.text||''))+(s.locate_text?' · 定位文本: '+esc(s.locate_text):'')+(s.submit?' · 回车提交':'');
    else if(op==='key')detail='按键: '+esc(s.key||'');
    else if(op==='wait')detail='等待 '+esc(String(s.ms||1500))+'ms'+(s.text?' 文本「'+esc(s.text)+'」':'')+(s.selector?' 选择器 '+esc(s.selector):'')+(s.network_idle?'（网络空闲智能等待）':'');
    else if(op==='scroll')detail='方向 '+esc(s.direction||'down')+' · '+esc(String(s.px||700))+'px';
    else detail=esc(s.text||s.locate_text||s.near||'');
    const sel=s.selector||(s.args&&s.args.selector)||'';
    return '<div class="qa-box" style="margin-bottom:8px;padding:10px 12px">'
      +'<div class="sub" style="font-size:11px">Step #'+(i+1)+' · '+(opNames[op]||esc(op))+'</div>'
      +(detail?'<div style="font-size:12.5px;word-break:break-all;margin:3px 0">'+detail+'</div>':'')
      +(sel?'<div class="sub" style="font-size:11px;color:var(--acc);word-break:break-all">选择器: '+esc(sel)+'</div>':'')
      +'<div style="display:flex;gap:6px;margin-top:5px">'
      +'<button class="btn sm" data-stp-del="'+i+'">移除本步</button>'
      +'</div></div>';
  }}).join('');
  $('#dr-body').innerHTML='<div class="qa-box"><label class="qa-lbl">技能名称</label><input class="inp" id="sk-ed-title" style="width:100%" value="'+esc(sk.title||'')+'">'
    +'<label class="qa-lbl" style="margin-top:8px;display:block">触发指令模板（用户说这句话时自动匹配执行）</label><input class="inp" id="sk-ed-q" style="width:100%" value="'+esc(sk.sample_query||sk.title||'')+'">'
    +'<label style="display:inline-flex;align-items:center;gap:6px;margin-top:8px;font-size:12.5px;cursor:pointer"><input type="checkbox" id="sk-ed-auto"'+(sk.auto_heal!==false?' checked':'')+'> 失败步骤自动局部 AI 自愈并热更新选择器</label></div>'
    +'<div class="qa-lbl">确定性步骤链（'+edSteps.length+' 步）</div>'+rows
    +'<div class="qa-lbl" style="margin-top:10px">最近自愈与执行记录</div><pre style="max-height:180px;overflow:auto;background:var(--sub);padding:10px;border-radius:9px;font-size:11px">'+esc(JSON.stringify(sk.history||sk.stats||{{}},null,2).slice(0,3000))+'</pre>';
  $('#dr-foot').innerHTML='<div style="display:flex;gap:8px;justify-content:space-between;flex-wrap:wrap">'
    +'<button class="btn pri sm" id="sk-save-btn">保存修改</button>'
    +'<span class="sub" style="font-size:11.5px">保存前请先点击要保留步骤上方的选择器与文本确认无误；修改立即对所有浏览器生效</span></div>';
  $('#dr-mask').classList.add('on');$('#drawer').classList.add('on');
  $('#sk-save-btn').onclick=async()=>{{
    const keepTitle=$('#sk-ed-title').value.trim(), keepQ=$('#sk-ed-q').value.trim(), keepAuto=$('#sk-ed-auto').checked;
    const r=await jpost('/api/ext/skills',{{action:'update',id:sk.id,patch:{{title:keepTitle,sample_query:keepQ,auto_heal:keepAuto,steps:window._edSkill.steps||[]}}}});
    if(r.ok){{toast('技能已保存并立即生效');window._edSkill=null;closeDrawer();loadSkills();}}else toast('保存失败：'+(r.error||''));
  }};
}}
function openRows(s){{return s||'';}}

function openDrawer(it){{
  S.curItem=it;
  const maxMs=Math.max(100,...(it.steps||[]).map(s=>s.ms||0));
  $('#dr-title').textContent=it.display_name+' · '+(ST_LABEL[it.status]||it.status);
  $('#dr-sub').textContent=fmtTime(it.ts)+' · '+(it.host||'通用')+' · '+it.steps_count+' 步 · '+Number(it.sec||0).toFixed(1)+'s';
  const tl=(it.steps||[]).map(s=>{{
    const dc=s.status==='ok'?'st-ok':s.status==='fail'?'st-fail':'st-warn';
    const ico=s.status==='ok'?'✓':s.status==='fail'?'!':'•';
    const w=Math.max(4,Math.min(100,Math.round((s.ms||0)*100/maxMs)));
    const sh=s.shot?'<div class="shots"><img data-lb="/api/ext/trace/shot?id='+encodeURIComponent(s.shot)+'" src="/api/ext/trace/shot?id='+encodeURIComponent(s.shot)+'"></div>':'';
    return '<div class="st-row"><div class="st-dot '+dc+'">'+ico+'</div><div style="min-width:0"><div style="font-weight:500;font-size:13px">'+esc(s.label)+'</div>'
      +(s.error?'<div class="sub" style="color:var(--err)">'+esc(s.error)+'</div>':'')
      +'<div class="st-bar-wrap"><div class="st-bar" style="width:'+w+'%"></div></div>'+sh
      +'</div><div class="sub" style="white-space:nowrap">'+(s.ms||0)+'ms</div></div>';
  }}).join('')||'<div class="empty">该轮无工具步骤</div>';
  $('#dr-body').innerHTML='<div class="qa-box"><div class="qa-lbl">提问</div><div style="font-weight:500">'+esc(it.q||'—')+'</div></div>'
    +(it.answer_head?'<div class="qa-box"><div class="qa-lbl">回答摘要</div><div style="font-size:13px;color:var(--fg2);white-space:pre-wrap">'+esc(it.answer_head)+'</div></div>':'')
    +'<div class="qa-lbl" style="margin:12px 0 8px">执行时间轴（'+(it.steps||[]).length+' 步）</div><div class="timeline">'+tl+'</div>';
  $('#dr-foot').innerHTML='<div style="display:flex;gap:6px"><input class="inp" style="flex:1;height:32px;font-size:12.5px" id="dr-tip" placeholder="写入一条该站避坑经验（可选，自动生效）"><button class="btn sm" style="height:32px" id="dr-tip-btn">写入经验</button></div>'
    +'<div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap"><button class="btn pri sm" id="dr-sop-btn">✨ 沉淀为共享流程</button><button class="btn sm" id="dr-skill-btn" style="background:var(--ok-s);color:var(--ok);border-color:transparent;font-weight:600">⚡ 编译为确定性技能</button></div>';
  $('#dr-mask').classList.add('on');$('#drawer').classList.add('on');
}}
function closeDrawer(){{$('#dr-mask').classList.remove('on');$('#drawer').classList.remove('on');}}

async function loadAll(){{
  const qp=new URLSearchParams({{days:String(S.days),limit:'80',operator:$('#f-op').value,host:$('#f-host').value,status:S.st,q:$('#f-q').value.trim()}});
  const [sum,act,iss,sops]=await Promise.all([
    jget('/api/ext/evolve/summary?days='+S.days),
    jget('/api/ext/evolve/activity?'+qp.toString()),
    jget('/api/ext/evolve/issues?limit=100&status='+(S.issMode==='all'?'all':'open')),
    jget('/api/ext/evolve/sops')
  ]);
  S.summary=sum;S.act=act;S.issues=iss.issues||[];S.sops=sops.sops||[];
  jget('/api/ext/skills').then(d=>{{S.skills=d.skills||[];const c=$('#cnt-skills');if(c)c.textContent=S.skills.length;if(S.tab==='skills')renderSkills();}}).catch(()=>{{}});
  syncFacets();renderKpis();renderPulse();renderFeed();renderIssues();renderMembers();renderSops();
}}

function startLive(){{if(S.timer)clearInterval(S.timer);if(S.live)S.timer=setInterval(()=>{{if(!$('#drawer').classList.contains('on'))loadAll().catch(()=>{{}});}},10000);}}
document.addEventListener('click',async e=>{{
  const t=e.target;
  const lbImg=t.closest('img[data-lb]');if(lbImg){{$('#lb-img').src=lbImg.dataset.lb;$('#lb').classList.add('on');return;}}
  const go=t.closest('[data-go]');if(go){{switchTab(go.dataset.go);return;}}
  const tab=t.closest('.nav-tab');if(tab){{switchTab(tab.dataset.tab);return;}}
  const fop=t.closest('[data-filter-op]');if(fop){{$('#f-op').value=fop.dataset.filterOp;switchTab('feed');loadAll();return;}}
  const card=t.closest('.tcard');if(card){{const it=(S.act&&S.act.items||[])[Number(card.dataset.idx)];if(it)openDrawer(it);return;}}
  const cr=t.closest('[data-cresolve]');if(cr){{
    const idx=Number(cr.dataset.cresolve),c=(S.act&&S.act.clusters||[])[idx];if(!c)return;
    const tip=($('#ctip_'+idx).value||'').trim();
    await jpost('/api/ext/evolve/issues/resolve',{{ids:c.issue_ids,host:c.host==='(未识别站点)'?'':c.host,tip}});
    toast(tip?'已批量关闭 '+c.count+' 条并写入站点经验':'已批量关闭 '+c.count+' 条');loadAll();return;
  }}
  const or=t.closest('[data-oresolve]');if(or){{
    await jpost('/api/ext/evolve/issues/resolve',{{id:or.dataset.oresolve,host:or.dataset.host}});
    toast('工单已关闭');loadAll();return;
  }}
  const ea=t.closest('[data-edit-alias]');if(ea){{const bx=$('#aedit_'+ea.dataset.editAlias);const show=bx.hidden;bx.hidden=!show;bx.style.display=show?'flex':'none';return;}}
  const sa=t.closest('[data-save-alias]');if(sa){{
    const i=Number(sa.dataset.saveAlias),u=(S.summary&&S.summary.users||[])[i];if(!u)return;
    const name=$('#aname_'+i).value.trim(),dept=$('#adept_'+i).value.trim();
    const r=await jpost('/api/ext/evolve/aliases',{{client_id:u.client_id||u.operator,name,dept}});
    if(r.ok){{toast('实名已保存并全控制台生效');loadAll();}}else toast('保存失败：'+(r.error||''));return;
  }}
  const sopBtn=t.closest('[data-sop-op]');if(sopBtn){{
    await jpost('/api/ext/evolve/sops',{{action:sopBtn.dataset.sopOp,id:sopBtn.dataset.id}});
    toast('SOP 已更新');loadAll();return;
  }}
  if(t.id==='dr-skill-btn'&&S.curItem){{
    const it=S.curItem;
    toast('正在分析轨迹并编译确定性脚本…');
    const r=await jpost('/api/ext/skills',{{action:'compile_disk',conv:it.conv||'',day:(it.ts||'').slice(0,10),title:(it.q||'未命名技能').slice(0,40),host:it.host||''}});
    if(r.ok&&r.skill){{toast('已编译 '+((r.skill.steps||[]).length)+' 步确定性技能');closeDrawer();switchTab('skills');}}
    else toast('编译失败：'+((r&&r.error)||'该轮缺少可编译的步骤轨迹'));
    return;
  }}
  const skBtn=t.closest('[data-sk-act]');if(skBtn){{
    const id=skBtn.dataset.skId,act=skBtn.dataset.skAct;
    const sk=(S.skills||[]).find(x=>x.id===id);
    if(act==='view'&&sk){{openSkillEditor(sk);return;}}
    if(act==='toggle'){{const r=await jpost('/api/ext/skills',{{action:'toggle',id}});if(r.ok){{toast('已更新启用状态');loadSkills();}}else toast('操作失败：'+(r.error||''));return;}}
    if(act==='del'){{if(!confirm('确定删除该确定性技能？删除后不可恢复。'))return;const r=await jpost('/api/ext/skills',{{action:'delete',id}});if(r.ok){{toast('已删除');loadSkills();}}return;}}
    if(act==='run'){{
      const cid=($('#sk-cid').value||'').trim();
      if(!cid){{toast('请先在上方填写目标浏览器 client_id（在「成员与版本」标签页复制）');return;}}
      const params=sk&&sk.slots&&sk.slots.length?prompt('该技能需要变量参数（JSON 格式，例如 {{"关键词":"保温杯"}}），留空直接按原参数运行：')||'':'';
      let parsed={{}};if(params){{try{{parsed=JSON.parse(params);}}catch(_){{toast('参数 JSON 格式不正确');return;}}}}
      toast('已向 '+cid+' 下发确定性技能，正在执行…');
      const r=await jpost('/api/ext/skills',{{action:'run',id,client_id:cid,params:parsed,message:(sk&&sk.sample_query)||''}});
      if(r&&r.ok){{toast('✓ 确定性技能执行成功（耗时 '+(r.ms!=null?Math.round(r.ms)+'ms':'完成')+(r.healed_steps?', 自愈 '+r.healed_steps+' 步':'')+'）');loadSkills();}}
      else toast('执行未完成：'+((r&&(r.error||r.message||r.summary))||'部分步骤需 AI 接管，可在侧栏续跑')+(r&&r.failed_step!=null?'（第 '+(r.failed_step+1)+' 步）':''));
      return;
    }}
  }}
  if(t.id==='dr-tip-btn'&&S.curItem){{
    const tip=($('#dr-tip').value||'').trim();if(!tip){{toast('请输入经验内容');return;}}
    const r=await jpost('/api/ext/evolve/issues/resolve',{{host:S.curItem.host||'',tip}});
    if(r.ok){{$('#dr-tip').value='';toast('已写入 '+((S.curItem.host)||'通用')+' 站点经验');loadAll();}}return;
  }}
  if(t.id==='dr-sop-btn'&&S.curItem){{
    const it=S.curItem,title=(it.q||'共享流程').slice(0,26);
    const steps=(it.steps||[]).filter(s=>s.ok).map(s=>({{tool:s.tool,label:s.label,status:'ok'}}));
    const r=await jpost('/api/ext/evolve/sops',{{action:'create',host:it.host||'',title,q:it.q||'',author:it.display_name||'',steps}});
    if(r.ok){{toast('已保存为共享流程');loadAll();}}return;
  }}
}});
$('#day-seg').addEventListener('click',e=>{{const b=e.target.closest('button');if(!b)return;S.days=Number(b.dataset.days);document.querySelectorAll('#day-seg button').forEach(x=>x.classList.toggle('on',x===b));loadAll();}});
$('#f-st').addEventListener('click',e=>{{const b=e.target.closest('button');if(!b)return;S.st=b.dataset.st;document.querySelectorAll('#f-st button').forEach(x=>x.classList.toggle('on',x===b));loadAll();}});
$('#iss-mode').addEventListener('click',e=>{{const b=e.target.closest('button');if(!b)return;S.issMode=b.dataset.im;document.querySelectorAll('#iss-mode button').forEach(x=>x.classList.toggle('on',x===b));loadAll();}});
$('#f-op').addEventListener('change',()=>loadAll());
$('#f-host').addEventListener('change',()=>loadAll());
let qt=null;$('#f-q').addEventListener('input',()=>{{clearTimeout(qt);qt=setTimeout(()=>loadAll(),220);}});
$('#btn-live').addEventListener('click',()=>{{S.live=!S.live;$('#btn-live').classList.toggle('live-on',S.live);$('#btn-live').textContent=S.live?'● 实时':'○ 暂停';startLive();}});
$('#btn-exp').addEventListener('click',()=>{{window.location='/api/ext/evolve/export?days='+S.days;}});
$('#btn-distill').addEventListener('click',async()=>{{toast('正在蒸馏站点经验…');const r=await jpost('/api/ext/evolve/distill',{{days:S.days}});toast('完成：更新 '+(r.hosts||0)+' 个站点经验');loadAll();}});
$('#btn-theme').addEventListener('click',()=>{{setTheme(document.documentElement.dataset.theme==='dark'?'light':'dark');}});
$('#dr-mask').addEventListener('click',closeDrawer);$('#dr-close').addEventListener('click',closeDrawer);
$('#lb').addEventListener('click',()=>$('#lb').classList.remove('on'));
$('#sk-search').addEventListener('input',()=>renderSkills());
$('#sk-refresh').addEventListener('click',()=>loadSkills().then(()=>toast('技能库已刷新')).catch(e=>toast('刷新失败：'+e.message)));
document.addEventListener('click',e=>{{const b=e.target.closest('[data-stp-del]');if(b&&window._edSkill){{window._edSkill.steps.splice(Number(b.dataset.stpDel),1);const keep=window._edSkill;window._edSkill.title=$('#sk-ed-title').value;window._edSkill.sample_query=$('#sk-ed-q').value;openSkillEditor(keep);}}}});
loadAll().catch(e=>toast('加载失败：'+e.message));startLive();

(function(){{
  let senState={{rules:[],alerts:[],loaded:false}};
  const escH=(s)=>String(s==null?'':s).replace(/[&<>"']/g,(c)=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
  async function loadSentinel(){{
    try{{
      const r=await fetch('/api/ext/sentinel').then(x=>x.json());
      if(!r.ok)return;
      senState.rules=r.rules||[];senState.alerts=r.alerts||[];senState.loaded=true;
      const c=document.getElementById('cnt-sentinel');if(c)c.textContent=senState.rules.filter(x=>x.enabled).length;
      const box=document.getElementById('sentinel-list');
      if(box){{
        box.innerHTML=senState.rules.length?senState.rules.map(x=>`<div style="border:1px solid var(--line);border-radius:12px;padding:12px;background:var(--card)">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px"><b>${{escH(x.title)}}</b><span style="font-size:11px;padding:2px 8px;border-radius:99px;background:${{x.enabled?'#dcfce7':'#f1f5f9'}};color:${{x.enabled?'#166534':'#64748b'}}">${{x.enabled?'运行中':'已暂停'}}</span></div>
          <div style="font-size:12px;color:var(--muted);margin:6px 0;word-break:break-all">${{escH(x.url||'当前页')}}</div>
          <div style="font-size:12px">条件：<code>${{escH(x.condition)}}${{x.keyword?' · '+escH(x.keyword):''}}</code> · 每 ${{x.interval_sec}}s · 累计告警 ${{x.alert_count}}</div>
          <div style="font-size:12px;color:var(--muted);margin:4px 0">最近巡检：${{escH(x.last_run_at||'未运行')}} · 状态：${{escH(x.last_status)}}</div>
          ${{x.last_excerpt?`<div style="font-size:12px;background:var(--bg,#f8fafc);padding:6px 8px;border-radius:8px;max-height:52px;overflow:hidden">${{escH(x.last_excerpt)}}</div>`:''}}
          <div style="display:flex;gap:6px;margin-top:10px;flex-wrap:wrap">
            <button class="btn sm pri" data-sn-run="${{x.id}}">立即探测</button>
            <button class="btn sm" data-sn-toggle="${{x.id}}">${{x.enabled?'暂停':'启用'}}</button>
            <button class="btn sm" data-sn-del="${{x.id}}" style="color:#dc2626">删除</button>
          </div></div>`).join(''):'<div class="muted" style="font-size:13px;padding:16px">暂无哨兵规则。点击上方「新建哨兵规则」创建第一条 7×24 巡检。</div>';
      }}
      const ab=document.getElementById('sentinel-alerts');
      if(ab)ab.innerHTML=senState.alerts.length?senState.alerts.map(a=>`<div style="border-left:3px solid #dc2626;padding:8px 10px;margin-bottom:6px;background:var(--card);border-radius:6px;font-size:12px"><b>${{escH(a.title)}}</b> <span class="muted">${{escH(a.ts)}}</span><div style="margin-top:4px">${{escH(a.excerpt)}}</div></div>`).join(''):'<div class="muted" style="font-size:12px">暂无告警</div>';
    }}catch(e){{}}
  }}
  document.addEventListener('click',async(e)=>{{
    const t=e.target.closest('button');if(!t)return;
    const api=async(body)=>{{const r=await fetch('/api/ext/sentinel',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify(body)}}).then(x=>x.json());return r;}};
    if(t.id==='sn-create'){{
      const body={{action:'create',title:document.getElementById('sn-title').value,client_id:document.getElementById('sn-cid').value,url:document.getElementById('sn-url').value,selector:document.getElementById('sn-sel').value,condition:document.getElementById('sn-cond').value,keyword:document.getElementById('sn-kw').value,interval_sec:Number(document.getElementById('sn-int').value)||1800,auto_run:document.getElementById('sn-autorun').checked,action_prompt:document.getElementById('sn-prompt').value}};
      const r=await api(body);
      document.getElementById('sn-msg').textContent=r.ok?'已创建！可点击「立即探测」验证。':('失败：'+(r.error||''));
      if(r.ok){{document.getElementById('sn-title').value='';loadSentinel();}}
    }}
    if(t.dataset.snRun){{
      t.disabled=true;t.textContent='探测中…';
      const r=await api({{action:'run_now',id:t.dataset.snRun}});
      t.disabled=false;t.textContent='立即探测';
      if(typeof toast==='function')toast(r.ok?(r.triggered?'触发告警！':'探测完成：'+r.status):('探测失败：'+r.error));
      loadSentinel();
    }}
    if(t.dataset.snToggle){{await api({{action:'toggle',id:t.dataset.snToggle}});loadSentinel();}}
    if(t.dataset.snDel){{await api({{action:'delete',id:t.dataset.snDel}});loadSentinel();}}
    if(t.dataset.tab==='sentinel'){{loadSentinel();}}
  }});
}})();
</script></body></html>"""
