# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""One dashboard widget drawn into its card on a PDF page: text, image placeholders, filters, counters, tables, pivots, charts, and
the table shown for chart types that have no native drawing."""
import math
import re
import textwrap
from typing import Any

from matplotlib.figure import SubFigure
from matplotlib.patches import Rectangle
from matplotlib.ticker import MaxNLocator

from app.dashboard_pdf import charts as c
from app.dashboard_pdf import data as d
from app.dashboard_pdf import viz as v

MAX_FACETS = 16
ROW_H = 0.165  # inches per table row
HEAD_H = 0.2
NOTE_H = 0.17
MIN_COL_W = 0.45


def char_w(size: float) -> float:
    """Average glyph width in inches (DejaVu Sans)."""
    return size / 72 * 0.6


def size_in(sub: SubFigure) -> tuple[float, float]:
    return sub.bbox.width / sub.dpi, sub.bbox.height / sub.dpi


class Canvas:
    """Axes over a whole card in inch coordinates, origin top left, for text and tables."""

    def __init__(self, sub: SubFigure) -> None:
        self.w, self.h = size_in(sub)
        self.ax = sub.add_axes((0, 0, 1, 1))
        self.ax.set_axis_off()
        self.ax.set_xlim(0, self.w)
        self.ax.set_ylim(self.h, 0)

    def text(self, x: float, y: float, s: str, size: float = c.FONT, color: str = c.INK, weight: str = "normal", ha: str = "left", va: str = "top", style: str = "normal") -> None:
        self.ax.text(x, y, s, fontsize=size, color=color, fontweight=weight, ha=ha, va=va, fontstyle=style, clip_on=True)

    def fit(self, s: str, width: float, size: float) -> str:
        return c.clip(s, max(1, int(width / char_w(size))))

    def line(self, x0: float, x1: float, y: float, color: str = c.GRID) -> None:
        self.ax.plot([x0, x1], [y, y], color=color, linewidth=0.5, solid_capstyle="butt")


def card(sub: SubFigure, plain: bool) -> None:
    sub.patch.set_facecolor("white")
    if plain:
        sub.patch.set_edgecolor("none")
    else:
        sub.patch.set_edgecolor(c.BORDER)
        sub.patch.set_linewidth(0.7)


def _heading(widget: dict[str, Any]) -> tuple[str, str]:
    kind = widget["type"]
    title = widget["title"].strip() if widget["show_title"] and kind in ("visualization", "filter") else ""
    desc = widget["description"].strip() if widget["show_description"] and widget["description"].strip() and kind in ("visualization", "filter") else ""
    return title, desc


def _draw_heading(sub: SubFigure, widget: dict[str, Any]) -> float:
    """Title and description at the top of the card; returns the space they take in inches."""
    title, desc = _heading(widget)
    w, _ = size_in(sub)
    used = 0.0
    if title:
        sub.text(0.1 / w, 1 - 0.07 / size_in(sub)[1], c.clip(title, int((w - 0.2) / char_w(8))), fontsize=8, fontweight="bold", color=c.INK, ha="left", va="top")
        used = 0.24
    if desc:
        h = size_in(sub)[1]
        sub.text(0.1 / w, 1 - (0.07 + used) / h, c.clip(desc, int((w - 0.2) / char_w(6.5))), fontsize=6.5, color=c.MUTED, ha="left", va="top")
        used += 0.15
    return used + (0.04 if used else 0.0)


def partial_note(sub: SubFigure) -> None:
    w, _ = size_in(sub)
    sub.text(1 - 0.08 / w, 0.03, "Partial data", fontsize=5.5, color=c.WARN, ha="right", va="bottom")


def error_card(sub: SubFigure, widget: dict[str, Any], message: str) -> None:
    sub.clear()
    card(sub, widget["type"] in ("text", "image"))
    cv = Canvas(sub)
    top = _draw_heading_canvas(cv, widget)
    width = int((cv.w - 0.2) / char_w(c.FONT))
    lines: list[str] = []
    for part in message.splitlines() or [""]:
        lines += textwrap.wrap(part, width) or [""]
    room = max(1, int((cv.h - top - 0.05) / (c.FONT / 72 * 1.4)))
    for n, line in enumerate(lines[:room]):
        cv.text(0.1, top + n * c.FONT / 72 * 1.4, line if n < room - 1 or len(lines) <= room else line[:-1] + "\u2026", color=c.ERROR)


def _draw_heading_canvas(cv: Canvas, widget: dict[str, Any]) -> float:
    title, desc = _heading(widget)
    y = 0.07
    if title:
        cv.text(0.1, y, cv.fit(title, cv.w - 0.2, 8), 8, c.INK, "bold")
        y += 0.24
    if desc:
        cv.text(0.1, y, cv.fit(desc, cv.w - 0.2, 6.5), 6.5, c.MUTED)
        y += 0.15
    return y + (0.04 if y > 0.07 else 0.0)


# ---------------------------------------------------------------- text, image and filter widgets

def markdown_lines(text: str) -> list[tuple[str, str]]:
    """Markdown as (text, style) lines: headings, bullets and paragraphs, with the inline marks removed."""
    out: list[tuple[str, str]] = []
    for raw in text.splitlines():
        s = raw.rstrip()
        if not s.strip():
            out.append(("", "p"))
            continue
        style = "p"
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            s, style = m.group(2), f"h{min(3, len(m.group(1)))}"
        else:
            s = re.sub(r"^\s*[-*+]\s+", "\u2022 ", s)
        s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"[image: \1]", s)
        s = re.sub(r"\[([^\]]*)\]\(([^)]*)\)", r"\1", s)
        s = re.sub(r"<[^>]+>", "", s)
        s = re.sub(r"(\*\*|__|`|~~)", "", s)
        s = re.sub(r"(?<![\w*])[*_]([^*_\n]+)[*_](?![\w*])", r"\1", s)
        out.append((s, style))
    return out


_SIZES = {"h1": 11.0, "h2": 9.5, "h3": 8.5, "p": 7.5}


def draw_text(sub: SubFigure, widget: dict[str, Any]) -> None:
    cv = Canvas(sub)
    lines = markdown_lines(widget.get("text", ""))
    y = 0.08
    for s, style in lines:
        size = _SIZES[style]
        step = size * 1.38 / 72
        if not s:
            y += step * 0.5
            continue
        for part in textwrap.wrap(s, max(8, int((cv.w - 0.2) / char_w(size)))) or [""]:
            if y + step > cv.h:
                cv.text(0.1, max(0.0, cv.h - 0.12), "\u2026", c.FONT, c.MUTED)
                return
            cv.text(0.1, y, part, size, c.INK, "bold" if style != "p" else "normal")
            y += step


def draw_image(sub: SubFigure, widget: dict[str, Any]) -> None:
    cv = Canvas(sub)
    img = widget.get("image") or {}
    label = img.get("alt") or img.get("url") or ""
    cv.text(0.1, 0.08, cv.fit(f"Image: {label}" if label else "Image", cv.w - 0.2, 7), 7, c.MUTED, style="italic")
    cv.text(0.1, 0.26, cv.fit("Pictures are not loaded into PDF snapshots", cv.w - 0.2, 6), 6, c.MUTED)


def draw_filter(sub: SubFigure, widget: dict[str, Any], values: dict[str, Any]) -> None:
    cv = Canvas(sub)
    top = _draw_heading_canvas(cv, widget)
    cv.ax.add_patch(Rectangle((0.1, top + 0.02), cv.w - 0.2, 0.26, facecolor="#f9fafb", edgecolor=c.BORDER, linewidth=0.6))
    cv.text(0.16, top + 0.15, cv.fit(d.describe_filter(widget, values), cv.w - 0.34, 7), 7, c.INK, va="center")


# ---------------------------------------------------------------- counter, table, pivot

def draw_counter(sub: SubFigure, widget: dict[str, Any], viz: v.Viz, data: d.Data) -> None:
    cv = Canvas(sub)
    top = _draw_heading_canvas(cv, widget)
    ref = viz.y[0] if viz.y else None
    if ref is None or data.index(ref.field) < 0:
        cv.text(cv.w / 2, (cv.h + top) / 2, "No data", 7, c.MUTED, ha="center", va="center")
        return

    def pick(r: d.Ref) -> Any:
        values = data.values(r.field)
        if r.agg != "none":
            return d.agg_raw(values, r.agg)
        return (values[-1] if viz.counter_row == "last" else values[0]) if values else None

    value = pick(ref)
    text = "N/A" if value is None else d.format_value(value, ref.fmt)
    cmp_ref = viz.counter_compare if viz.counter_compare and data.index(viz.counter_compare.field) >= 0 else None
    cmp_value = pick(cmp_ref) if cmp_ref else None
    room_h = cv.h - top
    size = max(10.0, min(46.0, room_h * 72 * 0.42, (cv.w - 0.3) / (max(len(text), 3) * 0.62) * 72))
    mid = top + room_h * (0.42 if cmp_value is not None else 0.46)
    cv.text(cv.w / 2, mid, text, size, c.INK, "bold", "center", "center")
    cv.text(cv.w / 2, mid + size / 72 * 0.75 + 0.04, cv.fit(ref.name, cv.w - 0.3, 7), 7, c.MUTED, ha="center")
    if cmp_ref is not None and cmp_value is not None:
        nv, nc = d.to_number(value), d.to_number(cmp_value)
        delta = (nv - nc) / abs(nc) * 100 if nv is not None and nc not in (None, 0) else None
        arrow = "" if delta is None else f"{'+' if delta >= 0 else '-'}{abs(delta):.1f}%  "
        cv.text(cv.w / 2, mid + size / 72 * 0.75 + 0.2, cv.fit(f"{arrow}vs {d.format_value(cmp_value, cmp_ref.fmt)}", cv.w - 0.3, 6.5), 6.5,
                c.MUTED if delta is None else ("#15803d" if delta >= 0 else c.ERROR), ha="center")


def draw_grid(cv: Canvas, top: float, headers: list[str], rows: list[list[str]], right: list[bool], total_rows: int | None = None, partial: bool = False, caption: str = "") -> None:
    """A table on the card: as many rows as fit, then the note "Showing first N of M rows"."""
    width = cv.w - 0.2
    avail = cv.h - top - 0.06
    if caption:
        cv.text(0.1, top, cv.fit(caption, width, 6), 6, c.MUTED, style="italic")
        top += 0.15
        avail -= 0.15
    n_cols = max(1, min(len(headers), int(width / MIN_COL_W)))
    shown_cols = n_cols if n_cols < len(headers) else len(headers)
    total = len(rows) if total_rows is None else total_rows
    weights = [min(36, max(4, len(headers[i]), *(len(r[i]) for r in rows[:60]))) if rows else min(36, max(4, len(headers[i]))) for i in range(shown_cols)]
    scale = width / sum(weights)
    x0s = [0.1 + sum(weights[:i]) * scale for i in range(shown_cols)]
    widths = [w * scale for w in weights]
    fit_all = int((avail - HEAD_H) / ROW_H)
    cap = max(0, fit_all) if len(rows) <= fit_all and not partial and shown_cols == len(headers) else max(0, int((avail - HEAD_H - NOTE_H) / ROW_H))
    shown = rows[:cap]
    cv.ax.add_patch(Rectangle((0.1, top), width, HEAD_H, facecolor="#f3f4f6", edgecolor="none"))
    for i in range(shown_cols):
        edge = x0s[i] + widths[i] - 0.05 if right[i] else x0s[i] + 0.05
        cv.text(edge, top + HEAD_H / 2, cv.fit(headers[i], widths[i] - 0.1, c.FONT), c.FONT, c.INK, "bold", "right" if right[i] else "left", "center")
    y = top + HEAD_H
    for line in shown:
        for i in range(shown_cols):
            edge = x0s[i] + widths[i] - 0.05 if right[i] else x0s[i] + 0.05
            cv.text(edge, y + ROW_H / 2, cv.fit(line[i], widths[i] - 0.1, c.FONT), c.FONT, c.INK, ha="right" if right[i] else "left", va="center")
        y += ROW_H
        cv.line(0.1, 0.1 + width, y)
    notes = []
    if len(shown) < total:
        notes.append(f"Showing first {len(shown):,} of {total:,} rows")
    if shown_cols < len(headers):
        notes.append(f"showing first {shown_cols} of {len(headers)} columns")
    if partial:
        notes.append("partial data: the dataset was cut at 10,000 rows")
    if notes:
        text = ", ".join(notes)
        cv.text(0.1, min(cv.h - NOTE_H, y + 0.03), cv.fit(text[0].upper() + text[1:], width, 6), 6, c.WARN)


def _table_columns(viz: v.Viz, data: d.Data) -> list[tuple[str, int, bool, d.Fmt]]:
    """(title, column index, right aligned, format) of the visible columns, the saved column settings first."""
    out = []
    if viz.columns:
        for col in viz.columns:
            if col.get("visible") is False or not isinstance(col.get("field"), str):
                continue
            i = data.index(col["field"])
            if i >= 0:
                right = col.get("align") == "right" if "align" in col else d.value_kind(data.values(col["field"])) == "num"
                out.append((col.get("title") or col["field"], i, right, d.parse_fmt(col.get("format"))))
    else:
        out = [(name, i, d.value_kind(data.values(name)) == "num", d.Fmt()) for i, name in enumerate(data.columns)]
    return out


def draw_table(sub: SubFigure, widget: dict[str, Any], viz: v.Viz, data: d.Data) -> None:
    cv = Canvas(sub)
    top = _draw_heading_canvas(cv, widget)
    cols = _table_columns(viz, data)
    if not cols:
        cv.text(cv.w / 2, (cv.h + top) / 2, "Select fields to visualize", 7, c.MUTED, ha="center", va="center")
        return
    rows = [[d.format_value(row[i], f) for _, i, _, f in cols] for row in data.rows]
    draw_grid(cv, top, [t for t, _, _, _ in cols], rows, [r for _, _, r, _ in cols], partial=data.truncated)


def draw_pivot(sub: SubFigure, widget: dict[str, Any], viz: v.Viz, data: d.Data) -> None:
    cv = Canvas(sub)
    top = _draw_heading_canvas(cv, widget)
    row_refs = [r for r in viz.pivot_rows if d.has_field(data, r)]
    col_refs = [r for r in viz.pivot_cols if d.has_field(data, r)]
    val_refs = [r for r in viz.pivot_values if d.has_field(data, r)]
    pivot = d.build_pivot(data, viz.pivot_rows, viz.pivot_cols, viz.pivot_values)
    if not pivot.row_heads or not val_refs:
        cv.text(cv.w / 2, (cv.h + top) / 2, "No data", 7, c.MUTED, ha="center", va="center")
        return
    multi = len(val_refs) > 1
    has_cols = bool(col_refs)
    totals = viz.pivot_totals
    headers = [r.name for r in row_refs]
    groups = [" / ".join(h) for h in pivot.col_heads] if has_cols else [""]
    if has_cols and totals:
        groups.append("Total")
    for g in groups:
        headers += [f"{g} / {r.name}" if g and multi else (g or r.name) if not has_cols or not multi else r.name for r in val_refs] if has_cols else [r.name for r in val_refs]
    rows: list[list[str]] = []
    prev: list[str] | None = None
    for r, heads in enumerate(pivot.row_heads):
        same = prev is not None
        shown = []
        for level, h in enumerate(heads):
            same = same and prev is not None and prev[level] == h
            shown.append("" if same and level < len(heads) - 1 else h)
        prev = heads
        cells = [x for col in pivot.cells[r] for x in col] if has_cols else list(pivot.cells[r][0]) if pivot.cells[r] else []
        if has_cols and totals:
            cells += pivot.row_totals[r]
        rows.append(shown + [d.format_value(x, val_refs[i % len(val_refs)].fmt) for i, x in enumerate(cells)])
    if totals:
        tail = [x for col in pivot.col_totals for x in col] if has_cols else list(pivot.grand)
        if has_cols:
            tail += pivot.grand
        rows.append(["Total"] + [""] * (len(row_refs) - 1) + [d.format_value(x, val_refs[i % len(val_refs)].fmt) for i, x in enumerate(tail)])
    right = [False] * len(row_refs) + [True] * (len(headers) - len(row_refs))
    draw_grid(cv, top, headers, rows, right, partial=data.truncated)


def draw_fallback(sub: SubFigure, widget: dict[str, Any], viz: v.Viz, data: d.Data) -> None:
    cv = Canvas(sub)
    top = _draw_heading_canvas(cv, widget)
    headers, rows, right = v.encoded_table(viz, data)
    draw_grid(cv, top, headers, rows, right, partial=data.truncated, caption=f"{v.chart_label(viz)} chart, shown as a table in PDF snapshots")


# ---------------------------------------------------------------- charts
def tune_ticks(sub: SubFigure) -> None:
    """Fewer value ticks on a short or narrow plot, so the labels do not run into each other."""
    w, h = size_in(sub)
    for ax in sub.axes:
        box = ax.get_position()
        for axis, size, per in ((ax.yaxis, box.height * h, 0.26), (ax.xaxis, box.width * w, 0.8)):
            locator = axis.get_major_locator()
            if isinstance(locator, MaxNLocator):
                locator.set_params(nbins=max(3, int(size / per)))


def fit_axes(sub: SubFigure, renderer: Any, region: tuple[float, float, float, float]) -> None:
    """Moves the plot area so its labels (ticks, titles, rotated names) end on the edges of `region` (left, bottom, right, top in card fractions)."""
    axes = [a for a in sub.axes]
    for _ in range(3):
        boxes = [b for b in (a.get_tightbbox(renderer) for a in axes) if b is not None and b.width > 0]
        if not boxes:
            return
        sb = sub.bbox
        l = min(b.x0 for b in boxes)
        r = max(b.x1 for b in boxes)
        bt = min(b.y0 for b in boxes)
        t = max(b.y1 for b in boxes)
        dl, dr = region[0] - (l - sb.x0) / sb.width, region[2] - (r - sb.x0) / sb.width
        db, dt = region[1] - (bt - sb.y0) / sb.height, region[3] - (t - sb.y0) / sb.height
        if max(abs(dl), abs(dr), abs(db), abs(dt)) < 0.004:
            return
        p = sub.subplotpars
        left, right, bottom, top = p.left + dl, p.right + dr, p.bottom + db, p.top + dt
        if right - left < 0.15 or top - bottom < 0.15:
            return
        sub.subplots_adjust(left=left, right=right, bottom=bottom, top=top)


def draw_chart(sub: SubFigure, widget: dict[str, Any], viz: v.Viz, data: d.Data, colors: list[str], renderer: Any) -> None:
    drawer = c.DRAWERS[viz.chart]
    used = _draw_heading(sub, widget)
    w, h = size_in(sub)
    pad = 0.05 + (0.16 / h if data.truncated else 0.0)  # room for the partial data note
    region = [0.02, pad, 0.98, 1 - (used + 0.05) / h]
    order = c.series_order(viz, data)
    facets: list[tuple[str, d.Data]] = []
    if viz.facet is not None and viz.chart in c.FACETABLE and d.has_field(data, viz.facet):
        groups = d.group_rows(data, data.index(viz.facet.field), viz.facet.bin)
        keys = d.order_keys(list(groups), d.value_kind(data.values(viz.facet.field)), viz.facet.sort)[:MAX_FACETS]
        facets = [(d.cat_label(k, groups[k].raw, viz.facet), d.Data(data.columns, [data.rows[i] for i in groups[k].rows], data.truncated)) for k in keys]
    legend: c.Legend = []
    if facets:
        cols = min(4, math.ceil(math.sqrt(len(facets))))
        rows = math.ceil(len(facets) / cols)
        axs = sub.subplots(rows, cols, squeeze=False)
        sub.subplots_adjust(left=0.1, right=0.98, bottom=0.14, top=region[3] - 0.08, wspace=0.45, hspace=1.1)
        for n, ax in enumerate(axs.flat):
            if n >= len(facets):
                ax.set_axis_off()
                continue
            label, part = facets[n]
            part_legend = drawer(ax, viz, part, colors, order)
            ax.set_title(c.clip(label, 24), fontsize=6.5, color=c.INK, pad=3)
            if n // cols < rows - 1:
                ax.set_xlabel("")  # the axis name is printed once, under the last row
            if n % cols:
                ax.set_ylabel("")
            for entry in part_legend or []:
                if entry not in legend:
                    legend.append(entry)
    else:
        ax = sub.subplots()
        sub.subplots_adjust(left=0.12, right=0.96, bottom=0.18, top=region[3] - 0.04)
        legend = drawer(ax, viz, data, colors, order) or []
    narrow = w < 2.4  # a narrow card keeps its legend under the plot, in short names; one too small for both has none, the plot matters more
    if legend and viz.legend != "hidden" and not (viz.chart == "funnel" and viz.legend == "auto") and not (narrow and h < 2.2):
        handles = [Rectangle((0, 0), 1, 1, facecolor=color, edgecolor="none") for _, color in legend[:12]]
        labels = [c.clip(name, 26) for name, _ in legend[:12]]
        if len(legend) > 12:
            labels[-1] = f"+{len(legend) - 11} more"
        if narrow:
            labels = [c.clip(name, 14) if not name.startswith("+") else name for name in labels]
        if viz.legend == "bottom" or narrow:
            lg = sub.legend(handles, labels, loc="lower center", ncol=max(1, min(4, len(labels), int((w - 0.2) / (0.25 + 0.056 * max(len(t) for t in labels))))), fontsize=6, frameon=False,
                            handlelength=1, handleheight=0.8, borderpad=0.2)
            lg_box = lg.get_window_extent(renderer)
            region[1] = pad + lg_box.height / sub.bbox.height + 0.01
        else:
            lg = sub.legend(handles, labels, loc="center right", bbox_to_anchor=(0.995, (region[1] + region[3]) / 2), fontsize=6, frameon=False, handlelength=1, handleheight=0.8, borderpad=0.2)
            lg_box = lg.get_window_extent(renderer)
            region[2] = 0.98 - (lg_box.width / sub.bbox.width) - 0.02
    fit_axes(sub, renderer, (region[0], region[1], region[2], region[3]))
    tune_ticks(sub)
    fit_axes(sub, renderer, (region[0], region[1], region[2], region[3]))
    if data.truncated:
        partial_note(sub)
