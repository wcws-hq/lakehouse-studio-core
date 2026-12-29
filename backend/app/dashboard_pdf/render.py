# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Lays a published dashboard out on landscape pages and draws it with matplotlib's PDF backend.

The six column grid of the dashboard becomes the page grid: a widget keeps its column span and its row height, a dashboard page that is
taller than one sheet continues on the next sheet at a widget boundary, and every sheet carries the dashboard name, the time it was
published and the time of the snapshot. Matplotlib keeps its settings in process wide state, so drawing is serialized by one lock.
"""
import io
import os
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

os.environ.setdefault("MPLBACKEND", "Agg")
# The font cache is built once and shared, like the notebook kernels do (app/kernel/manager.py); a read-only home must not break rendering.
os.environ.setdefault("MPLCONFIGDIR", os.path.join(tempfile.gettempdir(), f"lakehouse-matplotlib-{os.getuid()}"))

import matplotlib  # noqa: E402
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

from app.dashboard_pdf import Cancelled, charts, widgets  # noqa: E402
from app.dashboard_pdf import data as d  # noqa: E402
from app.dashboard_pdf import viz as v  # noqa: E402

PAGE_W, PAGE_H = 11.0, 8.5  # inches, landscape letter
MARGIN_X, TOP, BOTTOM = 0.5, 0.95, 0.55
GRID_ROWS = 14  # grid rows on one sheet
GAP = 0.1
MAX_PDF_PAGES = 60
_RC = {"pdf.fonttype": 42, "font.family": "DejaVu Sans", "axes.unicode_minus": False, "pdf.compression": 6}
_DRAW_LOCK = threading.Lock()


@dataclass
class Sheet:
    section: str
    widgets: list[dict[str, Any]]
    base: int
    first: bool
    filters: list[dict[str, Any]]


@dataclass
class Built:
    pdf: bytes
    pages: int
    notes: list[str] = field(default_factory=list)


def plan(definition: dict[str, Any], pages: list[dict[str, Any]]) -> tuple[list[Sheet], bool]:
    """The sheets of the snapshot and whether the page cap cut it short. A widget that would cross the bottom of a sheet starts the next one."""
    sheets: list[Sheet] = []
    for page in pages:
        filters = v.page_filters(definition, page)
        ordered = sorted(page["widgets"], key=lambda w: (w["y"], w["x"]))
        if not ordered:
            sheets.append(Sheet(page["name"], [], 0, True, filters))
            continue
        current: Sheet | None = None
        for w in ordered:
            height = min(w["h"], GRID_ROWS)
            if current is None or (current.widgets and w["y"] + height > current.base + GRID_ROWS):
                current = Sheet(page["name"], [], w["y"], current is None, filters)
                sheets.append(current)
            current.widgets.append(w)
    return sheets[:MAX_PDF_PAGES], len(sheets) > MAX_PDF_PAGES


def _stamp(ms: int | None) -> str:
    return "not published" if ms is None else datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _draw_widget(sub: Any, w: dict[str, Any], sheet: Sheet, results: dict[str, d.Data | str], values: dict[str, Any], colors: list[str], renderer: Any) -> None:
    kind = w["type"]
    widgets.card(sub, kind in ("text", "image"))
    if kind == "text":
        widgets.draw_text(sub, w)
    elif kind == "image":
        widgets.draw_image(sub, w)
    elif kind == "filter":
        widgets.draw_filter(sub, w, values)
    else:
        viz = w["viz"]
        ds_id = w.get("dataset_id")
        if ds_id is None:
            widgets.error_card(sub, w, "Select fields to visualize.")
            return
        result = results.get(ds_id)
        if result is None:
            widgets.error_card(sub, w, "This dataset was not loaded.")
        elif isinstance(result, str):
            widgets.error_card(sub, w, result)
        else:
            data = d.filter_rows(result, ds_id, sheet.filters, values)
            if viz.chart == "counter":
                widgets.draw_counter(sub, w, viz, data)
            elif viz.chart == "table":
                widgets.draw_table(sub, w, viz, data)
            elif viz.chart == "pivot":
                widgets.draw_pivot(sub, w, viz, data)
            elif v.is_native(viz) and _configured(viz, data):
                widgets.draw_chart(sub, w, viz, data, colors, renderer)
            elif v.is_native(viz):
                widgets.error_card(sub, w, "Select fields to visualize.")
            else:
                widgets.draw_fallback(sub, w, viz, data)
            if data.truncated and viz.chart == "counter":
                widgets.partial_note(sub)


def _configured(viz: v.Viz, data: d.Data) -> bool:
    y = viz.y[0] if viz.y else None
    if viz.chart == "histogram":
        return d.has_field(data, viz.x)
    if viz.chart in ("heatmap",):
        return d.has_field(data, viz.x) and d.has_field(data, y) and d.has_field(data, viz.color)
    return d.has_field(data, viz.x) and d.has_field(data, y)


def _header(fig: Figure, name: str, sheet: Sheet, global_filters: list[dict[str, Any]], published_at: int | None, generated: datetime, number: int, total: int,
            values: dict[str, Any], note: str) -> None:
    left, right = MARGIN_X / PAGE_W, 1 - MARGIN_X / PAGE_W
    fig.text(left, 1 - 0.42 / PAGE_H, charts.clip(name, 70), fontsize=15, fontweight="bold", color=charts.INK, va="center", ha="left")
    fig.text(left, 1 - 0.68 / PAGE_H, charts.clip(sheet.section if sheet.first else f"{sheet.section} (continued)", 90), fontsize=9, color=charts.MUTED, va="center", ha="left")
    fig.text(right, 1 - 0.36 / PAGE_H, f"Published {_stamp(published_at)}", fontsize=7, color=charts.MUTED, va="center", ha="right")
    fig.text(right, 1 - 0.52 / PAGE_H, f"Snapshot {generated.strftime('%Y-%m-%d %H:%M UTC')}", fontsize=7, color=charts.MUTED, va="center", ha="right")
    fig.add_artist(Line2D([left, right], [1 - 0.82 / PAGE_H] * 2, color=charts.BORDER, linewidth=0.7))
    foot = 0.28 / PAGE_H
    fig.text(left, foot, charts.clip(name, 80), fontsize=6.5, color=charts.MUTED, va="center", ha="left")
    fig.text(right, foot, f"Page {number} of {total}", fontsize=6.5, color=charts.MUTED, va="center", ha="right")
    if note:
        fig.text(0.5, foot, note, fontsize=6.5, color=charts.WARN, va="center", ha="center")
    chosen = [f"{w['title'] or 'Filter'}: {d.describe_filter(w, values)}" for w in global_filters]
    if chosen and sheet.first:
        fig.text(left, 1 - 0.9 / PAGE_H, charts.clip("Filters  " + "   |   ".join(chosen), 190), fontsize=6, color=charts.MUTED, va="center", ha="left")


def build_pdf(*, name: str, published_at: int | None, definition: dict[str, Any], pages: list[dict[str, Any]], results: dict[str, d.Data | str],
              values: dict[str, Any], generated: datetime, cancelled: Callable[[], bool]) -> Built:
    """`definition` is the normalized published definition, `pages` the dashboard pages to print in order, `results` the rows (or the error
    text) of every dataset a widget uses, `values` the selection of every filter."""
    sheets, cut = plan(definition, pages)
    colors = charts.palette(definition["settings"].get("theme"))
    usable_w = PAGE_W - 2 * MARGIN_X
    col_w = (usable_w - GAP * (v.GRID_COLS - 1)) / v.GRID_COLS
    row_h = (PAGE_H - TOP - BOTTOM - GAP * (GRID_ROWS - 1)) / GRID_ROWS
    # Sub figures ignore the margins and spacing of a grid, so both are cells of their own: margin, widget, gap, widget, ..., margin (sizes in inches).
    cols_in = [MARGIN_X, *[s for i in range(v.GRID_COLS) for s in ((col_w, GAP) if i < v.GRID_COLS - 1 else (col_w,))], MARGIN_X]
    rows_in = [TOP, *[s for i in range(GRID_ROWS) for s in ((row_h, GAP) if i < GRID_ROWS - 1 else (row_h,))], BOTTOM]
    notes: list[str] = []
    if cut:
        notes.append(f"The snapshot is limited to {MAX_PDF_PAGES} pages, so the rest of the dashboard is not shown")
    buf = io.BytesIO()
    meta = {"Title": name, "Creator": "Lakehouse Studio", "Producer": "Lakehouse Studio (matplotlib)", "CreationDate": generated, "ModDate": generated}
    with _DRAW_LOCK, matplotlib.rc_context(_RC), PdfPages(buf, metadata=meta) as pdf:
        for number, sheet in enumerate(sheets, 1):
            if cancelled():
                raise Cancelled()
            fig = Figure(figsize=(PAGE_W, PAGE_H), facecolor="white")
            FigureCanvasAgg(fig)
            renderer = fig.canvas.get_renderer()
            grid = fig.add_gridspec(len(rows_in), len(cols_in), height_ratios=rows_in, width_ratios=cols_in, wspace=0, hspace=0)
            _header(fig, name, sheet, definition["global_filters"], published_at, generated, number, len(sheets), values, notes[0] if cut and number == len(sheets) else "")
            for w in sheet.widgets:
                if cancelled():
                    raise Cancelled()
                r0 = max(0, w["y"] - sheet.base)
                r1 = min(GRID_ROWS, r0 + min(w["h"], GRID_ROWS))
                sub = fig.add_subfigure(grid[1 + 2 * r0:2 * r1, 1 + 2 * w["x"]:2 * (w["x"] + w["w"])])
                try:
                    _draw_widget(sub, w, sheet, results, values, colors, renderer)
                except Cancelled:
                    raise
                except Exception as e:  # noqa: BLE001 - one widget that cannot be drawn must not fail the dashboard
                    widgets.error_card(sub, w, f"This widget could not be drawn: {str(e)[:300]}")
            if not sheet.widgets:
                fig.text(0.5, 0.5, "This page has no widgets", fontsize=9, color=charts.MUTED, ha="center", va="center")
            pdf.savefig(fig)
    for ds_id, result in results.items():
        if isinstance(result, d.Data) and result.truncated:
            ds_name = next((x["name"] for x in definition["datasets"] if x["id"] == ds_id), ds_id)
            notes.append(f"Dataset '{ds_name}' was cut at {len(result.rows):,} rows, so its widgets show partial data")
    return Built(buf.getvalue(), len(sheets), notes)
