# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Exact-match masking of secret values in text and in JSON-like structures.

Standard library only: the notebook kernel worker (a separate process that cannot import `app`) loads this file by path, so the API and the
kernel mask with the same code. A `Redactor` collects the values one run, kernel or process resolved; `mask` replaces every occurrence with
`[REDACTED]`, the text Databricks shows for a redacted secret. It also masks the JSON-escaped form of a value, and each long line of a multi-line value (PEM keys). It does not recognise a value
that was transformed (base64, hex, reversed, split over several writes): masking is a safety net against accidents, not against code that
means to leak.
"""
import json
import threading
from typing import Any

MASK = "[REDACTED]"
MIN_LENGTH = 6  # shorter values would mask ordinary words; the store refuses to save them (the same floor as git/vault.py::redact)
MIN_LINE = 12  # a line of a multi-line value is masked on its own only when it is long enough to be distinctive


class Redactor:
    def __init__(self, values: Any = ()) -> None:
        self._lock = threading.Lock()
        self._needles: tuple[str, ...] = ()
        for v in values:
            self.add(v)

    def __bool__(self) -> bool:
        return bool(self._needles)

    def add(self, value: str) -> None:
        if not isinstance(value, str) or len(value) < MIN_LENGTH:
            return
        forms = {value, json.dumps(value)[1:-1]}
        if "\n" in value:
            forms.update(line.strip() for line in value.splitlines() if len(line.strip()) >= MIN_LINE)
        with self._lock:
            merged = {*self._needles, *(f for f in forms if len(f) >= MIN_LENGTH)}
            self._needles = tuple(sorted(merged, key=len, reverse=True))  # longest first, so a value that contains another is masked whole

    def mask(self, text: str) -> str:
        for needle in self._needles:
            if needle in text:
                text = text.replace(needle, MASK)
        return text

    def mask_obj(self, obj: Any, strict: bool = False) -> Any:
        """`obj` with every string (in dicts, lists and tuples, at any depth) masked. Keys are left alone, and so are bytes; `strict` masks the text of both too (a query result,
        where a MAP key or a BLOB cell can hold a value)."""
        if not self._needles:
            return obj
        if isinstance(obj, str):
            return self.mask(obj)
        if isinstance(obj, dict):
            return {(self.mask(k) if strict and isinstance(k, str) else k): self.mask_obj(v, strict) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.mask_obj(v, strict) for v in obj]
        if strict and isinstance(obj, (bytes, bytearray)):
            return self._mask_bytes(bytes(obj))
        return obj

    def _mask_bytes(self, data: bytes) -> bytes:
        for needle in self._needles:
            raw = needle.encode()
            if raw in data:
                data = data.replace(raw, MASK.encode())
        return data


# Every value this process has resolved, for places that write text no run owns (audit details). Grows with the number of distinct values
# resolved since the process started, which is bounded by the secrets that exist.
PROCESS = Redactor()
