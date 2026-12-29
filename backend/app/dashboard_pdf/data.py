# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The aggregation a dashboard widget performs on its dataset rows, for the PDF snapshot.

The browser aggregates dataset rows into chart data (frontend/src/components/dashboards/charts/aggregate.ts, format.ts and
filters.ts). This module is the one server side port of that logic, so a PDF shows the numbers the page shows. Rows are JSON
shaped values (see `plain`): numbers, strings, booleans, None, and ISO date strings.
"""
import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

NULL_KEY = "\x00"
SEP = "\x01"
MAX_POINTS = 5000  # scatter points drawn, like the page
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?$")


def plain(v: Any) -> Any:
    """A dataset cell as the API returns it to the browser: dates as ISO text, decimals as numbers, bytes as text."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() and v.as_tuple().exponent >= 0 else float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    if isinstance(v, (list, tuple, dict)):
        try:
            return json.loads(json.dumps(v, default=str))
        except (TypeError, ValueError):
            return str(v)
    return str(v)


@dataclass
class Data:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool = False

    def index(self, name: str) -> int:
        return self.columns.index(name) if name in self.columns else -1

    def values(self, name: str) -> list[Any]:
        i = self.index(name)
        return [] if i < 0 else [r[i] for r in self.rows]

    def subset(self, rows: list[list[Any]]) -> "Data":
        return Data(self.columns, rows, self.truncated)


@dataclass(frozen=True)
class Fmt:
    type: str = "auto"
    decimals: int | None = None
    thousands: bool = True
    prefix: str = ""
    suffix: str = ""


@dataclass(frozen=True)
class Ref:
    """A dataset column used as an encoding (FieldRef in the page code)."""
    field: str
    agg: str = "none"
    label: str = ""
    sort: str = "none"
    bin: str = "none"
    fmt: Fmt = field(default_factory=Fmt)

    @property
    def name(self) -> str:
        return self.label or self.field


def _str(v: Any, default: str = "") -> str:
    return v if isinstance(v, str) else default


def parse_fmt(raw: Any) -> Fmt:
    if not isinstance(raw, dict):
        return Fmt()
    d = raw.get("decimals")
    return Fmt(_str(raw.get("type"), "auto"), d if isinstance(d, (int, float)) and not isinstance(d, bool) else None,
               raw.get("thousands") is not False, _str(raw.get("prefix")), _str(raw.get("suffix")))


def parse_ref(raw: Any) -> Ref | None:
    if isinstance(raw, str) and raw:  # the legacy encoding stored plain column names
        return Ref(raw)
    if not isinstance(raw, dict) or not isinstance(raw.get("field"), str) or not raw["field"]:
        return None
    return Ref(raw["field"], _str(raw.get("agg"), "none"), _str(raw.get("label")), _str(raw.get("sort"), "none"), _str(raw.get("bin"), "none"), parse_fmt(raw.get("format")))


def parse_refs(raw: Any) -> list[Ref]:
    return [r for r in (parse_ref(x) for x in raw) if r is not None] if isinstance(raw, list) else []


def has_field(data: Data, ref: Ref | None) -> bool:
    return ref is not None and data.index(ref.field) >= 0


# ---------------------------------------------------------------- numbers and dates

def to_number(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) else None
    if isinstance(v, str):
        t = v.strip()
        if not t:
            return None
        try:
            n = float(t)
        except ValueError:
            return None
        return n if math.isfinite(n) else None
    return None


@dataclass(frozen=True)
class IsoParts:
    y: int
    mo: int
    d: int
    h: int = 0
    mi: int = 0
    s: int = 0
    has_time: bool = False


def parse_iso(v: Any) -> IsoParts | None:
    if not isinstance(v, str):
        return None
    m = _ISO.match(v.strip())
    if not m:
        return None
    p = IsoParts(int(m[1]), int(m[2]), int(m[3]), int(m[4] or 0), int(m[5] or 0), int(m[6] or 0), m[4] is not None)
    return p if p.y >= 1 and 1 <= p.mo <= 12 and 1 <= p.d <= 31 else None


