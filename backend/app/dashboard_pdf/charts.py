# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Native matplotlib drawings of dashboard charts for the PDF snapshot (light theme). Every function draws one chart on the axes it is
given from the same aggregated numbers the page uses (`app.dashboard_pdf.data`) and returns the legend entries it wants shown."""
import math
from datetime import datetime, timezone
from typing import Any, Callable

import matplotlib
from matplotlib.axes import Axes
from matplotlib.patches import Rectangle
from matplotlib.ticker import FuncFormatter, MaxNLocator

from app.dashboard_pdf import data as d
from app.dashboard_pdf.viz import Viz

INK = "#1f2937"
MUTED = "#6b7280"
GRID = "#e5e7eb"
BORDER = "#d1d5db"
ERROR = "#b42318"
WARN = "#b45309"
FONT = 6.5
Legend = list[tuple[str, str]]  # (label, color)

TABLEAU = ["#4e79a7", "#f28e2c", "#e15759", "#76b7b2", "#59a14f", "#edc949", "#af7aa1", "#ff9da7", "#9c755f", "#bab0ab"]
_THEMES = {
    "light": TABLEAU,
    "dark": ["#66c2a5", "#fc8d62", "#8da0cb", "#e78ac3", "#a6d854", "#ffd92f", "#e5c494", "#b3b3b3", "#ffd92f", "#e5c494"],
    "vibrant": ["#ff3b6b", "#ff9500", "#ffd60a", "#34c759", "#00c7be", "#0a84ff", "#5e5ce6", "#bf5af2", "#ff2d92", "#64d2ff"],
    "pastel": ["#b3e2cd", "#fdcdac", "#cbd5e8", "#f4cae4", "#e6f5c9", "#fff2ae", "#f1e2cc", "#cccccc", "#fbb4ae", "#b3cde3"],
    "colorblind": ["#0072b2", "#e69f00", "#009e73", "#cc79a7", "#56b4e9", "#d55e00", "#f0e442", "#8a8f94"],
}
_SCALES = {  # saved scale id -> (matplotlib colormap, from, to), as charts/palettes.ts ramps them
    "blues": ("Blues", 0.15, 1.0), "greens": ("Greens", 0.15, 1.0), "heat": ("YlOrRd", 0.1, 1.0), "viridis": ("viridis", 0.0, 1.0),
    "purples": ("Purples", 0.15, 1.0), "oranges": ("Oranges", 0.15, 1.0), "greys": ("Greys", 0.15, 1.0), "cividis": ("cividis", 0.0, 1.0),
    "plasma": ("plasma", 0.0, 1.0), "magma": ("magma", 0.0, 1.0), "diverging": ("RdBu", 0.0, 1.0), "rdylbu": ("RdYlBu", 0.0, 1.0),
    "piyg": ("PiYG", 0.0, 1.0), "spectral": ("Spectral", 0.0, 1.0), "brbg": ("BrBG", 0.0, 1.0),
}


def palette(theme: Any) -> list[str]:
    """The series colors of the dashboard theme; the app's own palette (no theme set) is drawn as Tableau."""
    if isinstance(theme, dict):
        colors = theme.get("colors")
        if theme.get("id") == "custom" and isinstance(colors, list):
            valid = [c for c in colors if isinstance(c, str) and len(c) == 7 and c.startswith("#")]
            if valid:
                return valid
        if theme.get("id") in _THEMES:
            return _THEMES[theme["id"]]
        if theme.get("id") == "mono":
            cmap = matplotlib.colormaps["Blues"]
            return [matplotlib.colors.to_hex(cmap(0.8 - 0.4 * i / 7)) for i in range(8)]
    return TABLEAU


def scale_color(scale: str, t: float) -> Any:
    name, lo, hi = _SCALES.get(scale, _SCALES["blues"])
    t = min(1.0, max(0.0, t if math.isfinite(t) else 0.0))
    return matplotlib.colormaps[name](lo + (hi - lo) * t)


