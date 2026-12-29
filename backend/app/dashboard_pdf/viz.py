# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reading a saved dashboard definition the way the page does (frontend/src/components/dashboards/normalize.ts and filters.ts):
defaults for every visualization field, the legacy single page shape, dataset parameters from filter selections, and the
table a visualization is shown as when the PDF has no native drawing for its chart type."""
import re
from dataclasses import dataclass, field
from typing import Any

from app.dashboard_pdf import data as d

GRID_COLS = 6
NATIVE_CHARTS = ("bar", "line", "area", "combo", "scatter", "pie", "heatmap", "histogram", "funnel", "box", "counter", "table", "pivot")
CHART_LABELS = {"treemap": "Treemap", "sankey": "Sankey", "sunburst": "Sunburst", "wordcloud": "Word cloud", "map": "Map", "cohort": "Cohort"}
MAX_FALLBACK_ROWS = 5000  # grouped rows kept before the table is cut to what fits on the page
_PARAM = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|/\*[\s\S]*?\*/|::""")
_PARAM_NAME = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")


@dataclass
class Viz:
    chart: str = "bar"
    x: d.Ref | None = None
    y: list[d.Ref] = field(default_factory=list)
    series_kind: dict[str, str] = field(default_factory=dict)
    color: d.Ref | None = None
    size: d.Ref | None = None
    facet: d.Ref | None = None
    labels: bool = False
    stacking: str = "grouped"
    swap_axes: bool = False
    color_scheme: str = "blues"
    series_colors: dict[str, str] = field(default_factory=dict)
    x_title: str = ""
    y_title: str = ""
    y_min: float | None = None
    y_max: float | None = None
    y_log: bool = False
    legend: str = "auto"
    bins: Any = 10
    counter_row: str = "first"
    counter_compare: d.Ref | None = None
    columns: list[dict[str, Any]] = field(default_factory=list)
    pivot_rows: list[d.Ref] = field(default_factory=list)
    pivot_cols: list[d.Ref] = field(default_factory=list)
    pivot_values: list[d.Ref] = field(default_factory=list)
    pivot_totals: bool = False
    levels: list[d.Ref] = field(default_factory=list)  # sunburst rings, outer first
    region: d.Ref | None = None  # map: the region key of a choropleth, or the label of a point
    lat: d.Ref | None = None
    lon: d.Ref | None = None


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def parse_viz(raw: Any) -> Viz:
    """A visualization with the page's defaults for whatever the saved definition leaves out."""
    if not isinstance(raw, dict):
        return Viz()
    ys = raw.get("y")
    agg = raw.get("agg") if isinstance(raw.get("agg"), str) else "none"
    legacy = isinstance(raw.get("x"), str) or (isinstance(ys, list) and ys and all(isinstance(i, str) for i in ys))
    if legacy:  # x and y are column names and one aggregate applies to every y
        x = d.Ref(raw["x"]) if isinstance(raw.get("x"), str) and raw["x"] else None
        return Viz(chart=d._str(raw.get("chart"), "bar"), x=x, y=[d.Ref(i, agg) for i in ys if isinstance(i, str)] if isinstance(ys, list) else [])
    kinds = raw.get("series_kind")
    colors = raw.get("series_colors")
    cols = raw.get("columns")
    return Viz(
        chart=d._str(raw.get("chart"), "bar"), x=d.parse_ref(raw.get("x")), y=d.parse_refs(ys), color=d.parse_ref(raw.get("color")),
        series_kind={k: v for k, v in kinds.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(kinds, dict) else {},
        size=d.parse_ref(raw.get("size")), facet=d.parse_ref(raw.get("facet")), labels=raw.get("labels") is True,
        stacking=d._str(raw.get("stacking"), "grouped"), swap_axes=raw.get("swap_axes") is True, color_scheme=d._str(raw.get("color_scheme"), "blues"),
        series_colors={k: v for k, v in colors.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(colors, dict) else {},
        x_title=d._str(raw.get("x_title")), y_title=d._str(raw.get("y_title")), y_min=_num(raw.get("y_min")), y_max=_num(raw.get("y_max")),
        y_log=raw.get("y_log") is True, legend=d._str(raw.get("legend"), "auto"), bins=raw.get("bins", 10),
        counter_row=d._str(raw.get("counter_row"), "first"), counter_compare=d.parse_ref(raw.get("counter_compare")),
        columns=[c for c in cols if isinstance(c, dict)] if isinstance(cols, list) else [],
        pivot_rows=d.parse_refs(raw.get("pivot_rows")), pivot_cols=d.parse_refs(raw.get("pivot_cols")),
        pivot_values=d.parse_refs(raw.get("pivot_values")), pivot_totals=raw.get("pivot_totals") is True,
        levels=d.parse_refs(raw.get("levels")), region=d.parse_ref(raw.get("region")), lat=d.parse_ref(raw.get("lat")), lon=d.parse_ref(raw.get("lon")))


def sql_param_names(sql: str) -> list[str]:
    return list(dict.fromkeys(_PARAM_NAME.findall(_PARAM.sub(" ", sql))))


def _legacy_filter(raw: dict[str, Any], datasets: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(raw.get("control"), str):
        return raw
    param = d._str(raw.get("param"))
    bindings: list[dict[str, Any]] = []
    ds_id, col = d._str(raw.get("options_dataset_id")), d._str(raw.get("options_column"))
    if raw["control"] == "dropdown" and ds_id and col:
        bindings.append({"kind": "field", "dataset_id": ds_id, "field": col})
    if param:
        bindings += [{"kind": "param", "dataset_id": ds["id"], "param": param} for ds in datasets if param in sql_param_names(ds["sql"])]
    return {"kind": "single" if raw["control"] == "dropdown" else "text", "bindings": bindings, "allow_all": True, "cascade": True, "default": d._str(raw.get("default"))}


def _int(v: Any, default: int) -> int:
    return round(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else default


def _widget(raw: dict[str, Any], datasets: list[dict[str, Any]], legacy: bool) -> dict[str, Any]:
    kind = d._str(raw.get("type"), "text")
    title = d._str(raw.get("title"))
    w: dict[str, Any] = {
        "id": d._str(raw.get("id")), "type": kind, "title": title,
        "show_title": raw["show_title"] if isinstance(raw.get("show_title"), bool) else title.strip() != "",
        "description": d._str(raw.get("description")), "show_description": raw.get("show_description") is True,
        "x": _int(raw.get("x"), 0), "y": _int(raw.get("y"), 0), "w": _int(raw.get("w"), 3), "h": _int(raw.get("h"), 4)}
    if legacy:
        w["x"] = min(GRID_COLS - 1, w["x"] // 2)
        w["w"] = max(1, min(GRID_COLS - w["x"], round(w["w"] / 2)))
        w["y"] = round(w["y"] * 40 / 60)
        w["h"] = max(1, round(w["h"] * 40 / 60))
    w["w"] = max(1, min(GRID_COLS, w["w"]))
    w["x"] = max(0, min(GRID_COLS - w["w"], w["x"]))
    w["h"] = max(1, w["h"])
    if isinstance(raw.get("dataset_id"), str) and any(ds["id"] == raw["dataset_id"] for ds in datasets):
        w["dataset_id"] = raw["dataset_id"]
    if kind == "visualization":
        w["viz"] = parse_viz(raw.get("viz"))
    if kind == "text":
        w["text"] = d._str(raw.get("text"))
    if kind == "image":
        img = raw.get("image") if isinstance(raw.get("image"), dict) else {}
        w["image"] = {"url": d._str(img.get("url")), "alt": d._str(img.get("alt"))}
    if kind == "filter":
        f = raw.get("filter")
        w["filter"] = _legacy_filter(f, datasets) if isinstance(f, dict) else {"kind": "single", "bindings": [], "allow_all": True, "cascade": True, "default": ""}
    return w


def normalize(raw: Any) -> dict[str, Any]:
    """A stored definition of either version as {datasets, pages: [{id, name, widgets}], global_filters, settings}."""
    raw = raw if isinstance(raw, dict) else {}
    legacy = raw.get("version") != 2
    datasets = []
    for ds in raw.get("datasets") or []:
        if isinstance(ds, dict) and isinstance(ds.get("id"), str):
            params = ds.get("params") if isinstance(ds.get("params"), list) else []
            if legacy:
                params = [{"name": n, "type": "string", "default": "", "multiple": False} for n in sql_param_names(d._str(ds.get("sql")))]
            datasets.append({"id": ds["id"], "name": d._str(ds.get("name"), "Untitled dataset"), "sql": d._str(ds.get("sql")),
                             "catalog": d._str(ds.get("catalog")), "schema": d._str(ds.get("schema")), "params": params})
    if legacy:
        widgets = [_widget(w, datasets, True) for w in raw.get("widgets") or [] if isinstance(w, dict)]
        for w in widgets:  # a legacy filter kept its default on the filter: mirror it into the dataset parameters
            for b in (w.get("filter") or {}).get("bindings", []):
                if b.get("kind") == "param":
                    ds = next((x for x in datasets if x["id"] == b["dataset_id"]), None)
                    p = next((q for q in ds["params"] if q["name"] == b["param"]), None) if ds else None
                    if p is not None:
                        p["default"] = w["filter"].get("default", "")
        pages = [{"id": "page-1", "name": "Untitled page", "widgets": widgets}]
    else:
        pages = [{"id": d._str(p.get("id")), "name": d._str(p.get("name"), "Untitled page"),
                  "widgets": [_widget(w, datasets, False) for w in p.get("widgets") or [] if isinstance(w, dict)]}
                 for p in raw.get("pages") or [] if isinstance(p, dict)]
    globals_ = [_widget(w, datasets, False) for w in raw.get("global_filters") or [] if isinstance(w, dict)]
    settings = raw.get("settings") if isinstance(raw.get("settings"), dict) else {}
    return {"datasets": datasets, "pages": pages or [{"id": "page-1", "name": "Untitled page", "widgets": []}], "global_filters": globals_, "settings": settings}


def all_filters(definition: dict[str, Any]) -> list[dict[str, Any]]:
    return [*definition["global_filters"], *(w for p in definition["pages"] for w in p["widgets"] if w["type"] == "filter" and w.get("filter"))]


def page_filters(definition: dict[str, Any], page: dict[str, Any]) -> list[dict[str, Any]]:
    return [*definition["global_filters"], *(w for w in page["widgets"] if w["type"] == "filter" and w.get("filter"))]


def effective_values(definition: dict[str, Any], supplied: dict[str, Any]) -> dict[str, Any]:
    """The selection of every filter widget: what was supplied, else its saved default."""
    return {w["id"]: d.filter_value(w, supplied) for w in all_filters(definition)}


def _coerce(ptype: str, raw: str) -> Any:
    if ptype == "number":
        return None if raw.strip() == "" else _to_number(raw)
    if ptype == "boolean":
        return raw == "true"
    return raw


def _to_number(raw: str) -> Any:
    n = d.to_number(raw)
    return raw if n is None else int(n) if n.is_integer() else n


def dataset_params(ds: dict[str, Any], filters: list[dict[str, Any]], values: dict[str, Any]) -> dict[str, Any]:
    """Parameter values filter selections override on a dataset (the declared defaults come from `merge_params`)."""
    out: dict[str, Any] = {}
    for w in filters:
        f = w.get("filter") or {}
        v = d.filter_value(w, values)
        if v is None or d.is_empty(v):
            continue
        for b in f.get("bindings", []):
            if b.get("kind") != "param" or b.get("dataset_id") != ds["id"]:
                continue
            p = next((q for q in ds["params"] if q["name"] == b.get("param")), None)
            if p is None:
                continue
            multiple, ptype = p.get("multiple", False), p.get("type", "string")
            if isinstance(v, list):
                out[p["name"]] = v if multiple else (v[0] if v else None)
            else:
                out[p["name"]] = [v] if multiple else _coerce(ptype, v)
    return out


def needed_datasets(definition: dict[str, Any], pages: list[dict[str, Any]]) -> set[str]:
    ids: set[str] = set()
    for w in [*definition["global_filters"], *(w for p in pages for w in p["widgets"])]:
        if w["type"] == "visualization" and w.get("dataset_id"):
            ids.add(w["dataset_id"])
        if w["type"] == "filter":
            ids.update(b["dataset_id"] for b in (w.get("filter") or {}).get("bindings", []) if isinstance(b.get("dataset_id"), str))
    return ids


def is_native(viz: Viz) -> bool:
    return viz.chart in NATIVE_CHARTS


def chart_label(viz: Viz) -> str:
    return CHART_LABELS.get(viz.chart, viz.chart.replace("_", " ").capitalize())


def encoded_table(viz: Viz, data: d.Data) -> tuple[list[str], list[list[str]], list[bool]]:
    """The rows a chart without a native PDF drawing stands for: the encoded fields, grouped on the category fields when any
    encoding aggregates (so a treemap or sankey lists its rectangles and flows), otherwise the raw rows of those fields.
    Returns (headers, rows as text, right aligned flags)."""
    refs: list[d.Ref] = []
    for r in (viz.x, *viz.levels, viz.region, viz.lat, viz.lon, viz.color, *viz.y, viz.size):
        if r is not None and d.has_field(data, r) and all(r.field != q.field or r.agg != q.agg for q in refs):
            refs.append(r)
    if not refs:
        refs = [d.Ref(c) for c in data.columns]
    headers = [r.name for r in refs]
    idx = [data.index(r.field) for r in refs]
    aggregated = any(r.agg != "none" for r in refs)
    rows: list[list[Any]] = []
    if aggregated:
        keys = [i for i, r in enumerate(refs) if r.agg == "none"]
        groups: dict[str, list[int]] = {}
        for n, row in enumerate(data.rows):
            groups.setdefault(d.SEP.join(d.bin_key(row[idx[i]], refs[i].bin) for i in keys), []).append(n)
        for members in groups.values():
            first = data.rows[members[0]]
            line: list[Any] = []
            for i, r in enumerate(refs):
                if r.agg == "none":
                    line.append(d.cat_label(d.bin_key(first[idx[i]], r.bin), first[idx[i]], r) if r.bin != "none" else first[idx[i]])
                else:
                    line.append(d.apply_agg([data.rows[m][idx[i]] for m in members], r.agg))
            rows.append(line)
        sort_at = next((i for i, r in enumerate(refs) if r.agg != "none"), None)
        if sort_at is not None:
            rows.sort(key=lambda line: (line[sort_at] is None, -(line[sort_at] or 0)))
        rows = rows[:MAX_FALLBACK_ROWS]
    else:
        rows = [[row[i] for i in idx] for row in data.rows[:MAX_FALLBACK_ROWS]]
    text = [[d.format_value(v, refs[i].fmt) if refs[i].fmt.type != "auto" or not isinstance(v, str) else v for i, v in enumerate(line)] for line in rows]
    right = [d.value_kind([line[i] for line in rows[:200]]) == "num" for i in range(len(refs))]
    return headers, text, right
