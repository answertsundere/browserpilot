# -*- coding: utf-8 -*-
"""自进化系统 · 蒸馏（0.15.0）：读 logs/ops-copilot-trace/trace-YYYY-MM-DD.jsonl → insights-<range>.md + patterns.json + fixtures-index.json

用法（91 开发机或 .12 服务器，纯标准库）：
  python evolve/distill.py                       # 蒸馏今天
  python evolve/distill.py --days 7              # 最近 7 天
  python evolve/distill.py --day 2026-12-19      # 指定一天
  python evolve/distill.py --trace-dir logs/trace --out-dir evolve
  python evolve/distill.py --set-main example.com=.iframe-wrap .container   # 人工确认后写入该站 main 选择器
  python evolve/distill.py --set-main www.baidu.com                              # 0.16.0 不带 css：直接采用轨迹里记录的第一个候选（insights 里列出的 main_candidates）
  python evolve/distill.py --set-tip example.com="先关掉新手引导弹层再点"     # 人工补一条本站经验

产物（--out-dir，默认 <项目根>/evolve）：
  insights-<day>.md / insights-<first>..<last>.md   给人看的日报：轮次/步骤/失败/按工具/按站/top 错误/建议
  patterns.json                                     给 ext_api 读：{host_tips, main_selector, proposals, generated_at, source_days, trace_dir}
  fixtures-index.json                               fixtures/ 下失败页面夹具清单（tests/evolve_replay.py 消费）

隐私：JSONL 由 ext_api 写入前已 redact（手机号/证件/卡号/邮箱/凭据）；蒸馏产物只含计数与站名，不含页面正文。
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT_TRACE = os.path.join(ROOT, "logs", "ops-copilot-trace")
DEFAULT_OUT = HERE

# 与 server/ext_api.py host_tips() 保持一致（在线 /api/ext/trace/insights 用同一阈值）
# 0.16.0：规则扩充（blocked / write_fail / option_fail / timeout）+ 阈值分档（n<10 看绝对次数，否则看比例）
TIP_RULES = [
    ("covered", 2, 0.15, "该站常有弹层遮挡目标（%d/%d 次）：点击前先找「关闭/取消/×」按钮点掉，或先 browser_wait 1~2s 再 snapshot"),
    ("not_found", 2, 0.15, "该站序号常失效（%d/%d 次）：操作前重新 browser_snapshot 取最新 index，或改用 text/near 定位"),
    ("unchanged", 2, 0.20, "该站点击后常无变化（%d/%d 次）：可能需要 hover/drag 或等待接口，点后 wait 1~2s 再 snapshot 确认"),
    ("blocked", 2, 0.10, "该站常触发敏感拦截（%d/%d 次）：支付/验证码/密码由运营手动完成，AI 只做读取与导航"),
    ("write_fail", 2, 0.10, "该站输入常未生效（value_ok/text_ok false %d/%d 次）：改用 selector 定位、clear=false 逐字输入，或点后再读一次值确认"),
    ("option_fail", 2, 0.10, "该站下拉/容器常找不到目标（%d/%d 次）：先 browser_snapshot 看选项文案，option 用完整文案，容器用更稳定的 class 选择器"),
    ("timeout", 2, 0.10, "该站等待常超时（%d/%d 次）：wait 的 ms 给到 3000~5000，或改用 url_contains/selector 等待"),
]


def _flags(r):
    """0.16.0 与 ext_api._step_flags 同口径：从步骤记录里识别 blocked / write_fail / option_fail / timeout。"""
    err = str(r.get("error") or "")
    out = r.get("outcome")
    return {
        "blocked": bool(r.get("blocked")) or out == "blocked" or "blocked" in err,
        "write_fail": (r.get("value_ok") is False) or (r.get("text_ok") is False),
        "option_fail": err.startswith(("option_not_found", "container_not_found", "not_found_from", "not_found_to")),
        "timeout": out == "timeout" or err.startswith("timeout") or err.startswith("等待"),
    }


def host_tips(by_host, by_toolhost=None):
    out = {}
    for h, b in by_host.items():
        if not h or b.get("steps", 0) < 3:
            continue
        n = max(1, b["steps"])
        t = []
        for key, lo, ratio, tpl in TIP_RULES:
            c = b.get(key, 0)
            if c >= lo and (n < 10 or c / n >= ratio):
                t.append(tpl % (c, n))
        if b.get("healed", 0) >= 2:
            t.append("该站序号绑定易漂移（healed %d 次）：优先用 text/near 定位" % b["healed"])
        if b.get("fail", 0) / n >= 0.4:
            t.append("该站历史失败率高（%d/%d）：先 browser_vision 看编号再操作，失败就把页面标题告诉运营" % (b["fail"], n))
        if by_toolhost:
            for key, tb in by_toolhost.items():
                hh, _, tool = key.partition("|")
                if hh == h and tb.get("fail", 0) >= 2 and tb["fail"] / max(1, tb["steps"]) >= 0.5:
                    t.append("%s 在该站失败 %d/%d 次（%s）：换 text/selector 定位或先 browser_snapshot 再操作" % (tool, tb["fail"], tb["steps"], (tb.get("err") or "见轨迹")[:60]))
        if t:
            out[h] = t[:8]
    return out


def load_days(trace_dir, days=None, day=None):
    """返回 {day: [rows]}。days=N 取最近 N 天（含今天）；day=指定一天。"""
    files = sorted(glob.glob(os.path.join(trace_dir, "trace-*.jsonl")))
    if day:
        files = [f for f in files if os.path.basename(f) == "trace-%s.jsonl" % day]
    elif days:
        files = files[-int(days):]
    out = {}
    for fp in files:
        rows = []
        with open(fp, encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    rows.append(json.loads(ln))
                except Exception:
                    pass
        out[os.path.basename(fp)[6:-6]] = rows
    return out


def analyze(rows):
    turns = [r for r in rows if r.get("type") == "turn"]
    steps = [r for r in rows if r.get("type") == "step"]
    by_tool, by_out, by_host, errs, by_hour = defaultdict(lambda: {"steps": 0, "ok": 0, "fail": 0}), defaultdict(int), defaultdict(lambda: defaultdict(int)), defaultdict(int), defaultdict(int)
    body_hosts = defaultdict(lambda: {"snaps": 0, "body": 0, "items": 0, "cands": defaultdict(int)})
    by_toolhost = defaultdict(lambda: {"steps": 0, "fail": 0, "err": ""})
    for r in steps:
        t = str(r.get("tool") or "")
        b = by_tool[t]
        b["steps"] += 1
        b["ok" if r.get("ok") else "fail"] += 1
        by_out[str(r.get("outcome") or "")] += 1
        h = str(r.get("host") or "")
        hb = by_host[h]
        hb["steps"] += 1
        hb["ms"] += int(r.get("ms") or 0)
        is_non_fail = bool(r.get("blocked")) or bool(r.get("needs_human")) or str(r.get("outcome") or "") in ("blocked", "needs_human")
        if r.get("needs_human") or str(r.get("outcome") or "") == "needs_human":
            hb["needs_human"] += 1
        if not r.get("ok") and not is_non_fail:
            hb["fail"] += 1
            k = re.sub(r"\d+", "N", str(r.get("error") or r.get("head") or ""))[:80]
            if k:
                errs[k] += 1
        for k in ("covered", "healed", "not_found"):
            if r.get(k) or k in str(r.get("outcome") or ""):
                hb[k] += 1
        if "unchanged" in str(r.get("outcome") or "") or (isinstance(r.get("verify"), dict) and r["verify"].get("changed") is False):
            hb["unchanged"] += 1
        for k, v in _flags(r).items():   # 0.16.0
            if v:
                hb[k] += 1
        th = by_toolhost["%s|%s" % (h, t)]
        th["steps"] += 1
        if not r.get("ok") and not is_non_fail:
            th["fail"] += 1
            th["err"] = th["err"] or str(r.get("error") or "")[:80]
        if t == "browser_snapshot":
            body_hosts[h]["snaps"] += 1
            body_hosts[h]["body"] += 1 if r.get("text_source") == "body" else 0
            body_hosts[h]["items"] += int(r.get("items") or 0)
            for c in (r.get("main_candidates") or []):   # 0.16.0 候选主内容选择器（text_source=body 时 ext_api 记录）
                try:
                    body_hosts[h]["cands"]["%s|%s" % (c.get("sel"), c.get("tag"))] += int(c.get("score") or 0)
                except Exception:
                    pass
        try:
            by_hour[str(r.get("ts") or "")[11:13]] += 1
        except Exception:
            pass
    bh = {}
    for h, v in body_hosts.items():
        cands = sorted(v["cands"].items(), key=lambda kv: -kv[1])[:3]
        bh[h] = {"snaps": v["snaps"], "body": v["body"], "items": v["items"], "candidates": [{"sel": c[0].split("|")[0], "tag": c[0].split("|")[1] if "|" in c[0] else "", "score": c[1]} for c in cands]}
    return {"turns": turns, "steps": steps, "by_tool": dict(by_tool), "by_outcome": dict(by_out), "by_host": {k: dict(v) for k, v in by_host.items()},
            "top_errors": sorted(errs.items(), key=lambda kv: -kv[1])[:10], "by_hour": dict(by_hour), "body_hosts": bh,
            "by_toolhost": {k: dict(v) for k, v in by_toolhost.items()}}


def proposals(a, host_tip_map):
    out = []
    for h, b in sorted(a["by_host"].items(), key=lambda kv: -kv[1].get("fail", 0)):
        if not h or b.get("fail", 0) < 2:
            continue
        out.append("站点 %s 失败 %d/%d 步，建议在 tests/web_corpus.py 增加该站结构夹具并跑 corpus_score；本站经验已提炼 %d 条" % (h, b["fail"], b["steps"], len(host_tip_map.get(h, []))))
        if len(out) >= 5:
            break
    for e, c in a["top_errors"][:3]:
        out.append("高频错误「%s」×%d：若是 covered/not_found，检查 rankEls 与弹层处理；若是 timeout，检查 settle 预算；若是 value_ok=false，检查输入框是否受控组件" % (e, c))
    for key, tb in sorted(a.get("by_toolhost", {}).items(), key=lambda kv: -kv[1].get("fail", 0))[:3]:
        if tb.get("fail", 0) >= 2:
            h, _, tool = key.partition("|")
            out.append("站×工具 %s / %s 失败 %d/%d（%s）：考虑给该站加专用夹具，或在提示里要求先 snapshot 再操作" % (h or "(无)", tool, tb["fail"], tb["steps"], (tb.get("err") or "")[:60]))
    for h, b in a["body_hosts"].items():
        if h and b["snaps"] >= 3 and b["body"] == b["snaps"]:
            cands = b.get("candidates") or []
            cs = "；".join("`%s`（%s，分 %d）" % (c["sel"], c.get("tag") or "?", c.get("score") or 0) for c in cands) or "（轨迹里还没有候选，先跑一次 browser_snapshot）"
            out.append("站点 %s 正文来源一直为 body（%d 次快照）：候选主容器 %s → 执行 distill --set-main %s 直接采用第一个候选，或 --set-main %s=<css> 指定" % (h, b["snaps"], cs, h, h))
    return out


def render_md(days, a, host_tip_map, props):
    L = ["# 运营助手 · 自进化日报（%s）" % ("..".join([days[0], days[-1]]) if len(days) > 1 else days[0]), ""]
    L.append("- 轨迹天数 %d，轮次 **%d**，步骤 **%d**，失败步骤 **%d**，被拒 %d，主动停止 %d，平均每轮 %.2f 步" % (
        len(days), len(a["turns"]), len(a["steps"]), sum(1 for r in a["steps"] if not r.get("ok")), sum(1 for r in a["turns"] if r.get("denied")),
        sum(1 for r in a["turns"] if r.get("stopped")), (len(a["steps"]) / len(a["turns"])) if a["turns"] else 0))
    L += ["", "## 按工具", "", "| 工具 | 步骤 | 成功 | 失败 |", "|---|---|---|---|"]
    for t, b in sorted(a["by_tool"].items(), key=lambda kv: -kv[1]["steps"]):
        L.append("| %s | %d | %d | %d |" % (t, b["steps"], b["ok"], b["fail"]))
    L += ["", "## 按结果", "", "| outcome | 次数 |", "|---|---|"]
    for o, c in sorted(a["by_outcome"].items(), key=lambda kv: -kv[1]):
        L.append("| %s | %d |" % (o or "(空)", c))
    L += ["", "## 按站点", "", "| host | 步骤 | 失败 | covered | healed | not_found | unchanged | blocked | write_fail | option_fail | timeout | 平均 ms | 经验 |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for h, b in sorted(a["by_host"].items(), key=lambda kv: -kv[1].get("steps", 0)):
        L.append("| %s | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d |" % (h or "(无)", b.get("steps", 0), b.get("fail", 0), b.get("covered", 0), b.get("healed", 0), b.get("not_found", 0), b.get("unchanged", 0),
                                                                 b.get("blocked", 0), b.get("write_fail", 0), b.get("option_fail", 0), b.get("timeout", 0),
                                                                 b.get("ms", 0) // max(1, b.get("steps", 0)), len(host_tip_map.get(h, []))))
    th = sorted(a.get("by_toolhost", {}).items(), key=lambda kv: -kv[1].get("fail", 0))
    th = [(k, v) for k, v in th if v.get("fail", 0) >= 1][:8]
    if th:
        L += ["", "## 站×工具失败（0.16.0）", "", "| host | tool | 失败/步骤 | 最近错误 |", "|---|---|---|---|"]
        for k, v in th:
            h, _, tool = k.partition("|")
            L.append("| %s | %s | %d/%d | %s |" % (h or "(无)", tool, v["fail"], v["steps"], (v.get("err") or "").replace("|", "/")[:60]))
    bh = [(h, v) for h, v in a.get("body_hosts", {}).items() if h and v.get("candidates")]
    if bh:
        L += ["", "## 正文候选主容器（text_source=body 时记录；确认后 distill --set-main HOST）", ""]
        for h, v in bh:
            L.append("- **%s**：%s" % (h, "；".join("`%s`（%s，分 %d）" % (c["sel"], c.get("tag") or "?", c.get("score") or 0) for c in v["candidates"])))
    if a["top_errors"]:
        L += ["", "## 高频错误（数字已归一）", ""] + ["- `%s` ×%d" % (e, c) for e, c in a["top_errors"]]
    if host_tip_map:
        L += ["", "## 本站经验（已写入 patterns.json，ext_api 自动注入提示）", ""]
        for h, ts in host_tip_map.items():
            L.append("- **%s**" % h)
            L += ["  - %s" % t for t in ts]
    if props:
        L += ["", "## 改进建议（给开发者）", ""] + ["- %s" % p for p in props]
    L += ["", "## 按小时分布", "", "| 小时 | 步骤 |", "|---|---|"] + ["| %s | %d |" % (h, c) for h, c in sorted(a["by_hour"].items())]
    return "\n".join(L) + "\n"


def fixtures_index(trace_dir):
    out = []
    shots = glob.glob(os.path.join(trace_dir, "fixtures", "shots", "*.jpg"))
    for fp in sorted(glob.glob(os.path.join(trace_dir, "fixtures", "*.html"))):
        base = os.path.basename(fp)[:-5]
        parts = base.split("-", 2)
        rest = parts[2] if len(parts) > 2 else ""
        host, _, tool = rest.rpartition("-")
        step_fp = fp[:-5] + ".step.json"
        step = None
        if os.path.exists(step_fp):   # 0.16.0：同目录 .step.json 记录原失败动作，evolve_replay 据此真回放
            try:
                with open(step_fp, encoding="utf-8") as fh:
                    step = json.load(fh)
            except Exception:
                step = None
        out.append({"file": "fixtures/" + os.path.basename(fp), "ts": parts[0] if parts else "", "host": host.replace("_", "."),
                    "tool": tool, "bytes": os.path.getsize(fp), "step": step})
    return out, len(shots)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace-dir", default=DEFAULT_TRACE)
    ap.add_argument("--out-dir", default=DEFAULT_OUT)
    ap.add_argument("--day")
    ap.add_argument("--days", type=int, default=0)
    ap.add_argument("--set-main", action="append", default=[], help="HOST=CSS 人工确认后写入 main_selector")
    ap.add_argument("--set-tip", action="append", default=[], help="HOST=提示 人工追加一条本站经验")
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    pat_path = os.path.join(a.out_dir, "patterns.json")
    patterns = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "source_days": [], "trace_dir": a.trace_dir,
                "host_tips": {}, "main_selector": {}, "proposals": []}
    if os.path.exists(pat_path):
        try:
            with open(pat_path, encoding="utf-8") as fh:
                patterns.update({k: v for k, v in json.load(fh).items() if k in ("host_tips", "main_selector")})
        except Exception:
            pass
    by_day = load_days(a.trace_dir, a.days, a.day)
    if not by_day:
        print("no trace files in", a.trace_dir)
    all_rows, days = [], sorted(by_day)
    tip_map_all = {}
    for d in days:
        rows = by_day[d]
        all_rows += rows
        an = analyze(rows)
        tips = host_tips({k: v for k, v in an["by_host"].items() if k})
        tip_map_all.update(tips)
        md = render_md([d], an, tips, proposals(an, tips))
        with open(os.path.join(a.out_dir, "insights-%s.md" % d), "w", encoding="utf-8") as fh:
            fh.write(md)
        print("insights-%s.md turns=%d steps=%d fail=%d hosts=%d tips=%d" % (d, len(an["turns"]), len(an["steps"]), sum(1 for r in an["steps"] if not r.get("ok")), len(an["by_host"]), len(tips)))
    if days:
        an_all = analyze(all_rows)
        props = proposals(an_all, tip_map_all)
        name = "insights-%s.md" % days[0] if len(days) == 1 else "insights-%s..%s.md" % (days[0], days[-1])
        with open(os.path.join(a.out_dir, name), "w", encoding="utf-8") as fh:
            fh.write(render_md(days, an_all, tip_map_all, props))
        patterns.update({"source_days": days, "host_tips": dict(patterns.get("host_tips") or {}, **tip_map_all), "proposals": props})
    for kv in a.set_main:
        h, _, css = kv.partition("=")
        h = h.strip()
        if not h:
            continue
        if not css.strip() and days:   # 0.16.0 不带 css：采用轨迹里该站得分最高的候选
            cands = ((an_all.get("body_hosts") or {}).get(h) or {}).get("candidates") or []
            if cands:
                css = cands[0]["sel"]
                print("set-main %s: 采用候选 %s（%s，分 %d）" % (h, css, cands[0].get("tag"), cands[0].get("score") or 0))
        if css.strip():
            patterns.setdefault("main_selector", {})[h] = css.strip()
    for kv in a.set_tip:
        h, _, tip = kv.partition("=")
        if h and tip:
            patterns.setdefault("host_tips", {}).setdefault(h.strip(), [])
            if tip.strip() not in patterns["host_tips"][h.strip()]:
                patterns["host_tips"][h.strip()].append(tip.strip())
    with open(pat_path, "w", encoding="utf-8") as fh:
        json.dump(patterns, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    fx, nshots = fixtures_index(a.trace_dir)
    with open(os.path.join(a.out_dir, "fixtures-index.json"), "w", encoding="utf-8") as fh:
        json.dump({"trace_dir": a.trace_dir, "count": len(fx), "shots": nshots, "fixtures": fx}, fh, ensure_ascii=False, indent=2)
    print("patterns.json host_tips=%d main_selector=%d proposals=%d; fixtures-index.json count=%d (with step %d) shots=%d -> %s" % (
        len(patterns["host_tips"]), len(patterns["main_selector"]), len(patterns.get("proposals") or []), len(fx), sum(1 for x in fx if x.get("step")), nshots, a.out_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