def _date_text(p: IsoParts, with_time: bool) -> str:
    text = f"{MONTHS[p.mo - 1]} {p.d}, {p.y}"
    return f"{text} {p.h:02d}:{p.mi:02d}" if with_time else text


def compact_number(n: float) -> str:
    """1.2K, 3.4M, 5.6B, 7.8T; values under 1000 keep up to two decimals (charts/format.ts)."""
    if not math.isfinite(n):
        return str(n)
    units = ((1e3, "K"), (1e6, "M"), (1e9, "B"), (1e12, "T"))
    a = abs(n)

    def scale(i: int) -> float:
        s = n / units[i][0]
        return round(s, 0 if abs(s) >= 100 else 1 if abs(s) >= 10 else 2)

    unit = -1
    for i, (size, _) in enumerate(units):
        if a >= size:
            unit = i
    if unit >= 0:
        value = scale(unit)
        if abs(value) >= 1000 and unit < len(units) - 1:
            unit += 1
            value = scale(unit)
        return f"{_trim(value)}{units[unit][1]}"
    if a != 0 and a < 0.1:
        return f"{n:.1e}".replace(".0e", "e") if a < 1e-4 else _trim(float(f"{n:.2g}"))
    return _trim(round(n, 2))


def _trim(n: float) -> str:
    return str(int(n)) if float(n).is_integer() else str(n)


def _number_string(n: float, decimals: int | None, thousands: bool, min_decimals: int = 0) -> str:
    fixed = None if decimals is None else min(20, max(0, int(decimals)))
    lo = fixed if fixed is not None else min_decimals
    hi = fixed if fixed is not None else max(2, min_decimals)
    ip, _, fp = f"{abs(n):.{hi}f}".partition(".")
    fp = fp.rstrip("0").ljust(lo, "0")
    body = f"{int(ip):,}" if thousands else ip
    body = f"{body}.{fp}" if fp else body
    return f"-{body}" if n < 0 and any(c not in "0.," for c in body) else body


def _numeric(v: Any) -> float | None:
    return to_number(v) if isinstance(v, (int, float, str)) and not isinstance(v, bool) else None


def _date_string(v: Any, with_time: bool) -> str:
    p = parse_iso(v)
    if p:
        return _date_text(p, with_time and p.has_time)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        try:
            d = datetime.fromtimestamp((v * 1000 if abs(v) < 1e11 else v) / 1000, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return str(v)
        return _date_text(IsoParts(d.year, d.month, d.day, d.hour, d.minute, d.second, True), with_time)
    return str(v)


def format_value(v: Any, fmt: Fmt) -> str:
    """A cell as the page shows it for a value format. None renders as an empty string."""
    if v is None:
        return ""
    n = _numeric(v)
    if fmt.type == "number":
        body = str(v) if n is None else _number_string(n, fmt.decimals, fmt.thousands)
    elif fmt.type == "percent":
        body = str(v) if n is None else _number_string(n * 100, fmt.decimals, fmt.thousands) + "%"
    elif fmt.type == "currency":
        body = str(v) if n is None else f"{'-' if n < 0 else ''}${_number_string(abs(n), fmt.decimals, fmt.thousands, 2)}"
    elif fmt.type == "date":
        body = _date_string(v, False)
    elif fmt.type == "datetime":
        body = _date_string(v, True)
    elif fmt.type == "text":
        body = str(v)
    elif isinstance(v, bool):
        body = "true" if v else "false"
    elif isinstance(v, (int, float)):
        if not math.isfinite(v):
            body = str(v)
        elif fmt.decimals is None and abs(v) >= 1e6:
            body = compact_number(v)
        else:
            body = _number_string(v, fmt.decimals, fmt.thousands)
    elif isinstance(v, (dict, list)):
        body = json.dumps(v)
    else:
        body = str(v)
    return f"{fmt.prefix}{body}{fmt.suffix}"


# ---------------------------------------------------------------- aggregates

def apply_agg(values: list[Any], agg: str) -> float | None:
    """"none" sums numeric values so rows that land on one group still give one number."""
    if agg == "count":
        return float(sum(1 for v in values if v is not None))
    if agg == "countdistinct":
        return float(len({json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else str(v) for v in values if v is not None}))
    nums = [n for n in (to_number(v) for v in values) if n is not None]
    if not nums:
        return None
    if agg == "avg":
        return sum(nums) / len(nums)
    if agg == "min":
        return min(nums)
    if agg == "max":
        return max(nums)
    if agg == "median":
        nums.sort()
        mid = len(nums) >> 1
        return nums[mid] if len(nums) % 2 else (nums[mid - 1] + nums[mid]) / 2
    return float(sum(nums))


def agg_raw(values: list[Any], agg: str) -> Any:
    """Like apply_agg, but "none" returns the first non-null raw value so text fields survive."""
    if agg == "none":
        return next((v for v in values if v is not None), None)
    return apply_agg(values, agg)


def value_kind(values: list[Any]) -> str:
    seen, time, num = False, True, True
    for v in values:
        if v is None:
            continue
        seen = True
        if time and parse_iso(v) is None:
            time = False
        if num and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)):
            num = False
        if not time and not num:
            return "text"
    if not seen:
        return "text"
    return "time" if time else "num" if num else "text"


