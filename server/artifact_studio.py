# -*- coding: utf-8 -*-
"""Artifacts Studio: generate straight-line SVG/HTML charts, Excel workbooks, executive HTML reports, and custom HTML pages."""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import html
import io
import json
import math
import os
import re
import secrets
import zipfile
from typing import Any

PALETTE = ["#2563eb", "#94a3b8", "#c96442", "#0f766e", "#d97706", "#7c3aed", "#dc2626", "#0284c7"]
_ID_RE = re.compile(r"^[a-f0-9]{16}$")


def _safe_id() -> str:
    return secrets.token_hex(8)


def _clean_name(title: str, fallback: str = "artifact") -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(title or "").strip()).strip(" .")
    return (s[:48] or fallback)


def _to_num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return None if math.isnan(v) or math.isinf(v) else float(v)
    s = str(v).strip().replace(",", "").replace("¥", "").replace("$", "").replace("%", "")
    if not s:
        return None
    try:
        n = float(s)
        return None if math.isnan(n) or math.isinf(n) else n
    except Exception:
        return None


def _fmt_num(n: float, unit: str = "") -> str:
    if abs(n) >= 10000:
        out = f"{n:,.0f}"
    elif abs(n) == int(abs(n)):
        out = f"{int(n):,}"
    else:
        out = f"{n:,.2f}".rstrip("0").rstrip(".")
    return f"{out}{unit}"


def _prune_dir(store_dir: str, keep: int = 200) -> None:
    try:
        items = []
        for fn in os.listdir(store_dir):
            if fn.endswith(".meta.json"):
                fp = os.path.join(store_dir, fn)
                items.append((os.path.getmtime(fp), fn[:-10]))
        if len(items) <= keep:
            return
        items.sort()
        for _, aid in items[:-keep]:
            for ext in (".meta.json", ".html", ".svg", ".xlsx", ".csv"):
                p = os.path.join(store_dir, aid + ext)
                if os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
    except Exception:
        pass


def _nice_bounds(vals: list[float]) -> tuple[float, float, float]:
    if not vals:
        return 0.0, 100.0, 25.0
    lo, hi = min(vals), max(vals)
    if lo > 0:
        lo = 0.0
    if lo == hi:
        hi = lo + (10.0 if lo == 0 else abs(lo) * 0.2)
    span = hi - lo
    raw_step = span / 4.0
    mag = 10 ** math.floor(math.log10(max(raw_step, 1e-9)))
    norm = raw_step / mag
    step = mag * (1 if norm <= 1 else 2 if norm <= 2 else 5 if norm <= 5 else 10)
    n_lo = math.floor(lo / step) * step
    n_hi = math.ceil(hi / step) * step
    if n_hi <= n_lo:
        n_hi = n_lo + step
    return n_lo, n_hi, step


