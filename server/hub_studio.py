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


# BP_STUCK_GUARD_V1_HUB
_BP_IM_ATTN_HUB_JS = '<script>\n// BP_STUCK_GUARD_V1 BEGIN —— Hub 全局「未确认发出消息」浮窗 + IM 草稿箱内嵌待处理列表（注意：写入 hub_studio.py 时由补丁器自动将 {} 转义为 {{}}）\n(function bpImAttentionGuard() {\n  if (window.__bpImAttentionGuardInit) return;\n  window.__bpImAttentionGuardInit = true;\n\n  var _state = { ok: true, count: 0, badge_count: 0, copied_count: 0, items: [], copied_items: [] };\n  var _floatMin = false;\n  var _busy = {};\n  var _toastMsg = "";\n  var _toastErr = false;\n  var _lastFetchAt = 0;\n\n  function esc(s) {\n    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");\n  }\n  function fmtAge(ageS) {\n    var s = Math.round(Number(ageS || 0));\n    if (s < 60) return s + " 秒前";\n    if (s < 3600) return Math.round(s / 60) + " 分钟前";\n    return Math.round(s / 3600) + " 小时前";\n  }\n  function stColor(eff) {\n    if (eff === "typed") return { bg: "#fff7ed", bd: "#fb923c", fg: "#9a3412" };\n    if (eff === "copied") return { bg: "#eff6ff", bd: "#93c5fd", fg: "#1d4ed8" };\n    if (eff === "failed") return { bg: "#fef2f2", bd: "#fca5a5", fg: "#b91c1c" };\n    return { bg: "#fefce8", bd: "#facc15", fg: "#854d0e" };\n  }\n\n  function btn(label, act, item, primary, disabled, title) {\n    var bg = primary === "green" ? "#16a34a" : (primary === "orange" ? "#ea580c" : (primary === "blue" ? "#2563eb" : "#ffffff"));\n    var fg = primary ? "#ffffff" : "#374151";\n    var bd = primary ? bg : "#d1d5db";\n    return \'<button type="button" data-bpim="\' + esc(act) + \'" data-sid="\' + esc(item.send_id || "") + \'" data-jid="\' + esc(item.job_id || "") + \'" data-did="\' + esc(item.draft_id || "") + \'"\' +\n      (disabled ? " disabled" : "") + \' title="\' + esc(title || label) + \'" style="border:1px solid \' + bd + \';background:\' + bg + \';color:\' + fg +\n      \';border-radius:6px;padding:4px 9px;font-size:12px;font-weight:\' + (primary ? "600" : "500") + \';cursor:\' + (disabled ? "not-allowed" : "pointer") + \';opacity:\' + (disabled ? ".5" : "1") + \'">\' + esc(label) + \'</button>\';\n  }\n\n  function itemHtml(it, idx) {\n    var eff = it.effective_status || "unknown";\n    var c = stColor(eff);\n    var key = (it.send_id || it.job_id || String(idx));\n    var h = \'<div style="background:#fff;border:1px solid #e5e7eb;border-left:4px solid \' + c.bd + \';border-radius:8px;padding:10px 12px;margin-top:8px;text-align:left">\';\n    h += \'<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">\';\n    h += \'<span style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600;background:\' + c.bg + \';color:\' + c.fg + \';border:1px solid \' + c.bd + \'">\' + esc(it.kind_label || eff) + \'</span>\';\n    h += \'<span style="font-size:11px;color:#6b7280">\' + esc(it.spec_id || it.env_id || "") + (it.peer_key ? " · " + esc(String(it.peer_key).slice(0, 20)) : "") + " · " + esc(fmtAge(it.age_s)) + \'</span>\';\n    h += \'</div>\';\n    h += \'<div style="margin-top:6px;font-size:13px;color:#111827;word-break:break-all;white-space:pre-wrap">\' + esc(it.text || it.preview || "") + \'</div>\';\n    if (it.error) h += \'<div style="margin-top:3px;font-size:11px;color:#9ca3af">错误码：\' + esc(it.error) + (it.receipt_evidence ? " · " + esc(it.receipt_evidence) : "") + \'</div>\';\n    if (it.hint) h += \'<div style="margin-top:5px;font-size:11.5px;color:#4b5563;line-height:1.5">\' + esc(it.hint) + \'</div>\';\n    h += \'<div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap">\';\n    if (it.item_type === "step_unknown") {\n      h += btn("标为已发出", "mark_sent", it, "green", false, "你已核对会话里确实发出了这条回复");\n      h += btn("确认未发出", "mark_failed", it, "", false, "确认未发出并释放该步骤 unknown 占位");\n    } else {\n      if (eff === "copied") {\n        h += btn("复制全文", "copy_text", it, "blue", false, "复制完整文案到剪贴板，去目标 IM 客户端客户端粘贴发送");\n        h += btn("已在目标 IM 客户端发出", "mark_sent", it, "green", false, "确认已在目标 IM 客户端客户端发出后归档");\n      } else {\n        h += btn("只读对账核实", "reconcile", it, "", false, "只读读取会话最近消息：找到原文则自动归档已发，未找到且超窗则标为明确未发出（绝不点击页面）");\n        h += btn("安全补发", "commit", it, "orange", !it.can_commit, it.can_commit ? it.commit_reason : (it.commit_reason || "需先核实未发出"));\n        if (!it.can_commit && eff !== "typed") {\n          h += btn("已核实未发出·直接补发", "attest_commit", it, "green", false, "你已查看会话确认这条没发出去：点击后先标为确认未发出并释放锁，再立即执行安全补发");\n        }\n      }\n      if (it.can_reopen_draft) h += btn("重开草稿改字", "reopen", it, "", false, "把草稿放回上方待审列表，可修改文案后重新点批准发送");\n      if (it.can_mark_sent && eff !== "copied") h += btn("标记已发出", "mark_sent", it, "", false, "人工确认这条消息已在聊天页面发出后归档");\n      if (it.can_mark_failed) h += btn("确认未发出", "mark_failed", it, "", false, "人工确认未发出并释放幂等锁，不立即发送");\n      h += btn("忽略提醒", "dismiss", it, "", false, "仅关闭提醒，不篡改账本真实状态");\n    }\n    h += \'</div></div>\';\n    return h;\n  }\n\n  function renderAll() {\n    var items = Array.isArray(_state.items) ? _state.items : [];\n    var copied = Array.isArray(_state.copied_items) ? _state.copied_items : [];\n    var total = items.length + copied.length;\n\n    // 1) 全局右下角浮窗（在所有 Hub 标签页都能看见）\n    var fl = document.getElementById("bp-im-attn-float");\n    if (!fl) {\n      fl = document.createElement("div");\n      fl.id = "bp-im-attn-float";\n      fl.style.cssText = "position:fixed;right:18px;bottom:18px;z-index:99999;width:410px;max-width:calc(100vw - 36px);background:#fff;border:1px solid rgba(234,88,12,.45);border-radius:12px;box-shadow:0 10px 32px rgba(0,0,0,.16);font-family:inherit;overflow:hidden";\n      document.body.appendChild(fl);\n    }\n    if (!total) {\n      fl.style.display = "none";\n    } else {\n      fl.style.display = "block";\n      var fh = \'<div style="background:linear-gradient(135deg,#fff7ed,#ffedd5);padding:10px 13px;display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid #fed7aa">\';\n      fh += \'<div style="font-weight:700;font-size:13px;color:#9a3412">⚠ \' + items.length + \' 条消息未确认发出\' + (copied.length ? \'（另有 \' + copied.length + \' 条已复制待发）\' : \'\') + \'</div>\';\n      fh += \'<div style="display:flex;gap:6px">\';\n      fh += \'<button type="button" data-bpim-fab="min" style="border:1px solid #fdba74;background:#fff;color:#9a3412;border-radius:6px;padding:2px 8px;font-size:11px;cursor:pointer">\' + (_floatMin ? "展开" : "收起") + \'</button>\';\n      fh += \'<button type="button" data-bpim-fab="goto" style="border:0;background:#ea580c;color:#fff;border-radius:6px;padding:3px 10px;font-size:11px;font-weight:600;cursor:pointer">去处理</button>\';\n      fh += \'</div></div>\';\n      if (!_floatMin) {\n        fh += \'<div style="max-height:46vh;overflow:auto;padding:2px 12px 10px">\';\n        fh += \'<div style="font-size:11px;color:#7c2d12;padding:6px 2px 0">字写进输入框不代表已发送。点「安全补发」会先只读查会话 + 核对输入框原文再点，绝不重复发。</div>\';\n        for (var i = 0; i < items.slice(0, 6).length; i++) fh += itemHtml(items[i], i);\n        if (items.length > 6) fh += \'<div style="font-size:12px;color:#6b7280;padding:8px 2px">其余 \' + (items.length - 6) + \' 条点「去处理」查看。</div>\';\n        for (var j = 0; j < copied.slice(0, 2).length; j++) fh += itemHtml(copied[j], 100 + j);\n        fh += \'</div>\';\n      }\n      if (_toastMsg) fh += \'<div style="padding:7px 12px;font-size:12px;color:\' + (_toastErr ? "#b91c1c" : "#15803d") + \';background:#f9fafb;border-top:1px solid #f3f4f6">\' + esc(_toastMsg) + \'</div>\';\n      fl.innerHTML = fh;\n    }\n\n    // 2) IM 草稿箱上方的内嵌区块（紧跟 #im-drafts）\n    var draftBox = document.getElementById("im-drafts");\n    if (draftBox && draftBox.parentNode) {\n      var sec = document.getElementById("bp-im-attn-inline");\n      if (!sec) {\n        sec = document.createElement("div");\n        sec.id = "bp-im-attn-inline";\n        sec.style.cssText = "margin-bottom:14px";\n        draftBox.parentNode.insertBefore(sec, draftBox);\n      }\n      var sh = \'<div style="display:flex;justify-content:space-between;align-items:center;margin:6px 0 4px">\';\n      sh += \'<div style="font-weight:700;font-size:14px;color:#9a3412">未确认发出与待核对发送（\' + total + \'）</div>\';\n      sh += \'<button type="button" data-bpim-fab="refresh" style="border:1px solid #d1d5db;background:#fff;border-radius:6px;padding:3px 10px;font-size:12px;cursor:pointer">刷新状态</button>\';\n      sh += \'</div>\';\n      sh += \'<div style="font-size:12px;color:#6b7280;line-height:1.5">草稿发出后若字留在输入框（typed）、超时结果未知（unknown）或按钮其实只复制草稿（copied），都会集中在这里处理，不会再悄悄从待审箱消失。</div>\';\n      if (!total) {\n        sh += \'<div style="margin-top:8px;padding:12px;border:1px dashed #d1d5db;border-radius:8px;color:#6b7280;font-size:12px;text-align:center">当前没有卡住或未确认的发送任务</div>\';\n      } else {\n        for (var k = 0; k < items.length; k++) sh += itemHtml(items[k], k);\n        for (var m = 0; m < copied.length; m++) sh += itemHtml(copied[m], 200 + m);\n      }\n      if (_toastMsg) sh += \'<div style="margin-top:8px;padding:8px 10px;border-radius:6px;font-size:12px;background:\' + (_toastErr ? "#fef2f2" : "#f0fdf4") + \';color:\' + (_toastErr ? "#b91c1c" : "#15803d") + \'">\' + esc(_toastMsg) + \'</div>\';\n      sec.innerHTML = sh;\n    }\n\n    bindEvents(fl);\n    var sec2 = document.getElementById("bp-im-attn-inline");\n    if (sec2) bindEvents(sec2);\n  }\n\n  function findItem(sid, jid) {\n    var all = (Array.isArray(_state.items) ? _state.items : []).concat(Array.isArray(_state.copied_items) ? _state.copied_items : []);\n    for (var i = 0; i < all.length; i++) {\n      if ((sid && all[i].send_id === sid) || (!sid && jid && all[i].job_id === jid)) return all[i];\n    }\n    return { send_id: sid || "", job_id: jid || "", text: "" };\n  }\n\n  function bindEvents(rootEl) {\n    if (!rootEl || rootEl.__bpimBound) return;\n    rootEl.__bpimBound = true;\n    rootEl.addEventListener("click", function(ev) {\n      var t = ev.target;\n      if (!t || !t.closest) return;\n      var fab = t.closest("button[data-bpim-fab]");\n      if (fab) {\n        var a = fab.getAttribute("data-bpim-fab");\n        if (a === "min") { _floatMin = !_floatMin; renderAll(); }\n        else if (a === "goto") { gotoImPanel(); }\n        else if (a === "refresh") { refresh(true); }\n        return;\n      }\n      var b = t.closest("button[data-bpim]");\n      if (!b || b.disabled) return;\n      var act = b.getAttribute("data-bpim");\n      var sid = b.getAttribute("data-sid") || "";\n      var jid = b.getAttribute("data-jid") || "";\n      var did = b.getAttribute("data-did") || "";\n      runAction(act, findItem(sid, jid), did, b);\n    });\n  }\n\n  function gotoImPanel() {\n    try {\n      location.hash = "tab=envs"; try { if (typeof switchTab === "function") switchTab("envs"); } catch (_) {} try { if (typeof switchTab === "function") switchTab("envs"); } catch (_) {}\n      var tabs = document.querySelectorAll(\'a[href*="#tab=envs"], button[data-tab="envs"], [data-tab-target="envs"], .tab\');\n      for (var i = 0; i < tabs.length; i++) {\n        var txt = (tabs[i].textContent || "").trim();\n        if (txt.indexOf("环境") >= 0 || txt.indexOf("IM") >= 0 || tabs[i].getAttribute("data-tab") === "envs" || (tabs[i].getAttribute("href") || "").indexOf("tab=envs") >= 0) {\n          tabs[i].click(); break;\n        }\n      }\n    } catch (_) {}\n    setTimeout(function() {\n      var sec = document.getElementById("bp-im-attn-inline") || document.getElementById("im-drafts");\n      if (sec && sec.scrollIntoView) sec.scrollIntoView({ behavior: "smooth", block: "start" });\n    }, 250);\n  }\n\n  async function postJson(url, body) {\n    var r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify(body || {}) });\n    var j = {};\n    try { j = await r.json(); } catch (_) { j = { ok: false, message: "HTTP " + r.status }; }\n    if (!r.ok && j.ok === undefined) j.ok = false;\n    j._http = r.status;\n    return j;\n  }\n\n  async function runAction(act, it, did, btnEl) {\n    var k = (it.send_id || it.job_id || "");\n    if (_busy[k]) return;\n    _busy[k] = true;\n    var oldTxt = btnEl ? btnEl.textContent : "";\n    if (btnEl) { btnEl.disabled = true; btnEl.textContent = "处理中…"; }\n    try {\n      var res = null;\n      if (act === "copy_text") {\n        var txt = String(it.text || "");\n        try { await navigator.clipboard.writeText(txt); } catch (_) {\n          var ta = document.createElement("textarea"); ta.value = txt; document.body.appendChild(ta); ta.select(); document.execCommand("copy"); document.body.removeChild(ta);\n        }\n        _toastMsg = "已复制全文（" + txt.length + " 字），请切到目标 IM 客户端客户端 Ctrl+V 粘贴并发送，发完点「已在目标 IM 客户端发出」。";\n        _toastErr = false;\n        renderAll();\n        return;\n      } else if (act === "reconcile") {\n        res = await postJson("/api/ext/im/reconcile_step", { send_id: it.send_id, job_id: it.job_id, window_s: 1, final: false });\n      } else if (act === "commit") {\n        res = await postJson("/api/ext/im/commit_typed", { send_id: it.send_id });\n      } else if (act === "attest_commit") {\n        var mf = await postJson("/api/ext/im/attention", { action: "mark_failed", send_id: it.send_id, job_id: it.job_id, note: "运营点击‘已核实未发出·直接补发’" });\n        if (!mf.ok) { res = mf; }\n        else { res = await postJson("/api/ext/im/commit_typed", { send_id: it.send_id }); }\n      } else if (act === "reopen") {\n        res = await postJson("/api/ext/im/reopen_draft", { send_id: it.send_id, draft_id: did || it.draft_id });\n      } else {\n        var amap = { mark_sent: "mark_sent", mark_failed: "mark_failed", dismiss: "dismiss" };\n        res = await postJson("/api/ext/im/attention", { action: amap[act] || act, send_id: it.send_id, job_id: it.job_id, note: "Hub 未发出提醒面板操作" });\n      }\n      var msg = (res && (res.message || res.error)) || (res && res.ok ? "操作已完成" : "操作未完成");\n      if (res && res.ok === false && res.code) msg = "[" + res.code + "] " + msg;\n      _toastMsg = msg;\n      _toastErr = !(res && res.ok);\n      renderAll();\n    } catch (e) {\n      _toastMsg = "请求失败：" + String((e && e.message) || e);\n      _toastErr = true;\n      renderAll();\n    } finally {\n      delete _busy[k];\n      if (btnEl) { btnEl.disabled = false; btnEl.textContent = oldTxt; }\n    }\n    setTimeout(function() { refresh(true); }, 900);\n    try { if (typeof window.loadImSend === "function") window.loadImSend(); } catch (_) {}\n  }\n\n  async function refresh(force) {\n    var now = Date.now();\n    if (!force && now - _lastFetchAt < 4000) return;\n    _lastFetchAt = now;\n    try {\n      var r = await fetch("/api/ext/im/attention?limit=60", { credentials: "same-origin", cache: "no-store" });\n      if (!r.ok) return;\n      var d = await r.json();\n      if (d && d.ok) { _state = d; renderAll(); }\n    } catch (_) {}\n  }\n\n  window.bpImAttnRefresh = refresh;\n  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function() { setTimeout(function() { refresh(true); }, 800); });\n  else setTimeout(function() { refresh(true); }, 800);\n  setInterval(function() { if (document.visibilityState !== "hidden") refresh(false); }, 12000);\n  window.addEventListener("focus", function() { refresh(false); });\n  window.addEventListener("hashchange", function() {\n    if (/im-attn/.test(location.hash)) setTimeout(function() { var s = document.getElementById("bp-im-attn-inline"); if (s) s.scrollIntoView({ behavior: "smooth", block: "start" }); refresh(true); }, 400);\n  });\n})();\n// BP_STUCK_GUARD_V1 END\n</script>\n'


