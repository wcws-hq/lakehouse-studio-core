# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Dashboard Insights: a viewer asks for the notable findings on a page of a published dashboard (trends, outliers, comparisons) as short cards.

The server does the work the client could fake or get wrong:

* The datasets of the page's charts are run again here, as the dashboard's credentials (`dashboard_refresh.published_credentials`), with the filter selections the
  viewer sent. Nothing the client posts is ever shown to the model as data.
* Field bound filters are applied to the rows the way the page does (`dashboard_pdf.data.filter_rows`), then the AI data rules of the policy in force
  (`ai.governance.datarules`) are applied to the rows of every dataset: columns tagged `pii.*` or masked for the caller never reach the prompt, and the policy's row and
  cell caps apply. A dataset whose tables cannot be identified is left out (the rules cannot be applied to it).
* Trend and outlier numbers are computed here in Python from what the page shows (the chart's own grouping and aggregation, `dashboard_pdf.data.build_cartesian`). The
  model receives those figures with a capped sample of points and only words them. What it answers is parsed defensively: a card that does not validate is dropped.
"""
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

from app import dashboard_refresh
from app.ai import sqlkit
from app.ai.governance import datarules
from app.ai.routing import resolve_model
from app.dashboard_pdf import data as d
from app.dashboard_pdf import viz as v
from app.engines import EngineError, get_engine
from app.governance.rewrite import DataPolicyDenied
from app.stores import dashboards as store

PURPOSE = "summarization"  # the model route the workspace already uses for short written summaries (Catalog descriptions)
SOURCE = "dashboard.insights"
KINDS = ("trend", "outlier", "comparison", "note")
MAX_WIDGETS = 12  # charts analyzed per request
MAX_SERIES = 4  # series sent per chart
MAX_POINTS = 30  # points sent per series
MAX_COLUMNS = 12  # columns sent for a table style chart
MAX_NUMERIC_COLUMNS = 6
MAX_SAMPLE_ROWS = 15
MAX_CELL = 60  # characters of a label or a text cell
MAX_FILTERS = 10
MAX_FILTER_TEXT = 120
MAX_CARDS = 8
MAX_TITLE = 80
MAX_TEXT = 600
MAX_EVIDENCE = 4
MAX_EVIDENCE_TEXT = 200
MAX_PROMPT_CHARS = 24_000
TREND_MIN = 0.05  # a drift under 5% of the mean over the whole series is flat
TREND_MIN_R2 = 0.25  # a line that explains less than a quarter of the variation is noise, not a trend
SAMPLED_CHARTS = ("scatter", "histogram", "box", "heatmap", "table", "pivot", "sankey", "cohort", "map", "sunburst", "wordcloud")  # shown from rows, not from x and y groups

SYSTEM_PROMPT = (
    "You help people read one page of a published dashboard. You receive JSON with the charts of the page. Each chart has figures computed for you "
    "(trend direction and percent change, outliers by the 1.5 x IQR rule, top and bottom categories, min, max and mean) and a capped sample of its points. "
    "Write insight cards about what stands out: trends, outliers and comparisons. Use only figures that appear in the input. Never invent values, never guess the cause "
    "of a change, never give advice. A value shown as [excluded: ...] is withheld by policy; do not guess it. "
    "Reply with only a JSON object of this shape: "
    '{"cards": [{"title": "at most 8 words", "kind": "trend" | "outlier" | "comparison" | "note", "text": "one or two plain sentences", '
    '"widget_id": "the id of the chart the card is about, or an empty string for the whole page", "evidence": ["up to 3 short strings quoting the figures used"]}]}. '
    "At most 6 cards. If nothing stands out, reply with {\"cards\": []}. Plain text only: no markdown and no dashes used as punctuation."
)


@dataclass
class Gathered:
    """What the model is shown, with what the person should be told about how it was made."""
    dashboard: str
    page: str
    widgets: list[dict[str, Any]]
    filters: list[str]
    notes: list[str] = field(default_factory=list)
    dropped_columns: int = 0
    truncated_rows: int = 0


def require_model() -> None:
    """Raises GatewayError (with the setup message) when no chat model is available for the summarization route, before any dataset is run."""
    resolve_model(PURPOSE)


def clean_filters(raw: Any) -> dict[str, Any]:
    """Filter selections keyed by filter widget id: a text, a list of text or null each, as the page serializes them. ValueError otherwise."""
    if not isinstance(raw, dict):
        raise ValueError("filters must be an object of selections keyed by filter id")
    for key, value in raw.items():
        if not (value is None or isinstance(value, str) or (isinstance(value, list) and all(isinstance(x, str) for x in value))):
            raise ValueError(f"the selection of filter {key} must be text, a list of text or null")
    return raw


# ---------------------------------------------------------------- statistics

def _num(x: float) -> float:
    return float(f"{x:.6g}")


def _label(text: Any) -> str:
    return str(text)[:MAX_CELL]


def _slope(ys: list[float]) -> tuple[float, float]:
    """(least squares slope per step, r squared) of `ys` against their position; needs at least two points."""
    n = len(ys)
    mx, my = (n - 1) / 2, sum(ys) / n
    sxx = sum((i - mx) ** 2 for i in range(n))
    sxy = sum((i - mx) * (y - my) for i, y in enumerate(ys))
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / sxx, (sxy * sxy) / (sxx * syy) if syy else 0.0


def _trend(labels: list[str], nums: list[float]) -> dict[str, Any]:
    slope, r2 = _slope(nums)
    mean = sum(nums) / len(nums)
    first, last = nums[0], nums[-1]
    scale = abs(mean) or max(abs(x) for x in nums)
    drift = slope * (len(nums) - 1) / scale if scale else 0.0
    direction = "up" if drift > TREND_MIN and r2 >= TREND_MIN_R2 else "down" if drift < -TREND_MIN and r2 >= TREND_MIN_R2 else "flat"
    out: dict[str, Any] = {"direction": direction, "first": _num(first), "last": _num(last), "slope_per_step": _num(slope), "r2": round(r2, 2)}
    if first != 0:
        out["change_pct"] = round((last - first) / abs(first) * 100, 1)
    step = max(range(1, len(nums)), key=lambda i: abs(nums[i] - nums[i - 1]))
    out["largest_step"] = {"to": labels[step], "change": _num(nums[step] - nums[step - 1])}
    return out


def _outlier_points(points: list[tuple[str, float]]) -> list[tuple[float, int, str, float, str]]:
    """(distance beyond the fence, position, label, value, side) of the points outside the 1.5 x IQR fences (the rule of the box plot), the furthest first. Needs four points
    and a spread."""
    if len(points) < 4:
        return []
    ordered = sorted(x for _, x in points)
    q1, q3 = d.quantile(ordered, 0.25), d.quantile(ordered, 0.75)
    iqr = q3 - q1
    if iqr <= 0:
        return []
    low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    found = [(low - x if x < low else x - high, i, label, x, "low" if x < low else "high") for i, (label, x) in enumerate(points) if x < low or x > high]
    return sorted(found, key=lambda f: f[0], reverse=True)


def series_stats(labels: list[Any], values: list[float | None], ordered: bool) -> dict[str, Any]:
    """The figures the model words for one series: size, min, max, mean and total, then a trend (`ordered`: the labels run in time or number order) or the top and
    bottom categories (they do not), then the outliers. Missing values are skipped. The trend is read without the outliers, so one spike does not hide the direction of the
    rest (`trend.without_outliers` says how many points were set aside)."""
    points = [(_label(lab), x) for lab, x in zip(labels, values) if x is not None and math.isfinite(x)]
    out: dict[str, Any] = {"points": len(points)}
    if not points:
        return out
    nums = [x for _, x in points]
    low, high = min(points, key=lambda p: p[1]), max(points, key=lambda p: p[1])
    out["min"], out["max"] = {"at": low[0], "value": _num(low[1])}, {"at": high[0], "value": _num(high[1])}
    out["mean"], out["total"] = _num(sum(nums) / len(nums)), _num(sum(nums))
    found = _outlier_points(points)
    if ordered and len(points) >= 3:
        set_aside = {f[1] for f in found}
        kept = [p for i, p in enumerate(points) if i not in set_aside]
        if len(kept) < 3:
            kept, set_aside = points, set()
        out["trend"] = _trend([lab for lab, _ in kept], [x for _, x in kept])
        if set_aside:
            out["trend"]["without_outliers"] = len(set_aside)
    elif not ordered and len(points) >= 2:
        ranked = sorted(points, key=lambda p: p[1], reverse=True)
        total = sum(nums)
        share = total > 0 and min(nums) >= 0
        pick = lambda p: {"label": p[0], "value": _num(p[1]), **({"share_pct": round(p[1] / total * 100, 1)} if share else {})}  # noqa: E731
        out["top"] = [pick(p) for p in ranked[:3]]
        out["bottom"] = pick(ranked[-1])
    if found:
        out["outliers"] = [{"label": label, "value": _num(x), "side": side} for _, _, label, x, side in found[:5]]
    return out


def _sample(points: list[list[Any]]) -> list[list[Any]]:
    """At most MAX_POINTS points spread evenly, the first and the last always among them."""
    if len(points) <= MAX_POINTS:
        return points
    keep = sorted({round(i * (len(points) - 1) / (MAX_POINTS - 1)) for i in range(MAX_POINTS)})
    return [points[i] for i in keep]


def _cell(v_: Any) -> Any:
    if v_ is None or isinstance(v_, (bool, int)):
        return v_
    if isinstance(v_, float):
        return _num(v_)
    return _label(v_)


# ---------------------------------------------------------------- one chart as the model sees it

def _used_fields(viz: v.Viz) -> set[str]:
    refs = [viz.x, viz.color, viz.counter_compare, *viz.y]
    return {r.field.lower() for r in refs if r is not None}


def _cartesian(viz: v.Viz, data: d.Data) -> dict[str, Any] | None:
    cart = d.build_cartesian(data, viz.x, viz.y, viz.color)
    if not cart.cats or not cart.series:
        return None
    ordered = cart.kind in ("time", "num") and all(r.sort == "none" for r in viz.y)
    flip = ordered and viz.x is not None and viz.x.sort == "desc"  # newest first: read it oldest first
    cats = cart.cats[::-1] if flip else cart.cats
    series = []
    for s in cart.series[:MAX_SERIES]:
        vals = s.values[::-1] if flip else s.values
        series.append({"name": _label(s.name), "stats": series_stats(cats, vals, ordered),
                       "points": _sample([[_label(c), None if x is None else _num(x)] for c, x in zip(cats, vals)])})
    out: dict[str, Any] = {"x": _label(viz.x.name if viz.x else ""), "x_kind": cart.kind, "categories": len(cats), "series": series}
    if len(cart.series) > MAX_SERIES:
        out["more_series"] = len(cart.series) - MAX_SERIES
    return out


def _counter(viz: v.Viz, data: d.Data) -> dict[str, Any] | None:
    ref = viz.y[0] if viz.y else None
    if ref is None or data.index(ref.field) < 0:
        return None

    def pick(r: d.Ref) -> Any:
        values = data.values(r.field)
        if r.agg != "none":
            return d.agg_raw(values, r.agg)
        return (values[-1] if viz.counter_row == "last" else values[0]) if values else None

    value = pick(ref)
    out: dict[str, Any] = {"label": _label(ref.name), "value": _cell(value)}
    cmp_ref = viz.counter_compare if viz.counter_compare is not None and data.index(viz.counter_compare.field) >= 0 else None
    if cmp_ref is not None:
        other = pick(cmp_ref)
        out["compared_with"] = {"label": _label(cmp_ref.name), "value": _cell(other)}
        nv, nc = d.to_number(value), d.to_number(other)
        if nv is not None and nc not in (None, 0):
            out["change_pct"] = round((nv - nc) / abs(nc) * 100, 1)
    return out


def _rows(data: d.Data, dropped: set[str]) -> dict[str, Any] | None:
    """A chart without an x and y grouping (scatter, table, pivot, map ...): the first rows and the spread of its numeric columns. Columns the policy keeps out are not sent."""
    keep = [i for i, c in enumerate(data.columns) if c.lower() not in dropped][:MAX_COLUMNS]
    if not keep or not data.rows:
        return None
    numeric = []
    for i in keep:
        column = [r[i] for r in data.rows]
        nums = [(f"row {n + 1}", x) for n, x in enumerate(d.to_number(c) for c in column) if x is not None]
        if nums and len(nums) >= 0.8 * sum(1 for c in column if c is not None):
            stats = series_stats([lab for lab, _ in nums], [x for _, x in nums], False)
            numeric.append({"column": _label(data.columns[i]), **{k: stats[k] for k in ("points", "min", "max", "mean", "outliers") if k in stats}})
    return {"columns": [_label(data.columns[i]) for i in keep], "row_count": len(data.rows), "truncated": data.truncated,
            "sample": [[_cell(r[i]) for i in keep] for r in data.rows[:MAX_SAMPLE_ROWS]], "numeric": numeric[:MAX_NUMERIC_COLUMNS]}


def _widget_payload(widget: dict[str, Any], data: d.Data, dropped: set[str]) -> tuple[dict[str, Any] | None, str | None]:
    """(what the model sees of the chart, why it is left out). A chart that shows a column the policy keeps out of prompts is left out whole."""
    viz: v.Viz = widget["viz"]
    title = widget["title"] or widget["id"]
    if viz.chart not in SAMPLED_CHARTS and _used_fields(viz) & dropped:
        return None, f"{title}: left out because a column it shows is kept out of AI prompts by policy."
    body: dict[str, Any] | None
    if viz.chart == "counter":
        body = _counter(viz, data)
    elif viz.chart not in SAMPLED_CHARTS and viz.x is not None and viz.y:
        body = _cartesian(viz, data)
    else:
        body = _rows(data, dropped)
    if body is None:
        return None, f"{title}: has no data to analyze."
    return {"widget_id": widget["id"], "title": _label(title), "chart": viz.chart, "rows_in_dataset": len(data.rows), **body}, None


# ---------------------------------------------------------------- running the page

def _select(definition: dict[str, Any], page_id: str, widget_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The page and the charts to analyze: one chart when `widget_id` is given (on `page_id` when that is given too), else every chart of the page (the first page when none is named)."""
    def shows_data(w: dict[str, Any]) -> bool:
        return w["type"] == "visualization" and w.get("viz") is not None and bool(w.get("dataset_id"))

    pages = definition["pages"]
    if widget_id:
        for p in pages:
            if page_id and p["id"] != page_id:
                continue
            for w in p["widgets"]:
                if w["id"] == widget_id:
                    if not shows_data(w):
                        raise ValueError("This widget shows no data to analyze")
                    return p, [w]
        raise LookupError("widget not found")
    page = next((p for p in pages if p["id"] == page_id), None) if page_id else pages[0]
    if page is None:
        raise LookupError("page not found")
    widgets = [w for w in page["widgets"] if shows_data(w)]
    if not widgets:
        raise ValueError("This page has no charts to analyze")
    return page, widgets[:MAX_WIDGETS]


def _tables(ds: dict[str, Any], params: dict[str, Any], engine: str) -> list[str] | None:
    """The tables the dataset's statement reads, which is what the AI data rules are looked up by; None when the statement cannot be analyzed."""
    statement = store.render_sql(ds["sql"], store.merge_params(ds.get("params"), params), engine)
    checked = sqlkit.validate(statement, engine, allowed=None)
    return checked.tables if checked.ok else None


def collect(dash_id: str, page_id: str, widget_id: str, filter_values: dict[str, Any]) -> Gathered:
    """Runs the datasets of the chosen charts on the published definition, as the dashboard's credentials, and reduces them to what the model may see.
    LookupError (unknown dashboard, page or widget, or not published), ValueError (nothing to analyze, bad filters, the publisher is gone) and DataPolicyDenied map to
    the usual 404, 400 and 403 of the dashboards router."""
    filters = clean_filters(filter_values)
    name = store.summary(dash_id)["name"]
    raw = store.definition(dash_id, "published")
    definition = v.normalize(raw)
    page, widgets = _select(definition, page_id, widget_id)
    values = v.effective_values(definition, filters)
    params = dashboard_refresh.filter_params(raw, filters)
    page_filters = v.page_filters(definition, page)
    datasets = {ds["id"]: ds for ds in definition["datasets"]}
    engine = get_engine().name
    g = Gathered(name, page["name"], [], [])
    prepared: dict[str, tuple[d.Data, set[str]]] = {}
    with dashboard_refresh.published_credentials(dash_id):  # the masks and row filters of the data policies are those of the person the dataset runs as
        for ds_id in dict.fromkeys(w["dataset_id"] for w in widgets):
            ds = datasets[ds_id]
            try:
                out = dashboard_refresh.execute_dataset(ds["sql"], params.get(ds_id, {}), catalog=ds["catalog"], schema=ds["schema"], declared=ds["params"])
                tables = _tables(ds, params.get(ds_id, {}), engine)
                if tables is None:
                    g.notes.append(f"{ds['name']}: left out because its tables could not be identified, so the AI data rules cannot be applied.")
                    continue
                shown = d.filter_rows(d.Data(list(out["columns"]), [[d.plain(c) for c in row] for row in out["rows"]], bool(out["truncated"])), ds_id, page_filters, values)
                columns, rows, report = datarules.prepare(shown.columns, shown.rows, tables)
            except (ValueError, EngineError, DataPolicyDenied) as e:
                g.notes.append(f"{ds['name']}: {e}")
                continue
            prepared[ds_id] = (d.Data(columns, rows, shown.truncated or report["truncated_rows"] > 0), {str(c).lower() for c in report["dropped_columns"]})
            g.dropped_columns += len(report["dropped_columns"])
            g.truncated_rows += report["truncated_rows"]
            line = datarules.describe(report)
            if line:
                g.notes.append(f"{ds['name']}: {line}.")
    for w in widgets:
        if w["dataset_id"] not in prepared:
            continue
        data, dropped = prepared[w["dataset_id"]]
        payload, why = _widget_payload(w, data, dropped)
        if payload is not None:
            g.widgets.append(payload)
        elif why:
            g.notes.append(why)
    if not g.widgets:
        raise ValueError("There is no chart data to analyze. " + " ".join(g.notes))
    g.filters = [f"{w.get('title') or 'Filter'}: {d.describe_filter(w, values)}"[:MAX_FILTER_TEXT] for w in page_filters if not d.is_empty(d.filter_value(w, values))][:MAX_FILTERS]
    return g


# ---------------------------------------------------------------- the model

def _slim(widget: dict[str, Any]) -> bool:
    """Drops the point samples of a chart (its figures stay); False when there were none."""
    changed = widget.pop("sample", None) is not None
    for s in widget.get("series", []):
        changed = s.pop("points", None) is not None or changed
    return changed


def _user_text(g: Gathered) -> str:
    body = {"dashboard": g.dashboard, "page": g.page, "filters": g.filters, "charts": g.widgets}
    text = json.dumps(body, ensure_ascii=False, separators=(",", ":"), default=str)
    for w in reversed(g.widgets):  # too long: first the samples, last chart first, then whole charts
        if len(text) <= MAX_PROMPT_CHARS:
            break
        if _slim(w):
            text = json.dumps(body, ensure_ascii=False, separators=(",", ":"), default=str)
    while len(text) > MAX_PROMPT_CHARS and len(g.widgets) > 1:
        g.widgets.pop()
        g.notes.append("Some charts were left out to keep the request small.")
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"), default=str)
    return text


def messages(g: Gathered) -> list[dict[str, str]]:
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": _user_text(g)}]


def _clip(value: Any, limit: int) -> str | None:
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def parse_cards(text: str, widget_ids: set[str]) -> list[dict[str, Any]]:
    """Insight cards from the model's reply. A reply that is not JSON gives no cards; a card that is not an object, has no title or text, names an unknown kind or a chart
    that was not analyzed is dropped, the rest are kept (at most MAX_CARDS, no repeated title). Text is clipped, never trusted."""
    body = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I)
    match = re.search(r"\{.*\}|\[.*\]", body, re.S)
    try:
        parsed = json.loads(match.group(0)) if match else None
    except (ValueError, RecursionError):
        return []
    items = parsed.get("cards") if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        return []
    cards: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        title, body_text, kind = _clip(item.get("title"), MAX_TITLE), _clip(item.get("text"), MAX_TEXT), item.get("kind")
        wid = item.get("widget_id") or ""
        if title is None or body_text is None or kind not in KINDS or not isinstance(wid, str) or (wid and wid not in widget_ids) or title.lower() in seen:
            continue
        raw_evidence = item.get("evidence")
        evidence = [raw_evidence] if isinstance(raw_evidence, str) else raw_evidence if isinstance(raw_evidence, list) else []
        seen.add(title.lower())
        cards.append({"title": title, "kind": kind, "text": body_text, "widget_id": wid or None,
                      "evidence": [e for e in (_clip(x, MAX_EVIDENCE_TEXT) for x in evidence) if e][:MAX_EVIDENCE]})
        if len(cards) == MAX_CARDS:
            break
    return cards