def clip(text: str, limit: int) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[: max(1, limit - 1)] + "\u2026"


def axis_fmt(ref: d.Ref | None) -> Callable[[float], str]:
    """Tick formatter: compact in auto mode, otherwise the field's own format (frontend charts/spec.ts axisFormatter)."""
    if ref is None or ref.fmt.type == "auto":
        pre, suf = (ref.fmt.prefix, ref.fmt.suffix) if ref else ("", "")
        return lambda v: f"{pre}{d.compact_number(v)}{suf}"
    return lambda v: d.format_value(v, ref.fmt)


def _color(viz: Viz, colors: list[str], name: str, index: int, order: list[str] | None) -> str:
    fixed = viz.series_colors.get(name)
    if fixed and len(fixed) == 7:
        return fixed
    return colors[(order.index(name) if order and name in order else index) % len(colors)]


def series_order(viz: Viz, data: d.Data) -> list[str]:
    """Series (or slice) names across the whole dataset, so each small multiple colors the same name the same way."""
    single = viz.chart in ("pie", "funnel")
    model = d.build_cartesian(data, viz.x, viz.y[:1] if single else viz.y, None if single else viz.color)
    return model.cats if single else [s.name for s in model.series]


def _style_axes(ax: Axes, grid_axis: str = "y") -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(BORDER)
    ax.tick_params(labelsize=FONT, colors=MUTED, length=2, width=0.5)
    ax.grid(True, axis=grid_axis, color=GRID, linewidth=0.5)
    ax.set_axisbelow(True)


def _axis_titles(ax: Axes, x_title: str, y_title: str) -> None:
    if x_title:
        ax.set_xlabel(clip(x_title, 40), fontsize=FONT, color=MUTED)
    if y_title:
        ax.set_ylabel(clip(y_title, 40), fontsize=FONT, color=MUTED)


def _category_ticks(ax: Axes, labels: list[str], horizontal: bool = False) -> None:
    """Category labels that fit: all of them when they do, else turned 30 degrees, else every nth."""
    n = len(labels)
    fig, box = ax.get_figure(), ax.get_position()
    width_in, height_in = box.width * fig.bbox.width / fig.dpi, box.height * fig.bbox.height / fig.dpi
    widest = min(18, max((len(t) for t in labels), default=1))
    if horizontal:
        step = max(1, math.ceil(n * 0.14 / max(height_in, 0.3)))
        rotate = False
    else:
        flat = widest * 0.062 + 0.1
        rotate = n * flat > width_in
        step = max(1, math.ceil(n * (0.17 if rotate else flat) / max(width_in, 0.3)))
    ticks = list(range(0, n, step))
    texts = [clip(labels[i], 18) for i in ticks]
    if horizontal:
        ax.set_yticks(ticks, texts)
        ax.invert_yaxis()
    else:
        ax.set_xticks(ticks, texts, rotation=30 if rotate else 0, ha="right" if rotate else "center")


def _message(ax: Axes, text: str, color: str = MUTED) -> None:
    ax.set_axis_off()
    ax.text(0.5, 0.5, text, ha="center", va="center", fontsize=FONT + 1, color=color, transform=ax.transAxes, wrap=True)


# ---------------------------------------------------------------- cartesian

def _kind(viz: Viz, s: d.SeriesData) -> str:
    if viz.chart == "combo":
        return viz.series_kind.get(s.ref.field) or ("bar" if viz.y and viz.y[0].field == s.ref.field else "line")
    return "line" if viz.chart == "line" else "area" if viz.chart == "area" else "bar"


def _max_abs(values: list[float | None]) -> float:
    return max([abs(v) for v in values if v is not None] + [0.0])