def render_hub_html(brand_name: str = "ReplayPilot", brand_subtitle: str = "进化总控台", default_days: int = 7) -> str:
    b_esc = html.escape(brand_name)
    s_esc = html.escape(brand_subtitle)
    d_num = max(1, min(int(default_days or 7), 30))
    _sg_hub_js = _BP_IM_ATTN_HUB_JS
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
    <button class="nav-tab" data-tab="components" style="font-weight:600">🧩 组件飞轮 <span class="cnt" id="cnt-components">0</span></button>
    <button class="nav-tab" data-tab="envs" style="font-weight:600">🖥 环境矩阵 <span class="cnt" id="cnt-envs">0</span></button>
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

  <section id="pane-components" hidden>
    <div id="fw-kpis" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin-bottom:14px"></div>
    <div class="card" style="padding:14px;margin-bottom:14px">
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;margin-bottom:10px">
        <div>
          <b style="font-size:14px">🖥 在线与历史电脑节点（中心大脑收拢）</b>
          <div class="sub" style="margin-top:2px">默认自动对全网开启组件飞轮的电脑生效；也可在右上方指定某一台电脑单独挖组件或做验证。所有数据仅含元素标签/class/角色与卡点类型，绝不含输入值、Cookie 或截图。</div>
        </div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
          <select class="sel" id="fw-target-node" title="选择要指定的目标电脑"><option value="">目标电脑：全网可认领</option></select>
          <select class="sel" id="fw-discover-sp" title="挖掘范围"><option value="">挖掘范围：该电脑当前打开的站点</option></select>
          <button class="btn sm pri" id="fw-btn-discover">向该电脑派发组件挖掘</button>
          <button class="btn sm" id="fw-btn-refresh">刷新</button>
        </div>
      </div>
      <div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:12px">
        <thead><tr style="text-align:left;border-bottom:1px solid rgba(148,163,184,.3)"><th style="padding:6px">电脑名称（点击可改）</th><th style="padding:6px">节点 ID</th><th style="padding:6px">扩展 clientId</th><th style="padding:6px">状态</th><th style="padding:6px">最近活跃</th><th style="padding:6px">上报次数</th><th style="padding:6px">已开站点</th></tr></thead>
        <tbody id="fw-nodes-body"><tr><td colspan="7" style="padding:10px">加载中…</td></tr></tbody>
      </table></div>
    </div>

    <div class="card" style="padding:14px;margin-bottom:14px">
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;margin-bottom:10px">
        <div>
          <b style="font-size:14px">🧬 配方库与跨电脑验证（staging 验证通过后自动激活下发）</b>
          <div class="sub" style="margin-top:2px">每台电脑只能贡献 1 票。默认 ≥2 台不同电脑干跑（或实战）通过才允许全网下发；干跑模式零点击、零输入、不改页面。</div>
        </div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
          <select class="sel" id="fw-probe-mode"><option value="dry_run">干跑验证（零点击零输入，安全）</option><option value="live">实战验证（真实点击/输入自愈）</option></select>
          <label style="font-size:12px">需通过电脑数 <input id="fw-req-nodes" type="number" min="1" max="10" value="2" style="width:52px;padding:4px"></label>
        </div>
      </div>
      <div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:12px">
        <thead><tr style="text-align:left;border-bottom:1px solid rgba(148,163,184,.3)"><th style="padding:6px">配方 / 版本</th><th style="padding:6px">状态</th><th style="padding:6px">多机验证票数</th><th style="padding:6px">实战反馈</th><th style="padding:6px">门槛</th><th style="padding:6px">操作</th></tr></thead>
        <tbody id="fw-recipes-body"><tr><td colspan="6" style="padding:10px">暂无配方</td></tr></tbody>
      </table></div>
      <pre id="fw-dsl-box" style="display:none;margin-top:12px;padding:12px;border-radius:8px;background:rgba(15,23,42,.92);color:#e2e8f0;font-size:11.5px;max-height:340px;overflow:auto"></pre>
    </div>

    <div class="card" style="padding:14px;margin-bottom:14px">
      <b style="font-size:14px">🧩 组件卡点签名池（跨电脑同型 UI 组件自动聚合）</b>
      <div style="overflow-x:auto;margin-top:8px"><table style="width:100%;border-collapse:collapse;font-size:12px">
        <thead><tr style="text-align:left;border-bottom:1px solid rgba(148,163,184,.3)"><th style="padding:6px">签名 ID</th><th style="padding:6px">组件家族 / 类型</th><th style="padding:6px">目标站点</th><th style="padding:6px">典型选择器</th><th style="padding:6px">不同电脑数 / 上报数</th><th style="padding:6px">状态</th><th style="padding:6px">操作</th></tr></thead>
        <tbody id="fw-sigs-body"><tr><td colspan="7" style="padding:10px">暂无卡点签名（各电脑遇到卡点会自动上报）</td></tr></tbody>
      </table></div>
    </div>

    <div class="card" style="padding:14px">
      <b style="font-size:14px">🕒 最近上报与飞轮事件</b>
      <div id="fw-events" style="font-size:12px;line-height:1.8;margin:8px 0;color:var(--sub,#64748b)"></div>
      <div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:11.5px">
        <thead><tr style="text-align:left;border-bottom:1px solid rgba(148,163,184,.3)"><th style="padding:6px">时间</th><th style="padding:6px">电脑</th><th style="padding:6px">站点</th><th style="padding:6px">家族</th><th style="padding:6px">选择器</th><th style="padding:6px">卡点类型</th><th style="padding:6px">状态摘要</th></tr></thead>
        <tbody id="fw-reports-body"><tr><td colspan="7" style="padding:10px">暂无上报</td></tr></tbody>
      </table></div>
    </div>
  </section>