def _bin_parts(p: IsoParts, bin_: str) -> str:
    if bin_ == "year":
        return str(p.y)
    if bin_ == "quarter":
        return f"{p.y}-Q{math.ceil(p.mo / 3)}"
    if bin_ == "month":
        return f"{p.y}-{p.mo:02d}"
    if bin_ == "week":
        d = _safe_date(p)
        d = date.fromordinal(d.toordinal() - d.weekday())
        return f"{d.year}-{d.month:02d}-{d.day:02d}"
    if bin_ == "day":
        return f"{p.y}-{p.mo:02d}-{p.d:02d}"
    return f"{p.y}-{p.mo:02d}-{p.d:02d} {p.h:02d}:00"


def _safe_date(p: IsoParts) -> date:
    """The calendar date, rolling a day past the end of the month into the next like JavaScript's Date.UTC does (Feb 30 is Mar 2)."""
    return date(p.y, p.mo, 1) + timedelta(days=p.d - 1)


def bin_key(raw: Any, bin_: str) -> str:
    if raw is None:
        return NULL_KEY
    if bin_ != "none":
        p = parse_iso(raw)
        if p:
            return _bin_parts(p, bin_)
    return json.dumps(raw) if isinstance(raw, (dict, list)) else _scalar_text(raw)


def _scalar_text(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))  # JavaScript prints 3.0 as 3
    return str(v)


def _bin_label(key: str, bin_: str) -> str:
    if bin_ == "year":
        return key
    if bin_ == "quarter":
        y, _, q = key.partition("-")
        return f"{q} {y}"
    if bin_ == "month":
        y, _, m = key.partition("-")
        return f"{MONTHS[int(m) - 1] if m.isdigit() and 1 <= int(m) <= 12 else m} {y}"
    p = parse_iso(key)
    return _date_text(p, bin_ == "hour") if p else key


def cat_label(key: str, raw: Any, ref: Ref) -> str:
    if key == NULL_KEY:
        return "Null"
    p = parse_iso(raw)
    if ref.bin != "none" and p:
        return _bin_label(key, ref.bin)
    if ref.fmt.type != "auto":
        return format_value(raw, ref.fmt)
    if p:
        return _date_text(p, p.has_time and (p.h != 0 or p.mi != 0))
    return key


def _text_key(s: str) -> list[tuple[int, int, str]]:
    return [(0, int(t), "") if t.isdigit() else (1, 0, t.casefold()) for t in re.split(r"(\d+)", s) if t]


def order_keys(keys: list[str], kind: str, sort: str) -> list[str]:
    """With sort "none", temporal and numeric keys ascend and text keeps its first seen order."""
    out = [k for k in keys if k != NULL_KEY]
    mode = ("none" if kind == "text" else "asc") if sort == "none" else sort
    if mode != "none":
        out.sort(key=(lambda k: float(k)) if kind == "num" else _text_key)
        if mode == "desc":
            out.reverse()
    if len(out) != len(keys):
        out.append(NULL_KEY)
    return out