def draw_cartesian(ax: Axes, viz: Viz, data: d.Data, colors: list[str], order: list[str] | None = None) -> Legend | None:
    model = d.build_cartesian(data, viz.x, viz.y, viz.color)
    if not model.cats or not model.series:
        _message(ax, "No data")
        return None
    n = len(model.cats)
    kinds = [_kind(viz, s) for s in model.series]
    right = [False] * len(kinds)
    if viz.chart == "combo":  # a line whose scale is 10x apart from the bars goes on a right axis
        left_max = max([_max_abs(s.values) for s, k in zip(model.series, kinds) if k != "line"] + [0.0])
        for i, (s, k) in enumerate(zip(model.series, kinds)):
            if k == "line" and left_max > 0:
                m = _max_abs(s.values)
                right[i] = m > 0 and (m / left_max > 10 or m / left_max < 0.1)
    stacking = viz.stacking if viz.stacking in ("stacked", "percent") else "none"
    stack_bars = stacking != "none" and viz.chart in ("bar", "area", "combo")
    horizontal = viz.swap_axes and viz.chart == "bar"
    xs = list(range(n))
    percent = stacking == "percent" and viz.chart in ("bar", "area")
    values = [[v if v is not None else float("nan") for v in s.values] for s in model.series]
    if percent:
        for c in range(n):
            total = sum(abs(values[i][c]) for i in range(len(values)) if not math.isnan(values[i][c]))
            for i in range(len(values)):
                values[i][c] = values[i][c] / total * 100 if total and not math.isnan(values[i][c]) else values[i][c]

    twin = ax.twinx() if any(right) else None
    bar_idx = [i for i, k in enumerate(kinds) if k == "bar"]
    group = 1 if stack_bars else max(1, len(bar_idx))
    bar_w = 0.8 / group
    pos_base, neg_base = [0.0] * n, [0.0] * n
    area_base = [0.0] * n
    legend: Legend = []
    for i, s in enumerate(model.series):
        color = _color(viz, colors, s.name, i, order)
        legend.append((s.name, color))
        target = twin if right[i] and twin is not None else ax
        vals = values[i]
        if kinds[i] == "bar":
            slot = 0 if stack_bars else bar_idx.index(i)
            offset = (slot - (group - 1) / 2) * bar_w
            clean = [0.0 if math.isnan(v) else v for v in vals]
            if stack_bars:
                bottoms = [pos_base[c] if clean[c] >= 0 else neg_base[c] for c in range(n)]
                for c in range(n):
                    (pos_base if clean[c] >= 0 else neg_base)[c] += clean[c]
            else:
                bottoms = [0.0] * n
            if horizontal:
                bars = target.barh([x + offset for x in xs], clean, height=bar_w, left=bottoms, color=color, linewidth=0)
            else:
                bars = target.bar([x + offset for x in xs], clean, width=bar_w, bottom=bottoms, color=color, linewidth=0)
            if viz.labels and n * len(bar_idx) <= 40:
                target.bar_label(bars, labels=[d.format_value(v, s.ref.fmt) if not math.isnan(v) and not percent else ("" if math.isnan(v) else f"{v:.0f}%") for v in vals],
                                 fontsize=5, color=MUTED, padding=1, label_type="center" if stack_bars else "edge")
        elif kinds[i] == "area":
            stacked_area = viz.chart == "area" and stacking != "none"
            low = area_base[:] if stacked_area else [0.0] * n
            clean = [0.0 if math.isnan(v) else v for v in vals]
            top = [low[c] + clean[c] for c in range(n)]
            target.fill_between(xs, low, top, color=color, alpha=0.45, linewidth=0)
            target.plot(xs, top, color=color, linewidth=1.1)
            if stacked_area:
                area_base = top
        else:
            target.plot(xs, vals, color=color, linewidth=1.3, marker="o" if n <= 30 else None, markersize=2.2)
            if viz.labels and n <= 20:
                for c in range(n):
                    if not math.isnan(vals[c]):
                        target.annotate(d.format_value(model.series[i].values[c], s.ref.fmt), (xs[c], vals[c]), textcoords="offset points", xytext=(0, 3), ha="center", fontsize=5, color=MUTED)
    left_refs = [s.ref for s, r in zip(model.series, right) if not r]
    left_ref = left_refs[0] if left_refs else None
    value_axis = ax.xaxis if horizontal else ax.yaxis
    value_axis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.0f}%" if percent else axis_fmt(left_ref)(v)))
    value_axis.set_major_locator(MaxNLocator(nbins=6))
    if twin is not None:
        twin.yaxis.set_major_formatter(FuncFormatter(lambda v, _: axis_fmt(next(s.ref for s, r in zip(model.series, right) if r))(v)))
        twin.tick_params(labelsize=FONT, colors=MUTED, length=2, width=0.5)
        for side in ("top", "left"):
            twin.spines[side].set_visible(False)
        twin.spines["right"].set_color(BORDER)
    _style_axes(ax, "x" if horizontal else "y")
    _category_ticks(ax, model.cats, horizontal)
    lo, hi = viz.y_min, viz.y_max
    if viz.y_log:
        (ax.set_xscale if horizontal else ax.set_yscale)("log")
    if lo is not None or hi is not None:
        (ax.set_xlim if horizontal else ax.set_ylim)(lo, hi)
    if horizontal:
        ax.set_ylim(n - 0.5, -0.5)
    else:
        ax.set_xlim(-0.6, n - 0.4)
    x_title = viz.x_title or (viz.x.name if viz.x else "")
    y_title = viz.y_title or (viz.y[0].name if len(viz.y) == 1 else "")
    _axis_titles(ax, y_title if horizontal else x_title, x_title if horizontal else y_title)
    return legend if len(model.series) > 1 else None


