# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The administrator's package policy, kept in `<data dir>/sandbox/packages.json` next to the sandbox settings.

Same rules as `app/sandbox/store.py`: one small JSON file replaced atomically, a missing file means the defaults, and a damaged file or invalid value falls back to the
default for that field (which is stricter than anything an admin would have written: nothing in the defaults opens a door) and says so. Reading never raises.

Fields:
  enabled              bool        package installs at all (notebook %pip, job libraries, app requirements.txt)
  index_url            https URL   the package index pip uses (default https://pypi.org/simple); no user name or password in it
  mode                 any | allow-list | block-list     what `packages` means
  packages             [name]      PEP 503 normalized names; a trailing `*` is a prefix (`torch-*`)
  allow_sdist          bool        source distributions may be built (default false: wheels only, pip gets --only-binary=:all:)
  allow_urls           bool        requirements may name a URL or a workspace wheel file
  allow_custom_index   bool        --index-url, --extra-index-url and --find-links may be given (https, no credentials, host in extra_hosts)
  extra_hosts          [host]      hosts the proxy may reach besides the index (and files.pythonhosted.org for pypi.org)
  offline              bool        pip runs with --no-index --find-links <wheel cache> and the proxy refuses every host
  max_download_mb, max_env_mb, timeout_seconds, max_envs        limits of one install and of the cache
"""
import copy
import ipaddress
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from packaging.utils import canonicalize_name

from app.paths import data_dir
from app.sandbox import store

log = logging.getLogger("lakehouse.sandbox")

MODES = ("any", "allow-list", "block-list")
DEFAULT_INDEX = "https://pypi.org/simple"
PYPI_FILE_HOST = "files.pythonhosted.org"
MAX_PACKAGES = 500
MAX_HOSTS = 32
# name: (default, smallest, largest)
LIMIT_FIELDS: dict[str, tuple[int, int, int]] = {
    "max_download_mb": (500, 1, 20_480),
    "max_env_mb": (2048, 16, 102_400),
    "timeout_seconds": (600, 10, 7200),
    "max_envs": (64, 1, 1000),
}
BOOLEANS = ("enabled", "allow_sdist", "allow_urls", "allow_custom_index", "offline")
_HOST = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$")

_lock = threading.Lock()
_reported: set[str] = set()


class PolicyError(ValueError):
    """An invalid value in a request; the text names the field and what is allowed, and is safe to show."""


def defaults() -> dict[str, Any]:
    return {"enabled": True, "index_url": DEFAULT_INDEX, "mode": "any", "packages": [], "allow_sdist": False, "allow_urls": False, "allow_custom_index": False,
            "extra_hosts": [], "offline": False, **{name: spec[0] for name, spec in LIMIT_FIELDS.items()}}


def path() -> Path:
    return data_dir("sandbox") / "packages.json"


def normalize_pattern(value: Any) -> str:
    """`Torch_*` becomes `torch-*`; a plain name is canonicalized as PEP 503 says. PolicyError for anything that is not a package name or a prefix pattern."""
    if not isinstance(value, str) or not value.strip():
        raise PolicyError("packages must hold package names such as requests or a prefix such as torch-*")
    text = value.strip()
    star = text.endswith("*")
    body = text[:-1] if star else text
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*" if star else r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?", body):
        raise PolicyError(f"'{text[:64]}' is not a package name or prefix; use letters, digits, '-', '_' and '.', optionally ending in '*'")
    return str(canonicalize_name(body)) + ("*" if star else "")


def _packages(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise PolicyError("packages must be a list of package names")
    out: list[str] = []
    for item in value:
        name = normalize_pattern(item)
        if name not in out:
            out.append(name)
    if len(out) > MAX_PACKAGES:
        raise PolicyError(f"packages can hold at most {MAX_PACKAGES} entries")
    return sorted(out)


def _host(value: Any) -> str:
    if not isinstance(value, str):
        raise PolicyError("extra_hosts must be a list of host names such as packages.corp.example")
    text = value.strip().lower().rstrip(".")
    if "://" in text or "/" in text or "@" in text or ":" in text:
        raise PolicyError(f"'{value[:64]}' is not a host name: write only the name, like packages.corp.example (no scheme, port or path)")
    try:
        ipaddress.ip_address(text)
    except ValueError:
        pass
    else:
        raise PolicyError("extra_hosts takes host names, not IP addresses")
    if not _HOST.match(text):
        raise PolicyError(f"'{value[:64]}' is not a valid host name")
    return text


def _hosts(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise PolicyError("extra_hosts must be a list of host names such as packages.corp.example")
    out: list[str] = []
    for item in value:
        host = _host(item)
        if host not in out:
            out.append(host)
    if len(out) > MAX_HOSTS:
        raise PolicyError(f"extra_hosts can hold at most {MAX_HOSTS} hosts")
    return sorted(out)


def check_index_url(value: Any, field: str = "index_url") -> str:
    """The URL when it is an https package index without credentials; PolicyError otherwise."""
    if not isinstance(value, str) or not value.strip():
        raise PolicyError(f"{field} must be an https address such as {DEFAULT_INDEX}")
    text = value.strip()
    try:
        parts = urlsplit(text)
        host = parts.hostname
        parts.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        raise PolicyError(f"{field} is not a valid web address") from None
    if parts.scheme != "https" or not host:
        raise PolicyError(f"{field} must start with https:// (plain http is not allowed for package downloads)")
    if parts.username or parts.password or "@" in parts.netloc:
        raise PolicyError(f"{field} must not contain a user name or password")
    if parts.query or parts.fragment:
        raise PolicyError(f"{field} must not contain a query string or fragment")
    return text.rstrip("/") if parts.path.strip("/") else text


def _int(name: str, value: Any) -> int:
    _default, low, high = LIMIT_FIELDS[name]
    if isinstance(value, bool) or not isinstance(value, int):
        raise PolicyError(f"{name} must be a whole number")
    if not low <= value <= high:
        raise PolicyError(f"{name} must be between {low} and {high}")
    return value


def _set(out: dict[str, Any], key: str, value: Any) -> None:
    if key in BOOLEANS:
        if not isinstance(value, bool):
            raise PolicyError(f"{key} must be true or false")
        out[key] = value
    elif key == "index_url":
        out[key] = check_index_url(value)
    elif key == "mode":
        if value not in MODES:
            raise PolicyError(f"mode must be one of {', '.join(MODES)}")
        out[key] = value
    elif key == "packages":
        out[key] = _packages(value)
    elif key == "extra_hosts":
        out[key] = _hosts(value)
    elif key in LIMIT_FIELDS:
        out[key] = _int(key, value)
    else:
        raise PolicyError(f"unknown setting '{str(key)[:32]}'")


def _merge(base: dict[str, Any], changes: dict[str, Any], *, strict: bool, problems: list[str]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in changes.items():
        try:
            _set(out, key, value)
        except PolicyError as e:
            if strict:
                raise
            problems.append(f"{str(key)[:32]}: {e}")
    return out


def _read() -> tuple[dict[str, Any], str | None]:
    try:
        raw = path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return defaults(), None
    except OSError as e:
        return defaults(), f"the package settings file cannot be read ({e.strerror or type(e).__name__})"
    try:
        parsed = json.loads(raw)
    except ValueError:
        return defaults(), "the package settings file is not valid JSON"
    if not isinstance(parsed, dict):
        return defaults(), "the package settings file does not hold a JSON object"
    problems: list[str] = []
    settings = _merge(defaults(), parsed, strict=False, problems=problems)
    if problems:
        return settings, "the package settings file has invalid values (" + "; ".join(problems[:4]) + ")"
    return settings, None


def load() -> tuple[dict[str, Any], str | None]:
    """(policy, problem). `problem` is a plain sentence about a damaged file or value, else None; the returned policy is always complete and valid."""
    settings, problem = _read()
    if problem is None:
        return settings, None
    problem = f"{problem}; the defaults are used for what is wrong until an administrator saves the package settings again"[:600]
    with _lock:
        fresh = problem not in _reported
        _reported.add(problem)
    if fresh:
        log.error("%s", problem)
    return settings, problem


def get() -> dict[str, Any]:
    return load()[0]


def update(changes: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply a partial change. Returns (new policy, {field: {"before", "after"}} for what really changed). Saving the same values again writes nothing."""
    with _lock:
        current, problem = _read()
        new = _merge(current, changes, strict=True, problems=[])
        diff = {k: {"before": current[k], "after": new[k]} for k in new if new[k] != current[k]}
        if diff or problem or not path().exists():
            store.write_json(path(), new)
        return new, diff


def bounds() -> dict[str, dict[str, int]]:
    return {name: {"min": low, "max": high, "default": default} for name, (default, low, high) in LIMIT_FIELDS.items()}


# ---------------------------------------------------------------- what the policy decides

def matches(name: str, patterns: list[str]) -> bool:
    """True when the normalized package `name` is one of `patterns` (a trailing `*` makes a prefix)."""
    name = str(canonicalize_name(name))
    for pattern in patterns:
        if pattern.endswith("*"):
            if name.startswith(pattern[:-1]):
                return True
        elif name == pattern:
            return True
    return False


def refusal_for(name: str, policy: dict[str, Any]) -> str | None:
    """The plain sentence saying why `name` may not be installed under `policy`, or None."""
    if policy["mode"] == "block-list" and matches(name, policy["packages"]):
        return f"{name} is blocked by the package policy set by your administrator (block list)."
    if policy["mode"] == "allow-list" and not matches(name, policy["packages"]):
        return f"{name} is not on the list of packages your administrator allows (allow list)."
    return None


def allowed_hosts(policy: dict[str, Any], extra_index_hosts: tuple[str, ...] | list[str] = ()) -> list[str]:
    """The hosts the package proxy may connect to: none in offline mode; else the index host (plus files.pythonhosted.org for pypi.org), the admin's extra hosts and
    the hosts of custom indexes a person named (already checked against extra_hosts by the caller)."""
    if policy["offline"]:
        return []
    host = (urlsplit(policy["index_url"]).hostname or "").lower()
    hosts = [host]
    if host == "pypi.org":
        hosts.append(PYPI_FILE_HOST)
    for h in (*policy["extra_hosts"], *extra_index_hosts):
        if h not in hosts:
            hosts.append(h)
    return hosts


def fingerprint(policy: dict[str, Any], wheels_digest: str = "") -> str:
    """What about the policy changes which packages a requirement set resolves to: the index, source builds, offline mode (and then the wheel cache's content)."""
    return json.dumps([policy["index_url"], policy["allow_sdist"], policy["offline"], wheels_digest if policy["offline"] else ""], separators=(",", ":"))