</div>


  <section id="pane-envs" hidden>
    <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:14px">
      <div class="card" style="padding:12px"><div class="sub">已注册环境</div><div style="font-size:22px;font-weight:700" id="env-kpi-total">0</div></div>
      <div class="card" style="padding:12px"><div class="sub">在线</div><div style="font-size:22px;font-weight:700" id="env-kpi-online">0</div></div>
      <div class="card" style="padding:12px"><div class="sub">人工接管中</div><div style="font-size:22px;font-weight:700" id="env-kpi-human">0</div></div>
      <div class="card" style="padding:12px"><div class="sub">冷却中</div><div style="font-size:22px;font-weight:700" id="env-kpi-cooldown">0</div></div>
      <div class="card" style="padding:12px"><div class="sub">后台模式（不抢焦点）</div><div style="font-size:22px;font-weight:700" id="env-kpi-background">0</div></div>
      <div class="card" style="padding:12px" title="超时/中心重启后结果未知的步骤；迟到结果会自动迁回 confirmed。超过 24h 仍未知 = 待人工对账"><div class="sub">待对账 unknown</div><div style="font-size:22px;font-weight:700" id="env-kpi-unknown">0</div></div>
    </div>
    <div class="card" style="padding:14px;margin-bottom:14px">
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;justify-content:space-between;margin-bottom:10px">
        <div><b style="font-size:14px">🖥 浏览器环境（每台电脑 / 每个浏览器实例一行）</b>
          <div class="sub" style="margin-top:2px">状态机：offline / idle / running / human（人工接管：AI 只读）/ cooldown。后台模式下 AI 不置前、不抢焦点；人工接管与冷却只放行只读操作。</div></div>
        <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
          <select class="sel" id="env-act-sel"><option value="pause_ai">暂停 AI（人工接管）</option><option value="resume_ai">恢复 AI</option><option value="cooldown">冷却 10 分钟</option><option value="clear_cooldown">清除冷却</option><option value="sync_bundle">同步配方包（提示）</option></select>
          <button class="btn" id="env-act-btn" onclick="envActSelected()">对选中环境执行</button>
        </div>
      </div>
      <div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:12px">
        <thead><tr style="text-align:left;border-bottom:1px solid rgba(148,163,184,.3)"><th style="padding:6px"><input type="checkbox" id="env-sel-all" onclick="envSelAll(this.checked)"></th><th style="padding:6px">环境</th><th style="padding:6px">备注名 / 标签</th><th style="padding:6px">状态</th><th style="padding:6px">模式</th><th style="padding:6px">代数</th><th style="padding:6px">版本 / 协议</th><th style="padding:6px">最近心跳</th><th style="padding:6px">累计任务</th></tr></thead>
        <tbody id="env-body"><tr><td colspan="9" style="padding:10px">暂无已注册环境（扩展 0.33.0+ 启动后自动注册）</td></tr></tbody>
      </table></div>
    </div>
    <div class="card" style="padding:14px;margin-bottom:14px">
      <b style="font-size:14px">📋 任务步骤账本（最近 20 条，v0.35.0）</b>
      <div class="sub" style="margin-top:2px">pending → delivered → completed / confirmed（写）/ failed；超时 → unknown（迟到结果可迁回 confirmed，记 late_result）；中心重启后 pending → expired、delivered → unknown。取消：未派发 cancelled，已派发 cancel_requested，已完成则 cancel_ignored。</div>
      <div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:12px;margin-top:8px">
        <thead><tr style="text-align:left;border-bottom:1px solid rgba(148,163,184,.3)"><th style="padding:6px">步骤</th><th style="padding:6px">环境</th><th style="padding:6px">op</th><th style="padding:6px">状态</th><th style="padding:6px">迟到</th><th style="padding:6px">结果</th><th style="padding:6px">更新</th></tr></thead>
        <tbody id="step-body"><tr><td colspan="7" style="padding:10px">暂无步骤</td></tr></tbody>
      </table></div>
    </div>
    <div class="card" style="padding:14px;margin-bottom:14px">
      <b style="font-size:14px">💬 IM 事件流（只读摘要，v0.36.0）<span id="im-count" class="sub" style="margin-left:6px"></span></b>
      <div class="sub" style="margin-top:2px">SPEC-003：中心只收 ≤60 字脱敏摘要（手机号/邮箱/证件号已抹除），不收消息正文；正文只留在运营浏览器与当前会话上下文内。</div>
      <div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:12px;margin-top:8px">
        <thead><tr style="text-align:left;border-bottom:1px solid rgba(148,163,184,.3)"><th style="padding:6px">时间</th><th style="padding:6px">环境</th><th style="padding:6px">规格</th><th style="padding:6px">会话</th><th style="padding:6px">类型</th><th style="padding:6px">摘要</th></tr></thead>
        <tbody id="im-body"><tr><td colspan="6" style="padding:10px">暂无 IM 事件</td></tr></tbody>
      </table></div>
    </div>
    <div class="card" id="im-send-card" style="padding:14px;margin-bottom:14px">
      <b style="font-size:14px">✉️ IM 发送审批与策略（M4 · SPEC-004，v0.37.3）<span id="im-draft-count" class="sub" style="margin-left:6px"></span></b>
      <div class="sub" style="margin-top:2px">默认策略为 approve（草稿待人工审批后才发送）；policy=off 一律拒绝；数字接地/黑名单/限速/突发合并与未知结果对账由中心策略引擎把关。</div>
      <div id="im-drafts" style="font-size:12px;margin-top:8px">暂无待审草稿</div>
    </div>
    <div class="card" style="padding:14px">
      <b style="font-size:14px">🕒 最近环境事件</b>
      <div id="env-events" style="font-size:12px;line-height:1.8;margin:8px 0;color:var(--sub,#64748b)"></div>
    </div>
  </section>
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
  ['feed','issues','members','sops','skills','sentinel','components','envs'].forEach(k=>{{$('#pane-'+k).hidden=(k!==t);}});
  if(t==='envs')loadEnvs().catch(e=>toast('加载环境矩阵失败：'+e.message));
  if(t==='envs'){{clearTimeout(window._envT);window._envT=setInterval(()=>{{if(S.tab==='envs')loadEnvs().catch(()=>{{}});}},10000);}}
  if(t==='skills')loadSkills().catch(e=>toast('加载技能失败：'+e.message));
  if(t==='components')loadComponents().catch(e=>toast('加载组件飞轮失败：'+e.message));
}}


