# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Dashboard files: the Databricks `.lvdash.json` shape in both directions.

Export writes what Databricks reads (docs.databricks.com/gcp/en/dashboards/automate/import-export and the Lakeview `serialized_dashboard` schema): `datasets` with
`name`, `displayName`, `queryLines` and `parameters`, and `pages` with `name`, `displayName`, `pageType` and a `layout` of `{widget, position}` entries on the 6 column
grid (a page without `layoutVersion`; Databricks' newer `GRID_V1` pages are 12 columns wide and are scaled to 6 on import). A widget is a `spec` with `version`,
`widgetType`, `encodings` and `frame` plus the `queries` that feed it, or a `multilineTextboxSpec`. What the file cannot carry is returned as notes.

Import reads that shape (older files with a `query` string instead of `queryLines` too, a page without `pageType`, and the Lakeview API envelope with
`serialized_dashboard`) and the Lakehouse export this application wrote before it spoke Databricks. Whatever cannot be mapped is returned in a `not_imported` list
(left out) or an `adjusted` list (kept, but changed), each entry `{item, reason}`: nothing is dropped without being named.
Errors are ValueError (400) with a message for the person who picked the file.
"""
import json
import re
from typing import Any

from app.stores import dashboards as store

OWN_FORMAT = "lakehouse-dashboard"  # the file this application wrote before it spoke Databricks
OWN_VERSION = 1
MAX_FILE_BYTES = 5_000_000
MAX_ID = 60  # Databricks: a widget name is at most 60 characters of letters, digits, hyphens and underscores
_SAFE_ID = re.compile(r"[^A-Za-z0-9_-]+")

_GRID_COLUMNS = {None: 6, "GRID_V1": 12}  # `layoutVersion` -> columns; Databricks writes no version for the original 6 column grid
_PAGE_CANVAS, _PAGE_FILTERS = "PAGE_TYPE_CANVAS", "PAGE_TYPE_GLOBAL_FILTERS"
_PARAM_IN = {"STRING": "string", "INTEGER": "number", "DECIMAL": "number", "FLOAT": "number", "DOUBLE": "number", "BIGINT": "number", "DATE": "date", "DATETIME": "datetime",
             "TIMESTAMP": "datetime", "BOOLEAN": "boolean"}
_PARAM_OUT = {"string": "STRING", "number": "DECIMAL", "date": "DATE", "datetime": "DATETIME", "boolean": "BOOLEAN"}
_FILTER_IN = {"filter-single-select": "single", "filter-multi-select": "multiple", "filter-date-picker": "date", "filter-date-range-picker": "date_range",
              "filter-text-entry": "text", "range-slider": "range"}
_FILTER_OUT = {v: k for k, v in _FILTER_IN.items()}
_BINS = ("YEAR", "QUARTER", "MONTH", "WEEK", "DAY", "HOUR")
_BIN_NAME = {"year": "yearly", "quarter": "quarterly", "month": "monthly", "week": "weekly", "day": "daily", "hour": "hourly"}
_SPEC_VERSION = {"counter": 2, "table": 2, "bar": 3, "line": 3, "area": 3, "pie": 3, "scatter": 3, "heatmap": 3, "histogram": 3, "pivot": 3, "combo": 1, "funnel": 1, "box": 1,
                 "sankey": 1}
_CHART_IN = {"counter", "table", "bar", "line", "area", "pie", "scatter", "heatmap", "histogram", "pivot", "combo", "funnel", "box", "sankey"}
_AGGS = ("sum", "avg", "min", "max", "median", "count")

_COL = r"`((?:[^`]|``)+)`"
_PLAIN = re.compile(rf"^{_COL}$")
_AGG = re.compile(rf"^(SUM|AVG|MIN|MAX|MEDIAN|COUNT)\(\s*{_COL}\s*\)$", re.I)
_DISTINCT = re.compile(rf"^COUNT\(\s*DISTINCT\s+{_COL}\s*\)$", re.I)
_STAR = re.compile(r"^COUNT\(\s*(?:`\*`|\*|1)\s*\)$", re.I)
_TRUNC = re.compile(rf"^DATE_TRUNC\(\s*[\"']?({'|'.join(_BINS)})[\"']?\s*,\s*{_COL}\s*\)$", re.I)
_BIN_FLOOR = re.compile(rf"^BIN_FLOOR\(\s*{_COL}\s*,\s*([0-9.]+)\s*\)$", re.I)

# What a widget can carry that this application has no place for, by the key Databricks stores it under. Named when present, never silently dropped.
_FEATURES = {"annotations": "annotations", "colorRamp": "color ramps", "mappings": "color or value mappings", "style": "conditional styles", "formatTemplate": "format templates",
             "facet": "facets", "extraTooltip": "extra tooltips", "linkUrlTemplate": "links"}


class _Report:
    def __init__(self) -> None:
        self.not_imported: list[dict[str, str]] = []
        self.adjusted: list[dict[str, str]] = []

    def skip(self, item: str, reason: str) -> None:
        entry = {"item": item, "reason": reason}
        if entry not in self.not_imported:
            self.not_imported.append(entry)

    def adjust(self, item: str, reason: str) -> None:
        entry = {"item": item, "reason": reason}
        if entry not in self.adjusted:
            self.adjusted.append(entry)

    def dump(self) -> dict[str, list[dict[str, str]]]:
        return {"not_imported": self.not_imported, "adjusted": self.adjusted}


class _Unmapped(Exception):
    """A widget (or part of one) this application cannot show; the message is the reason given to the person."""


def _text(v: Any, default: str = "") -> str:
    return v if isinstance(v, str) else default


def _obj(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else []


def _unique(raw: str, taken: set[str], fallback: str) -> str:
    """A Databricks name or an id of ours as a unique id: letters, digits, hyphens and underscores, at most MAX_ID characters, numbered when taken."""
    base = _SAFE_ID.sub("-", raw).strip("-")[:MAX_ID] or fallback
    out, n = base, 2
    while out in taken:
        out = f"{base[:MAX_ID - len(str(n)) - 1]}-{n}"
        n += 1
    taken.add(out)
    return out


def _fmt_default() -> dict[str, Any]:
    return {"type": "auto", "decimals": None, "thousands": True, "prefix": "", "suffix": ""}


def _ref(col: str, agg: str = "none", bin_: str = "none", label: str = "") -> dict[str, Any]:
    return {"field": col, "agg": agg, "label": label, "sort": "none", "bin": bin_, "format": _fmt_default()}


def _parse_expression(expr: str) -> dict[str, Any] | None:
    """{col, agg, bin, width} for the expressions a widget query may hold (docs: column, SUM/AVG/COUNT/COUNT DISTINCT/MIN/MAX/MEDIAN of a column, DATE_TRUNC, BIN_FLOOR,
    COUNT(*)); None for anything else."""
    e = expr.strip()
    if m := _PLAIN.match(e):
        return {"col": m.group(1).replace("``", "`"), "agg": "none", "bin": "none"}
    if m := _DISTINCT.match(e):
        return {"col": m.group(1).replace("``", "`"), "agg": "countdistinct", "bin": "none"}
    if _STAR.match(e):
        return {"col": None, "agg": "count", "bin": "none"}
    if m := _AGG.match(e):
        return {"col": m.group(2).replace("``", "`"), "agg": m.group(1).lower(), "bin": "none"}
    if m := _TRUNC.match(e):
        return {"col": m.group(2).replace("``", "`"), "agg": "none", "bin": m.group(1).lower()}
    if m := _BIN_FLOOR.match(e):
        return {"col": m.group(1).replace("``", "`"), "agg": "none", "bin": "none", "width": float(m.group(2))}
    return None


def _scan(node: Any, found: set[str]) -> None:
    """Collects the names of the features in `_FEATURES` that appear anywhere below `node` with a value."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in _FEATURES and v not in (None, [], {}, "", False) and not (k == "linkUrlTemplate" and v == "{{ @ }}"):
                found.add(_FEATURES[k])
            _scan(v, found)
    elif isinstance(node, list):
        for v in node:
            _scan(v, found)


# ====================================================================================================================================================
# import
# ====================================================================================================================================================

def read_file(content: Any) -> dict[str, Any]:
    """The dashboard in `content` (a file's text or its parsed JSON): {name, source, definition, report}. `name` is the dashboard name the file carries (None for a plain
    `.lvdash.json`, whose name is the file name); `source` is `databricks` or `lakehouse`."""
    if isinstance(content, str):
        if len(content.encode("utf-8", "replace")) > MAX_FILE_BYTES:
            raise ValueError(f"The file is larger than {MAX_FILE_BYTES // 1_000_000} MB, which is more than a dashboard can be")
        try:
            content = json.loads(content)
        except (ValueError, RecursionError) as e:
            raise ValueError("The file is not valid JSON, so it cannot be imported") from e
    if not isinstance(content, dict):
        raise ValueError("The file is not a dashboard: expected a JSON object with datasets and pages")
    if content.get("format") == OWN_FORMAT:
        return _read_own(content)
    name: str | None = None
    if "serialized_dashboard" in content:  # the Lakeview API's dashboard object: the dashboard is a JSON string inside it
        name = _text(content.get("display_name")).strip() or None
        inner = content["serialized_dashboard"]
        if isinstance(inner, str):
            try:
                inner = json.loads(inner)
            except (ValueError, RecursionError) as e:
                raise ValueError("serialized_dashboard is not valid JSON, so the dashboard cannot be imported") from e
        if not isinstance(inner, dict):
            raise ValueError("serialized_dashboard must hold a JSON object with datasets and pages")
        content = inner
    if not isinstance(content.get("pages"), list) or ("datasets" in content and not isinstance(content["datasets"], list)):
        raise ValueError("This is not a dashboard file: a Databricks .lvdash.json has a list of pages (and of datasets), and a Lakehouse export has format "
                         f"'{OWN_FORMAT}'")
    report = _Report()
    definition = _from_databricks(content, report)
    try:
        store.validate_definition(definition)
    except ValueError as e:
        raise ValueError(f"The dashboard in the file is not valid: {e}") from e
    return {"name": name, "source": "databricks", "definition": definition, "report": report.dump()}


def _read_own(content: dict[str, Any]) -> dict[str, Any]:
    if content.get("version") != OWN_VERSION:
        raise ValueError(f"unsupported export version {content.get('version')!r}")
    draft = content.get("draft")
    try:
        store.validate_definition(draft)
    except ValueError as e:
        raise ValueError(f"The dashboard in the file is not valid: {e}") from e
    return {"name": _text(content.get("name")).strip() or None, "source": "lakehouse", "definition": draft, "report": _Report().dump()}


def _from_databricks(raw: dict[str, Any], report: _Report) -> dict[str, Any]:
    for key in raw:
        if key not in ("datasets", "pages", "uiSettings"):
            report.skip(f"File property {key}", "Not part of the dashboard definition this application reads")
    taken: set[str] = set()
    datasets, ds_ids = [], {}
    for i, ds in enumerate(_list(raw.get("datasets"))):
        if not isinstance(ds, dict):
            report.skip(f"Dataset {i + 1}", "Not a dataset object")
            continue
        item = _dataset(ds, i, taken, report)
        datasets.append(item)
        ds_ids[_text(ds.get("name")) or item["id"]] = item["id"]
    pages: list[dict[str, Any]] = []
    globals_: list[dict[str, Any]] = []
    ids: set[str] = set()
    page_ids: set[str] = set()
    for i, page in enumerate(_list(raw.get("pages"))):
        if not isinstance(page, dict):
            report.skip(f"Page {i + 1}", "Not a page object")
            continue
        label = _text(page.get("displayName")) or _text(page.get("name")) or f"Page {i + 1}"
        kind = page.get("pageType") or _PAGE_CANVAS
        columns = _GRID_COLUMNS.get(page.get("layoutVersion"))
        if columns is None:
            report.adjust(f"Page '{label}'", f"Layout version {page.get('layoutVersion')!r} is not known; positions were read as the original 6 column grid")
            columns = 6
        widgets = []
        for entry in _list(page.get("layout")):
            w = _widget(_obj(entry), columns, label, ds_ids, ids, report, filters_only=kind == _PAGE_FILTERS)
            if w is not None:
                widgets.append(w)
        if columns != 6 and any(_odd(_obj(_obj(e).get("position")), columns) for e in _list(page.get("layout"))):
            report.adjust(f"Page '{label}'", f"Widget positions were rescaled from {columns} to 6 columns, so some edges moved by half a column")
        if kind == _PAGE_FILTERS:
            globals_ += widgets
        elif kind == _PAGE_CANVAS:
            pages.append({"id": _unique(_text(page.get("name")), page_ids, f"page-{len(pages) + 1}"), "name": (label or "Untitled page")[:store.MAX_NAME], "widgets": widgets})
        else:
            report.skip(f"Page '{label}'", f"Page type {kind} is not supported ({len(widgets)} widgets on it)")
    if not pages:
        pages = [{"id": "page-1", "name": "Untitled page", "widgets": []}]
    settings: dict[str, Any] = {"canvas_width": "fluid"}
    ui = _obj(raw.get("uiSettings"))
    theme = _theme(ui, report)
    if theme is not None:
        settings["theme"] = theme
    return {"version": 2, "datasets": datasets, "pages": pages, "global_filters": globals_, "settings": settings}


def _theme(ui: dict[str, Any], report: _Report) -> dict[str, Any] | None:
    t = _obj(ui.get("theme"))
    for key in ui:
        if key not in ("theme",) and ui[key] not in (None, False, {}, []):
            report.skip(f"Dashboard setting {key}", "This application has no such setting")
    other = sorted(k for k, v in t.items() if k != "visualizationColors" and v not in (None, "", {}, []))
    if other:
        report.skip("Theme settings: " + ", ".join(other), "Only the chart colors of a theme are imported (fonts, backgrounds and selection colors are not)")
    colors = [c for c in _list(t.get("visualizationColors")) if isinstance(c, str)]
    if not colors:
        return None
    usable = [c for c in colors if re.fullmatch(r"#[0-9a-fA-F]{6}", c)]
    if len(usable) != len(colors):
        report.adjust("Theme chart colors", "Colors that are not written like #1a2b3c were left out")
    if len(usable) > store.MAX_THEME_COLORS:
        report.adjust("Theme chart colors", f"Only the first {store.MAX_THEME_COLORS} colors were kept")
    return {"id": "custom", "colors": usable[:store.MAX_THEME_COLORS]} if usable else None


def _dataset(ds: dict[str, Any], index: int, taken: set[str], report: _Report) -> dict[str, Any]:
    name = _text(ds.get("displayName")) or _text(ds.get("name")) or f"Dataset {index + 1}"
    lines = ds.get("queryLines")
    if isinstance(lines, list) and all(isinstance(x, str) for x in lines):
        sql = "".join(lines)  # the lines are joined as they are: each carries its own line break
    elif isinstance(ds.get("query"), str):
        sql = ds["query"]  # the original file shape
    else:
        sql = ""
        report.adjust(f"Dataset '{name}'", "It has no SQL (queryLines or query), so it is imported empty")
    item: dict[str, Any] = {"id": _unique(_text(ds.get("name")), taken, f"dataset-{index + 1}"), "name": name[:store.MAX_NAME], "sql": sql, "catalog": "", "schema": "", "params": []}
    for key in ("catalog", "schema"):
        if isinstance(ds.get(key), str):
            item[key] = ds[key]
    if ds.get("columns"):
        report.skip(f"Dataset '{name}': column definitions (measures)", "Dataset level columns and measures are not supported; use them in the SQL")
    names: set[str] = set()
    for p in _list(ds.get("parameters")):
        param = _param(_obj(p), name, report)
        if param is not None and param["name"] not in names:
            names.add(param["name"])
            item["params"].append(param)
    return item


def _param(p: dict[str, Any], dataset: str, report: _Report) -> dict[str, Any] | None:
    keyword = _text(p.get("keyword"))
    where = f"Dataset '{dataset}': parameter {keyword or '?'}"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", keyword):
        report.skip(where, "A parameter needs a keyword made of letters, digits and underscores")
        return None
    if p.get("complexType") == "RANGE":
        report.skip(where, "Range parameters (:name.min and :name.max) are not supported; the SQL that uses them will not run until it is rewritten")
        return None
    data_type = _text(p.get("dataType")).upper()
    kind = _PARAM_IN.get(data_type)
    if kind is None:
        report.adjust(where, f"Type {data_type or 'unknown'} became a string")
        kind = "string"
    multiple = p.get("complexType") == "MULTI"
    values = _selection_values(_obj(_obj(p.get("defaultSelection")).get("values")))
    if any(v.lower().startswith("now") for v in values):
        report.adjust(where, "Relative dates such as now-7d/d are not supported, so the default was left empty")
        values = []
    default = (json.dumps(values) if values else "") if multiple else (values[0] if values else "")
    return {"name": keyword, "type": kind, "default": default, "multiple": multiple}


def _selection_values(values: dict[str, Any]) -> list[str]:
    out = []
    for v in _list(values.get("values")):
        raw = _obj(v).get("value")
        if isinstance(raw, (str, int, float, bool)) and raw is not None:
            out.append(str(raw).lower() if isinstance(raw, bool) else str(raw))
    return out


def _odd(position: dict[str, Any], columns: int) -> bool:
    return columns != 6 and any(isinstance(position.get(k), int) and position[k] % (columns // 6) for k in ("x", "width"))


def _position(pos: dict[str, Any], columns: int) -> dict[str, int] | None:
    vals = {k: pos.get(k) for k in ("x", "y", "width", "height")}
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in vals.values()):
        return None
    x, y, w, h = (int(vals[k]) for k in ("x", "y", "width", "height"))
    if columns != 6:
        factor = columns // 6
        left = x // factor
        right = -(-(x + w) // factor)
        x, w = left, max(1, right - left)
    w = max(1, min(6, w))
    x = max(0, min(6 - w, x))
    return {"x": x, "y": y, "w": w, "h": max(1, h)}


def _widget(entry: dict[str, Any], columns: int, page: str, ds_ids: dict[str, str], ids: set[str], report: _Report, *, filters_only: bool) -> dict[str, Any] | None:
    raw = _obj(entry.get("widget"))
    name = _text(raw.get("name"))
    where = f"Widget '{_text(_obj(_obj(raw.get('spec')).get('frame')).get('title')) or name or '?'}' on page '{page}'"
    pos = _position(_obj(entry.get("position")), columns)
    if pos is None:
        report.skip(where, "It has no valid position (x, y, width and height)")
        return None
    base: dict[str, Any] = {"id": _unique(name, ids, "widget"), "title": "", "show_title": False, "description": "", "show_description": False, **pos}
    try:
        if "multilineTextboxSpec" in raw:
            if filters_only:
                raise _Unmapped("Only filters can be on a page of global filters")
            lines = [x for x in _list(_obj(raw["multilineTextboxSpec"]).get("lines")) if isinstance(x, str)]
            return {**base, "type": "text", "text": "".join(lines)}
        spec = _obj(raw.get("spec"))
        wtype = _text(spec.get("widgetType"))
        frame = _obj(spec.get("frame"))
        base["title"] = _text(frame.get("title"))[:store.MAX_NAME]
        base["show_title"] = bool(frame.get("showTitle")) and base["title"] != ""
        base["description"] = _text(frame.get("description"))
        base["show_description"] = bool(frame.get("showDescription")) and base["description"] != ""
        if wtype in _FILTER_IN:
            config = _filter(wtype, raw, spec, ds_ids, base, where, report)  # may fill in the title, so it runs before `base` is copied
            return {**base, "type": "filter", "filter": config}
        if filters_only:
            raise _Unmapped("Only filters can be on a page of global filters")
        if wtype not in _CHART_IN:
            raise _Unmapped(f"Widget type {wtype or 'unknown'} is not supported" if wtype else "It is not a text box, filter or visualization this application knows")
        queries = [q for q in _list(raw.get("queries")) if isinstance(q, dict)]
        query = next((q for q in queries if q.get("name") == "main_query"), queries[0] if queries else None)
        dataset = _text(_obj(_obj(query).get("query")).get("datasetName"))
        if dataset not in ds_ids:
            raise _Unmapped(f"It reads dataset {dataset or '(none)'}, which is not in the file")
        mapper = _Mapper(_obj(_obj(query).get("query")), where, report)
        viz = mapper.viz(wtype, _obj(spec.get("encodings")), spec)
        found: set[str] = set()
        _scan(spec, found)
        if mapper.query.get("filters"):
            found.add("widget query filters")
        if found:
            report.adjust(where, f"These are not imported: {', '.join(sorted(found))}")
        return {**base, "type": "visualization", "dataset_id": ds_ids[dataset], "viz": viz}
    except _Unmapped as e:
        report.skip(where, str(e))
        return None


class _Mapper:
    """Turns the encodings of one visualization into this application's `viz`, resolving each field name through the widget's query."""

    def __init__(self, query: dict[str, Any], where: str, report: _Report) -> None:
        self.query, self.where, self.report = query, where, report
        self.fields = {_text(f.get("name")): _text(f.get("expression")) for f in _list(query.get("fields")) if isinstance(f, dict)}
        self.star_col: str | None = next((p["col"] for e in self.fields.values() if (p := _parse_expression(e)) and p["col"] and p["agg"] == "none" and p["bin"] == "none"), None)

    def ref(self, enc: Any, *, base: str = "") -> dict[str, Any]:
        e = _obj(enc)
        field = _text(e.get("fieldName"))
        if not field:
            raise _Unmapped("A field this visualization needs is missing from its encodings")
        expr = self.fields.get(field, f"`{field}`")
        parsed = _parse_expression(expr)
        if parsed is None:
            raise _Unmapped(f"The expression {expr} is not supported (columns, SUM, AVG, MIN, MAX, MEDIAN, COUNT, COUNT DISTINCT and DATE_TRUNC are)")
        col = parsed["col"]
        if col is None:
            if self.star_col is None:
                raise _Unmapped("COUNT(*) needs another column in the same visualization to count")
            col = self.star_col
            self.report.adjust(self.where, f"COUNT(*) became a count of the values in {col} (empty values are not counted)")
        label = _text(e.get("displayName"))
        return _ref(col, parsed["agg"], parsed["bin"], "" if label in ("", field, col) else label)

    def refs(self, enc: Any) -> list[dict[str, Any]]:
        e = _obj(enc)
        if isinstance(e.get("fields"), list):
            return [self.ref(f) for f in e["fields"]]
        return [self.ref(e)] if e.get("fieldName") else []

    def viz(self, wtype: str, enc: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
        v: dict[str, Any] = {"chart": wtype}
        label = _obj(enc.get("label"))
        if label.get("show") is True:
            v["labels"] = True
        if wtype == "counter":
            v["y"] = [self.ref(enc.get("value"))]
            if enc.get("target"):
                v["counter_compare"] = self.ref(enc["target"])
            if enc.get("period"):
                self.report.adjust(self.where, "The sparkline behind the value (period) is not imported")
        elif wtype == "table":
            v["columns"], v["page_size"] = self._table(enc, spec)
        elif wtype in ("bar", "line", "area"):
            v.update(self._cartesian(wtype, enc, spec))
        elif wtype == "pie":
            v["x"], v["y"] = self.ref(enc.get("color")), [self.ref(enc.get("angle"))]
        elif wtype == "scatter":
            v["x"], v["y"] = self.ref(enc.get("x")), [self.ref(enc.get("y"))]
            if enc.get("size"):
                v["size"] = self.ref(enc["size"])
            if enc.get("color"):
                v["color"] = self.ref(enc["color"])
        elif wtype == "heatmap":
            v["x"], v["y"], v["color"] = self.ref(enc.get("x")), [self.ref(enc.get("y"))], self.ref(enc.get("color"))
        elif wtype in ("funnel", "box"):
            v["x"], v["y"] = self.ref(enc.get("x")), [self.ref(enc.get("y"))]
        elif wtype == "combo":
            y = _obj(enc.get("y"))
            primary, secondary = self.refs(_obj(y.get("primary"))), self.refs(_obj(y.get("secondary")))
            v["x"], v["y"] = self.ref(enc.get("x")), primary + secondary
            v["series_kind"] = {**{r["field"]: "bar" for r in primary}, **{r["field"]: "line" for r in secondary}}
        elif wtype == "sankey":
            stages = [self.ref(s) for s in _list(enc.get("stages"))]
            if len(stages) < 2:
                raise _Unmapped("A sankey needs at least two stages")
            if len(stages) > 2:
                self.report.adjust(self.where, f"A sankey here has two stages (a source and a target); the first two of {len(stages)} were kept")
            v["x"], v["color"], v["y"] = stages[0], stages[1], [self.ref(enc.get("value"))]
        elif wtype == "histogram":
            x = _obj(enc.get("x"))
            parsed = _parse_expression(self.fields.get(_text(x.get("fieldName")), ""))
            v["x"] = self.ref(x)
            if parsed and parsed.get("width"):
                self.report.adjust(self.where, f"The bin width {parsed['width']:g} became 10 equal bins (this application sets a number of bins, not a width)")
        elif wtype == "pivot":
            v.update(self._pivot(enc))
        return v

    def _cartesian(self, wtype: str, enc: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
        x, y = _obj(enc.get("x")), _obj(enc.get("y"))
        swapped = isinstance(x.get("fields"), list) or (_obj(x.get("scale")).get("type") == "quantitative" and bool(y.get("fieldName")) and _obj(y.get("scale")).get("type") != "quantitative")
        dimension, measures = (y, self.refs(x)) if swapped else (x, self.refs(y))
        out: dict[str, Any] = {"x": self.ref(dimension), "y": measures, "swap_axes": swapped}
        if enc.get("color"):
            out["color"] = self.ref(enc["color"])
        layout = _obj(spec.get("mark")).get("layout")
        out["stacking"] = "grouped" if layout == "group" else "percent" if layout == "stack-100" else ("grouped" if wtype == "line" else "stacked")
        return out

    def _table(self, enc: dict[str, Any], spec: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
        columns = []
        for c in sorted((c for c in _list(enc.get("columns")) if isinstance(c, dict)), key=lambda c: c.get("order") if isinstance(c.get("order"), (int, float)) else 0):
            ref = self.ref(c)
            if ref["agg"] != "none" or ref["bin"] != "none":
                self.report.adjust(self.where, f"Column {ref['field']} shows the column itself: aggregates and date truncation in a table are not imported")
            title = _text(c.get("title")) or _text(c.get("displayName")) or ref["field"]
            align = c.get("alignContent") if c.get("alignContent") in ("left", "center", "right") else "left"
            columns.append({"field": ref["field"], "title": title, "visible": c.get("visible") is not False, "align": align, "format": _fmt_default(), "display": "text"})
        size = spec.get("itemsPerPage")
        return columns, size if isinstance(size, int) and not isinstance(size, bool) and size > 0 else 25

    def _pivot(self, enc: dict[str, Any]) -> dict[str, Any]:
        rows, cols = [self.ref(r) for r in _list(enc.get("rows"))], [self.ref(c) for c in _list(enc.get("columns"))]
        cell = _obj(enc.get("cell"))
        values = [self.ref(f) for f in (_list(cell.get("fields")) if cell.get("fields") else [cell])] if (cell.get("fields") or cell.get("fieldName")) else []
        totals = any(_obj(_obj(e).get("total")).get("show") for e in (*_list(enc.get("rows")), *_list(enc.get("columns"))))
        return {"pivot_rows": rows, "pivot_cols": cols, "pivot_values": values, "pivot_totals": totals}


def _filter(wtype: str, raw: dict[str, Any], spec: dict[str, Any], ds_ids: dict[str, str], base: dict[str, Any], where: str, report: _Report) -> dict[str, Any]:
    kind = _FILTER_IN[wtype]
    queries = {_text(q.get("name")): _obj(q.get("query")) for q in _list(raw.get("queries")) if isinstance(q, dict)}
    bindings: list[dict[str, str]] = []
    for f in (e for e in _list(_obj(spec.get("encodings")).get("fields")) if isinstance(e, dict)):
        q = queries.get(_text(f.get("queryName")), {})
        ds = ds_ids.get(_text(q.get("datasetName")))
        if ds is None:
            report.adjust(where, f"A binding reads dataset {_text(q.get('datasetName')) or '(none)'}, which is not in the file; it was left out")
            continue
        if f.get("parameterName"):
            param = next((p for p in _list(q.get("parameters")) if isinstance(p, dict) and p.get("name") == f["parameterName"]), None)
            bindings.append({"kind": "param", "dataset_id": ds, "param": _text(_obj(param).get("keyword")) or _text(f["parameterName"])})
            continue
        field = _text(f.get("fieldName"))
        expr = next((e for n, e in ((_text(x.get("name")), _text(x.get("expression"))) for x in _list(q.get("fields")) if isinstance(x, dict)) if n == field), "")
        parsed = _parse_expression(expr) if expr else None
        bindings.append({"kind": "field", "dataset_id": ds, "field": parsed["col"] if parsed and parsed["col"] and parsed["agg"] == "none" else field})
    if not bindings:
        report.adjust(where, "The filter is bound to no field or parameter that could be imported, so it filters nothing until you bind it")
    selection = _obj(_obj(spec.get("selection")).get("defaultSelection"))
    default = ""
    if kind in ("date_range", "range") and isinstance(selection.get("range"), dict):
        lo, hi = (_text(_obj(_obj(selection["range"]).get(k)).get("value")) for k in ("min", "max"))
        default = json.dumps([lo, hi]) if lo or hi else ""
    else:
        values = _selection_values(_obj(selection.get("values")))
        default = json.dumps(values) if kind == "multiple" and values else (values[0] if values and kind != "multiple" else "")
    if default and "now" in default.lower():
        report.adjust(where, "A relative default such as now-7d/d is not supported, so the filter starts with no selection")
        default = ""
    if not base["title"]:
        label = next((_text(e.get("displayName")) for e in _list(_obj(spec.get("encodings")).get("fields")) if isinstance(e, dict) and _text(e.get("displayName"))), "")
        base["title"], base["show_title"] = label, label != ""
    return {"kind": kind, "bindings": bindings, "allow_all": True, "cascade": True, "default": default}


# ====================================================================================================================================================
# export
# ====================================================================================================================================================

def write_file(definition: dict[str, Any]) -> dict[str, Any]:
    """{file, notes}: the Databricks `.lvdash.json` of a dashboard definition (version 2) and what the file could not carry (a list of {item, reason})."""
    if not isinstance(definition, dict) or definition.get("version") != 2 or not isinstance(definition.get("pages"), list):
        raise ValueError("This dashboard was saved in an old format. Open it once in the editor so it is upgraded, then export it")
    report = _Report()
    taken: set[str] = set()
    ds_names: dict[str, str] = {}
    datasets = []
    for ds in definition.get("datasets", []):
        ds_names[ds["id"]] = _unique(ds["id"], taken, "dataset")
        out: dict[str, Any] = {"name": ds_names[ds["id"]], "displayName": ds["name"], "queryLines": ds["sql"].splitlines(keepends=True) or [""]}
        if ds.get("params"):
            out["parameters"] = [_param_out(p) for p in ds["params"]]
        if ds.get("catalog") or ds.get("schema"):
            report.skip(f"Dataset '{ds['name']}': default catalog and schema", "A .lvdash.json has no place for them (Databricks sets them when a dashboard is created); qualify the table names in the SQL")
        datasets.append(out)
    ids: set[str] = set()
    page_names: set[str] = set()
    pages = []
    for i, page in enumerate(definition["pages"]):
        layout = [e for w in page.get("widgets", []) if (e := _widget_out(w, ds_names, ids, report)) is not None]
        pages.append({"name": _unique(page["id"], page_names, f"page-{i + 1}"), "displayName": page["name"], "pageType": _PAGE_CANVAS, "layout": layout})
    if definition.get("global_filters"):
        layout = [e for w in definition["global_filters"] if (e := _widget_out(w, ds_names, ids, report)) is not None]
        pages.append({"name": _unique("global-filters", page_names, "filters"), "displayName": "Filters", "pageType": _PAGE_FILTERS, "layout": layout})
    file: dict[str, Any] = {"datasets": datasets, "pages": pages}
    theme = _obj(definition.get("settings")).get("theme")
    if isinstance(theme, dict) and theme.get("id") == "custom" and theme.get("colors"):
        file["uiSettings"] = {"theme": {"visualizationColors": list(theme["colors"])}}
    elif isinstance(theme, dict) and theme.get("id") not in (None, "default"):
        report.skip("Theme", f"The built in theme '{theme['id']}' has no Databricks equivalent; only a custom list of chart colors is written")
    return {"file": file, "notes": report.not_imported}


def _param_out(p: dict[str, Any]) -> dict[str, Any]:
    kind = _PARAM_OUT.get(p.get("type", "string"), "STRING")
    out: dict[str, Any] = {"displayName": p["name"], "keyword": p["name"], "dataType": kind}
    default = p.get("default", "")
    if p.get("multiple"):
        out["complexType"] = "MULTI"
        try:
            parsed = json.loads(default) if default else []
        except ValueError:
            parsed = [default]
        values = [str(v) for v in (parsed if isinstance(parsed, list) else [parsed])]
    else:
        values = [default] if default != "" else []
    out["defaultSelection"] = {"values": {"dataType": kind, "values": [{"value": v} for v in values]}} if values or p.get("multiple") else {}
    return out


def _frame(w: dict[str, Any]) -> dict[str, Any]:
    frame: dict[str, Any] = {"showTitle": bool(w.get("show_title")) and bool(w.get("title"))}
    if w.get("title"):
        frame["title"] = w["title"]
    if w.get("description"):
        frame["description"], frame["showDescription"] = w["description"], bool(w.get("show_description"))
    return frame


def _field_out(ref: dict[str, Any], fields: dict[str, dict[str, str]]) -> str:
    """Registers the query field for `ref` and returns its name (`sum(sales)`, `monthly(day)`, `region`: the names Databricks gives them)."""
    col, agg, bin_ = ref["field"], ref.get("agg", "none"), ref.get("bin", "none")
    quoted = "`" + col.replace("`", "``") + "`"
    if bin_ != "none" and bin_ in _BIN_NAME:
        name, expr = f"{_BIN_NAME[bin_]}({col})", f'DATE_TRUNC("{bin_.upper()}", {quoted})'
    elif agg == "countdistinct":
        name, expr = f"countdistinct({col})", f"COUNT(DISTINCT {quoted})"
    elif agg in _AGGS:
        name, expr = f"{agg}({col})", f"{agg.upper()}({quoted})"
    else:
        name, expr = col, quoted
    fields.setdefault(name, {"name": name, "expression": expr})
    return name


def _enc(ref: dict[str, Any], fields: dict[str, dict[str, str]], scale: str | None = None, label: str = "") -> dict[str, Any]:
    name = _field_out(ref, fields)
    out: dict[str, Any] = {"fieldName": name}
    if scale:
        out["scale"] = {"type": scale}
    shown = ref.get("label") or label
    if shown:
        out["displayName"] = shown
    return out


def _scale_of(ref: dict[str, Any] | None) -> str:
    return "temporal" if ref and ref.get("bin", "none") != "none" else "categorical"


def _widget_out(w: dict[str, Any], ds_names: dict[str, str], ids: set[str], report: _Report) -> dict[str, Any] | None:
    name = _unique(w["id"], ids, "widget")
    title = w.get("title") or name
    position = {"x": w["x"], "y": w["y"], "width": w["w"], "height": w["h"]}
    kind = w["type"]
    if kind in ("text", "image"):
        if kind == "image":
            image = _obj(w.get("image"))
            text = f"![{image.get('alt', '')}]({image.get('url', '')})"
            if image.get("fit", "contain") != "contain":
                report.skip(f"Image '{title}': fit", "A Markdown image has no fit setting")
        else:
            text = w.get("text", "")
        if w.get("show_title") and w.get("title"):
            text = f"## {w['title']}\n\n{text}"
        return {"widget": {"name": name, "multilineTextboxSpec": {"lines": text.splitlines(keepends=True) or [""]}}, "position": position}
    dataset = ds_names.get(w.get("dataset_id", ""))
    if kind == "filter":
        return {"widget": _filter_out(w, name, ds_names, report), "position": position}
    viz = _obj(w.get("viz"))
    chart = viz.get("chart")
    if dataset is None:
        report.skip(f"Widget '{title}'", "It has no dataset, so there is nothing to export")
        return None
    if chart not in _CHART_IN:
        report.skip(f"Widget '{title}'", f"The {chart} chart has no Databricks visualization to write it as")
        return None
    if chart == "histogram":
        report.skip(f"Widget '{title}'", "A histogram here sets a number of bins; Databricks sets a bin width, which depends on the data")
        return None
    fields: dict[str, dict[str, str]] = {}
    try:
        encodings, disaggregated = _encodings(chart, viz, fields)
    except _Unmapped as e:
        report.skip(f"Widget '{title}'", str(e))
        return None
    lost = _lost_settings(viz)
    if lost:
        report.skip(f"Widget '{title}': {', '.join(lost)}", "This application has these settings, Databricks files have no place for them")
    spec: dict[str, Any] = {"version": _SPEC_VERSION[chart], "widgetType": chart, "encodings": encodings, "frame": _frame(w)}
    if chart in ("bar", "area") and viz.get("stacking") in ("grouped", "percent"):
        spec["mark"] = {"layout": "group" if viz["stacking"] == "grouped" else "stack-100"}
    if chart == "table":
        spec["itemsPerPage"] = viz.get("page_size", 25)
    query = {"datasetName": dataset, "fields": list(fields.values()), "disaggregated": disaggregated}
    return {"widget": {"name": name, "queries": [{"name": "main_query", "query": query}], "spec": spec}, "position": position}


def _encodings(chart: str, viz: dict[str, Any], fields: dict[str, dict[str, str]]) -> tuple[dict[str, Any], bool]:
    ys = [r for r in viz.get("y", []) if isinstance(r, dict)]
    x, color, size = viz.get("x"), viz.get("color"), viz.get("size")
    aggregated = any(r.get("agg", "none") != "none" or r.get("bin", "none") != "none" for r in [*ys, *([x] if x else []), *([color] if color else []), *([size] if size else [])])
    enc: dict[str, Any] = {}
    if viz.get("labels"):
        enc["label"] = {"show": True}

    def need(ref: Any, what: str) -> dict[str, Any]:
        if not isinstance(ref, dict) or not ref.get("field"):
            raise _Unmapped(f"It has no {what} chosen yet")
        return ref

    if chart == "counter":
        enc["value"] = _enc(need(ys[0] if ys else None, "value"), fields)
        if viz.get("counter_compare"):
            enc["target"] = _enc(viz["counter_compare"], fields)
    elif chart == "table":
        cols = [c for c in viz.get("columns", []) if isinstance(c, dict) and c.get("field")]
        if not cols:
            raise _Unmapped("It has no columns chosen yet")
        enc["columns"] = []
        for i, c in enumerate(cols):
            fields.setdefault(c["field"], {"name": c["field"], "expression": "`" + c["field"].replace("`", "``") + "`"})
            enc["columns"].append({"fieldName": c["field"], "title": c.get("title") or c["field"], "displayName": c.get("title") or c["field"], "visible": c.get("visible", True),
                                   "order": 100000 + i, "alignContent": c.get("align", "left")})
        return enc, True
    elif chart in ("bar", "line", "area"):
        xr, measures = need(x, "x field"), [need(r, "y field") for r in ys]
        if not measures:
            raise _Unmapped("It has no y field chosen yet")
        dim = _enc(xr, fields, _scale_of(xr))
        meas = {"scale": {"type": "quantitative"}, "fields": [_enc(r, fields) for r in measures]} if len(measures) > 1 or viz.get("swap_axes") else {**_enc(measures[0], fields, "quantitative")}
        enc["x"], enc["y"] = (meas, dim) if viz.get("swap_axes") else (dim, meas)
        if color:
            enc["color"] = _enc(color, fields, "categorical")
    elif chart == "pie":
        enc["angle"] = _enc(need(ys[0] if ys else None, "value"), fields, "quantitative")
        enc["color"] = _enc(need(x, "category"), fields, "categorical")
    elif chart == "scatter":
        enc["x"], enc["y"] = _enc(need(x, "x field"), fields, "quantitative"), _enc(need(ys[0] if ys else None, "y field"), fields, "quantitative")
        if size:
            enc["size"] = _enc(size, fields, "quantitative")
        if color:
            enc["color"] = _enc(color, fields, "categorical")
    elif chart == "heatmap":
        enc["x"], enc["y"] = _enc(need(x, "x field"), fields, "categorical"), _enc(need(ys[0] if ys else None, "y field"), fields, "categorical")
        enc["color"] = _enc(need(color, "color value"), fields, "quantitative")
    elif chart in ("funnel", "box"):
        enc["x"], enc["y"] = _enc(need(x, "stage" if chart == "funnel" else "category"), fields), _enc(need(ys[0] if ys else None, "value"), fields, "quantitative")
    elif chart == "combo":
        kinds = viz.get("series_kind", {})
        bars = [r for i, r in enumerate(ys) if kinds.get(r["field"], "bar" if i == 0 else "line") == "bar"]
        lines = [r for r in ys if r not in bars]
        xr = need(x, "x field")
        enc["x"] = _enc(xr, fields, _scale_of(xr))
        enc["y"] = {"scale": {"type": "quantitative"}, "primary": {"fields": [_enc(r, fields) for r in bars]}, "secondary": {"fields": [_enc(r, fields) for r in lines]}}
    elif chart == "sankey":
        enc["stages"] = [_enc(need(x, "source"), fields), _enc(need(color, "target"), fields)]
        enc["value"] = _enc(need(ys[0] if ys else None, "value"), fields)
    elif chart == "pivot":
        enc["rows"], enc["columns"] = ([{**_enc(r, fields), **({"total": {"show": True}} if viz.get("pivot_totals") else {})} for r in viz.get(key, [])] for key in ("pivot_rows", "pivot_cols"))
        values = viz.get("pivot_values", [])
        if not values:
            raise _Unmapped("It has no values chosen yet")
        enc["cell"] = {"type": "multi-cell", "fields": [{**_enc(r, fields), "cellType": "text"} for r in values]}
    return enc, not aggregated


def _lost_settings(viz: dict[str, Any]) -> list[str]:
    lost = []
    if viz.get("series_colors"):
        lost.append("series colors")
    if viz.get("y_min") is not None or viz.get("y_max") is not None or viz.get("y_log"):
        lost.append("axis range and log scale")
    if viz.get("tooltip"):
        lost.append("tooltip fields")
    if viz.get("facet"):
        lost.append("facet")
    if viz.get("x_title") or viz.get("y_title"):
        lost.append("axis titles")
    if viz.get("color_scheme", "blues") != "blues":
        lost.append("color scheme")
    if viz.get("legend", "auto") != "auto":
        lost.append("legend position")
    if viz.get("chart") == "table" and any(isinstance(c, dict) and (c.get("display", "text") != "text" or c.get("format", {}).get("type", "auto") != "auto") for c in viz.get("columns", [])):
        lost.append("column display and number formats")
    if any(isinstance(r, dict) and r.get("format", {}).get("type", "auto") != "auto" for r in viz.get("y", [])):
        lost.append("value formats")
    return lost


def _filter_out(w: dict[str, Any], name: str, ds_names: dict[str, str], report: _Report) -> dict[str, Any]:
    f = _obj(w.get("filter"))
    kind = f.get("kind", "single")
    queries, fields_enc = [], []
    for i, b in enumerate(f.get("bindings", [])):
        dataset = ds_names.get(b.get("dataset_id", ""))
        if dataset is None:
            continue
        qname = f"{name}-q{i + 1}"
        if b.get("kind") == "param":
            queries.append({"name": qname, "query": {"datasetName": dataset, "parameters": [{"name": b["param"], "keyword": b["param"]}], "disaggregated": False}})
            fields_enc.append({"parameterName": b["param"], "queryName": qname})
            continue
        col = b["field"]
        quoted = "`" + col.replace("`", "``") + "`"
        if kind == "range":
            qfields = [{"name": f"min({col})", "expression": f"MIN({quoted})"}, {"name": f"max({col})", "expression": f"MAX({quoted})"}]
        else:
            qfields = [{"name": col, "expression": quoted}]
        queries.append({"name": qname, "query": {"datasetName": dataset, "fields": qfields, "disaggregated": False}})
        fields_enc.append({"fieldName": col, "displayName": w.get("title") or col, "queryName": qname})
    spec: dict[str, Any] = {"version": 2, "widgetType": _FILTER_OUT.get(kind, "filter-single-select"), "encodings": {"fields": fields_enc}, "frame": _frame(w)}
    if kind == "text":
        spec["matchMode"], spec["isCaseSensitive"] = "contains", False
    default = f.get("default", "")
    if default:
        try:
            parsed = json.loads(default) if kind in ("multiple", "date_range", "range") else default
        except ValueError:
            parsed = default
        if kind in ("date_range", "range") and isinstance(parsed, list) and len(parsed) == 2:
            data_type = "DATE" if kind == "date_range" else "DECIMAL"
            spec["selection"] = {"defaultSelection": {"range": {"dataType": data_type, "min": {"value": str(parsed[0])}, "max": {"value": str(parsed[1])}}}}
        elif kind in ("single", "multiple", "date", "text"):
            values = parsed if isinstance(parsed, list) else [parsed]
            spec["selection"] = {"defaultSelection": {"values": {"dataType": "DATE" if kind == "date" else "STRING", "values": [{"value": str(v)} for v in values]}}}
    if not fields_enc:
        report.skip(f"Filter '{w.get('title') or name}'", "It is bound to no field or parameter; it is written without one")
    if f.get("allow_all") is False or f.get("cascade") is False:
        report.skip(f"Filter '{w.get('title') or name}': options", "'Allow All' and 'only values that remain' have no Databricks setting")
    return {"name": name, "queries": queries, "spec": spec}