# ---------------------------------------------------------------- scatter, pie, funnel, histogram, heatmap, box

def draw_scatter(ax: Axes, viz: Viz, data: d.Data, colors: list[str], order: list[str] | None = None) -> Legend | None:
    y = viz.y[0] if viz.y else None
    groups, temporal = d.build_scatter(data, viz.x, y, viz.color, viz.size)
    if not groups or viz.x is None or y is None:
        _message(ax, "No data")
        return None
    sizes = [p[2] for g in groups for p in g.points if p[2] is not None]
    lo, hi = (min(sizes), max(sizes)) if sizes else (0.0, 0.0)
    legend: Legend = []
    for i, g in enumerate(groups):
        name = g.name or y.name
        color = _color(viz, colors, name, i, order)
        area = [10.0 if p[2] is None or hi == lo else 6 + 44 * (p[2] - lo) / (hi - lo) for p in g.points]
        ax.scatter([p[0] for p in g.points], [p[1] for p in g.points], s=area, color=color, alpha=0.7, linewidth=0)
        legend.append((name, color))
    _style_axes(ax, "both")
    if temporal:
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: datetime.fromtimestamp(v, timezone.utc).strftime("%b %-d, %Y")))
    else:
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: axis_fmt(viz.x)(v)))
    ax.xaxis.set_major_locator(MaxNLocator(nbins=6))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: axis_fmt(y)(v)))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6))
    if viz.y_log:
        ax.set_yscale("log")
    if viz.y_min is not None or viz.y_max is not None:
        ax.set_ylim(viz.y_min, viz.y_max)
    _axis_titles(ax, viz.x_title or viz.x.name, viz.y_title or y.name)
    return legend if len(groups) > 1 else None