def render_svg_chart(
    chart_type: str,
    title: str,
    labels: list[str],
    series: list[dict[str, Any]],
    unit: str = "",
    subtitle: str = "",
    width: int = 760,
    height: int = 410,
    show_values: bool = True,
    show_peak: bool = True,
    peak_label: str = "",
    footer: str = "",
) -> str:
    """Render a crisp pure-SVG chart with annotated values, peak callout, and straight line segments (no splines)."""
    ctype = str(chart_type or "line").strip().lower()
    if ctype not in ("line", "bar", "area", "pie", "donut"):
        ctype = "line"
    esc = html.escape
    clean_labels = [str(x) for x in (labels or [])]
    norm_series = []
    for i, s in enumerate(series or []):
        if not isinstance(s, dict):
            continue
        vals = [_to_num(v) for v in (s.get("values") or [])]
        if not vals:
            continue
        norm_series.append({
            "name": str(s.get("name") or f"Series {i + 1}"),
            "values": vals,
            "color": str(s.get("color") or PALETTE[i % len(PALETTE)]),
            "dashed": bool(s.get("dashed")),
        })
    if not norm_series:
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}"><rect width="{width}" height="{height}" fill="#faf9f5"/><text x="{width/2}" y="{height/2}" text-anchor="middle" fill="#6b675f" font-family="system-ui,sans-serif" font-size="14">No numeric data</text></svg>'

    n_pts = max(len(clean_labels), max(len(s["values"]) for s in norm_series))
    while len(clean_labels) < n_pts:
        clean_labels.append(str(len(clean_labels) + 1))

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="{esc(title)}">',
        '<rect width="100%" height="100%" rx="14" fill="#ffffff" stroke="#e5e7eb"/>',
        f'<text x="32" y="38" font-family="system-ui,-apple-system,PingFang SC,Microsoft YaHei,sans-serif" font-size="18" font-weight="700" fill="#0f172a">{esc(title)}</text>',
    ]
    if subtitle:
        parts.append(f'<text x="32" y="59" font-family="system-ui,-apple-system,PingFang SC,Microsoft YaHei,sans-serif" font-size="12" fill="#64748b">{esc(subtitle)}</text>')

    top_pad = 92 if subtitle else 76
    if ctype in ("pie", "donut"):
        cx, cy, r = 210, top_pad + (height - top_pad - 24) / 2, min(115, (height - top_pad - 50) / 2)
        s0 = norm_series[0]
        total = sum(max(0.0, v or 0.0) for v in s0["values"]) or 1.0
        angle = -math.pi / 2
        for idx, val in enumerate(s0["values"]):
            fv = max(0.0, val or 0.0)
            frac = fv / total
            ang2 = angle + frac * 2 * math.pi
            x1, y1 = cx + r * math.cos(angle), cy + r * math.sin(angle)
            x2, y2 = cx + r * math.cos(ang2), cy + r * math.sin(ang2)
            large = 1 if frac > 0.5 else 0
            col = PALETTE[idx % len(PALETTE)]
            if frac >= 0.9999:
                parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{col}"/>')
            elif frac > 0:
                parts.append(f'<path d="M {cx:.1f} {cy:.1f} L {x1:.1f} {y1:.1f} A {r:.1f} {r:.1f} 0 {large} 1 {x2:.1f} {y2:.1f} Z" fill="{col}" stroke="#fff" stroke-width="1.5"/>')
            ly = top_pad + 26 + idx * 24
            if ly < height - 18:
                lbl = clean_labels[idx] if idx < len(clean_labels) else f"Item {idx+1}"
                parts.append(f'<rect x="380" y="{ly - 10}" width="12" height="12" rx="3" fill="{col}"/>')
                parts.append(f'<text x="400" y="{ly}" font-family="system-ui,sans-serif" font-size="12" fill="#1f1e1c">{esc(lbl[:24])}</text>')
                parts.append(f'<text x="{width - 32}" y="{ly}" text-anchor="end" font-family="system-ui,sans-serif" font-size="12" fill="#57534e">{esc(_fmt_num(fv, unit))} ({frac*100:.1f}%)</text>')
            angle = ang2
        if ctype == "donut":
            parts.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r*0.56:.1f}" fill="#ffffff"/>')
            parts.append(f'<text x="{cx:.1f}" y="{cy+4:.1f}" text-anchor="middle" font-family="system-ui,sans-serif" font-size="14" font-weight="600" fill="#1f1e1c">{esc(_fmt_num(total, unit))}</text>')
        parts.append("</svg>")
        return "\n".join(parts)

    pad_l, pad_r, pad_b = 64, 34, 64
    plot_w = width - pad_l - pad_r
    plot_h = height - top_pad - pad_b
    all_vals = [v for s in norm_series for v in s["values"] if v is not None]
    y_min, y_max, y_step = _nice_bounds(all_vals)
    y_span = (y_max - y_min) or 1.0
    if all_vals and max(all_vals) > y_max - 0.14 * y_span:
        y_max += y_step
        y_span = (y_max - y_min) or 1.0

    def _est_text_w(txt: str, font_px: float = 11.5) -> float:
        return sum((font_px * 1.02) if ord(ch) > 127 else (font_px * 0.58) for ch in str(txt or ""))

    if unit:
        parts.append(f'<text x="{pad_l - 8}" y="{top_pad - 14}" text-anchor="end" font-family="system-ui,-apple-system,PingFang SC,sans-serif" font-size="11" fill="#64748b">{esc(unit)}</text>')

    # Horizontal gridlines & Y ticks
    y_val = y_min
    ticks = 0
    while y_val <= y_max + y_step * 0.01 and ticks < 9:
        py = top_pad + plot_h - ((y_val - y_min) / y_span) * plot_h
        parts.append(f'<line x1="{pad_l}" y1="{py:.1f}" x2="{width - pad_r}" y2="{py:.1f}" stroke="#eef2f6" stroke-width="1"/>')
        parts.append(f'<text x="{pad_l - 10}" y="{py + 4:.1f}" text-anchor="end" font-family="system-ui,-apple-system,sans-serif" font-size="11" fill="#64748b">{esc(_fmt_num(y_val))}</text>')
        y_val += y_step
        ticks += 1

    base_y = top_pad + plot_h - ((0.0 - y_min) / y_span) * plot_h
    base_y = max(top_pad, min(top_pad + plot_h, base_y))
    parts.append(f'<line x1="{pad_l}" y1="{top_pad + plot_h:.1f}" x2="{width - pad_r}" y2="{top_pad + plot_h:.1f}" stroke="#94a3b8" stroke-width="1.2"/>')

    # X tick stride
    stride = max(1, math.ceil(n_pts / 12))
    if ctype == "bar":
        slot_w = plot_w / max(n_pts, 1)
        group_w = slot_w * 0.72
        bar_w = max(4.0, group_w / max(len(norm_series), 1) - 2.0)
        for i, lbl in enumerate(clean_labels):
            cx = pad_l + (i + 0.5) * slot_w
            if i % stride == 0 or i == n_pts - 1:
                parts.append(f'<text x="{cx:.1f}" y="{top_pad + plot_h + 18}" text-anchor="middle" font-family="system-ui,-apple-system,PingFang SC,sans-serif" font-size="11" fill="#475569">{esc(lbl[:12])}</text>')
        for si, s in enumerate(norm_series):
            for i, v in enumerate(s["values"]):
                if v is None:
                    continue
                gx = pad_l + i * slot_w + (slot_w - group_w) / 2.0 + si * (bar_w + 2.0)
                py = top_pad + plot_h - ((v - y_min) / y_span) * plot_h
                rh = abs(base_y - py)
                ry = min(py, base_y)
                parts.append(f'<rect x="{gx:.1f}" y="{ry:.1f}" width="{bar_w:.1f}" height="{max(1.0, rh):.1f}" rx="3" fill="{esc(s["color"])}"><title>{esc(clean_labels[i])} · {esc(s["name"])}: {esc(_fmt_num(v, unit))}</title></rect>')
                if show_values and n_pts <= 20 and len(norm_series) <= 3:
                    ly = ry - 6 if v >= 0 else ry + rh + 13
                    parts.append(f'<text x="{gx + bar_w/2:.1f}" y="{ly:.1f}" text-anchor="middle" font-family="system-ui,-apple-system,sans-serif" font-size="11" font-weight="700" fill="{esc(s["color"])}" paint-order="stroke" stroke="#ffffff" stroke-width="3" stroke-linejoin="round">{esc(_fmt_num(v))}</text>')
    else:
        grad_id = f"ag_{secrets.token_hex(4)}"
        if any(not s["dashed"] for s in norm_series):
            c0 = norm_series[0]["color"]
            parts.append(
                f'<defs><linearGradient id="{grad_id}" x1="0" y1="0" x2="0" y2="1">'
                f'<stop offset="0%" stop-color="{esc(c0)}" stop-opacity="0.16"/>'
                f'<stop offset="100%" stop-color="{esc(c0)}" stop-opacity="0.01"/>'
                f'</linearGradient></defs>'
            )
        step_x = plot_w / max(n_pts - 1, 1) if n_pts > 1 else 0.0
        for i, lbl in enumerate(clean_labels):
            px = pad_l + (i * step_x if n_pts > 1 else plot_w / 2.0)
            if i % stride == 0 or i == n_pts - 1:
                parts.append(f'<text x="{px:.1f}" y="{top_pad + plot_h + 18}" text-anchor="middle" font-family="system-ui,-apple-system,PingFang SC,sans-serif" font-size="11" fill="#475569">{esc(lbl[:12])}</text>')

        series_pts: list[tuple[int, dict[str, Any], list[tuple[int, float, float, float]]]] = []
        for si, s in enumerate(norm_series):
            pts = []
            for i, v in enumerate(s["values"]):
                if v is None:
                    continue
                px = pad_l + (i * step_x if n_pts > 1 else plot_w / 2.0)
                py = top_pad + plot_h - ((v - y_min) / y_span) * plot_h
                pts.append((i, px, py, v))
            if not pts:
                continue
            series_pts.append((si, s, pts))

        # 1) Soft straight-edge area fills first (behind polylines)
        for si, s, pts in series_pts:
            if len(pts) < 2:
                continue
            if (si == 0 and not s["dashed"]) or ctype == "area":
                poly = [f"{pts[0][1]:.1f},{base_y:.1f}"] + [f"{x:.1f},{y:.1f}" for _, x, y, _ in pts] + [f"{pts[-1][1]:.1f},{base_y:.1f}"]
                if si == 0 and not s["dashed"]:
                    parts.append(f'<polygon points="{" ".join(poly)}" fill="url(#{grad_id})"/>')
                else:
                    parts.append(f'<polygon points="{" ".join(poly)}" fill="{esc(s["color"])}" fill-opacity="0.12"/>')

        # 2) Strictly straight line segments via <polyline> (draw secondary first so primary stays crisp on top)
        for si, s, pts in reversed(series_pts):
            pline = " ".join(f"{x:.1f},{y:.1f}" for _, x, y, _ in pts)
            sw = "2.6" if si == 0 else "1.9"
            dash = ' stroke-dasharray="5,4"' if s["dashed"] else ""
            parts.append(f'<polyline fill="none" stroke="{esc(s["color"])}" stroke-width="{sw}" stroke-linejoin="round" stroke-linecap="round"{dash} points="{pline}"/>')

        # 3) Dots + collision-free bold value annotations
        placed_by_x: dict[int, list[float]] = {}
        label_stride = 1 if n_pts <= 24 else max(2, math.ceil(n_pts / 18))
        for si, s, pts in series_pts:
            vals_only = [v for _, _, _, v in pts]
            vmax, vmin = max(vals_only), min(vals_only)
            max_i = next(i for i, _, _, v in pts if v == vmax)
            min_i = next(i for i, _, _, v in pts if v == vmin)
            fsize = "12" if (si == 0 and n_pts <= 16) else "10.5"
            fweight = "700" if si == 0 else "600"
            for i, x, y, v in pts:
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{"4.0" if si == 0 else "3.3"}" fill="{esc(s["color"])}" stroke="#ffffff" stroke-width="2"><title>{esc(clean_labels[i])} · {esc(s["name"])}: {esc(_fmt_num(v, unit))}</title></circle>')
                should_lbl = show_values and (n_pts <= 24 or i % label_stride == 0 or i in (0, n_pts - 1, max_i, min_i))
                if not should_lbl:
                    continue
                if si == 0:
                    ly = y - 10
                else:
                    ly = y + 16 if (y + 18 <= top_pad + plot_h) else y - 10
                ly = max(top_pad + 10.0, min(top_pad + plot_h - 4.0, ly))
                used = placed_by_x.setdefault(i, [])
                if any(abs(ly - uy) < 13.0 for uy in used):
                    alt_ly = max(top_pad + 10.0, min(top_pad + plot_h - 4.0, (y + 16) if ly < y else (y - 11)))
                    if not any(abs(alt_ly - uy) < 13.0 for uy in used):
                        ly = alt_ly
                    else:
                        ly = max(top_pad + 10.0, min(used) - 14.0)
                used.append(ly)
                parts.append(
                    f'<text x="{x:.1f}" y="{ly:.1f}" text-anchor="middle" font-family="system-ui,-apple-system,PingFang SC,sans-serif" '
                    f'font-size="{fsize}" font-weight="{fweight}" fill="{esc(s["color"])}" '
                    f'paint-order="stroke" stroke="#ffffff" stroke-width="3.5" stroke-linejoin="round">{esc(_fmt_num(v))}</text>'
                )

        # 4) Viewport-clamped Peak Callout Pill (never clips off right/left edge)
        if show_peak and series_pts:
            _, s0, pts0 = series_pts[0]
            pk_i, pk_x, pk_y, pk_v = max(pts0, key=lambda item: item[3])
            if len(pts0) >= 3 and pk_v > 0:
                pill_txt = str(peak_label or "").strip() or f"峰值 {_fmt_num(pk_v, unit)}"
                est_w = max(76.0, _est_text_w(pill_txt, 11.0) + 22.0)
                pill_h = 22.0
                bx = max(float(pad_l), min(float(width - pad_r) - est_w, pk_x - est_w / 2.0))
                by = max(float(top_pad - 24), min(float(top_pad + plot_h - 32), pk_y - 44.0))
                parts.append(
                    f'<g class="peak-badge">'
                    f'<rect x="{bx:.1f}" y="{by:.1f}" width="{est_w:.1f}" height="{pill_h:.1f}" rx="6" fill="#fff7ed" stroke="#fb923c" stroke-width="1"/>'
                    f'<text x="{bx + est_w / 2:.1f}" y="{by + 15:.1f}" text-anchor="middle" font-family="system-ui,-apple-system,PingFang SC,sans-serif" font-size="11" font-weight="600" fill="#c2410c">{esc(pill_txt)}</text>'
                    f'</g>'
                )

    # Bottom Legend (left-aligned with line+dot / dashed glyphs) + Optional Summary Footer (right-aligned)
    leg_y = height - 18
    lx = float(pad_l)
    for s in norm_series:
        col = esc(s["color"])
        name_txt = s["name"][:24]
        dash = ' stroke-dasharray="4,3"' if s["dashed"] else ""
        parts.append(f'<line x1="{lx:.1f}" y1="{leg_y - 4}" x2="{lx + 22:.1f}" y2="{leg_y - 4}" stroke="{col}" stroke-width="2.2"{dash}/>')
        if not s["dashed"]:
            parts.append(f'<circle cx="{lx + 11:.1f}" cy="{leg_y - 4}" r="3" fill="{col}"/>')
        parts.append(f'<text x="{lx + 28:.1f}" y="{leg_y}" font-family="system-ui,-apple-system,PingFang SC,sans-serif" font-size="11.5" fill="#475569">{esc(name_txt)}</text>')
        lx += 38.0 + _est_text_w(name_txt, 11.5)
    if footer:
        parts.append(f'<text x="{width - pad_r}" y="{leg_y}" text-anchor="end" font-family="system-ui,-apple-system,PingFang SC,sans-serif" font-size="11.5" font-weight="600" fill="#0f172a">{esc(str(footer)[:80])}</text>')

    parts.append("</svg>")
    return "\n".join(parts)


