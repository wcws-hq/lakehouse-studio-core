# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`ai_forecast`, the Databricks table-valued time series function, on the DuckDB engine (see docs/ai-functions.md).

    SELECT * FROM ai_forecast(TABLE(observed), horizon => '2016-03-31', time_col => 'ds', value_col => 'revenue' [, group_col, covariate_col, prediction_interval_width,
                              frequency, holiday_region, positive_only, version])

`tablefns.expand` hands the call over as an `Invocation`; `expand` below reads the relation it was given on the statement's own connection (the first argument is a subquery,
so table access, row filters and column masks already apply to it), forecasts every group in Python and returns the result as a relation that takes the call's place.

Databricks runs a time series foundation model. This app ships none, and forecasts with classical methods that need nothing but numpy, chosen per series and per value column
by a deterministic holdout. Its numbers are NOT those of Databricks and were not validated against them.

The method, for one series (`forecast_series`):

* The series is the value column on the frequency grid of its group, at most the last `FIT_WINDOW` steps. A missing step or a NULL inside the series is filled by linear
  interpolation, trailing missing values repeat the last value, leading ones are dropped.
* Candidates: naive (the last value), drift (the last value plus the average change), seasonal naive with drift (the value one season ago plus the average seasonal change),
  damped trend exponential smoothing, additive Holt-Winters with a damped trend, and the last two on the logarithm of a strictly positive series (a multiplicative model; its
  forecast is the median, and its interval is asymmetric and never below zero). A season is used only when the frequency has one (hourly 24, daily 7, weekly 52, monthly 12,
  quarterly 4) and the training part holds at least two full seasons. The smoothing parameters come from a small fixed grid, the one with the least squared one-step error.
* The last max(season, 8) steps, at most a quarter of the series, are held out; each candidate is fitted on the rest and the one with the least root mean squared error on the held
  out steps wins (a tie goes to the simpler one). It is then fitted again on the whole series. A series shorter than 6 steps is forecast by the naive model.
* The interval is the forecast plus and minus z times the standard deviation of the forecast error at each step, z = the normal quantile of (1 + width) / 2. That standard deviation
  is the root mean square of the one-step in-sample errors (corrected for the fitted parameters), widened by the model: sqrt(h) for naive, sqrt(h (1 + h / n)) for drift,
  sqrt(ceil(h / season)) for seasonal naive, and sqrt(1 + sum of c_j squared for j below h) for the smoothing models, with c_j = alpha + beta phi (1 - phi^j) / (1 - phi) +
  gamma [j is a multiple of the season] (the impulse response of the additive model).
* Covariates (version 2) are a regression: the value column is regressed on the covariates that are known for every forecast step (an intercept and one coefficient each, by least
  squares over the history); the remainder is forecast by the method above and the effect of the future covariate values is added back. A covariate with no values over the
  forecast steps is used as a past-only covariate, which adds nothing.
