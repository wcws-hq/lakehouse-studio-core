# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cron expressions for every scheduler (jobs, ingestion pipelines, data quality, contracts, maintenance, PII scans).

Two dialects, told apart by the number of fields:

* five fields, Unix style: `minute hour day-of-month month day-of-week` (day-of-week 0 or 7 = Sunday). The scheduler's own editor writes these.
* six or seven fields, Quartz style, the syntax Databricks job schedules use (`quartz_cron_expression`): `second minute hour day-of-month month
  day-of-week [year]`, day-of-week 1-7 with 1 = Sunday (or SUN-SAT), `?` in exactly one of the two day fields, and `L`, `W`, `#` in the day fields
  (`L` last day, `L-3` third last day, `LW` last weekday, `15W` weekday nearest the 15th, `6L` last Friday, `2#3` third Monday).
  Quartz refuses a pattern that sets both day fields, so this parser does too. Source: docs.databricks.com/gcp/en/jobs/scheduled (Quartz syntax,
  minimum interval 10 seconds between runs).

`parse_cron(expression)` returns an object with `next_after(after_ms, zone)`: the next fire time strictly after `after_ms`, in epoch milliseconds, or None
when the expression can never fire again. Local times that do not exist (the spring-forward hour) are skipped; a time that happens twice (fall back)
fires once, at the first occurrence.
"""
import calendar
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MIN_QUARTZ_GAP_SECONDS = 10

_MONTHS = {n: i for i, n in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DAYS = {n: i for i, n in enumerate(["sun", "mon", "tue", "wed", "thu", "fri", "sat"])}
_QUARTZ_DAYS = {n: i + 1 for n, i in _DAYS.items()}


def _field(text: str, lo: int, hi: int, names: dict[str, int] | None = None, wrap: bool = False) -> tuple[set[int], bool]:
    values: set[int] = set()

    def num(tok: str) -> int:
        if names and tok.lower() in names:
            return names[tok.lower()]
        if not tok.isdigit():
            raise ValueError(f"'{tok}' is not a valid value")
        return int(tok)

    for part in text.split(","):
        rng, _, step_text = part.partition("/")
        step = 1
        if step_text:
            if not step_text.isdigit() or int(step_text) < 1:
                raise ValueError(f"'{step_text}' is not a valid step")
            step = int(step_text)
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            x, y = rng.split("-", 1)
            a, b = num(x), num(y)
        else:
            a = num(rng)
            b = hi if step_text else a
        if not (lo <= a <= hi and lo <= b <= hi):
            raise ValueError(f"'{part}' is outside {lo}-{hi}")
        if a <= b:
            values.update(range(a, b + 1, step))
        elif wrap:  # 22-2 means 22, 23, 0, 1, 2
            values.update(range(a, hi + 1, step))
            values.update(range(lo, b + 1, step))
        else:
            raise ValueError(f"'{part}' is outside {lo}-{hi}")
    return values, text == "*" or text.startswith("*/")


# ---------------------------------------------------------------- five fields (Unix)

@dataclass
class Cron:
    minutes: set[int]
    hours: set[int]
    dom: set[int]
    months: set[int]
    dow: set[int]
    dom_any: bool
    dow_any: bool

    def day_matches(self, t: datetime) -> bool:
        dow_ok = ((t.weekday() + 1) % 7) in self.dow
        dom_ok = t.day in self.dom
        if not self.dom_any and not self.dow_any:
            return dom_ok or dow_ok
        return dom_ok and dow_ok

    def next_after(self, after_ms: int, tz: ZoneInfo) -> int | None:
        t = datetime.fromtimestamp(after_ms / 1000, tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(20000):
            if t.month not in self.months:
                t = (t.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
            elif not self.day_matches(t):
                t = t.replace(hour=0, minute=0) + timedelta(days=1)
            elif t.hour not in self.hours:
                t = t.replace(minute=0) + timedelta(hours=1)
            elif t.minute not in self.minutes:
                t += timedelta(minutes=1)
            elif t.timestamp() * 1000 <= after_ms:
                t += timedelta(minutes=1)
            else:
                return int(t.timestamp() * 1000)
        return None


def _parse_unix(parts: list[str]) -> Cron:
    minutes, _ = _field(parts[0], 0, 59)
    hours, _ = _field(parts[1], 0, 23)
    dom, dom_any = _field(parts[2], 1, 31)
    months, _ = _field(parts[3], 1, 12, _MONTHS)
    dow, dow_any = _field(parts[4], 0, 7, _DAYS)
    return Cron(minutes, hours, dom, months, {d % 7 for d in dow}, dom_any, dow_any)


# ---------------------------------------------------------------- six or seven fields (Quartz)

def _last_dom(d: date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


def _is_weekday(d: date) -> bool:
    return d.weekday() < 5


def _nearest_weekday(d: date, day: int) -> date | None:
    """The weekday nearest the `day`th of d's month without leaving the month (Quartz `nW`), or None when the month has no such day."""
    last = _last_dom(d)
    if day > last:
        return None
    target = date(d.year, d.month, day)
    if _is_weekday(target):
        return target
    if target.weekday() == 5:  # Saturday: the Friday before, or the Monday after when that leaves the month
        return target - timedelta(days=1) if day > 1 else target + timedelta(days=2)
    return target + timedelta(days=1) if day < last else target - timedelta(days=2)