def compare_values(a: Any, b: Any) -> int:
    na, nb = to_number(a), to_number(b)
    if na is not None and nb is not None:
        return (na > nb) - (na < nb)
    ka, kb = _text_key(str(a)), _text_key(str(b))
    return (ka > kb) - (ka < kb)


@dataclass
class Group:
    key: str
    raw: Any
    rows: list[int]


def group_rows(data: Data, col: int, bin_: str, subset: list[int] | None = None) -> dict[str, Group]:
    groups: dict[str, Group] = {}
    for r in (range(len(data.rows)) if subset is None else subset):
        raw = data.rows[r][col]
        key = bin_key(raw, bin_)
        g = groups.get(key)
        if g:
            g.rows.append(r)
        else:
            groups[key] = Group(key, raw, [r])
    return groups


def _ordered(groups: dict[str, Group], kind: str, sort: str) -> list[Group]:
    return [groups[k] for k in order_keys(list(groups), kind, sort)]


# ---------------------------------------------------------------- chart models

@dataclass
class SeriesData:
    name: str
    ref: Ref
    values: list[float | None]


@dataclass
class Cartesian:
    cats: list[str] = field(default_factory=list)
    series: list[SeriesData] = field(default_factory=list)
    kind: str = "text"


def build_cartesian(data: Data, x: Ref | None, ys: list[Ref], color: Ref | None) -> Cartesian:
    """x categories by series: one per y field, or per color value when a color field is set."""
    if x is None or not has_field(data, x):
        return Cartesian()
    y_refs = [r for r in ys if has_field(data, r)]
    if not y_refs:
        return Cartesian()
    xi = data.index(x.field)
    kind = value_kind(data.values(x.field))
    x_groups = list(group_rows(data, xi, x.bin).values())

    color = color if has_field(data, color) else None
    color_of: dict[int, str] = {}
    color_keys = [""]
    color_labels: dict[str, str] = {}
    if color:
        groups = group_rows(data, data.index(color.field), color.bin)
        for g in groups.values():
            color_labels[g.key] = cat_label(g.key, g.raw, color)
            for r in g.rows:
                color_of[r] = g.key
        color_keys = order_keys(list(groups), value_kind(data.values(color.field)), color.sort)

    specs: list[tuple[str, Ref, str | None]] = []
    used: dict[str, int] = {}

    def unique(name: str) -> str:
        used[name] = used.get(name, 0) + 1
        return name if used[name] == 1 else f"{name} ({used[name]})"

    if color:
        for ck in color_keys:
            for ref in y_refs:
                cl = color_labels.get(ck, ck)
                specs.append((unique(cl if len(y_refs) == 1 else f"{cl} - {ref.name}"), ref, ck))
    else:
        specs.extend((unique(ref.name), ref, None) for ref in y_refs)

    y_idx = [data.index(s[1].field) for s in specs]
    matrix: list[list[float | None]] = [[] for _ in specs]
    for g in x_groups:
        by_color: dict[str, list[int]] = {}
        if color:
            for r in g.rows:
                by_color.setdefault(color_of[r], []).append(r)
        for si, (_, ref, ck) in enumerate(specs):
            rows = g.rows if ck is None else by_color.get(ck, [])
            matrix[si].append(None if not rows else apply_agg([data.rows[r][y_idx[si]] for r in rows], ref.agg))

    order = list(range(len(x_groups)))
    sort_ref = next((r for r in y_refs if r.sort != "none"), None)
    if sort_ref is not None:
        def total(ci: int) -> float:
            return sum(matrix[si][ci] or 0 for si, s in enumerate(specs) if s[1] is sort_ref)
        order.sort(key=total, reverse=sort_ref.sort == "desc")
    else:
        key_to_idx = {g.key: i for i, g in enumerate(x_groups)}
        order = [key_to_idx[k] for k in order_keys([g.key for g in x_groups], kind, x.sort)]
    return Cartesian([cat_label(x_groups[i].key, x_groups[i].raw, x) for i in order],
                     [SeriesData(name, ref, [matrix[si][i] for i in order]) for si, (name, ref, _) in enumerate(specs)], kind)