async function loadEnvs(){{
  const d = await jget('/api/ext/envs');
  const envs = (d && d.envs) || [];
  $('#cnt-envs').textContent = envs.length;
  $('#env-kpi-total').textContent = envs.length;
  $('#env-kpi-online').textContent = envs.filter(e=>['online','idle','running'].includes(e.status)).length;
  $('#env-kpi-human').textContent = envs.filter(e=>e.status==='human').length;
  $('#env-kpi-cooldown').textContent = envs.filter(e=>e.status==='cooldown').length;
  $('#env-kpi-background').textContent = envs.filter(e=>e.mode==='background').length;
  const sm = await jget('/api/ext/steps/summary').catch(()=>({{summary:{{}}}}));
  $('#env-kpi-unknown').textContent = ((sm && sm.summary) || {{}}).unknown || 0;
  const tb = $('#env-body');
  if(!envs.length){{ tb.innerHTML = '<tr><td colspan="9" style="padding:10px">暂无已注册环境</td></tr>'; }}
  else tb.innerHTML = envs.map(e=>{{
    const tags = Object.entries(e.tags||{{}}).map(([k,v])=>k+'='+v).join(' ') || '<span style="color:#94a3b8">—</span>';
    const caps = e.caps||{{}};
    const ago = e.last_seen ? Math.max(0, Math.round((Date.now()/1000 - e.last_seen))) : '—';
    return '<tr data-env="'+esc(e.env_id)+'"><td style="padding:6px"><input type="checkbox" class="env-sel" value="'+esc(e.env_id)+'"></td>'+
      '<td style="padding:6px;font-family:ui-monospace,monospace">'+esc(e.env_id)+'<div class="sub">'+esc(e.client_id)+'</div></td>'+
      '<td style="padding:6px">'+esc(e.label||'')+'<div class="sub">'+tags+'</div></td>'+
      '<td style="padding:6px"><span class="tag st-'+esc(e.status)+'">'+esc(e.status)+'</span>'+(e.cooldown_until&&e.status==='cooldown'?'<div class="sub">至 '+new Date(e.cooldown_until*1000).toLocaleTimeString()+'</div>':'')+'</td>'+
      '<td style="padding:6px">'+esc(e.mode)+'</td>'+
      '<td style="padding:6px">'+(e.generation||0)+'</td>'+
      '<td style="padding:6px">'+esc(caps.extension_version||'—')+'<div class="sub">p'+(caps.protocol_version||1)+'</div></td>'+
      '<td style="padding:6px" title="'+new Date((e.last_seen||0)*1000).toLocaleString()+'">'+(typeof ago==='number'?(ago<60?ago+'s 前':Math.round(ago/60)+'m 前'):ago)+'</td>'+
      '<td style="padding:6px">'+(e.op_count||0)+'</td></tr>';
  }}).join('');
  const sd = await jget('/api/ext/steps?limit=20').catch(()=>({{steps:[]}}));
  const sb = $('#step-body');
  const steps = (sd && sd.steps) || [];
  if(!steps.length){{ sb.innerHTML = '<tr><td colspan="7" style="padding:10px">暂无步骤</td></tr>'; }}
  else sb.innerHTML = steps.map(s=>{{
    const res = s.result || {{}};
    const ago = s.updated ? Math.max(0, Math.round((Date.now()/1000 - s.updated))) : '—';
    const resTxt = res.error ? ('✗ '+esc(String(res.error).slice(0,40))) : (s.result_ok ? '✓' : (s.status==='unknown' ? '<span style="color:#f59e0b">结果未知</span>' : '—'));
    return '<tr><td style="padding:6px;font-family:ui-monospace,monospace" title="'+esc(s.job_id)+'">'+esc(String(s.job_id||'').slice(0,10))+'</td>'+
      '<td style="padding:6px">'+esc(s.env_id||'—')+'</td>'+
      '<td style="padding:6px">'+esc(s.op||s.kind||'')+'</td>'+
      '<td style="padding:6px"><span class="tag st-'+esc(s.status==='unknown'?'offline':(s.status==='confirmed'||s.status==='completed'?'online':s.status))+'">'+esc(s.status||'')+(s.cancel_requested?' ⚑':'')+'</span></td>'+
      '<td style="padding:6px">'+(s.late_by_s!=null?s.late_by_s.toFixed(1)+'s':'—')+'</td>'+
      '<td style="padding:6px">'+resTxt+(res.replayed?' <span class="sub">replayed</span>':'')+'</td>'+
      '<td style="padding:6px" title="'+new Date((s.updated||0)*1000).toLocaleString()+'">'+(typeof ago==='number'?(ago<60?ago+'s 前':Math.round(ago/60)+'m 前'):ago)+'</td></tr>';
  }}).join('');
  const ev = await jget('/api/ext/envs/events').catch(()=>({{events:[]}}));
  const el = $('#env-events');
  const evs = (ev && ev.events) || [];
  el.innerHTML = evs.length ? evs.slice(0,40).map(x=>new Date(x.ts*1000).toLocaleTimeString()+' · '+esc(x.env_id)+' · <b>'+esc(x.kind)+'</b> '+esc(JSON.stringify(x.detail||{{}}).slice(0,120))).join('<br>') : '暂无事件';
  try {{
    // v0.36.0 SPEC-003：只读 IM 事件摘要（中心只存 ≤60 字脱敏 summary；旧中心无该路由时静默显示「未启用」）
    const ie = await jget('/api/ext/im/events?limit=20').catch(()=>null);
    const ib = $('#im-body'); const ic = $('#im-count');
    const ievs = (ie && ie.ok && Array.isArray(ie.events)) ? ie.events : null;
    if(ic) ic.textContent = ievs ? ('· '+ievs.length+' 条') : '· 中心未启用';
    if(ib){{
      if(!ievs || !ievs.length){{ ib.innerHTML = '<tr><td colspan="6" style="padding:10px">暂无 IM 事件</td></tr>'; }}
      else ib.innerHTML = ievs.slice(0,20).map(x=>'<tr><td style="padding:6px">'+new Date(((x.observed_at||x.ts||0))*1000).toLocaleTimeString()+'</td>'+
        '<td style="padding:6px">'+esc(x.env_id||'')+'</td><td style="padding:6px">'+esc(x.spec_id||'')+'</td>'+
        '<td style="padding:6px;font-family:ui-monospace,monospace">'+esc(String(x.peer_key||'').slice(0,16))+'</td>'+
        '<td style="padding:6px"><span class="tag">'+esc(x.kind||'')+'</span></td><td style="padding:6px">'+esc(x.summary||'')+'</td></tr>').join('');
    }}
  }} catch(_){{}}
  loadImSend().catch(()=>{{}});
}}
// v0.37.0 SPEC-004 / v0.37.4 UX fix: standalone loadImSend, called by both loadEnvs and loadAll so drafts stay fresh on every tab.
// Never wipe an in-progress textarea on the 10s auto-refresh; render full 16-char draft_id and add a cancel-edit button.
async function loadImSend(){{
  try {{
    const dl = await jget('/api/ext/im/drafts?status=pending&limit=20').catch(()=>null);
    const dbox = $('#im-drafts'); const dc = $('#im-draft-count');
    const drafts = (dl && dl.ok && Array.isArray(dl.drafts)) ? dl.drafts : [];
    if(dc) dc.textContent = '· ' + drafts.length + ' 条待审';
    if(!dbox) return;
    const pendingIds = new Set(drafts.map(d => String(d.draft_id || '')));
    const activeEditingTa = Array.from(dbox.querySelectorAll('textarea')).find(el => {{ const r = el.closest('[data-draft-id]'); return r && pendingIds.has(r.getAttribute('data-draft-id')); }});
    if(activeEditingTa) return; // operator is editing a still-pending draft; preserve that textarea until submit/cancel
    if(!drafts.length){{ dbox.textContent = '暂无待审草稿（默认策略 approve：所有 im_send 都会先落草稿）'; return; }}
    dbox.textContent = '';
    drafts.forEach(d => {{
      const row = document.createElement('div');
      row.setAttribute('data-draft-id', d.draft_id || '');
      row.style.cssText = 'border:1px solid rgba(148,163,184,.3);border-radius:8px;padding:8px;margin-bottom:8px';
      const head = document.createElement('div');
      head.style.cssText = 'color:var(--sub,#64748b);margin-bottom:4px;font-family:ui-monospace,monospace;font-size:11px';
      head.title = d.draft_id || '';
      head.textContent = (d.draft_id || '') + ' · env=' + (d.env_id||'') + ' · peer=' + (d.peer_key||'') + ' · 原因=' + (d.reason||'');
      const body = document.createElement('div');
      body.style.cssText = 'white-space:pre-wrap;margin-bottom:6px;font-size:13px';
      body.textContent = d.text || d.summary || '';
      const bar = document.createElement('div');
      bar.style.cssText = 'display:flex;gap:8px;flex-wrap:wrap';
      const mkBtn = (label, fn) => {{
        const b = document.createElement('button');
        b.className = 'btn'; b.style.cssText = 'padding:4px 10px;font-size:12px;cursor:pointer';
        b.textContent = label;
        b.onclick = fn;
        return b;
      }};
      bar.appendChild(mkBtn('批准发送', async () => {{
        const r = await jpost('/api/ext/im/approve', {{draft_id: d.draft_id, decision: 'approve'}});
        toast(r && (r.ok || r.drafted) ? ('草稿结果：' + (r.status || 'dispatched')) : ('发送未确认：' + ((r && (r.code || r.error)) || 'error')));
        if (r && (r.ok || r.drafted)) {{ try {{ const _ta = row.querySelector('textarea'); if (_ta) _ta.remove(); }} catch(_) {{}} }}
        loadImSend().catch(()=>{{}});
        if (typeof loadEnvs === 'function' && S.tab === 'envs') loadEnvs().catch(()=>{{}});
      }}));
      bar.appendChild(mkBtn('编辑后发送', async () => {{
        if (row.querySelector('textarea')) return;
        const ta = document.createElement('textarea');
        ta.value = body.textContent; ta.style.cssText = 'width:100%;min-height:64px;margin-bottom:6px;font-size:12px';
        row.insertBefore(ta, bar);
        ta.focus();
        const okB = mkBtn('确认编辑发送', async () => {{
          okB.disabled = true;
          let r = null;
          try {{ r = await jpost('/api/ext/im/approve', {{draft_id: d.draft_id, decision: 'edit', text: ta.value}}); }} catch(_) {{ r = null; }}
          const good = !!(r && (r.ok || r.drafted));
          toast(good ? ('编辑草稿结果：' + (r.status || 'dispatched')) : ('编辑发送未确认：' + ((r && (r.code || r.error)) || 'error')));
          if (good) {{ try {{ ta.remove(); }} catch(_) {{}} try {{ okB.remove(); }} catch(_) {{}} try {{ cancelB.remove(); }} catch(_) {{}} }}
          else {{ okB.disabled = false; }}
          loadImSend().catch(()=>{{}});
        }});
        const cancelB = mkBtn('取消编辑', () => {{ try {{ ta.remove(); }} catch(_) {{}} loadImSend().catch(()=>{{}}); }});
        bar.insertBefore(okB, bar.firstChild);
        bar.insertBefore(cancelB, okB.nextSibling);
      }}));
      bar.appendChild(mkBtn('驳回', async () => {{
        const r = await jpost('/api/ext/im/approve', {{draft_id: d.draft_id, decision: 'reject'}});
        toast(r && r.ok ? '已驳回草稿' : ('驳回失败：' + ((r && r.error) || '')));
        if (r && r.ok) {{ try {{ const _ta = row.querySelector('textarea'); if (_ta) _ta.remove(); }} catch(_) {{}} }}
        loadImSend().catch(()=>{{}});
      }}));
      row.appendChild(head); row.appendChild(body); row.appendChild(bar);
      dbox.appendChild(row);
    }});
  }} catch(_){{}}
}}
function escShort(s){{ return String(s||'').slice(0,12); }}
function envSelAll(on){{ document.querySelectorAll('.env-sel').forEach(c=>c.checked=on); }}
async function envActSelected(){{
  const ids = Array.from(document.querySelectorAll('.env-sel:checked')).map(c=>c.value);
  if(!ids.length){{ toast('先勾选至少一个环境'); return; }}
  const action = $('#env-act-sel').value;
  const body = {{action}};
  if(action==='cooldown') body.seconds = 600;
  let n=0, lastErr='';
  for(const id of ids){{
    const r = await jpost('/api/ext/envs/'+encodeURIComponent(id)+'/action', body);
    if(r && r.ok) n++; else lastErr = (r && r.error) || 'HTTP error';
  }}
  toast('已对 '+n+'/'+ids.length+' 个环境执行 '+action+(lastErr?'（'+lastErr+'）':''));
  loadEnvs().catch(()=>{{}});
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
  loadImSend().catch(()=>{{}});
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

let FW_CACHE={{summary:null,nodes:[],recipes:[],sigs:[],reports:[]}};
const FW_KIND={{covered:'遮挡/弹层拦截',verify_unchanged:'点击后页面无变化',type_value_mismatch:'输入值未生效',popup_not_open:'下拉弹层未展开',miner_block:'矿工发现不可交互',manual:'手动上报组件',input_blocked:'输入受阻',click_fallback:'点击降级',probe_not_ready:'组件未就绪'}};
const FW_ST={{staging:['待跨机验证','#1d4ed8','rgba(59,130,246,.14)'],active:['已生效下发','#15803d','rgba(34,197,94,.14)'],rolled_back:['已回滚停用','#64748b','rgba(100,116,139,.14)'],rejected:['已驳回','#b91c1c','rgba(239,68,68,.14)'],open:['待挖掘/聚合','#7c3aed','rgba(168,85,247,.12)']}};
function fwBadge(st){{const b=FW_ST[st]||[st||'unknown','#475569','rgba(148,163,184,.15)'];return `<span style="display:inline-block;padding:2px 8px;border-radius:99px;font-size:11px;font-weight:600;color:${{b[1]}};background:${{b[2]}}">${{esc(b[0])}}</span>`;}}
function fwTime(ts){{if(!ts)return '—';const d=new Date(ts*1000);const diff=Date.now()/1000-ts;const t=d.toLocaleTimeString('zh-CN',{{hour12:false}});return diff<120?`刚刚 (${{t}})`:(diff<3600?`${{Math.floor(diff/60)}} 分钟前`:`${{d.getMonth()+1}}/${{d.getDate()}} ${{t}}`);}}
async function loadComponents(quiet){{
  const [sum,nodes,recipes,sigs,reports,probes]=await Promise.all([
    jget('/api/ext/components/summary'),
    jget('/api/ext/components/nodes'),
    jget('/api/ext/components/recipes'),
    jget('/api/ext/components/signatures'),
    jget('/api/ext/components/reports?limit=30'),
    jget('/api/ext/components/probes')
  ]);
  FW_CACHE.summary=sum;FW_CACHE.nodes=nodes.nodes||[];FW_CACHE.recipes=recipes.recipes||[];FW_CACHE.sigs=sigs.signatures||[];FW_CACHE.reports=reports.reports||[];
  const st=sum.stats||{{}};
  $('#cnt-components').textContent=String(st.recipes_active||0);
  const kpis=[['在线电脑节点',`${{st.nodes_online||0}} / ${{st.nodes_total||0}}`,'最近 150 秒有心跳的节点'],['累计卡点签名',st.signatures||0,`上报样本 ${{st.reports_total||0}} 条（24h +${{st.reports_24h||0}}）`],['已激活全网配方',st.recipes_active||0,`待验证 ${{st.recipes_staging||0}} · 回滚 ${{st.recipes_rolled_back||0}}`],['多机验证门槛配方',st.recipes_multi_pc_gate||0,`进行中验证任务 ${{st.open_probes||0}} 个`]];
  $('#fw-kpis').innerHTML=kpis.map(k=>`<div class="card" style="padding:12px"><div class="sub" style="font-size:11.5px">${{esc(k[0])}}</div><div style="font-size:24px;font-weight:700;margin:4px 0">${{esc(String(k[1]))}}</div><div class="sub" style="font-size:11px">${{esc(k[2])}}</div></div>`).join('');

  // Nodes table + target dropdown options
  const curTarget=$('#fw-target-node').value;
  const opts=['<option value="">目标电脑：全网可认领</option>'].concat(FW_CACHE.nodes.map(n=>`<option value="${{esc(n.node_id)}}">${{esc((n.label||'未命名电脑')+' ('+n.node_id+')')}}</option>`));
  $('#fw-target-node').innerHTML=opts.join('');$('#fw-target-node').value=curTarget;
  const curSp=$('#fw-discover-sp').value;
  const hostsArr=Array.from(new Set(FW_CACHE.nodes.flatMap(n=>Array.isArray(n.open_hosts)?n.open_hosts:(Array.isArray(n.hosts)?n.hosts:[])))).slice(0,40);
  $('#fw-discover-sp').innerHTML='<option value="">挖掘范围：目标节点指定站点（或仅该电脑当前打开的站）</option>'+hostsArr.map(h=>`<option value="${{esc(h)}}">${{esc(h)}}</option>`).join('');
  $('#fw-discover-sp').value=curSp;
  $('#fw-nodes-body').innerHTML=FW_CACHE.nodes.length?FW_CACHE.nodes.map(n=>{{
    const online=(sum.server_time||0)-n.last_seen<150;
    return `<tr style="border-bottom:1px solid rgba(148,163,184,.12)">
      <td style="padding:6px"><span style="cursor:pointer;text-decoration:underline dotted" data-fw-rename="${{esc(n.node_id)}}" title="点击修改这台电脑的备注名">${{esc(n.label||'未命名电脑')}}</span></td>
      <td style="padding:6px;font-family:monospace">${{esc(n.node_id)}}</td>
      <td style="padding:6px;font-family:monospace;color:#64748b">${{esc(n.client_id||'—')}}</td>
      <td style="padding:6px">${{online?'<span style="color:#16a34a;font-weight:600">● 在线</span>':'<span style="color:#94a3b8">○ 离线</span>'}}</td>
      <td style="padding:6px">${{esc(fwTime(n.last_seen))}}</td>
      <td style="padding:6px">${{esc(String((n.reports!=null?n.reports:0)||0))}}</td>
      <td style="padding:6px;max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${{esc((n.open_hosts||n.hosts||[]).join(', '))}}">${{esc((n.open_hosts||n.hosts||[]).slice(0,4).join(', ')||'—')}}</td></tr>`;
  }}).join(''):'<tr><td colspan="7" style="padding:10px">还没有电脑接入。在扩展「设置 → 组件飞轮」开启组件飞轮并确认后端地址指向本中心即可接入。</td></tr>';

  // Recipes table
  $('#fw-recipes-body').innerHTML=FW_CACHE.recipes.length?FW_CACHE.recipes.map(r=>{{
    const stMeta=r.status==='staging'?'rgba(59,130,246,.14)':(r.status==='active'?'rgba(34,197,94,.14)':'rgba(100,116,139,.12)');
    const okCnt=(r.ok_node_count!=null?r.ok_node_count:((r.ok_nodes||[]).length));const votes=`已通过 ${{okCnt}} 台 / 需 ${{r.required_nodes||2}} 台`;
    return `<tr style="border-bottom:1px solid rgba(148,163,184,.12)">
      <td style="padding:6px"><div style="font-weight:600">${{esc(r.name||r.id)}}</div><div class="sub" style="font-family:monospace;font-size:11px">${{esc(r.id)}} · ${{esc(r.mode||'dry_run')}}</div></td>
      <td style="padding:6px">${{fwBadge(r.status)}}</td>
      <td style="padding:6px"><b>${{esc(votes)}}</b>${{(r.ok_node_labels&&r.ok_node_labels.length)?`<div class="sub" style="font-size:11px">${{esc(r.ok_node_labels.join('、'))}}</div>`:''}}</td>
      <td style="padding:6px"><span style="color:#16a34a">✓ ${{r.success_count||0}}</span> / <span style="color:#dc2626">✗ ${{r.fail_count||0}}</span></td>
      <td style="padding:6px">${{r.required_nodes>=2?'多机门槛':'单机门槛'}}</td>
      <td style="padding:6px;white-space:nowrap">
        <button class="btn sm" data-fw-view="${{esc(r.id)}}">查看</button>
        ${{r.status!=='rejected'?`<button class="btn sm pri" data-fw-verify="${{esc(r.id)}}" title="向所选目标电脑或全网派发验证">派验证</button>`:''}}
        ${{r.status!=='active'?`<button class="btn sm" data-fw-act="promote" data-fw-rid="${{esc(r.id)}}" title="跳过自动门槛手动上架">激活</button>`:''}}
        ${{r.status==='active'||r.status==='staging'?`<button class="btn sm" data-fw-act="rollback" data-fw-rid="${{esc(r.id)}}" title="回滚后各电脑下次同步立即移除">回滚</button>`:''}}
      </td></tr>`;
  }}).join(''):'<tr><td colspan="6" style="padding:10px">暂无配方。下方签名池可一键锻造配方并派发跨机验证。</td></tr>';

  // Signatures table
  $('#fw-sigs-body').innerHTML=FW_CACHE.sigs.length?FW_CACHE.sigs.map(s=>{{
    const fp=s.fp||{{}};
    return `<tr style="border-bottom:1px solid rgba(148,163,184,.12)">
      <td style="padding:6px;font-family:monospace">${{esc(s.sig_id||s.id)}}</td>
      <td style="padding:6px">${{esc(fp.family||s.family||'')}}<div class="sub" style="font-size:11px">${{esc(FW_KIND[s.kind]||s.kind||'')}}</div></td>
      <td style="padding:6px">${{esc(s.site_pattern||'')}}</td>
      <td style="padding:6px;font-family:monospace;font-size:11px">${{esc(fp.selectorHint||s.selector_hint||'')}}</td>
      <td style="padding:6px">${{esc(String(s.node_count!=null?s.node_count:'—'))}} 台 / ${{esc(String(s.report_count||0))}} 次</td>
      <td style="padding:6px">${{fwBadge(s.status||'open')}}</td>
      <td style="padding:6px"><button class="btn sm pri" data-fw-forge="${{esc(s.sig_id||s.id)}}" title="生成候选配方并立即派发跨机验证">锻造+派验证</button></td></tr>`;
  }}).join(''):'<tr><td colspan="7" style="padding:10px">暂无卡点签名。电脑端操作遇到遮挡/点击无变化/输入未生效时会自动上报。</td></tr>';

  // Reports and events
  $('#fw-reports-body').innerHTML=FW_CACHE.reports.length?FW_CACHE.reports.map(r=>{{
    const fp=r.fp||{{}};const sym=r.symptom||{{}};
    const brief=sym.reason||sym.error||sym.probeStatus||sym.coveredBy||'—';
    return `<tr style="border-bottom:1px solid rgba(148,163,184,.1)"><td style="padding:5px">${{esc(fwTime(r.created))}}</td><td style="padding:5px">${{esc(r.node_label||r.node_id||'')}}</td><td style="padding:5px">${{esc(r.host||'')}}</td><td style="padding:5px">${{esc(fp.family||'')}}</td><td style="padding:5px;font-family:monospace">${{esc(fp.selectorHint||'')}}</td><td style="padding:5px">${{esc(FW_KIND[r.kind]||r.kind||'')}}</td><td style="padding:5px;color:#64748b">${{esc(String(brief).slice(0,60))}}</td></tr>`;
  }}).join(''):'<tr><td colspan="7" style="padding:10px">暂无上报</td></tr>';
  const evs=(sum.events||[]).slice(0,10);
  $('#fw-events').innerHTML=evs.length?evs.map(e=>`<div>· [${{esc(fwTime(e.ts))}}] ${{esc(e.text||e.type||'')}}</div>`).join(''):'<div>暂无事件记录</div>';
  if(!quiet)toast('组件飞轮数据已刷新');
}}

document.addEventListener('click',async ev=>{{
  const t=ev.target&&ev.target.closest?ev.target.closest('button,span[data-fw-rename]'):null;
  if(!t)return;
  if(S.tab!=='components')return;
  try{{
    if(t.dataset.fwRename){{
      const cur=FW_CACHE.nodes.find(n=>n.node_id===t.dataset.fwRename)||{{}};
      const lbl=prompt('给这台电脑设置备注名（方便在总控台一眼认出是哪台电脑）：',cur.label||'');
      if(lbl===null)return;
      await jpost('/api/ext/components/admin',{{action:'set_node_label',node_id:t.dataset.fwRename,label:lbl}});
      await loadComponents(true);toast('已保存电脑备注名');
    }}else if(t.dataset.fwView){{
      const d=await jget('/api/ext/components/recipes/detail?id='+encodeURIComponent(t.dataset.fwView));
      const box=$('#fw-dsl-box');box.style.display='block';
      box.textContent=JSON.stringify({{recipe_id:d.recipe&&d.recipe.id,status:d.recipe&&d.recipe.status,version:d.recipe&&d.recipe.version,sha256:d.recipe&&d.recipe.sha256,sig:d.recipe&&d.recipe.sig,ok_nodes:d.recipe&&d.recipe.ok_nodes,dsl:d.recipe&&d.recipe.dsl,votes:d.votes}},null,2);
      box.scrollIntoView({{behavior:'smooth',block:'nearest'}});
    }}else if(t.dataset.fwVerify){{
      const targetNode=$('#fw-target-node').value||'';
      const mode=$('#fw-probe-mode').value||'dry_run';
      let minNodes=Number($('#fw-req-nodes').value)||2;
      if(targetNode&&minNodes>1&&!confirm('已指定单台目标电脑，是否同时把本次任务的最低通过台数设为 1 台？（点「取消」保持需多台电脑共同通过）'))minNodes=1;
      if(targetNode)minNodes=1;
      t.disabled=true;
      const r=await jpost('/api/ext/components/admin',{{action:'dispatch_probe',kind:'verify_recipe',recipe_id:t.dataset.fwVerify,mode,target_node:targetNode,min_nodes:minNodes}});
      t.disabled=false;
      toast(r.ok?'验证任务已派发（目标电脑下次同步时自动执行）':('派发失败：'+(r.error||'')));
      await loadComponents(true);
    }}else if(t.dataset.fwAct){{
      const r=await jpost('/api/ext/components/admin',{{action:t.dataset.fwAct,recipe_id:t.dataset.fwRid}});
      toast(r.ok?'操作成功：'+r.status:'操作失败：'+(r.error||''));
      await loadComponents(true);
    }}else if(t.dataset.fwForge){{
      const targetNode=$('#fw-target-node').value||'';
      const mode=$('#fw-probe-mode').value||'dry_run';
      t.disabled=true;
      const r=await jpost('/api/ext/components/admin',{{action:'forge_recipe',sig_id:t.dataset.fwForge,mode,required_nodes:Number($('#fw-req-nodes').value)||2}});
      if(r.ok){{
        await jpost('/api/ext/components/admin',{{action:'dispatch_probe',kind:'verify_recipe',recipe_id:r.recipe_id,mode,target_node:targetNode,min_nodes:targetNode?1:(Number($('#fw-req-nodes').value)||2)}});
      }}
      t.disabled=false;
      toast(r.ok?'已锻造候选配方 '+(r.recipe_id||'')+' 并派发验证':'锻造失败：'+(r.error||''));
      await loadComponents(true);
    }}
  }}catch(e){{toast('飞轮操作失败：'+e.message);}}
}});

if($('#fw-btn-refresh'))$('#fw-btn-refresh').addEventListener('click',()=>loadComponents(false));
if($('#fw-btn-discover'))$('#fw-btn-discover').addEventListener('click',async()=>{{
  const targetNode=$('#fw-target-node').value||'';
  const spSel=$('#fw-discover-sp').value||'';
  if(!targetNode){{toast('请先在「目标电脑」下拉框中选择要派发挖掘任务的那台电脑');return;}}
  const nodeObj=FW_CACHE.nodes.find(n=>n.node_id===targetNode)||{{}};
  const sp=spSel||(nodeObj.hosts&&nodeObj.hosts[0])||'';
  if(!sp){{toast('未获取到该电脑当前打开的站点，请在「挖掘范围」里手动选一个站点域名');return;}}
  const r=await jpost('/api/ext/components/admin',{{action:'dispatch_probe',kind:'discover_components',site_pattern:sp,target_node:targetNode,min_nodes:1,mode:'dry_run'}});
  toast(r.ok?'挖掘任务已派发给目标电脑（下次同步自动执行，纯只读扫描）':('派发失败：'+(r.error||'')));
  await loadComponents(true);
}});
setInterval(()=>{{if(typeof S!=='undefined'&&S.tab==='components'){{loadComponents(true).catch(()=>{{}});}}}},10000);

</script>{_sg_hub_js}</body></html>"""