@dataclass
class QuartzCron:
    seconds: set[int]
    minutes: set[int]
    hours: set[int]
    months: set[int]
    years: set[int] | None
    dom: set[int] | None  # None: day-of-month is `?`
    dom_last: int | None  # `L` is 0, `L-n` is n: that many days before the last day
    dom_last_weekday: bool  # LW
    dom_weekday_of: list[int]  # nW
    dow: set[int] | None  # None: day-of-week is `?`; 0 = Sunday ... 6 = Saturday
    dow_last: set[int]  # nL
    dow_nth: set[tuple[int, int]]  # (weekday, n) for weekday#n
    times: list[tuple[int, int, int]]  # every (hour, minute, second) of a matching day, sorted

    def day_matches(self, d: date) -> bool:
        if d.month not in self.months or (self.years is not None and d.year not in self.years):
            return False
        sunday_based = (d.weekday() + 1) % 7
        if self.dom is not None:
            if d.day in self.dom:
                return True
            last = _last_dom(d)
            if self.dom_last is not None and d.day == last - self.dom_last:
                return True
            if self.dom_last_weekday:
                end = date(d.year, d.month, last)
                while not _is_weekday(end):
                    end -= timedelta(days=1)
                if d == end:
                    return True
            return any(_nearest_weekday(d, n) == d for n in self.dom_weekday_of)
        assert self.dow is not None
        if sunday_based in self.dow:
            return True
        if sunday_based in self.dow_last and d.day + 7 > _last_dom(d):
            return True
        return (sunday_based, (d.day - 1) // 7 + 1) in self.dow_nth

    def next_after(self, after_ms: int, tz: ZoneInfo) -> int | None:
        start = datetime.fromtimestamp(after_ms / 1000, tz).replace(microsecond=0) + timedelta(seconds=1)
        day = start.date()
        for offset in range(366 * 12):
            if self.day_matches(day):
                first = bisect_left(self.times, (start.hour, start.minute, start.second)) if offset == 0 else 0
                for h, m, s in self.times[first:]:
                    naive = datetime(day.year, day.month, day.day, h, m, s)
                    at = naive.replace(tzinfo=tz)  # fold 0: the first occurrence of a repeated time
                    if datetime.fromtimestamp(at.timestamp(), tz).replace(tzinfo=None) != naive:
                        continue  # this local time does not exist today (the clocks jumped over it)
                    if at.timestamp() * 1000 > after_ms:
                        return int(at.timestamp() * 1000)
            day += timedelta(days=1)
        return None


def _quartz_dom(text: str) -> tuple[set[int] | None, int | None, bool, list[int]]:
    if text == "?":
        return None, None, False, []
    if text == "L":
        return set(), 0, False, []
    if text == "LW":
        return set(), None, True, []
    if text.startswith("L-"):
        n = text[2:]
        if not n.isdigit() or not 1 <= int(n) <= 30:
            raise ValueError(f"'{text}' is not a valid day-of-month")
        return set(), int(n), False, []
    plain: set[int] = set()
    weekday_of: list[int] = []
    for part in text.split(","):
        if part.endswith("W") and part[:-1].isdigit():
            n = int(part[:-1])
            if not 1 <= n <= 31:
                raise ValueError(f"'{part}' is outside 1-31")
            weekday_of.append(n)
        else:
            if part in ("L", "LW") or part.startswith("L-"):
                raise ValueError(f"'{part}' cannot be combined with other day-of-month values")
            values, _ = _field(part, 1, 31)
            plain |= values
    return plain, None, False, weekday_of


def _quartz_dow(text: str) -> tuple[set[int] | None, set[int], set[tuple[int, int]]]:
    if text == "?":
        return None, set(), set()
    plain: set[int] = set()
    last: set[int] = set()
    nth: set[tuple[int, int]] = set()

    def day(tok: str) -> int:
        return _QUARTZ_DAYS[tok.lower()] if tok.lower() in _QUARTZ_DAYS else int(tok)

    for part in text.split(","):
        if part == "L":
            plain.add(6)  # a lone L is Saturday (7)
        elif part.endswith("L") and part != "L":
            n = part[:-1]
            if not (n.isdigit() or n.lower() in _QUARTZ_DAYS) or not 1 <= day(n) <= 7:
                raise ValueError(f"'{part}' is not a valid day-of-week")
            last.add(day(n) - 1)
        elif "#" in part:
            n, _, k = part.partition("#")
            if not (n.isdigit() or n.lower() in _QUARTZ_DAYS) or not 1 <= day(n) <= 7 or not k.isdigit() or not 1 <= int(k) <= 5:
                raise ValueError(f"'{part}' is not a valid weekday#occurrence")
            nth.add((day(n) - 1, int(k)))
        else:
            values, _ = _field(part, 1, 7, _QUARTZ_DAYS, wrap=True)
            plain |= {v - 1 for v in values}
    return plain, last, nth


def _parse_quartz(parts: list[str]) -> QuartzCron:
    seconds, _ = _field(parts[0], 0, 59, wrap=True)
    minutes, _ = _field(parts[1], 0, 59, wrap=True)
    hours, _ = _field(parts[2], 0, 23, wrap=True)
    dom, dom_last, dom_lw, dom_w = _quartz_dom(parts[3])
    months, _ = _field(parts[4], 1, 12, _MONTHS, wrap=True)
    dow, dow_last, dow_nth = _quartz_dow(parts[5])
    years = _field(parts[6], 1970, 2099)[0] if len(parts) == 7 else None
    if (dom is None) == (dow is None):
        raise ValueError("Quartz cron needs a ? in exactly one of day-of-month and day-of-week (the other one says which days)")
    times = sorted((h, m, s) for h in hours for m in minutes for s in seconds)
    seconds_of_day = [h * 3600 + m * 60 + s for h, m, s in times]
    gaps = [b - a for a, b in zip(seconds_of_day, seconds_of_day[1:])] + [86400 - seconds_of_day[-1] + seconds_of_day[0]]
    if min(gaps) < MIN_QUARTZ_GAP_SECONDS:
        raise ValueError(f"a schedule cannot run more often than every {MIN_QUARTZ_GAP_SECONDS} seconds")
    return QuartzCron(seconds, minutes, hours, months, years, dom, dom_last, dom_lw, dom_w, dow, dow_last, dow_nth, times)


def parse_cron(expr: str) -> Cron | QuartzCron:
    """Parse a five field (Unix) or six or seven field (Quartz) expression. Raises ValueError with a message that says what is wrong."""
    parts = expr.split()
    try:
        if len(parts) == 5:
            return _parse_unix(parts)
        if len(parts) in (6, 7):
            return _parse_quartz(parts)
    except ValueError as e:
        raise ValueError(f"invalid cron expression: {e}") from e
    raise ValueError("cron needs 5 fields (minute hour day-of-month month day-of-week) or 6 or 7 Quartz fields (second minute hour day-of-month month day-of-week [year])")