"""
import math
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from statistics import NormalDist
from typing import Any, Callable

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
from sqlglot import exp

from app.docintel.sqlfuncs.tablefns import Invocation
from app.engines import statement
from app.engines.statement import FunctionError

MAX_INPUT_ROWS = 1_000_000  # rows the relation may have
MAX_VALUE_COLUMNS = 100  # Databricks: up to 100 metrics
MAX_GROUPS = 10_000
MAX_SERIES = 20_000  # groups times value columns
MAX_STEPS = 100_000  # forecast steps in one group
MAX_OUTPUT_ROWS = 2_000_000
MAX_OUTPUT_VALUES = 10_000_000  # output rows times value columns
MAX_HISTORY_STEPS = 1_000_000  # steps from the first to the last observation of a group on its grid
FIT_WINDOW = 400  # the model reads the last this many steps of a series
FREQUENCY_GAPS = 100  # the frequency of a group is the most common step among its last this many gaps
MIN_OBSERVATIONS = 2  # rows with a value a group needs
DEFAULT_WIDTH = 0.95  # the Databricks page does not say; 0.95 is the usual choice
_SELECTION_MIN = 6  # a shorter series is forecast by the naive model
_SMOOTHING_MIN = 8  # training points the smoothing models need
_MAX_SEASON = FIT_WINDOW // 2

_EPOCH = datetime(1970, 1, 1)
_SECOND = 1_000_000
_MINUTE = 60 * _SECOND
_HOUR = 60 * _MINUTE
_DAY = 24 * _HOUR
_WEEK = 7 * _DAY

ARGUMENTS = {"horizon", "time_col", "value_col", "group_col", "covariate_col", "prediction_interval_width", "frequency", "holiday_region", "positive_only", "version"}
_VERSION_2 = ("covariate_col", "holiday_region", "positive_only")

# ---------------------------------------------------------------------------- frequencies

_FIXED = {"us": 1, "ms": 1_000, "s": _SECOND, "S": _SECOND, "min": _MINUTE, "T": _MINUTE, "h": _HOUR, "H": _HOUR, "D": _DAY, "W": _WEEK}
_CALENDAR = {"M": ("end", 1), "ME": ("end", 1), "MS": ("start", 1), "Q": ("end", 3), "QE": ("end", 3), "QS": ("start", 3),
             "Y": ("end", 12), "YE": ("end", 12), "A": ("end", 12), "YS": ("start", 12), "AS": ("start", 12)}
_WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
_ALIAS = re.compile(r"^(\d*)([A-Za-z]+)(?:-([A-Za-z]+))?$")
SUPPORTED_ALIASES = "us, ms, s, min, h, D, W (W-MON ...), ME, MS, QE, QS, YE, YS, with an optional count in front such as 15min or 2W"


def _month_index(us: np.ndarray) -> np.ndarray:
    return us.astype("datetime64[us]").astype("datetime64[M]").astype(np.int64)


def _month_start(months: np.ndarray) -> np.ndarray:
    return months.astype("datetime64[M]").astype("datetime64[us]").astype(np.int64)


@dataclass(frozen=True)
class Frequency:
    """The step of a time series: `fixed` (`step` microseconds) or `calendar` (`step` months, on the first or last day of the month, or on the same day of the month, clamped
    to the month's length: `day` is the day it was seen on)."""
    kind: str
    step: int
    anchor: str = ""
    day: int = 0
    weekday: int | None = None  # only a frequency a person wrote, such as W-MON

    @property
    def key(self) -> tuple[str, int, str]:
        return (self.kind, self.step, self.anchor)

    @property
    def label(self) -> str:
        if self.kind == "fixed":
            for unit, name in ((_WEEK, "W"), (_DAY, "D"), (_HOUR, "h"), (_MINUTE, "min"), (_SECOND, "s"), (1_000, "ms")):
                if self.step % unit == 0:
                    n = self.step // unit
                    return f"{n if n > 1 else ''}{name}"
            return f"{self.step}us"
        if self.anchor == "day":
            every = {1: "monthly", 3: "quarterly", 12: "yearly"}.get(self.step, f"every {self.step} months")
            return f"{every} on the same day of the month"
        letter, n = ("Y", self.step // 12) if self.step % 12 == 0 else ("Q", self.step // 3) if self.step % 3 == 0 else ("M", self.step)
        return f"{n if n > 1 else ''}{letter}{'S' if self.anchor == 'start' else 'E'}"

    def shift(self, anchor: int, k: np.ndarray) -> np.ndarray:
        """The times (microseconds) `k` steps after `anchor` (before it for a negative k), as the grid through `anchor` has them."""
        k = np.asarray(k, dtype=np.int64)
        if self.kind == "fixed":
            return anchor + k * self.step
        base = np.array([anchor], dtype=np.int64)
        month0 = int(_month_index(base)[0])
        rest = anchor - int(_month_start(np.array([month0]))[0])
        day0, tod = rest // _DAY + 1, rest % _DAY
        months = month0 + k * self.step
        starts = _month_start(months)
        length = (_month_start(months + 1) - starts) // _DAY
        day = np.ones_like(length) if self.anchor == "start" else length if self.anchor == "end" else np.minimum(self.day or day0, length)
        return starts + (day - 1) * _DAY + tod

    def position(self, anchor: int, times: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """For each time its step number relative to `anchor` (0 is the anchor, negative before it), and whether it lies exactly on the grid through `anchor`."""
        if self.kind == "fixed":
            delta = times - anchor
            return delta // self.step, delta % self.step == 0
        delta = _month_index(times) - int(_month_index(np.array([anchor]))[0])
        k = delta // self.step
        return k, (delta % self.step == 0) & (self.shift(anchor, k) == times)


def parse_frequency(alias: str) -> Frequency:
    """A pandas offset alias (`D`, `W`, `W-MON`, `ME`, `MS`, `QE`, `YS`, `15min`, `h`, ...); ValueError when it is not one of those this function supports."""
    m = _ALIAS.match(alias.strip())
    count = int(m.group(1)) if m and m.group(1) else 1
    if m is None or count < 1:
        raise ValueError(alias)
    unit, suffix = m.group(2), (m.group(3) or "").upper()
    if unit in _FIXED:
        if suffix and not (unit == "W" and suffix in _WEEKDAYS):
            raise ValueError(alias)
        return Frequency("fixed", count * _FIXED[unit], weekday=_WEEKDAYS.index(suffix) if suffix else None)
    if unit in _CALENDAR:
        anchor, months = _CALENDAR[unit]
        if suffix and not (months > 1 and suffix in _MONTHS):  # the month a quarter or a year starts in is not checked
            raise ValueError(alias)
        return Frequency("calendar", count * months, anchor)
    raise ValueError(alias)


def infer_frequency(times: np.ndarray) -> Frequency:
    """The frequency of a series from its times (distinct, ascending, at least two, microseconds since 1970): the most common step among the last `FREQUENCY_GAPS` gaps. A gap
    votes for its length in time and, when it joins the first days, the last days or the same day of two months, for that many months; a tie goes to the months (a series
    that is one month apart is monthly, not 31 days), then to the shorter step. 99 Mondays and one Tuesday are weekly."""
    t = np.asarray(times, dtype=np.int64)[-(FREQUENCY_GAPS + 1):]
    votes: Counter[tuple[str, int, str]] = Counter()
    gaps, counts = np.unique(np.diff(t), return_counts=True)
    for gap, count in zip(gaps.tolist(), counts.tolist()):
        votes[("fixed", gap, "")] += count
    month = _month_index(t)
    starts = _month_start(month)
    rest = t - starts
    day, tod = rest // _DAY + 1, rest % _DAY
    length = (_month_start(month + 1) - starts) // _DAY
    months = np.diff(month)
    both_start = (day[:-1] == 1) & (day[1:] == 1)
    both_end = (day[:-1] == length[:-1]) & (day[1:] == length[1:])
    same_day = day[1:] == np.minimum(day[:-1], length[1:])
    for i in np.flatnonzero((months >= 1) & (tod[:-1] == tod[1:]) & (both_start | both_end | same_day)).tolist():
        votes[("calendar", int(months[i]), "start" if both_start[i] else "end" if both_end[i] else "day")] += 1
    kind, step, anchor = max(votes, key=lambda key: (votes[key], key[0] == "calendar", -key[1]))[:3]
    return Frequency(kind, step, anchor, day=int(day.max()) if anchor == "day" else 0)


def season_length(freq: Frequency) -> int:
    """Steps in the seasonal cycle of a frequency, 0 when there is none to use: hourly 24, daily 7, weekly 52, monthly 12, quarterly 4; a step that divides a day or an hour
    (15 minutes 96, a minute 60); a year has no cycle."""
    if freq.kind == "calendar":
        return 12 // freq.step if freq.step < 12 and 12 % freq.step == 0 else 0
    if freq.step == _WEEK:
        return 52
    if freq.step == _DAY:
        return 7
    for cycle in (_DAY, _HOUR):
        if cycle % freq.step == 0 and 2 <= cycle // freq.step <= _MAX_SEASON:
            return cycle // freq.step
    return 0


# ---------------------------------------------------------------------------- the models of one series

@dataclass
class _Fit:
    name: str
    sigma: float
    point: Callable[[int], np.ndarray]  # the forecast for steps 1..h on the scale the model was fitted on
    spread: Callable[[int], np.ndarray]  # the standard deviation of the forecast error for steps 1..h, on that scale
    log: bool = False

    def middle(self, steps: int) -> np.ndarray:
        mid = self.point(steps)
        return np.exp(mid) if self.log else mid

    def interval(self, steps: int, z: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        mid, spread = self.point(steps), z * self.spread(steps)
        return (np.exp(mid), np.exp(mid - spread), np.exp(mid + spread)) if self.log else (mid, mid - spread, mid + spread)


@dataclass
class Forecast:
    model: str
    mid: np.ndarray
    lower: np.ndarray
    upper: np.ndarray


def _rms(errors: np.ndarray, fitted: int) -> float:
    return math.sqrt(float(errors @ errors) / max(len(errors) - fitted, 1))


def _naive(y: np.ndarray) -> _Fit:
    sigma, last = _rms(np.diff(y), 0), float(y[-1])
    return _Fit("naive", sigma, lambda h: np.full(h, last), lambda h: sigma * np.sqrt(np.arange(1, h + 1)))


def _drift(y: np.ndarray) -> _Fit:
    n, last = len(y), float(y[-1])
    slope = (y[-1] - y[0]) / (n - 1)
    sigma = _rms(np.diff(y) - slope, 1)

    def spread(h: int) -> np.ndarray:
        k = np.arange(1, h + 1)
        return sigma * np.sqrt(k * (1 + k / n))

    return _Fit("drift", sigma, lambda h: last + slope * np.arange(1, h + 1), spread)


def _seasonal_naive(y: np.ndarray, m: int) -> _Fit:
    n = len(y)
    seasonal = y[m:] - y[:-m]
    delta = float(seasonal.mean())
    sigma = _rms(seasonal - delta, 1)

    def point(h: int) -> np.ndarray:
        step = np.arange(h)
        return y[n - m + step % m] + (step // m + 1) * delta

    return _Fit("seasonal naive", sigma, point, lambda h: sigma * np.sqrt(np.arange(h) // m + 1))


_ALPHAS, _BETA_STARS, _PHIS, _GAMMA_STARS = (0.1, 0.3, 0.6, 0.9), (0.0, 0.1, 0.4), (0.0, 0.9, 0.98), (0.05, 0.3, 0.7)


def _grid(seasonal: bool) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    alpha, beta_star, phi, gamma_star = (a.ravel() for a in np.meshgrid(_ALPHAS, _BETA_STARS, _PHIS, _GAMMA_STARS if seasonal else (0.0,), indexing="ij"))
    return alpha, alpha * beta_star, phi, (1.0 - alpha) * gamma_star


_GRIDS = {False: _grid(False), True: _grid(True)}


def _smoothing(z: np.ndarray, m: int, name: str, log: bool) -> _Fit | None:
    """Exponential smoothing with a damped additive trend (and an additive season when `m` > 0), the error-trend-season form: level, trend and season move by alpha, beta and
    gamma times the one-step error. Every parameter combination of the grid runs in one pass (arrays over the grid); None when none of them gives a finite error."""
    n = len(z)
    alpha, beta, phi, gamma = _GRIDS[m > 0]
    size = alpha.size
    if m:
        first = z[:m]
        mean, slope = float(first.mean()), float((z[m:2 * m].mean() - first.mean()) / m)
        season = np.tile(first - (mean + slope * (np.arange(m) - (m - 1) / 2)), (size, 1))
        level, start = np.full(size, mean + slope * (m - 1) / 2), m
    else:
        reach = min(4, n - 1)
        slope, season = float((z[reach] - z[0]) / reach), None
        level, start = np.full(size, float(z[0])), 1
    trend = np.full(size, slope)
    errors = np.empty((n - start, size))
    with np.errstate(all="ignore"):
        for i in range(start, n):
            step = level + phi * trend
            if m:
                col = i % m
                err = z[i] - step - season[:, col]  # type: ignore[index]
                season[:, col] += gamma * err  # type: ignore[index]
            else:
                err = z[i] - step
            errors[i - start] = err
            level = step + alpha * err
            trend = phi * trend + beta * err
        squared = np.where(np.isfinite(errors), errors, np.inf)
        score = np.einsum("ij,ij->j", squared, squared)
    best = int(np.argmin(score))
    if not np.isfinite(score[best]):
        return None
    a, b, p, g = float(alpha[best]), float(beta[best]), float(phi[best]), float(gamma[best])
    lvl, trd = float(level[best]), float(trend[best])
    cycle = season[best].copy() if m else None  # type: ignore[index]
    sigma = _rms(errors[:, best], 4 if m else 3)

    def damping(steps: np.ndarray) -> np.ndarray:
        return p * (1 - p ** steps) / (1 - p) if p < 1 else steps.astype(float)

    def point(h: int) -> np.ndarray:
        steps = np.arange(1, h + 1)
        out = lvl + damping(steps) * trd
        return out + cycle[(n - 1 + steps) % m] if m else out  # type: ignore[index]

    def spread(h: int) -> np.ndarray:
        j = np.arange(1, h)
        c = a + b * damping(j) + (g * (j % m == 0) if m else 0.0)
        variance = np.ones(h)
        variance[1:] += np.cumsum(c * c)
        return sigma * np.sqrt(variance)

    return _Fit(name, sigma, point, spread, log)


def _fit_model(name: str, y: np.ndarray, m: int) -> _Fit | None:
    if name == "naive":
        return _naive(y)
    if name == "drift":
        return _drift(y)
    if name == "seasonal naive":
        return _seasonal_naive(y, m)
    log = name.startswith("log ")
    return _smoothing(np.log(y) if log else y, m if name.endswith("Holt-Winters") else 0, name, log)


def _available(train: int, m: int, positive: bool) -> list[str]:
    """The models worth trying on `train` points: a season needs two full seasons, the smoothing models a few points, the logarithm positive values."""
    seasonal = m >= 2 and train >= 2 * m
    names = ["naive", "drift"] + (["seasonal naive"] if seasonal else [])
    if train >= _SMOOTHING_MIN:
        smoothers = ["damped trend"] + (["Holt-Winters"] if seasonal else [])
        names += smoothers + ([f"log {s}" for s in smoothers] if positive else [])
    return names


def _ranked(y: np.ndarray, m: int) -> list[str]:
    """The candidate models, best first, by the root mean squared error of the steps held out at the end of the series."""
    n = len(y)
    if n < _SELECTION_MIN:
        return ["naive"]
    holdout = max(1, min(max(m, 8), n // 4))
    train, test = y[:-holdout], y[-holdout:]
    scores: dict[str, float] = {}
    for name in _available(len(train), m, bool((y > 0).all())):
        fit = _fit_model(name, train, m)
        with np.errstate(all="ignore"):
            miss = np.sqrt(np.mean((test - fit.middle(holdout)) ** 2)) if fit is not None else math.inf
        scores[name] = float(miss) if math.isfinite(miss) else math.inf
    return sorted(scores, key=scores.__getitem__)  # a stable sort: a tie keeps the simpler model first


def forecast_series(y: Any, steps: int, period: int = 0, width: float = DEFAULT_WIDTH, positive_only: bool = False, effect: np.ndarray | None = None) -> Forecast:
    """The forecast of the next `steps` values of the series `y` (finite numbers, at least `MIN_OBSERVATIONS`, equally spaced), with a prediction interval of `width`.
    `period` is the length of the seasonal cycle (0 for none). `effect` (one number per step) is added to the forecast and both bounds; `positive_only` then keeps all of them at
    zero or above. The choice among the models is deterministic, so the same series gives the same forecast."""
    series = np.asarray(y, dtype=float)
    if len(series) < MIN_OBSERVATIONS or not np.isfinite(series).all():
        raise ValueError(f"a series needs at least {MIN_OBSERVATIONS} finite values")
    if not 0 < width < 1:
        raise ValueError("the interval width must be between 0 and 1")
    z = NormalDist().inv_cdf(0.5 + width / 2)
    with np.errstate(all="ignore"):
        for name in _ranked(series, period):
            fit = _fit_model(name, series, period)
            if fit is None:
                continue
            mid, lower, upper = fit.interval(steps, z)
            if np.isfinite(mid).all() and np.isfinite(lower).all() and np.isfinite(upper).all():
                break
        else:
            name = "naive"
            mid, lower, upper = _naive(series).interval(steps, z)
    if effect is not None:
        mid, lower, upper = mid + effect, lower + effect, upper + effect
    if positive_only:
        mid, lower, upper = np.maximum(mid, 0.0), np.maximum(lower, 0.0), np.maximum(upper, 0.0)
    return Forecast(name, mid, lower, upper)


# ---------------------------------------------------------------------------- the arguments

def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _text(inv: Invocation, argument: str) -> str | None:
    value = inv.constant(argument)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise FunctionError(f"{argument} must be a quoted text such as '{argument}' => 'name'")
    return value


def _names(inv: Invocation, argument: str, required: bool = False) -> list[str]:
    """The column names in `argument`: one text or an array of texts."""
    value = inv.constant(argument)
    if value is None:
        if required:
            raise FunctionError(f"ai_forecast needs {argument}: the column to forecast, such as {argument} => 'revenue' or {argument} => ARRAY('revenue', 'orders')")
        return []
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items or not all(isinstance(i, str) and i.strip() for i in items):
        raise FunctionError(f"{argument} must be a column name or an array of column names, for example {argument} => 'revenue' or {argument} => ARRAY('a', 'b')")
    if len({i.lower() for i in items}) != len(items):
        raise FunctionError(f"{argument} names a column twice")
    return items


def _column(name: str, schema: pa.Schema, argument: str) -> str:
    """The column of the relation that `name` means: the same spelling, else the one that differs only in case."""
    names = schema.names
    if names.count(name) == 1:
        return name
    hits = [n for n in names if n.lower() == name.lower()]
    if len(hits) == 1:
        return hits[0]
    if hits or names.count(name) > 1:
        raise FunctionError(f"{argument} names '{name}', which is ambiguous: the table has more than one column that spells it. Select the columns you need with distinct names")
    raise FunctionError(f"{argument} names the column '{name}', which the table does not have. Its columns are: {', '.join(names)}")


def _horizon(inv: Invocation) -> int:
    """The horizon as microseconds since 1970 (a time zone is read as UTC)."""
    value = inv.constant("horizon")
    if value is None:
        raise FunctionError("ai_forecast needs horizon, the time the forecast ends (exclusive), for example horizon => '2016-03-31'")
    if isinstance(value, str):
        try:
            row = inv.conn.execute("SELECT try_cast(? AS TIMESTAMP)", [value]).fetchone()
            parsed = row[0] if row else None
        except (duckdb.Error, OverflowError, ValueError):
            parsed = None
        if not isinstance(parsed, datetime):
            raise FunctionError(f"horizon '{value[:60]}' is not a date or a timestamp. Write it like '2016-03-31' or '2016-03-31 12:00:00'")
        value = parsed
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
    elif isinstance(value, date):
        value = datetime(value.year, value.month, value.day)
    else:
        raise FunctionError("horizon must be a date or a timestamp, for example horizon => '2016-03-31'")
    return (value - _EPOCH) // timedelta(microseconds=1)


def _type_name(kind: pa.DataType) -> str:
    if pa.types.is_string(kind) or pa.types.is_large_string(kind):
        return "text"
    if pa.types.is_boolean(kind):
        return "BOOLEAN"
    if pa.types.is_time(kind):
        return "TIME"
    return str(kind)


def _boolean(inv: Invocation, argument: str) -> bool:
    value = inv.constant(argument, False)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise FunctionError(f"{argument} must be true or false")
    return value


@dataclass
class _Request:
    horizon: int
    time: str
    values: list[str]
    groups: list[str]
    covariates: list[str]
    width: float
    frequency: Frequency | None
    given: str | None
    positive_only: bool


def _request(inv: Invocation, schema: pa.Schema) -> _Request:
    version = inv.constant("version", "1")
    if isinstance(version, bool) or str(version).strip() not in ("1", "2"):
        raise FunctionError("version must be '1' or '2'. Version 1 is the default; version 2 adds covariate_col, holiday_region and positive_only")
    if str(version).strip() == "1":
        used = [a for a in _VERSION_2 if a in inv.named]
        if used:
            raise FunctionError(f"{', '.join(used)} {'needs' if len(used) == 1 else 'need'} version => '2'. The default is version 1; add version => '2' to the call")
    if "holiday_region" in inv.named:
        raise FunctionError("holiday_region is not supported here: this app has no holiday calendars, so a forecast cannot model holidays. Leave holiday_region out")
    horizon = _horizon(inv)
    time_name = _text(inv, "time_col")
    if time_name is None:
        raise FunctionError("ai_forecast needs time_col, the DATE or TIMESTAMP column, for example time_col => 'ds'")
    time = _column(time_name, schema, "time_col")
    kind = schema.field(time).type
    if not (pa.types.is_date(kind) or pa.types.is_timestamp(kind)):
        raise FunctionError(f"time_col '{time}' must be a DATE or a TIMESTAMP column, and it is {_type_name(kind)}. Cast it in the query you pass, for example CAST({time} AS DATE)")
    values = [_column(v, schema, "value_col") for v in _names(inv, "value_col", required=True)]
    if len(values) > MAX_VALUE_COLUMNS:
        raise FunctionError(f"value_col names {len(values)} columns; ai_forecast forecasts at most {MAX_VALUE_COLUMNS} in one call. Split them over several calls")
    groups = [_column(g, schema, "group_col") for g in _names(inv, "group_col")]
    covariates = [_column(c, schema, "covariate_col") for c in _names(inv, "covariate_col")]
    named = [time, *values, *groups, *covariates]
    if len({n.lower() for n in named}) != len(named):
        raise FunctionError("time_col, value_col, group_col and covariate_col must name different columns")
    for argument, columns in (("value_col", values), ("covariate_col", covariates)):
        for c in columns:
            t = schema.field(c).type
            if not (pa.types.is_integer(t) or pa.types.is_floating(t) or pa.types.is_decimal(t)):
                raise FunctionError(f"{argument} '{c}' must be a number (castable to DOUBLE), and it is {_type_name(t)}. Cast it in the query you pass, for example CAST({c} AS DOUBLE)")
    for c in groups:
        t = schema.field(c).type
        if pa.types.is_nested(t) or pa.types.is_binary(t) or pa.types.is_large_binary(t):
            raise FunctionError(f"group_col '{c}' must be a plain column (text, number, date, ...), and it is {_type_name(t)}")
    width = inv.constant("prediction_interval_width", DEFAULT_WIDTH)
    if width is None:
        width = DEFAULT_WIDTH
    try:
        width = float(width) if not isinstance(width, bool) else math.nan
    except (TypeError, ValueError):
        width = math.nan
    if not 0 < width < 1:
        raise FunctionError("prediction_interval_width must be a number between 0 and 1, for example 0.95")
    given = _text(inv, "frequency")
    try:
        frequency = parse_frequency(given) if given is not None else None
    except ValueError:
        raise FunctionError(f"frequency '{given}' is not supported. Use one of: {SUPPORTED_ALIASES}. Leave it out to infer it from the data") from None
    output = [time, *groups] + [f"{v}_{part}" for v in values for part in ("forecast", "upper", "lower")]
    if len({n.lower() for n in output}) != len(output):
        raise FunctionError("The result would have two columns with the same name (a group column is named like one of the value columns plus _forecast, _upper or _lower). Rename a column in the query you pass")
    return _Request(horizon, time, values, groups, covariates, width, frequency, given, _boolean(inv, "positive_only"))


# ---------------------------------------------------------------------------- the data

def _microseconds(column: pa.ChunkedArray) -> tuple[np.ndarray, np.ndarray]:
    """The time column as microseconds since 1970 (a time zone is read as UTC) and a mask of its NULLs."""
    ts = column.combine_chunks().cast(pa.timestamp("us"), safe=False)
    return pc.fill_null(ts.cast(pa.int64()), 0).to_numpy(zero_copy_only=False), ts.is_null().to_numpy(zero_copy_only=False)


def _numbers(table: pa.Table, names: list[str], rows: int) -> np.ndarray:
    out = np.full((rows, len(names)), np.nan)
    for j, name in enumerate(names):
        col = table.column(name).combine_chunks().cast(pa.float64())
        out[:, j] = col.to_numpy(zero_copy_only=False)
        if np.isinf(out[:, j]).any():
            raise FunctionError(f"The column '{name}' holds an infinite value, which cannot be forecast. Filter it out or replace it in the query you pass")
    return out


def _show(us: int, is_date: bool) -> str:
    text = str(_EPOCH + timedelta(microseconds=int(us)))
    return text[:10] if is_date else text


def _label(table: pa.Table, groups: list[str], row: int) -> str:
    if not groups:
        return "The table"
    return "The group " + ", ".join(f"{g} = {table.column(g)[row].as_py()!r}" for g in groups)


@dataclass
class _Plan:
    rows: np.ndarray  # every row of the group, by time (rows after the last observation can hold future covariates)
    seen: int  # the first this many of them are at or before the last observation
    frequency: Frequency
    last: int  # the last observed time
    steps: int
    label: str

    @property
    def observed(self) -> np.ndarray:
        return self.rows[:self.seen]


def _future(freq: Frequency, last: int, horizon: int, label: str) -> int:
    """How many grid steps lie after `last` and before `horizon`."""
    if horizon <= last:
        return 0
    if freq.kind == "fixed":
        steps = (horizon - last - 1) // freq.step
    else:
        reach = (int(_month_index(np.array([horizon]))[0]) - int(_month_index(np.array([last]))[0])) // freq.step + 2
        if reach > MAX_STEPS + 2:
            steps = reach
        else:
            times = freq.shift(last, np.arange(1, reach + 1))
            steps = int((times < horizon).sum())
    if steps > MAX_STEPS:
        raise FunctionError(f"{label} would get {steps:,} forecast steps ({freq.label}) before the horizon; ai_forecast forecasts at most {MAX_STEPS:,} steps per group. "
                            "Use a nearer horizon or aggregate the table to a coarser time step")
    return steps


def _plan(req: _Request, table: pa.Table, times: np.ndarray, values: np.ndarray, rows: np.ndarray, is_date: bool) -> _Plan:
    label = _label(table, req.groups, int(rows[0]))
    t = times[rows]
    if (np.diff(t) == 0).any():
        at = int(t[np.flatnonzero(np.diff(t) == 0)[0]])
        raise FunctionError(f"{label} has more than one row at {_show(at, is_date)}. ai_forecast needs one row per time step in each group; "
                            f"aggregate the table first, for example GROUP BY {req.time}{''.join(', ' + g for g in req.groups)}")
    filled = ~np.isnan(values[rows]).all(axis=1)
    if not filled.any():
        raise FunctionError(f"{label} has no values in {', '.join(req.values)}, so there is nothing to forecast")
    end = int(np.flatnonzero(filled)[-1])
    if int(filled.sum()) < MIN_OBSERVATIONS:
        raise FunctionError(f"{label} has {int(filled.sum())} {'observation' if filled.sum() == 1 else 'observations'}; ai_forecast needs at least {MIN_OBSERVATIONS} per group to forecast")
    seen, last = t[:end + 1], int(t[end])
    freq = infer_frequency(seen)
    if req.frequency is not None:
        want = req.frequency
        if want.key != freq.key or (want.weekday is not None and (last // _DAY + 3) % 7 != want.weekday):
            raise FunctionError(f"{label} has the frequency {freq.label}, the most common step between its latest observations, not {req.given!r}. "
                                "Leave frequency out, give the one the data has, or aggregate the table to the step you want first")
    steps_back, on_grid = freq.position(last, seen)
    if not on_grid.all():
        at = int(seen[np.flatnonzero(~on_grid)[0]])
        raise FunctionError(f"{label} has a time that is not on its {freq.label} steps: {_show(at, is_date)}. Round the time column to the step (for example with date_trunc) or aggregate the table")
    if -int(steps_back[0]) + 1 > MAX_HISTORY_STEPS:
        raise FunctionError(f"{label} spans more than {MAX_HISTORY_STEPS:,} {freq.label} steps; ai_forecast reads at most that many. Filter the table to a shorter period")
    return _Plan(rows, end + 1, freq, last, _future(freq, last, req.horizon, label), label)


def _series(plan: _Plan, times: np.ndarray, column: np.ndarray, name: str) -> tuple[np.ndarray, int]:
    """The series of one value column (`column`: its values at the observed rows) on the grid of its group, the last FIT_WINDOW steps at most, the gaps filled; and the step
    offset of its first element from the last time (negative or 0)."""
    back, _ = plan.frequency.position(plan.last, times[plan.observed])
    keep = (back > -FIT_WINDOW) & ~np.isnan(column)
    if int(keep.sum()) < MIN_OBSERVATIONS:
        raise FunctionError(f"{plan.label} has fewer than {MIN_OBSERVATIONS} values of {name} in its last {FIT_WINDOW} steps, which is all the model reads. Filter out the series or fill the column")
    low = int(back[keep].min())
    y = np.full(-low + 1, np.nan)
    y[back[keep] - low] = column[keep]
    gaps = np.isnan(y)
    if gaps.any():
        at = np.arange(len(y))
        y[gaps] = np.interp(at[gaps], at[~gaps], y[~gaps])  # a gap inside is a straight line; after the last value, the last value
    return y, low


def _effect(plan: _Plan, times: np.ndarray, covariates: np.ndarray, y: np.ndarray, low: int) -> tuple[np.ndarray, np.ndarray] | None:
    """The regression on the covariates that are known for every forecast step: the series without their effect, and the effect over the forecast steps; None when no covariate
    can be used (a past-only covariate, a constant one, too few points)."""
    count = covariates.shape[1]
    ahead = np.full((plan.steps, count), np.nan)
    after = plan.rows[plan.seen:]
    if len(after):
        forward, on_grid = plan.frequency.position(plan.last, times[after])
        use = on_grid & (forward >= 1) & (forward <= plan.steps)
        ahead[forward[use] - 1] = covariates[after[use]]
    observed = plan.observed
    back, _ = plan.frequency.position(plan.last, times[observed])
    window = back >= low
    history = np.full((len(y), count), np.nan)
    history[back[window] - low] = covariates[observed[window]]
    usable = [j for j in range(count) if not np.isnan(ahead[:, j]).any() and np.isfinite(history[:, j]).sum() >= 2 and np.ptp(history[np.isfinite(history[:, j]), j]) > 0]
    if not usable or len(y) < len(usable) + 3:
        return None
    x = history[:, usable]
    x = np.where(np.isnan(x), np.nanmean(x, axis=0), x)  # a step the table has no covariate for is read as the average
    coefficients = np.linalg.lstsq(np.column_stack([np.ones(len(y)), x]), y, rcond=None)[0][1:]
    if not np.isfinite(coefficients).all():
        return None
    return y - x @ coefficients, ahead[:, usable] @ coefficients


def expand(inv: Invocation) -> exp.Expression:
    """The relation that takes the place of `ai_forecast(...)` in the statement."""
    st = statement.current()
    token = st.token if st is not None else None

    def check_cancelled() -> None:
        if token is not None and token.cancelled:
            raise token.failure()

    create = inv.node.find_ancestor(exp.Create)
    if create is not None and str(create.args.get("kind") or "").upper() in ("VIEW", "FUNCTION", "MACRO"):
        raise FunctionError("ai_forecast cannot be part of a view or a function: it reads its table and forecasts when a statement runs, and a view stores only the query. "
                            "Run it in a query, or keep the result with CREATE TABLE my_forecast AS SELECT * FROM ai_forecast(TABLE(my_table), ...)")
    if "observed" in inv.named or len(inv.positional) > 1:
        raise FunctionError("ai_forecast takes the table as its first argument and everything else by name: ai_forecast(TABLE(my_table), horizon => '2016-03-31', time_col => 'ds', value_col => 'revenue')")
    inv.reject_unknown(ARGUMENTS)
    if inv.positional and not isinstance(inv.positional[0], exp.Subquery):
        raise FunctionError("ai_forecast reads its table only as TABLE(my_table), TABLE(SELECT ...) or a subquery in parentheses, not as a name in quotes: a table is checked against your "
                            "access and the data policies when it is written as a query. Write ai_forecast(TABLE(my_table), ...)")
    observed = inv.observed_query()
    schema = inv.read(f"SELECT * FROM ({observed}) AS __observed LIMIT 0", 1).schema
    req = _request(inv, schema)
    select = ", ".join([_quote(req.time), *(_quote(g) for g in req.groups), *(f"CAST({_quote(c)} AS DOUBLE) AS {_quote(c)}" for c in [*req.values, *req.covariates])])
    data = inv.read(f"SELECT {select} FROM ({observed}) AS __observed", MAX_INPUT_ROWS, "The table given to ai_forecast")
    times, no_time = _microseconds(data.column(req.time))
    data = data.filter(pa.array(~no_time))
    times = times[~no_time]
    rows = len(times)
    is_date = pa.types.is_date(schema.field(req.time).type)
    values, covariates = _numbers(data, req.values, rows), _numbers(data, req.covariates, rows)
    if rows == 0:
        groups: list[np.ndarray] = []
    else:
        codes = data.select(req.groups).to_pandas().groupby(req.groups, sort=True, dropna=False).ngroup().to_numpy() if req.groups else np.zeros(rows, dtype=np.int64)
        order = np.lexsort((times, codes))
        groups = np.split(order, np.flatnonzero(np.diff(codes[order])) + 1)
    if len(groups) > MAX_GROUPS or len(groups) * len(req.values) > MAX_SERIES:
        raise FunctionError(f"The table has {len(groups):,} groups and {len(req.values)} value column(s); ai_forecast forecasts at most {MAX_GROUPS:,} groups and {MAX_SERIES:,} series (groups times value columns) in one call. Filter the table or split the call")
    plans: list[_Plan] = []
    total = 0
    for group in groups:
        check_cancelled()
        plan = _plan(req, data, times, values, group, is_date)
        total += plan.steps
        if total > MAX_OUTPUT_ROWS or total * len(req.values) > MAX_OUTPUT_VALUES:
            raise FunctionError(f"The forecast would have more than {MAX_OUTPUT_ROWS:,} rows or {MAX_OUTPUT_VALUES:,} values; ai_forecast returns at most that many. Use a nearer horizon, fewer groups or value columns")
        plans.append(plan)
    steps_of = [p.steps for p in plans]
    out_times = np.concatenate([p.frequency.shift(p.last, np.arange(1, p.steps + 1)) for p in plans]) if plans else np.empty(0, dtype=np.int64)
    columns: dict[str, list[np.ndarray]] = {f"{v}_{part}": [] for v in req.values for part in ("forecast", "upper", "lower")}
    for plan in plans:
        period = season_length(plan.frequency)
        for j, name in enumerate(req.values):
            check_cancelled()
            if plan.steps == 0:
                continue
            y, low = _series(plan, times, values[plan.observed, j], name)
            effect = None
            if covariates.shape[1]:
                adjusted = _effect(plan, times, covariates, y, low)
                if adjusted is not None:
                    y, effect = adjusted
            result = forecast_series(y, plan.steps, period, req.width, req.positive_only, effect)
            columns[f"{name}_forecast"].append(result.mid)
            columns[f"{name}_upper"].append(result.upper)
            columns[f"{name}_lower"].append(result.lower)
    if st is not None:
        st.meter.add("ai_forecast", rows=rows, calls=len(plans) * len(req.values))
    time_type = schema.field(req.time).type
    stamps = pa.array(out_times, pa.int64()).cast(pa.timestamp("us"))
    arrays: list[pa.Array | pa.ChunkedArray] = [stamps.cast(time_type, safe=False)]
    firsts = pa.array(np.repeat(np.array([int(p.rows[0]) for p in plans], dtype=np.int64), steps_of) if plans else np.empty(0, dtype=np.int64))
    arrays += [data.column(g).take(firsts) for g in req.groups]
    for name, parts in columns.items():
        arrays.append(pa.array(np.concatenate(parts) if parts else np.empty(0), pa.float64()))
    names = [req.time, *req.groups, *columns]
    return inv.register(pa.Table.from_arrays([a.combine_chunks() if isinstance(a, pa.ChunkedArray) else a for a in arrays], names=names))
