# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The one retry policy shared by job tasks (`routers/jobs.py`) and ingestion pipelines (`ingest/runner.py`).

A policy says how many attempts a unit of work gets, how long to wait between them (fixed or exponential, capped, with jitter) and
which failures are worth another attempt. The callers keep their own attempt loops, because what an attempt is differs (a task
with a log, a pipeline run with state to restore); they ask this module three things:

* `decide(policy, attempt, error, ...)` whether to retry the failed attempt and how long to wait first,
* `wait(cancel, seconds)` to sit out the backoff, ending at once when the cancel event is set,
* `attempt_record(...)` the shape of one entry of an attempt history, the same for both callers.

The per-attempt timeout is not part of the policy: the caller still enforces it and only reports that an attempt timed out.
"""
import random
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

MAX_ATTEMPTS = 10
MAX_DELAY_SECONDS = 3600
JITTER_SPREAD = 0.25  # with jitter a wait is its nominal value times a random factor in [1 - spread, 1 + spread], still capped at the maximum delay

RetryOn = Literal["transient", "all"]


class RetryOptions(BaseModel):
    """Everything about a policy except how many attempts there are (jobs count retries, pipelines count attempts)."""
    initial_delay_seconds: int = Field(default=30, ge=0, le=MAX_DELAY_SECONDS)
    backoff_multiplier: float = Field(default=2, ge=1, le=10)  # 1 = the same wait every time, 2 = doubling
    max_delay_seconds: int = Field(default=MAX_DELAY_SECONDS, ge=0, le=MAX_DELAY_SECONDS)
    jitter: bool = True
    retry_on: RetryOn = "transient"
    retry_on_timeout: bool = True  # an attempt that hit its own timeout is retried (job tasks only; nothing else times an attempt out)

    @model_validator(mode="after")
    def _delays(self) -> "RetryOptions":
        if self.max_delay_seconds < self.initial_delay_seconds:
            raise ValueError("the maximum delay cannot be shorter than the initial delay")
        return self


class RetryPolicy(RetryOptions):
    max_attempts: int = Field(default=3, ge=1, le=MAX_ATTEMPTS)  # including the first attempt


# Retries as jobs had them before policies existed: immediately, on any error. Existing tasks are migrated to this.
IMMEDIATE = RetryOptions(initial_delay_seconds=0, backoff_multiplier=1, max_delay_seconds=0, jitter=False, retry_on="all", retry_on_timeout=True)


def task_policy(retries: int, options: dict[str, Any] | None) -> RetryPolicy:
    """Policy of a job task: `retries` extra attempts, with `options` (None for the defaults)."""
    return RetryPolicy(max_attempts=retries + 1, **(options or {}))


def resolve_task(task: dict[str, Any], job_default: dict[str, Any] | None) -> tuple[int, dict[str, Any] | None]:
    """(retries, options) a task runs with. A task whose `retries` is None takes the job's default policy, or no retries when the job has none."""
    if task.get("retries") is not None:
        return task["retries"], task.get("retry")
    if not job_default:
        return 0, None
    return job_default["retries"], {k: v for k, v in job_default.items() if k != "retries"}


def nominal_delay(policy: RetryPolicy, retry_number: int) -> float:
    """Seconds before retry number `retry_number` (1 = the first retry) without jitter."""
    return min(policy.initial_delay_seconds * policy.backoff_multiplier ** (retry_number - 1), policy.max_delay_seconds)


def delay_bounds(policy: RetryPolicy, retry_number: int) -> tuple[float, float]:
    """The shortest and longest the wait before retry `retry_number` can be."""
    base = nominal_delay(policy, retry_number)
    if not policy.jitter:
        return base, base
    return base * (1 - JITTER_SPREAD), min(base * (1 + JITTER_SPREAD), policy.max_delay_seconds)


def delay_for(policy: RetryPolicy, retry_number: int) -> float:
    low, high = delay_bounds(policy, retry_number)
    return low if low == high else random.uniform(low, high)


# ---------------------------------------------------------------- what is worth retrying

# Checked in this order. A message that matches an earlier class is never retried under "transient", whatever else it says.
_NEVER = (
    ("permission", re.compile(r"permission|not permitted|access (is )?denied|denied by|forbidden|unauthori[sz]ed|authentication (failed|required)|"
                              r"not allowed|data polic|governance|\b40[13]\b", re.I)),
    ("syntax", re.compile(r"syntax error|parser error|parse error|binder error|catalog error|conversion error|constraint error|type mismatch|"
                          r"no such (table|column)|unknown (table|column)|does not exist|not found|cannot be resolved|unresolved|references job parameter", re.I)),
    ("validation", re.compile(r"validation|invalid (argument|parameter|configuration|request)|is not a valid|already exists|\b(400|404|409|422)\b|"
                              r"is required|not supported|unsupported", re.I)),
)
_TRANSIENT = re.compile(
    r"timed? ?out|timeout|connection (reset|refused|aborted|closed|error|failed|lost)|broken pipe|network|temporar|try again|unavailable|"
    r"too many requests|rate.?limit|\b429\b|\b5\d\d (server )?error\b|\bhttp[ /]?5\d\d\b|status(?: code)?[:= ]*5\d\d|bad gateway|gateway time-?out|"
    r"internal server error|database is locked|warehouse busy|lock (timeout|busy|wait)|could not (acquire|obtain) .*lock|deadlock|cold start|"
    r"starting up|is starting|warming up|not ready|resource exhausted|throttl|econnreset|name or service not known|"
    r"temporary failure in name resolution|remote end closed|incomplete read|overloaded|ssl.*(eof|reset)", re.I)