def draw_pie(ax: Axes, viz: Viz, data: d.Data, colors: list[str], order: list[str] | None = None) -> Legend | None:
    model = d.build_cartesian(data, viz.x, viz.y[:1], None)
    if not model.series:
        _message(ax, "No data")
        return None
    s = model.series[0]
    slices = [(c, v, i) for i, (c, v) in enumerate(zip(model.cats, s.values)) if v is not None and v > 0]
    if not slices:
        _message(ax, "No data")
        return None
    total = sum(v for _, v, _ in slices)
    cols = [_color(viz, colors, c, i, order) for c, _, i in slices]
    ax.pie([v for _, v, _ in slices], colors=cols, startangle=90, counterclock=False, wedgeprops={"edgecolor": "white", "linewidth": 0.8},
           autopct=(lambda p: f"{p:.0f}%" if p >= 4 else "") if viz.labels or len(slices) <= 8 else None, pctdistance=0.72,
           textprops={"fontsize": 5.5, "color": "white"})
    ax.set_aspect("equal")
    return [(f"{clip(c, 22)} ({d.format_value(v, s.ref.fmt)}, {v / total * 100:.0f}%)", col) for (c, v, _), col in zip(slices, cols)][:14]


def draw_funnel(ax: Axes, viz: Viz, data: d.Data, colors: list[str], order: list[str] | None = None) -> Legend | None:
    model = d.build_cartesian(data, viz.x, viz.y[:1], None)
    if not model.series or not model.cats:
        _message(ax, "No data")
        return None
    s = model.series[0]
    values = [max(0.0, v or 0.0) for v in s.values]
    top = max(values)
    if top <= 0:
        _message(ax, "No data")
        return None
    n = len(values)
    for i, (c, v) in enumerate(zip(model.cats, values)):
        ax.barh(i, v, left=-v / 2, height=0.86, color=_color(viz, colors, c, i, order), linewidth=0)
        pct = f" ({v / values[0] * 100:.0f}%)" if values[0] > 0 and i > 0 else ""
        ax.text(0, i, f"{clip(c, 24)}: {d.format_value(v, s.ref.fmt)}{pct}", ha="center", va="center", fontsize=5.8, color=INK if v / top < 0.45 else "white",
                bbox={"facecolor": "white", "alpha": 0.65, "edgecolor": "none", "pad": 0.8} if v / top < 0.45 else None)
    ax.set_ylim(n - 0.5, -0.5)
    ax.set_xlim(-top / 2 * 1.02, top / 2 * 1.02)
    ax.set_axis_off()
    return None


def draw_histogram(ax: Axes, viz: Viz, data: d.Data, colors: list[str], order: list[str] | None = None) -> Legend | None:
    bins = d.build_histogram(data, viz.x, viz.bins)
    if not bins or viz.x is None:
        _message(ax, "No data")
        return None
    color = _color(viz, colors, "Count", 0, order)
    ax.bar([(b.lo + b.hi) / 2 for b in bins], [b.count for b in bins], width=[(b.hi - b.lo) * 0.96 for b in bins], color=color, linewidth=0)
    if viz.labels and len(bins) <= 30:
        for b in bins:
            ax.annotate(str(b.count), ((b.lo + b.hi) / 2, b.count), textcoords="offset points", xytext=(0, 2), ha="center", fontsize=5, color=MUTED)
    _style_axes(ax)
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: axis_fmt(viz.x)(v)))
    ax.xaxis.set_major_locator(MaxNLocator(nbins=6))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
    if viz.y_log:
        ax.set_yscale("log")
    if viz.y_min is not None or viz.y_max is not None:
        ax.set_ylim(viz.y_min, viz.y_max)
    _axis_titles(ax, viz.x_title or viz.x.name, viz.y_title or "Count")
    return None