def _write_xlsx_bytes(sheets: list[dict[str, Any]]) -> bytes:
    """Write a real .xlsx file using openpyxl when available, or a compact stdlib OOXML fallback."""
    try:
        import openpyxl  # type: ignore
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # type: ignore

        wb = openpyxl.Workbook()
        header_fill = PatternFill(fill_type="solid", fgColor="1F2937")
        header_font = Font(bold=True, color="FFFFFF", size=11)
        thin = Side(style="thin", color="D1D5DB")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        for idx, sh in enumerate(sheets):
            ws = wb.active if idx == 0 else wb.create_sheet()
            name = _clean_name(sh.get("name") or f"Sheet{idx + 1}", f"Sheet{idx + 1}")[:31]
            ws.title = name
            headers = [str(h) for h in (sh.get("headers") or [])]
            rows = sh.get("rows") or []
            if headers:
                ws.append(headers)
                for col_i in range(1, len(headers) + 1):
                    c = ws.cell(row=1, column=col_i)
                    c.fill = header_fill
                    c.font = header_font
                    c.alignment = Alignment(horizontal="center", vertical="center")
                    c.border = border
                ws.freeze_panes = "A2"
            for r in rows:
                vals = []
                for v in (r if isinstance(r, (list, tuple)) else [r]):
                    n = _to_num(v)
                    vals.append(n if (n is not None and not str(v).startswith("0") and len(str(v)) < 15 and "%" not in str(v) and "¥" not in str(v) and "$" not in str(v)) else v)
                ws.append(vals)
                cur_r = ws.max_row
                for col_i in range(1, len(vals) + 1):
                    ws.cell(row=cur_r, column=col_i).border = border
            for col_i in range(1, max([len(headers)] + [len(r) for r in rows if isinstance(r, (list, tuple))] + [1]) + 1):
                mx = 10
                for row_i in range(1, min(ws.max_row, 80) + 1):
                    txt = str(ws.cell(row=row_i, column=col_i).value or "")
                    w = sum(2 if ord(ch) > 127 else 1 for ch in txt)
                    mx = max(mx, w)
                ws.column_dimensions[openpyxl.utils.get_column_letter(col_i)].width = min(46, mx + 4)
        bio = io.BytesIO()
        wb.save(bio)
        return bio.getvalue()
    except ImportError:
        return _write_minimal_xlsx(sheets)