@dataclass
class HistBin:
    lo: float
    hi: float
    count: int


def build_histogram(data: Data, x: Ref | None, bins: Any) -> list[HistBin]:
    if x is None or not has_field(data, x):
        return []
    nums = [n for n in (to_number(v) for v in data.values(x.field)) if n is not None]
    if not nums:
        return []
    lo, hi = min(nums), max(nums)
    count = 1 if hi == lo else max(1, min(200, round(bins) if isinstance(bins, (int, float)) and bins else 10))
    width = 1 if hi == lo else (hi - lo) / count
    out = [HistBin(lo + i * width, lo + (i + 1) * width, 0) for i in range(count)]
    for n in nums:
        out[min(count - 1, int((n - lo) // width))].count += 1
    return out


@dataclass
class ScatterGroup:
    name: str | None
    points: list[tuple[float, float, float | None]]


def build_scatter(data: Data, x: Ref | None, y: Ref | None, color: Ref | None, size: Ref | None) -> tuple[list[ScatterGroup], bool]:
    """Raw points split into one group per color value, and whether x is temporal."""
    if x is None or y is None or not has_field(data, x) or not has_field(data, y):
        return [], False
    xi, yi = data.index(x.field), data.index(y.field)
    color = color if has_field(data, color) else None
    size = size if has_field(data, size) else None
    ci = data.index(color.field) if color else -1
    si = data.index(size.field) if size else -1
    temporal = value_kind(data.values(x.field)) == "time"
    groups: dict[str, tuple[Any, list[tuple[float, float, float | None]]]] = {}
    count = 0
    for row in data.rows:
        if count >= MAX_POINTS:
            break
        if temporal:
            p = parse_iso(row[xi])
            px = None if p is None else datetime(*_clamp(p), tzinfo=timezone.utc).timestamp()
        else:
            px = to_number(row[xi])
        py = to_number(row[yi])
        if px is None or py is None:
            continue
        key = bin_key(row[ci], color.bin) if color else ""
        groups.setdefault(key, (row[ci] if color else None, []))[1].append((px, py, to_number(row[si]) if si >= 0 else None))
        count += 1
    keys = order_keys(list(groups), value_kind(data.values(color.field)), color.sort) if color else list(groups)
    return [ScatterGroup(cat_label(k, groups[k][0], color) if color else None, groups[k][1]) for k in keys], temporal


def _clamp(p: IsoParts) -> tuple[int, int, int, int, int, int]:
    d = _safe_date(p)
    return d.year, d.month, d.day, min(p.h, 23), min(p.mi, 59), min(p.s, 59)


@dataclass
class Heatmap:
    xs: list[str] = field(default_factory=list)
    ys: list[str] = field(default_factory=list)
    cells: list[list[float | None]] = field(default_factory=list)  # [y][x]; None where no row falls
    present: list[list[bool]] = field(default_factory=list)
    lo: float = 0.0
    hi: float = 0.0


def build_heatmap(data: Data, x: Ref | None, y: Ref | None, color: Ref | None) -> Heatmap:
    if x is None or y is None or not has_field(data, x) or not has_field(data, y):
        return Heatmap()
    color = color if has_field(data, color) else None
    xi, yi = data.index(x.field), data.index(y.field)
    ci = data.index(color.field) if color else -1
    xg = _ordered(group_rows(data, xi, x.bin), value_kind(data.values(x.field)), x.sort)
    yg = _ordered(group_rows(data, yi, y.bin), value_kind(data.values(y.field)), y.sort)
    y_pos = {g.key: i for i, g in enumerate(yg)}
    cell_rows: list[list[list[int]]] = [[[] for _ in xg] for _ in yg]
    for xp, g in enumerate(xg):
        for r in g.rows:
            cell_rows[y_pos[bin_key(data.rows[r][yi], y.bin)]][xp].append(r)
    cells = [[None] * len(xg) for _ in yg]
    present = [[bool(rows) for rows in line] for line in cell_rows]
    lo, hi = math.inf, -math.inf
    for yp, line in enumerate(cell_rows):
        for xp, rows in enumerate(line):
            if rows and color:
                v = apply_agg([data.rows[r][ci] for r in rows], color.agg)
                cells[yp][xp] = v
                if v is not None:
                    lo, hi = min(lo, v), max(hi, v)
    if lo > hi:
        lo = hi = 0.0
    return Heatmap([cat_label(g.key, g.raw, x) for g in xg], [cat_label(g.key, g.raw, y) for g in yg], cells, present, lo, hi)


@dataclass
class Pivot:
    row_heads: list[list[str]]
    col_heads: list[list[str]]
    cells: list[list[list[Any]]]  # [row][col][value]
    row_totals: list[list[Any]]
    col_totals: list[list[Any]]
    grand: list[Any]


def _pivot_axes(data: Data, refs: list[Ref]) -> tuple[list[dict[str, Any]], list[int]]:
    idx = [data.index(r.field) for r in refs]
    by_key: dict[str, int] = {}
    axes: list[dict[str, Any]] = []
    row_axis: list[int] = []
    for r, row in enumerate(data.rows):
        keys = [bin_key(row[idx[i]], ref.bin) for i, ref in enumerate(refs)]
        joined = SEP.join(keys)
        a = by_key.get(joined)
        if a is None:
            a = len(axes)
            by_key[joined] = a
            axes.append({"keys": keys, "raws": [row[i] for i in idx], "rows": []})
        axes[a]["rows"].append(r)
        row_axis.append(a)
    ranks = []
    for level, ref in enumerate(refs):
        keys = list(dict.fromkeys(a["keys"][level] for a in axes))
        ordered = order_keys(keys, value_kind(data.values(ref.field)), "asc" if ref.sort == "none" else ref.sort)
        ranks.append({k: i for i, k in enumerate(ordered)})
    order = sorted(range(len(axes)), key=lambda a: [ranks[lv][axes[a]["keys"][lv]] for lv in range(len(refs))])
    remap = {frm: to for to, frm in enumerate(order)}
    return [axes[i] for i in order], [remap[a] for a in row_axis]


def build_pivot(data: Data, rows: list[Ref], cols: list[Ref], values: list[Ref]) -> Pivot:
    row_refs = [r for r in rows if has_field(data, r)]
    col_refs = [r for r in cols if has_field(data, r)]
    val_refs = [r for r in values if has_field(data, r)]
    row_axes, row_axis = _pivot_axes(data, row_refs)
    col_axes, col_axis = _pivot_axes(data, col_refs)
    v_idx = [data.index(r.field) for r in val_refs]

    def agg_rows(idx: list[int]) -> list[Any]:
        return [None if not idx else agg_raw([data.rows[r][v_idx[v]] for r in idx], ref.agg) for v, ref in enumerate(val_refs)]

    cell_rows: list[list[list[int]]] = [[[] for _ in col_axes] for _ in row_axes]
    for r in range(len(data.rows)):
        cell_rows[row_axis[r]][col_axis[r]].append(r)

    def head(axis: dict[str, Any], refs: list[Ref]) -> list[str]:
        return [cat_label(k, axis["raws"][i], refs[i]) for i, k in enumerate(axis["keys"])]

    return Pivot([head(a, row_refs) for a in row_axes], [head(a, col_refs) for a in col_axes],
                 [[agg_rows(c) for c in line] for line in cell_rows], [agg_rows(a["rows"]) for a in row_axes],
                 [agg_rows(a["rows"]) for a in col_axes], agg_rows(list(range(len(data.rows)))))


def quantile(sorted_nums: list[float], p: float) -> float:
    pos = (len(sorted_nums) - 1) * p
    lo, hi = math.floor(pos), math.ceil(pos)
    return sorted_nums[lo] + (sorted_nums[hi] - sorted_nums[lo]) * (pos - lo)


@dataclass
class BoxData:
    categories: list[str] = field(default_factory=list)
    boxes: list[tuple[float, float, float, float, float]] = field(default_factory=list)
    outliers: list[tuple[int, float]] = field(default_factory=list)


def build_box(data: Data, x: Ref | None, y: Ref | None) -> BoxData:
    """Quartiles per x group; whiskers reach the furthest points within 1.5 IQR and the rest are outliers."""
    out = BoxData()
    if y is None or not has_field(data, y):
        return out
    yi = data.index(y.field)
    x = x if has_field(data, x) else None
    groups: list[tuple[str, list[int]]] = []
    if x:
        by_key = group_rows(data, data.index(x.field), x.bin)
        for key in order_keys(list(by_key), value_kind(data.values(x.field)), x.sort):
            g = by_key[key]
            groups.append((cat_label(g.key, g.raw, x), g.rows))
    else:
        groups.append((y.name, list(range(len(data.rows)))))
    for label, rows in groups:
        nums = sorted(n for n in (to_number(data.rows[r][yi]) for r in rows) if n is not None)
        if not nums:
            continue
        q1, q3 = quantile(nums, 0.25), quantile(nums, 0.75)
        fence_lo, fence_hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
        inside = [n for n in nums if fence_lo <= n <= fence_hi]
        idx = len(out.categories)
        out.categories.append(label)
        out.boxes.append((inside[0], q1, quantile(nums, 0.5), q3, inside[-1]))
        out.outliers.extend((idx, n) for n in nums if n < fence_lo or n > fence_hi)
    return out


# ---------------------------------------------------------------- filters (frontend/src/components/dashboards/filters.ts)

def _default_filter_value(f: dict[str, Any]) -> Any:
    kind, default = f.get("kind"), f.get("default") or ""
    if kind in ("multiple", "date_range", "range"):
        if not default:
            return [] if kind == "multiple" else ["", ""]
        try:
            v = json.loads(default)
        except ValueError:
            return [] if kind == "multiple" else ["", ""]
        return [str(x) for x in v] if isinstance(v, list) else []
    return default


def filter_value(w: dict[str, Any], values: dict[str, Any]) -> Any:
    """The selection of a filter widget: the given value, else its saved default."""
    return values[w["id"]] if w["id"] in values else _default_filter_value(w.get("filter") or {})


def is_empty(v: Any) -> bool:
    if v is None or v == "":
        return True
    return isinstance(v, list) and all(x == "" for x in v)


def _matches(kind: str, v: Any, raw: Any) -> bool:
    if is_empty(v):
        return True
    s = "" if raw is None else _scalar_text(raw)
    if kind == "single":
        return s == v
    if kind == "multiple":
        return s in v
    if kind == "text":
        return str(v).lower() in s.lower()
    if kind == "date":
        return s[:10] == str(v)[:10]
    if kind == "date_range":
        lo, hi = v[0], v[1]
        return (not lo or s[:10] >= lo) and (not hi or s[:10] <= hi)
    if kind == "range":
        n = to_number(raw)
        lo, hi = v[0], v[1]
        return n is not None and (lo == "" or n >= float(lo)) and (hi == "" or n <= float(hi))
    return True


def filter_rows(data: Data, dataset_id: str, filters: list[dict[str, Any]], values: dict[str, Any]) -> Data:
    """Rows of a dataset that pass every field bound filter."""
    active: list[tuple[str, Any, int]] = []
    for w in filters:
        f = w.get("filter")
        if not isinstance(f, dict):
            continue
        v = filter_value(w, values)
        if is_empty(v):
            continue
        for b in f.get("bindings", []):
            if b.get("kind") == "field" and b.get("dataset_id") == dataset_id and data.index(b.get("field", "")) >= 0:
                active.append((f.get("kind", ""), v, data.index(b["field"])))
    if not active:
        return data
    try:
        return data.subset([r for r in data.rows if all(_matches(k, v, r[i]) for k, v, i in active)])
    except (TypeError, ValueError):
        return data  # a malformed saved default must not stop the snapshot


def describe_filter(w: dict[str, Any], values: dict[str, Any]) -> str:
    """The selection as text: "All" when nothing is chosen."""
    v = filter_value(w, values)
    if is_empty(v):
        return "All"
    if isinstance(v, list):
        if (w.get("filter") or {}).get("kind") in ("date_range", "range"):
            return f"{v[0] or '...'} to {v[1] or '...'}"
        return ", ".join(str(x) for x in v)
    return str(v)