def draw_heatmap(ax: Axes, viz: Viz, data: d.Data, colors: list[str], order: list[str] | None = None) -> Legend | None:
    y = viz.y[0] if viz.y else None
    hm = d.build_heatmap(data, viz.x, y, viz.color)
    if not hm.xs or not hm.ys or viz.x is None or y is None:
        _message(ax, "No data")
        return None
    span = hm.hi - hm.lo
    colored = viz.color is not None and d.has_field(data, viz.color)
    ax.set_xlim(-0.5, len(hm.xs) - 0.5)
    ax.set_ylim(len(hm.ys) - 0.5, -0.5)
    for yi, line in enumerate(hm.cells):
        for xi, v in enumerate(line):
            if not hm.present[yi][xi] or (colored and v is None):
                continue
            t = 0.5 if not colored or span == 0 else (v - hm.lo) / span
            ax.add_patch(Rectangle((xi - 0.5, yi - 0.5), 1, 1, facecolor=scale_color(viz.color_scheme, t), edgecolor="white", linewidth=0.4))
            if viz.labels and len(hm.xs) * len(hm.ys) <= 150 and v is not None and viz.color is not None:
                ax.text(xi, yi, d.format_value(v, viz.color.fmt), ha="center", va="center", fontsize=4.8, color="white" if t > 0.55 else INK)
    ax.set_xticks(range(len(hm.xs)), [clip(x, 14) for x in hm.xs], rotation=30 if len(hm.xs) > 5 else 0, ha="right" if len(hm.xs) > 5 else "center")
    ax.set_yticks(range(len(hm.ys)), [clip(t, 14) for t in hm.ys])
    ax.tick_params(labelsize=FONT, colors=MUTED, length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)
    if colored and viz.legend != "hidden" and span > 0:
        norm = matplotlib.colors.Normalize(hm.lo, hm.hi)
        cmap = matplotlib.colors.LinearSegmentedColormap.from_list("scale", [scale_color(viz.color_scheme, i / 8) for i in range(9)])
        bar = ax.get_figure().colorbar(matplotlib.cm.ScalarMappable(norm, cmap), ax=ax, shrink=0.8, aspect=18, pad=0.02)
        bar.ax.tick_params(labelsize=FONT - 1, colors=MUTED, length=2, width=0.4)
        bar.outline.set_visible(False)
        bar.formatter = FuncFormatter(lambda v, _: d.format_value(v, viz.color.fmt) if viz.color else str(v))
        bar.update_ticks()
    _axis_titles(ax, viz.x_title or viz.x.name, viz.y_title or y.name)
    return None


def draw_box(ax: Axes, viz: Viz, data: d.Data, colors: list[str], order: list[str] | None = None) -> Legend | None:
    y = viz.y[0] if viz.y else None
    box = d.build_box(data, viz.x, y)
    if not box.categories or y is None:
        _message(ax, "No data")
        return None
    color = _color(viz, colors, y.name, 0, order)
    stats = []
    for i, (lo, q1, med, q3, hi) in enumerate(box.boxes):
        stats.append({"whislo": lo, "q1": q1, "med": med, "q3": q3, "whishi": hi, "fliers": [v for idx, v in box.outliers if idx == i]})
    ax.bxp(stats, positions=range(len(stats)), widths=0.5, patch_artist=True, showfliers=True,
           boxprops={"facecolor": color, "alpha": 0.55, "edgecolor": color, "linewidth": 0.8}, medianprops={"color": INK, "linewidth": 1},
           whiskerprops={"color": color, "linewidth": 0.8}, capprops={"color": color, "linewidth": 0.8},
           flierprops={"marker": "o", "markersize": 2, "markerfacecolor": color, "markeredgecolor": color, "alpha": 0.6})
    _style_axes(ax)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: axis_fmt(y)(v)))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6))
    _category_ticks(ax, box.categories)
    if viz.y_log:
        ax.set_yscale("log")
    if viz.y_min is not None or viz.y_max is not None:
        ax.set_ylim(viz.y_min, viz.y_max)
    _axis_titles(ax, viz.x_title or (viz.x.name if viz.x else ""), viz.y_title or y.name)
    return None


DRAWERS: dict[str, Callable[..., Legend | None]] = {
    "bar": draw_cartesian, "line": draw_cartesian, "area": draw_cartesian, "combo": draw_cartesian, "scatter": draw_scatter,
    "pie": draw_pie, "funnel": draw_funnel, "histogram": draw_histogram, "heatmap": draw_heatmap, "box": draw_box,
}
FACETABLE = ("bar", "line", "area", "combo", "scatter", "pie", "funnel", "histogram", "heatmap", "box")
