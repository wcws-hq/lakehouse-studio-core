# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Scrubbing: the one place text, URLs and small dictionaries are cleaned before diagnostics stores them.

Everything that reaches the diagnostics store (error messages, stack text, breadcrumbs, context dictionaries) passes through here, whatever the sender
already did: the browser scrubs too, but the server never trusts it. Removed: e-mail addresses, JWT-like strings, API tokens and bearer credentials,
long hex strings, long opaque tokens, values that follow a secret-looking name (`password=...`), card-like digit runs, URL fragments, user names inside
URLs and every query string value except the allow-listed keys. Idempotent: `text(text(x)) == text(x)`.
"""
import re
from typing import Any

MAX_TEXT = 1000
MAX_STACK = 6000
DEFAULT_QUERY_KEYS = ("tab", "page", "sort", "view")
_SECRET_NAMES = ("password", "passwd", "pwd", "secret", "token", "api_key", "apikey", "api-key", "authorization", "cookie", "session", "credential", "private_key", "access_key")
SENSITIVE_KEYS = frozenset({*_SECRET_NAMES, "body", "payload", "content", "value", "values", "statement", "sql", "prompt", "messages", "text", "query", "headers", "data", "rows"})

_SURROGATE = re.compile("[\ud800-\udfff]")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{4,}(?:\.[A-Za-z0-9_\-]*)?")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=\-]{6,}")
_PREFIXED = re.compile(r"\b(?:lks|whsec|sk|pk|rk|ghp|gho|ghs|glpat|xox[abpr]|AKIA|ASIA|AIza)[_\-]?[A-Za-z0-9_\-]{12,}")
_AUTH_LINE = re.compile(r"(?i)\b(authorization|cookie|set-cookie|x-lakehouse-[a-z\-]+)\s*[:=]\s*[^\r\n]+")
_PAIR = re.compile(r"(?i)(\b(?:[a-z0-9_\-]*(?:" + "|".join(re.escape(n) for n in _SECRET_NAMES) + r")[a-z0-9_\-]*)s?\b[\"']?\s*[:=]\s*[\"']?)([^\s\"',;&)\]}]+)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_URL = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]{1,15}://)([^\s\"'<>)\]]+)")
_QUERY = re.compile(r"(?<=[\w/\]])\?([A-Za-z0-9_.~%\-]+=[^\s\"'#<>)\]]*)")
_HEX = re.compile(r"\b[0-9a-fA-F]{24,}\b")
_OPAQUE = re.compile(r"(?<![A-Za-z0-9_\-/.])[A-Za-z0-9_\-]{32,}={0,2}(?![A-Za-z0-9_\-])")
_CARD = re.compile(r"(?<![\d.])(?:\d[ \-]?){13,19}(?![\d.])")


def _luhn(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if flip:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        flip = not flip
    return total % 10 == 0


def _card(m: "re.Match[str]") -> str:
    digits = re.sub(r"\D", "", m.group(0))
    return "[card]" if 13 <= len(digits) <= 19 and _luhn(digits) else m.group(0)


def _opaque(m: "re.Match[str]") -> str:
    value = m.group(0)
    return "[token]" if any(c.isdigit() for c in value) and any(c.isalpha() for c in value) else value


def query(qs: str, allowed: tuple[str, ...] | list[str] = DEFAULT_QUERY_KEYS) -> str:
    """A query string with every value dropped except for the allow-listed keys (`a=1&b=2` with allowed `a` becomes `a=1&b=*`)."""
    out = []
    for part in qs.split("&"):
        if not part:
            continue
        key, sep, value = part.partition("=")
        out.append(f"{key}={value}" if sep and key in allowed and re.fullmatch(r"[A-Za-z0-9_.\-]{0,40}", value) else f"{key}=*" if sep else key)
    return "&".join(out)


def url(value: str, allowed: tuple[str, ...] | list[str] = DEFAULT_QUERY_KEYS) -> str:
    """One URL without user info and fragment, with the query reduced to allow-listed values."""
    scheme, sep, rest = value.partition("://")
    rest = rest.split("#", 1)[0]
    authority, slash, tail = rest.partition("/")
    if "@" in authority:
        authority = authority.rsplit("@", 1)[1]
    path, qmark, qs = tail.partition("?")
    clean_qs = query(qs, allowed)
    return f"{scheme}{sep}{authority}{slash}{path}" + (f"?{clean_qs}" if qmark and clean_qs else "")


def text(value: Any, limit: int = MAX_TEXT, allowed: tuple[str, ...] | list[str] = DEFAULT_QUERY_KEYS) -> str:
    """`value` as a safe string of at most `limit` characters."""
    s = value if isinstance(value, str) else ("" if value is None else str(value))
    if len(s) > limit * 4:
        s = s[: limit * 4]  # bound the work before the regular expressions run
    s = _SURROGATE.sub("\ufffd", s)
    s = _AUTH_LINE.sub(lambda m: f"{m.group(1)}: [redacted]", s)
    s = _URL.sub(lambda m: url(m.group(0), allowed), s)
    s = _QUERY.sub(lambda m: "?" + query(m.group(1), allowed), s)
    s = _JWT.sub("[jwt]", s)
    s = _BEARER.sub(lambda m: f"{m.group(1)} [token]", s)
    s = _PREFIXED.sub("[token]", s)
    s = _PAIR.sub(lambda m: m.group(1) + ("[redacted]" if m.group(2) != "[redacted]" and not m.group(2).startswith("[") else m.group(2)), s)
    s = _EMAIL.sub("[email]", s)
    s = _HEX.sub("[hex]", s)
    s = _OPAQUE.sub(_opaque, s)
    s = _CARD.sub(_card, s)
    return s if len(s) <= limit else s[: limit - 1] + "\u2026"


def stack(value: Any) -> str:
    return text(value, MAX_STACK)


def obj(value: Any, depth: int = 3, allowed: tuple[str, ...] | list[str] = DEFAULT_QUERY_KEYS) -> Any:
    """A small JSON-like value with every string scrubbed; values under a sensitive key are replaced; depth and sizes are capped."""
    if isinstance(value, str):
        return text(value, 300, allowed)
    if isinstance(value, bool) or value is None or isinstance(value, (int, float)):
        return value
    if depth <= 0:
        return None
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= 40:
                break
            key = text(k, 60)
            out[key] = "[redacted]" if key.lower() in SENSITIVE_KEYS else obj(v, depth - 1, allowed)
        return out
    if isinstance(value, (list, tuple, set)):
        return [obj(v, depth - 1, allowed) for _, v in zip(range(40), value)]
    return text(str(value), 120)


_NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
_QUOTED = re.compile(r"(['\"`])(?:(?!\1).){1,200}\1")
_PLACEHOLDER_HEX = re.compile(r"\b[0-9a-fA-F]{8,}\b")
_URLISH = re.compile(r"\b[a-z][a-z0-9+.\-]*://\S+", re.I)


def template(message: str) -> str:
    """A message with the parts that vary between occurrences (numbers, quoted values, ids, addresses) replaced, so equal failures share a fingerprint."""
    s = _URLISH.sub("<url>", text(message, 300))
    s = _QUOTED.sub(lambda m: m.group(1) + "?" + m.group(1), s)
    s = _PLACEHOLDER_HEX.sub("<id>", s)
    s = _NUMBER.sub("N", s)
    return re.sub(r"\s+", " ", s).strip()