def _chain(error: BaseException) -> list[BaseException]:
    """The exception, its causes and the exception a dlt step wrapped (`PipelineStepFailed.exception`)."""
    out: list[BaseException] = []
    cur: BaseException | None = error
    while cur is not None and cur not in out and len(out) < 8:
        out.append(cur)
        inner = getattr(cur, "exception", None)
        cur = cur.__cause__ or (inner if isinstance(inner, BaseException) else None)
    return out


def _status_class(error: BaseException) -> str | None:
    """Class of an HTTP status carried by an exception (requests and httpx put it on `response`)."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    if not isinstance(status, int):
        return None
    if status in (401, 403):
        return "permission"
    if status in (408, 425, 429) or status >= 500:
        return "transient"
    return "validation" if status >= 400 else None


_KIND_WORDS = {"permission": "permission", "syntax": "syntax or schema", "validation": "validation", "unknown": "unrecognised"}


def classify(error: BaseException | str) -> str:
    """'transient' for temporary failures worth another attempt, otherwise what kind of failure it is: permission, syntax, validation, or unknown
    (nothing recognised: retried only when the policy says to retry every error). A cancel is not read from the text: callers pass `cancelled`."""
    chain = _chain(error) if isinstance(error, BaseException) else []
    text = " | ".join(str(e) for e in chain) if chain else str(error)
    for e in chain:
        kind = _status_class(e)
        if kind:
            return kind
    for kind, pattern in _NEVER:
        if pattern.search(text):
            return kind
    if any(isinstance(e, (TimeoutError, ConnectionError)) for e in chain) or _TRANSIENT.search(text):
        return "transient"
    return "unknown"


@dataclass(frozen=True)
class Decision:
    retry: bool
    delay: float  # seconds to wait before the next attempt (0 when not retrying)
    note: str  # when not retrying: why, in words fit for a log line and the attempt history


def decide(policy: RetryPolicy, attempt: int, error: BaseException | str, *, timed_out: bool = False, cancelled: bool = False) -> Decision:
    """Whether the failed attempt number `attempt` (1-based) gets another one, and the wait before it."""
    if cancelled:
        return Decision(False, 0, "Canceled")
    if attempt >= policy.max_attempts:
        return Decision(False, 0, "Attempts exhausted" if policy.max_attempts > 1 else "Retries are off")
    if timed_out:
        if not policy.retry_on_timeout:
            return Decision(False, 0, "Timeout not retried")
    else:
        kind = classify(error)
        if policy.retry_on == "transient" and kind != "transient":
            return Decision(False, 0, f"Not retried: {_KIND_WORDS[kind]} error")
    return Decision(True, delay_for(policy, attempt), "")


def wait(cancel: threading.Event, seconds: float) -> bool:
    """Sit out a backoff. True when it elapsed, False when `cancel` was set (also if it was set already): the wait ends at once."""
    return not cancel.wait(max(0.0, seconds))


def fmt_seconds(seconds: float) -> str:
    """A wait in words for a log line: 45s, 2m 30s, 1h."""
    s = round(seconds)
    if s < 60:
        return f"{seconds:.1f}s" if 0 < seconds < 10 else f"{s}s"
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    return " ".join(p for p in (f"{h}h" if h else "", f"{m}m" if m else "", f"{sec}s" if sec else "") if p)


def now_ms() -> int:
    return int(time.time() * 1000)


def attempt_record(number: int, started_at: int, delay_ms: int) -> dict[str, Any]:
    """A running attempt of an attempt history (what the run detail pages list). Finish it with `finish_attempt`."""
    return {"attempt": number, "started_at": started_at, "ended_at": None, "status": "running", "error": None,
            "delay_ms": delay_ms, "retry_at": None, "retry_note": None}


def finish_attempt(record: dict[str, Any], status: Literal["success", "failed", "cancelled"], error: str | None = None,
                   decision: Decision | None = None) -> dict[str, Any]:
    """The record of an ended attempt. For a failure, `decision` says whether and when the next attempt is scheduled, or why it is not."""
    ended = now_ms()
    out = {**record, "ended_at": ended, "status": status, "error": error}
    if decision is not None:
        out["retry_at"] = ended + round(decision.delay * 1000) if decision.retry else None
        out["retry_note"] = None if decision.retry else decision.note
    return out