def _col_letter(idx: int) -> str:
    s = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


def _write_minimal_xlsx(sheets: list[dict[str, Any]]) -> bytes:
    """Compact stdlib zipfile SpreadsheetML builder (inline strings, zero external deps)."""
    esc = html.escape
    bio = io.BytesIO()
    sheet_defs = []
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as z:
        for i, sh in enumerate(sheets, 1):
            nm = esc(_clean_name(sh.get("name") or f"Sheet{i}", f"Sheet{i}")[:31])
            sheet_defs.append((i, nm))
            all_rows = []
            if sh.get("headers"):
                all_rows.append(sh["headers"])
            all_rows.extend(sh.get("rows") or [])
            row_xml = []
            for ri, row in enumerate(all_rows, 1):
                cells = []
                for ci, val in enumerate(row if isinstance(row, (list, tuple)) else [row]):
                    ref = f"{_col_letter(ci)}{ri}"
                    n = _to_num(val)
                    if n is not None and ri > 1 and not str(val).startswith("0") and len(str(val)) < 15:
                        cells.append(f'<c r="{ref}"><v>{n}</v></c>')
                    else:
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{esc(str(val if val is not None else ""))}</t></is></c>')
                row_xml.append(f'<row r="{ri}">{"".join(cells)}</row>')
            z.writestr(
                f"xl/worksheets/sheet{i}.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetData>{"".join(row_xml)}</sheetData></worksheet>',
            )
        overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i, _ in sheet_defs
        )
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f'{overrides}</Types>',
        )
        z.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            '</Relationships>',
        )
        s_nodes = "".join(f'<sheet name="{nm}" sheetId="{i}" r:id="rId{i}"/>' for i, nm in sheet_defs)
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets>{s_nodes}</sheets></workbook>',
        )
        rels = "".join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i, _ in sheet_defs
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{rels}</Relationships>',
        )
    return bio.getvalue()


def _csv_bytes(headers: list[Any], rows: list[Any]) -> bytes:
    sio = io.StringIO()
    w = csv.writer(sio)
    if headers:
        w.writerow([str(h) for h in headers])
    for r in rows:
        w.writerow(r if isinstance(r, (list, tuple)) else [r])
    return ("\ufeff" + sio.getvalue()).encode("utf-8")


def _wrap_html_doc(title: str, inner_body: str, extra_css: str = "") -> str:
    esc = html.escape
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title>
<style>
:root{{--bg:#faf9f5;--card:#ffffff;--ink:#1f1e1c;--mut:#6b675f;--bd:#e7e3db;--acc:#c96442;--ok:#0f766e;--err:#dc2626}}
[data-theme="dark"]{{--bg:#141413;--card:#1e1e1c;--ink:#f3f1ec;--mut:#a39f96;--bd:#302f2b}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif}}
.wrap{{max-width:1040px;margin:0 auto;padding:28px 24px 64px}}
.hd{{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;flex-wrap:wrap;margin-bottom:22px}}
.hd h1{{margin:0;font-size:24px;letter-spacing:-.02em}}.sub{{color:var(--mut);font-size:13px;margin-top:4px}}
.tools{{display:flex;gap:8px}}.btn{{height:32px;padding:0 12px;border:1px solid var(--bd);border-radius:8px;background:var(--card);color:var(--ink);cursor:pointer;font-size:12.5px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:20px}}
.kpi{{background:var(--card);border:1px solid var(--bd);border-radius:12px;padding:14px 16px}}
.kpi .kl{{font-size:12px;color:var(--mut)}}.kpi .kv{{font-size:24px;font-weight:700;margin-top:4px;font-variant-numeric:tabular-nums}}.kpi .kd{{font-size:12px;margin-top:2px;color:var(--ok)}}.kpi .kd.down{{color:var(--err)}}
.panel{{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:18px 20px;margin-bottom:16px;overflow:hidden}}
.panel h2{{margin:0 0 12px;font-size:16px}}.svg-wrap{{overflow-x:auto}}.svg-wrap svg{{max-width:100%;height:auto;display:block}}
table{{width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}}
th,td{{padding:9px 12px;border-bottom:1px solid var(--bd);text-align:left}}th{{background:rgba(128,128,128,.07);font-weight:600}}
tr:last-child td{{border-bottom:0}}ul{{margin:0;padding-left:20px}}li{{margin:4px 0}}
@media print{{.tools{{display:none}}body{{background:#fff}}.panel,.kpi{{break-inside:avoid}}}}
{extra_css}
</style>
</head>
<body>
<div class="wrap">
{inner_body}
</div>
</body>
</html>"""


def create_artifact(
    store_dir: str,
    kind: str,
    title: str = "Artifact",
    subtitle: str = "",
    chart_type: str = "line",
    labels: list[str] | None = None,
    series: list[dict[str, Any]] | None = None,
    unit: str = "",
    headers: list[Any] | None = None,
    rows: list[Any] | None = None,
    sheets: list[dict[str, Any]] | None = None,
    kpis: list[dict[str, Any]] | None = None,
    charts: list[dict[str, Any]] | None = None,
    tables: list[dict[str, Any]] | None = None,
    sections: list[dict[str, Any]] | None = None,
    html_content: str = "",
    show_values: bool = True,
    show_peak: bool = True,
    peak_label: str = "",
    footer: str = "",
) -> dict[str, Any]:
    os.makedirs(store_dir, exist_ok=True)
    _prune_dir(store_dir, keep=200)
    k = str(kind or "").strip().lower()
    if k not in ("chart", "excel", "report", "html"):
        return {"ok": False, "error": f"Unsupported artifact kind: {kind}"}
    aid = _safe_id()
    safe_title = _clean_name(title, k)
    now = dt.datetime.now().isoformat(timespec="seconds")
    meta: dict[str, Any] = {
        "id": aid,
        "kind": k,
        "title": str(title or safe_title)[:120],
        "subtitle": str(subtitle or "")[:200],
        "created_at": now,
        "filename_base": safe_title,
    }
    res: dict[str, Any] = dict(meta)
    res["ok"] = True

    if k == "chart":
        svg = render_svg_chart(
            chart_type, meta["title"], labels or [], series or [],
            unit=unit, subtitle=meta["subtitle"],
            show_values=show_values, show_peak=show_peak, peak_label=peak_label, footer=footer,
        )
        body = (
            f'<div class="hd"><div><h1>{html.escape(meta["title"])}</h1>'
            f'<div class="sub">{html.escape(meta["subtitle"] or ("Generated " + now))}</div></div>'
            '<div class="tools"><button class="btn" onclick="document.documentElement.dataset.theme=document.documentElement.dataset.theme===\'dark\'?\'\':\'dark\'">Theme</button>'
            '<button class="btn" onclick="window.print()">Print</button></div></div>'
            f'<div class="panel"><div class="svg-wrap">{svg}</div></div>'
        )
        doc = _wrap_html_doc(meta["title"], body)
        with open(os.path.join(store_dir, aid + ".svg"), "w", encoding="utf-8") as fh:
            fh.write(svg)
        with open(os.path.join(store_dir, aid + ".html"), "w", encoding="utf-8", newline="") as fh:
            fh.write(doc)
        meta["chart_type"] = chart_type
        meta["ext"] = "html"
        meta["bytes"] = len(doc.encode("utf-8"))
        res.update({
            "chart_type": chart_type,
            "svg": svg,
            "url": f"/api/ext/artifact?id={aid}",
            "svg_url": f"/api/ext/artifact?id={aid}&fmt=svg&download=1",
            "download_url": f"/api/ext/artifact?id={aid}&download=1",
            "bytes": meta["bytes"],
        })

    elif k == "excel":
        norm_sheets = list(sheets or [])
        if not norm_sheets:
            norm_sheets = [{"name": safe_title[:31] or "Sheet1", "headers": headers or [], "rows": rows or []}]
        xbytes = _write_xlsx_bytes(norm_sheets)
        s0 = norm_sheets[0]
        cbytes = _csv_bytes(s0.get("headers") or [], s0.get("rows") or [])
        with open(os.path.join(store_dir, aid + ".xlsx"), "wb") as fh:
            fh.write(xbytes)
        with open(os.path.join(store_dir, aid + ".csv"), "wb") as fh:
            fh.write(cbytes)
        total_rows = sum(len(s.get("rows") or []) for s in norm_sheets)
        meta["ext"] = "xlsx"
        meta["sheet_count"] = len(norm_sheets)
        meta["total_rows"] = total_rows
        meta["bytes"] = len(xbytes)
        res.update({
            "sheet_count": len(norm_sheets),
            "total_rows": total_rows,
            "preview_headers": [str(x) for x in (s0.get("headers") or [])[:8]],
            "preview_rows": [[str(c) for c in (r if isinstance(r, (list, tuple)) else [r])[:8]] for r in (s0.get("rows") or [])[:5]],
            "download_url": f"/api/ext/artifact?id={aid}&fmt=xlsx&download=1",
            "csv_url": f"/api/ext/artifact?id={aid}&fmt=csv&download=1",
            "bytes": len(xbytes),
        })

    elif k == "report":
        esc = html.escape
        parts = [
            f'<div class="hd"><div><h1>{esc(meta["title"])}</h1>'
            f'<div class="sub">{esc(meta["subtitle"] or ("Generated " + now))}</div></div>'
            '<div class="tools"><button class="btn" onclick="document.documentElement.dataset.theme=document.documentElement.dataset.theme===\'dark\'?\'\':\'dark\'">Theme</button>'
            '<button class="btn" onclick="window.print()">Print / PDF</button></div></div>',
        ]
        if kpis:
            cards = []
            for kp in kpis[:12]:
                if not isinstance(kp, dict):
                    continue
                tone = "down" if str(kp.get("tone") or "") == "down" else ""
                delta = f'<div class="kd {tone}">{esc(str(kp.get("delta") or ""))}</div>' if kp.get("delta") else ""
                cards.append(f'<div class="kpi"><div class="kl">{esc(str(kp.get("label") or ""))}</div><div class="kv">{esc(str(kp.get("value") or ""))}</div>{delta}</div>')
            parts.append(f'<div class="kpis">{"".join(cards)}</div>')
        for ch in (charts or [])[:6]:
            if not isinstance(ch, dict):
                continue
            svg = render_svg_chart(
                str(ch.get("chart_type") or "line"),
                str(ch.get("title") or "Chart"),
                ch.get("labels") or [],
                ch.get("series") or [],
                unit=str(ch.get("unit") or ""),
                subtitle=str(ch.get("subtitle") or ""),
                show_values=bool(ch.get("show_values", show_values)),
                show_peak=bool(ch.get("show_peak", show_peak)),
                peak_label=str(ch.get("peak_label") or ""),
                footer=str(ch.get("footer") or ""),
            )
            parts.append(f'<div class="panel"><div class="svg-wrap">{svg}</div></div>')
        for tb in (tables or [])[:6]:
            if not isinstance(tb, dict):
                continue
            ths = "".join(f"<th>{esc(str(h))}</th>" for h in (tb.get("headers") or []))
            trs = "".join("<tr>" + "".join(f"<td>{esc(str(c))}</td>" for c in (r if isinstance(r, (list, tuple)) else [r])) + "</tr>" for r in (tb.get("rows") or [])[:200])
            hd = f'<h2>{esc(str(tb.get("title") or ""))}</h2>' if tb.get("title") else ""
            parts.append(f'<div class="panel">{hd}<div style="overflow-x:auto"><table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table></div></div>')
        for sec in (sections or [])[:10]:
            if not isinstance(sec, dict):
                continue
            hd = f'<h2>{esc(str(sec.get("heading") or ""))}</h2>' if sec.get("heading") else ""
            lis = "".join(f"<li>{esc(str(b))}</li>" for b in (sec.get("bullets") or []))
            parts.append(f'<div class="panel">{hd}<ul>{lis}</ul></div>')
        doc = _wrap_html_doc(meta["title"], "\n".join(parts))
        with open(os.path.join(store_dir, aid + ".html"), "w", encoding="utf-8", newline="") as fh:
            fh.write(doc)
        meta["ext"] = "html"
        meta["bytes"] = len(doc.encode("utf-8"))
        res.update({
            "kpi_count": len(kpis or []),
            "chart_count": len(charts or []),
            "table_count": len(tables or []),
            "url": f"/api/ext/artifact?id={aid}",
            "download_url": f"/api/ext/artifact?id={aid}&download=1",
            "preview_html": doc[:40000],
            "bytes": meta["bytes"],
        })

    elif k == "html":
        raw = str(html_content or "").strip()
        if not raw:
            return {"ok": False, "error": "html_content is required when kind=html"}
        doc = raw if re.search(r"<!doctype|<html\b", raw, re.I) else _wrap_html_doc(meta["title"], raw)
        with open(os.path.join(store_dir, aid + ".html"), "w", encoding="utf-8", newline="") as fh:
            fh.write(doc)
        meta["ext"] = "html"
        meta["bytes"] = len(doc.encode("utf-8"))
        res.update({
            "url": f"/api/ext/artifact?id={aid}",
            "download_url": f"/api/ext/artifact?id={aid}&download=1",
            "preview_html": doc[:40000],
            "bytes": meta["bytes"],
        })

    meta["version"] = 1
    meta["updated_at"] = now
    try:
        _snap_ext = str(meta.get("ext") or "html")
        _src_fp = os.path.join(store_dir, f"{aid}.{_snap_ext}")
        with open(_src_fp, "rb") as _sf:
            _sbytes = _sf.read()
        os.makedirs(_version_dir(store_dir, aid), exist_ok=True)
        with open(os.path.join(_version_dir(store_dir, aid), f"v1.{_snap_ext}"), "wb") as _vf:
            _vf.write(_sbytes)
        meta["versions"] = [{
            "version": 1, "at": now, "note": "初始生成",
            "bytes": len(_sbytes), "sha256": hashlib.sha256(_sbytes).hexdigest()[:16],
        }]
    except Exception:
        meta.setdefault("versions", [{"version": 1, "at": now, "note": "初始生成"}])
    res["version"] = 1
    with open(os.path.join(store_dir, aid + ".meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
    return res


def get_artifact(store_dir: str, aid: str, fmt: str = "", version: int = 0) -> tuple[bytes, str, str]:
    if not _ID_RE.match(str(aid or "")):
        raise KeyError("invalid artifact id")
    meta_fp = os.path.join(store_dir, aid + ".meta.json")
    if not os.path.isfile(meta_fp):
        raise KeyError("artifact not found")
    with open(meta_fp, encoding="utf-8") as fh:
        meta = json.load(fh)
    ext = str(fmt or meta.get("ext") or "html").strip().lower()
    mime_map = {
        "html": "text/html; charset=utf-8",
        "svg": "image/svg+xml; charset=utf-8",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "csv": "text/csv; charset=utf-8",
    }
    if ext not in mime_map:
        raise KeyError("unsupported format")
    try:
        _v = int(version or 0)
    except Exception:
        _v = 0
    fp = os.path.join(store_dir, f"{aid}.{ext}")
    if _v > 0:
        vfp = os.path.join(_version_dir(store_dir, aid), f"v{_v}.{ext}")
        if os.path.isfile(vfp):
            fp = vfp
        elif _v != int(meta.get("version") or 1):
            raise KeyError(f"artifact version v{_v} not found")
    if not os.path.isfile(fp):
        raise KeyError("artifact file missing")
    with open(fp, "rb") as fh:
        body = fh.read()
    fname = f'{_clean_name(meta.get("filename_base") or aid)}.{ext}'
    return body, mime_map[ext], fname


# ---------------------------------------------------------------- v0.39.0 版本历史与原地更新

def _version_dir(store_dir: str, aid: str) -> str:
    return os.path.join(store_dir, "versions", aid)


def _write_json_atomic(fp: str, obj: Any) -> None:
    tmp = fp + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, fp)


def _write_bytes_atomic(fp: str, data: bytes) -> None:
    tmp = fp + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
    os.replace(tmp, fp)


def _norm_meta_versions(meta: dict[str, Any], store_dir: str, aid: str) -> dict[str, Any]:
    m = dict(meta or {})
    cur_v = int(m.get("version") or 1)
    m["version"] = cur_v
    vers = m.get("versions")
    if not isinstance(vers, list) or not vers:
        vers = []
    known = set()
    for it in vers:
        if isinstance(it, dict) and it.get("version"):
            try:
                known.add(int(it["version"]))
            except Exception:
                pass
    vdir = _version_dir(store_dir, aid)
    if os.path.isdir(vdir):
        for fn in os.listdir(vdir):
            mm = re.match(r"^v(\d+)\.(html|svg|xlsx|csv)$", fn)
            if mm:
                vv = int(mm.group(1))
                if vv not in known:
                    fp = os.path.join(vdir, fn)
                    vers.append({"version": vv, "at": "", "note": "历史版本", "bytes": os.path.getsize(fp)})
                    known.add(vv)
    if 1 not in known:
        vers.append({"version": 1, "at": m.get("created_at") or "", "note": "初始生成"})
    vers.sort(key=lambda x: int(x.get("version") or 0))
    m["versions"] = vers
    return m


def get_meta(store_dir: str, aid: str) -> dict[str, Any]:
    if not _ID_RE.match(str(aid or "")):
        raise KeyError("invalid artifact id")
    fp = os.path.join(store_dir, aid + ".meta.json")
    if not os.path.isfile(fp):
        raise KeyError("artifact not found")
    with open(fp, encoding="utf-8") as fh:
        meta = json.load(fh)
    return _norm_meta_versions(meta, store_dir, aid)


def read_html(store_dir: str, aid: str) -> tuple[int, str]:
    meta = get_meta(store_dir, aid)
    ext = str(meta.get("ext") or "html")
    if ext != "html":
        raise KeyError("only html artifacts have html source")
    fp = os.path.join(store_dir, f"{aid}.html")
    if not os.path.isfile(fp):
        raise KeyError("artifact file missing")
    with open(fp, encoding="utf-8", newline="") as fh:
        return int(meta["version"]), fh.read()


def _apply_patch_ops(doc: str, patch_ops: list) -> tuple[str | None, dict[str, Any]]:
    for i, op in enumerate(patch_ops or []):
        if not isinstance(op, dict):
            return None, {"ok": False, "error": "E_PATCH_BAD_ITEM", "detail": f"第 {i + 1} 个 patch 不是对象"}
        kind = str(op.get("op") or op.get("action") or "").strip().lower()
        if kind == "replace":
            old = str(op.get("old") if op.get("old") is not None else "")
            new = str(op.get("new") if op.get("new") is not None else "")
            if not old:
                return None, {"ok": False, "error": "E_PATCH_EMPTY_OLD", "detail": f"第 {i + 1} 个 replace 缺少 old 字段"}
            if old not in doc:
                return None, {"ok": False, "error": "E_PATCH_ANCHOR_MISS", "detail": f"未找到替换锚点：{old[:90]}"}
            try:
                cnt = int(op.get("count") if op.get("count") is not None else 1)
            except Exception:
                cnt = 1
            doc = doc.replace(old, new) if cnt <= 0 else doc.replace(old, new, cnt)
        elif kind == "append_css":
            css = str(op.get("css") or "")
            if not css.strip():
                continue
            css = re.sub(r"</style", "< /style", css, flags=re.I)
            block = f'\n<style data-yh-rev="{len(doc)}">\n{css}\n</style>\n'
            m = re.search(r"</head\s*>", doc, re.I)
            doc = (doc[:m.start()] + block + doc[m.start():]) if m else (doc + block)
        elif kind == "append_js":
            js = str(op.get("js") or "")
            if not js.strip():
                continue
            js = re.sub(r"</script", r"<\/script", js, flags=re.I)
            wrapped = "try {\n" + js + "\n} catch (e) { console.error('[studio]', e); }"
            block = f"\n<script>\n{wrapped}\n</script>\n"
            m = re.search(r"</body\s*>", doc, re.I)
            doc = (doc[:m.start()] + block + doc[m.start():]) if m else (doc + block)
        elif kind == "set_title":
            title = html.escape(str(op.get("title") or ""), quote=False)
            if re.search(r"<title[^>]*>.*?</title\s*>", doc, re.I | re.S):
                doc = re.sub(r"(<title[^>]*>).*?(</title\s*>)", lambda mm: mm.group(1) + title + mm.group(2), doc, count=1, flags=re.I | re.S)
            else:
                m = re.search(r"<head[^>]*>", doc, re.I)
                ins = f"<title>{title}</title>"
                doc = (doc[:m.end()] + ins + doc[m.end():]) if m else (ins + doc)
        else:
            return None, {"ok": False, "error": "E_PATCH_UNKNOWN_OP", "detail": f"第 {i + 1} 个 patch op 不支持：{kind}（仅支持 replace/append_css/append_js/set_title）"}
    return doc, {}


def update_artifact(
    store_dir: str,
    artifact_id: str,
    html_content: str = "",
    patch_ops: list | None = None,
    note: str = "",
    base_version: int = 0,
    title: str = "",
    studio_report: Any = None,
) -> dict[str, Any]:
    meta = get_meta(store_dir, artifact_id)
    aid = str(artifact_id)
    cur_v = int(meta["version"])
    ext = str(meta.get("ext") or "html")
    if ext != "html":
        return {"ok": False, "error": "E_KIND_NOT_EDITABLE", "detail": "Excel/CSV 交付物暂不支持在线原地修改，请重新生成"}
    cur_fp = os.path.join(store_dir, f"{aid}.html")
    if not os.path.isfile(cur_fp):
        raise KeyError("artifact file missing")
    try:
        bv = int(base_version or 0)
    except Exception:
        bv = 0
    if bv and bv != cur_v:
        return {
            "ok": False, "error": "E_VERSION_CONFLICT", "version": cur_v, "base_version": bv,
            "detail": f"当前版本已是 v{cur_v}（你的修改基于 v{bv}），已拒绝覆盖以防互相覆盖",
        }
    with open(cur_fp, encoding="utf-8", newline="") as fh:
        cur_doc = fh.read()

    os.makedirs(_version_dir(store_dir, aid), exist_ok=True)
    old_snap = os.path.join(_version_dir(store_dir, aid), f"v{cur_v}.html")
    if not os.path.isfile(old_snap):
        _write_bytes_atomic(old_snap, cur_doc.encode("utf-8"))

    new_html = str(html_content or "").strip()
    if new_html:
        doc = new_html if re.search(r"<!doctype|<html\b", new_html, re.I) else _wrap_html_doc(title or meta.get("title") or "Page", new_html)
    elif patch_ops:
        doc, err = _apply_patch_ops(cur_doc, patch_ops)
        if err:
            return err
    else:
        return {"ok": False, "error": "E_EMPTY_UPDATE", "detail": "未提供 html_content 或有效 patch_ops"}

    data = doc.encode("utf-8")
    new_v = cur_v + 1
    _write_bytes_atomic(os.path.join(_version_dir(store_dir, aid), f"v{new_v}.html"), data)
    _write_bytes_atomic(cur_fp, data)

    now = dt.datetime.now().isoformat(timespec="seconds")
    meta["version"] = new_v
    meta["updated_at"] = now
    meta["bytes"] = len(data)
    if title:
        meta["title"] = str(title)[:120]
    vers = list(meta.get("versions") or [])
    vers.append({
        "version": new_v, "at": now, "note": str(note or "")[:200],
        "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()[:16],
    })
    meta["versions"] = vers[-300:]
    if isinstance(studio_report, dict):
        tr = studio_report.get("test_report") if isinstance(studio_report.get("test_report"), dict) else studio_report
        tests = []
        for t in (tr.get("tests") or [])[:16]:
            if isinstance(t, dict):
                tests.append({
                    "id": str(t.get("id") or "")[:40],
                    "name": str(t.get("name") or "")[:120],
                    "kind": str(t.get("kind") or "")[:30],
                    "pass": bool(t.get("pass")),
                    "ms": t.get("ms") if isinstance(t.get("ms"), (int, float)) else 0,
                    "backend": str(t.get("backend") or "")[:20],
                    "reason": str(t.get("reason") or "")[:300],
                })
        meta["studio_last"] = {
            "summary": str(studio_report.get("summary") or tr.get("summary") or "")[:500],
            "passed": tr.get("passed") if isinstance(tr.get("passed"), int) else sum(1 for t in tests if t.get("pass")),
            "total": tr.get("total") if isinstance(tr.get("total"), int) else len(tests),
            "all_pass": bool(tr.get("all_pass")),
            "rounds": studio_report.get("rounds") if isinstance(studio_report.get("rounds"), int) else 0,
            "mode": str(studio_report.get("mode") or "")[:20],
            "branch": str(studio_report.get("branch") or "")[:20],
            "tests": tests,
        }
    _write_json_atomic(os.path.join(store_dir, f"{aid}.meta.json"), meta)

    return {
        "ok": True,
        "id": aid,
        "kind": meta.get("kind") or "html",
        "title": meta.get("title") or "",
        "version": new_v,
        "prev_version": cur_v,
        "updated": True,
        "url": f"/api/ext/artifact?id={aid}",
        "download_url": f"/api/ext/artifact?id={aid}&download=1",
        "filename_base": meta.get("filename_base") or aid,
        "bytes": len(data),
        "preview_html": doc[:40000],
        "note": str(note or "")[:200],
    }


def rollback_artifact(store_dir: str, aid: str, target_version: int, base_version: int = 0, studio_report: Any = None) -> dict[str, Any]:
    meta = get_meta(store_dir, aid)
    cur_v = int(meta["version"])
    try:
        tv = int(target_version)
    except Exception:
        return {"ok": False, "error": "E_BAD_VERSION", "detail": "target_version 必须是正整数"}
    if tv < 1 or tv > cur_v:
        return {"ok": False, "error": "E_BAD_VERSION", "detail": f"版本范围应在 1..{cur_v} 之间"}
    vfp = os.path.join(_version_dir(store_dir, aid), f"v{tv}.html")
    if os.path.isfile(vfp):
        with open(vfp, encoding="utf-8", newline="") as fh:
            txt = fh.read()
    elif tv == cur_v:
        with open(os.path.join(store_dir, f"{aid}.html"), encoding="utf-8", newline="") as fh:
            txt = fh.read()
    else:
        return {"ok": False, "error": "E_VERSION_MISSING", "detail": f"v{tv} 快照文件不存在"}
    return update_artifact(
        store_dir, aid, html_content=txt,
        note=f"回退到 v{tv}", base_version=base_version, studio_report=studio_report,
    )


def list_versions(store_dir: str, aid: str) -> dict[str, Any]:
    meta = get_meta(store_dir, aid)
    return {
        "ok": True,
        "id": str(aid),
        "current": int(meta["version"]),
        "kind": meta.get("kind") or "html",
        "title": meta.get("title") or "",
        "versions": meta.get("versions") or [],
        "studio_last": meta.get("studio_last") or None,
    }
