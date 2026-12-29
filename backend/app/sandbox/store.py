# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The administrator's sandbox settings, kept in `<data dir>/sandbox/policy.json`.

One small JSON file per environment, replaced atomically on every change (write a temp file, fsync, rename), so a crash mid-write leaves the old
file intact. Reading never raises: a missing file means the defaults, and a file that cannot be parsed or holds an invalid value falls back to the
default for that field and reports what was wrong, so a damaged file can only ever make the sandbox stricter than the admin asked (the defaults are
`auto` and `egress`), never open it up. The next save writes a clean file.

Fields:
  execution_sandbox  auto | required | best_effort   what happens when the platform cannot confine code (see app/sandbox/__init__.py)
  network_mode       egress | none                   outbound network for kernels, pip and apps
  blocked_cidrs      [CIDR, ...]                     extra destinations denied on top of the built-in list (loopback, link-local, cloud metadata, this host)
  limits             {kernel|app|pip: {memory_mb, tasks, cpu_percent, scratch_mb, file_mb, open_files}}
"""
import copy
import ipaddress
import json
import logging
import os
import threading
from typing import Any

from app.paths import data_dir

log = logging.getLogger("lakehouse.sandbox")

MODES = ("auto", "required", "best_effort")
NETWORKS = ("egress", "none")
KINDS = ("kernel", "app", "pip")
MAX_CIDRS = 32

# name: (default per kind, smallest, largest). The largest values are the platform's own ceilings; the helper clamps again to its configured maximum.
LIMIT_FIELDS: dict[str, tuple[dict[str, int], int, int]] = {
    "memory_mb": ({"kernel": 4096, "app": 2048, "pip": 2048}, 128, 1_048_576),
    "tasks": ({"kernel": 256, "app": 512, "pip": 256}, 8, 65_536),
    "cpu_percent": ({"kernel": 200, "app": 200, "pip": 200}, 10, 6400),
    "scratch_mb": ({"kernel": 2048, "app": 4096, "pip": 4096}, 16, 10_485_760),
    "file_mb": ({"kernel": 512, "app": 2048, "pip": 1024}, 1, 10_485_760),
    "open_files": ({"kernel": 1024, "app": 4096, "pip": 1024}, 64, 1_048_576),
}

_lock = threading.Lock()
_reported: set[str] = set()  # damaged-file messages already logged, so a status poll does not repeat them


class SettingsError(ValueError):
    """An invalid value in a request; the text names the field and what is allowed, and is safe to show."""


def _default_mode() -> str:
    """`auto`, unless the operator set LAKEHOUSE_EXECUTION_SANDBOX to another valid mode in the service environment. It is the default of
    every environment that has not saved a policy; a saved policy always wins."""
    value = os.environ.get("LAKEHOUSE_EXECUTION_SANDBOX", "").strip().lower()
    return value if value in MODES else "auto"


def defaults() -> dict[str, Any]:
    return {
        "execution_sandbox": _default_mode(),
        "network_mode": "egress",
        "blocked_cidrs": [],
        "limits": {kind: {name: spec[0][kind] for name, spec in LIMIT_FIELDS.items()} for kind in KINDS},
    }


def path():
    return data_dir("sandbox") / "policy.json"


def _cidrs(value: Any) -> list[str]:
    if not isinstance(value, list):
        raise SettingsError("blocked_cidrs must be a list of network ranges such as 10.0.0.0/8")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise SettingsError("blocked_cidrs must contain text values such as 10.0.0.0/8")
        try:
            net = ipaddress.ip_network(item.strip(), strict=False)
        except ValueError:
            raise SettingsError(f"'{item[:64]}' is not a network range; write it like 10.0.0.0/8 or fd00::/8") from None
        if net.prefixlen == 0:
            raise SettingsError("blocked_cidrs cannot hold a range that covers every address; set network_mode to none instead")
        text = str(net)
        if text not in out:
            out.append(text)
    if len(out) > MAX_CIDRS:
        raise SettingsError(f"blocked_cidrs can hold at most {MAX_CIDRS} ranges")
    return out


def _limit(kind: str, name: str, value: Any) -> int:
    _default, low, high = LIMIT_FIELDS[name]
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError(f"limits.{kind}.{name} must be a whole number")
    if not low <= value <= high:
        raise SettingsError(f"limits.{kind}.{name} must be between {low} and {high}")
    return value


def _flatten(changes: dict[str, Any]):
    """(path, value) for every leaf a change touches: ("execution_sandbox",), ("limits", kind, name), ... A shape that is not an object stops at its parent."""
    for key, value in changes.items():
        if key != "limits":
            yield (key,), value
        elif not isinstance(value, dict):
            yield ("limits",), value
        else:
            for kind, fields in value.items():
                if not isinstance(fields, dict):
                    yield ("limits", kind), fields
                else:
                    for name, number in fields.items():
                        yield ("limits", kind, name), number


def _set(out: dict[str, Any], where: tuple[str, ...], value: Any) -> None:
    key = where[0]
    if key == "execution_sandbox":
        if value not in MODES:
            raise SettingsError(f"execution_sandbox must be one of {', '.join(MODES)}")
        out[key] = value
    elif key == "network_mode":
        if value not in NETWORKS:
            raise SettingsError(f"network_mode must be one of {', '.join(NETWORKS)}")
        out[key] = value
    elif key == "blocked_cidrs":
        out[key] = _cidrs(value)
    elif key == "limits" and len(where) == 3 and where[1] in KINDS and where[2] in LIMIT_FIELDS:
        out["limits"][where[1]][where[2]] = _limit(where[1], where[2], value)
    elif key == "limits":
        raise SettingsError("limits must be an object like {\"kernel\": {\"memory_mb\": 4096}}; kinds are " + ", ".join(KINDS)
                            + " and limits are " + ", ".join(LIMIT_FIELDS))
    else:
        raise SettingsError(f"unknown setting '{str(key)[:32]}'")


def _merge(base: dict[str, Any], changes: dict[str, Any], *, strict: bool, problems: list[str]) -> dict[str, Any]:
    """`base` with the valid parts of `changes` applied. Strict: the first invalid part raises. Lenient: it is skipped and described in `problems`."""
    out = copy.deepcopy(base)
    for where, value in _flatten(changes):
        try:
            _set(out, where, value)
        except SettingsError as e:
            if strict:
                raise
            problems.append(f"{'.'.join(str(p)[:32] for p in where)}: {e}")
    return out


def _read() -> tuple[dict[str, Any], str | None]:
    """(settings, problem) from the file, without logging."""
    try:
        raw = path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return defaults(), None
    except OSError as e:
        return defaults(), f"the sandbox settings file cannot be read ({e.strerror or type(e).__name__})"
    try:
        parsed = json.loads(raw)
    except ValueError:
        return defaults(), "the sandbox settings file is not valid JSON"
    if not isinstance(parsed, dict):
        return defaults(), "the sandbox settings file does not hold a JSON object"
    problems: list[str] = []
    settings = _merge(defaults(), parsed, strict=False, problems=problems)
    if problems:
        return settings, "the sandbox settings file has invalid values (" + "; ".join(problems[:4]) + ")"
    return settings, None


def load() -> tuple[dict[str, Any], str | None]:
    """(settings, problem). `problem` is a plain sentence about a damaged file or value, else None; the returned settings are always complete and valid."""
    settings, problem = _read()
    if problem is None:
        return settings, None
    problem = f"{problem}; the defaults are used for what is wrong until an administrator saves the settings again"[:600]
    with _lock:
        fresh = problem not in _reported
        _reported.add(problem)
    if fresh:
        log.error("%s", problem)
    return settings, problem


def get() -> dict[str, Any]:
    return load()[0]


def update(changes: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Apply a partial change. Returns (new settings, {field: {"before", "after"}} for what really changed). Saving the same values again writes nothing."""
    with _lock:
        current, problem = _read()
        new = _merge(current, changes, strict=True, problems=[])
        diff = {k: {"before": current[k], "after": new[k]} for k in new if new[k] != current[k]}
        if diff or problem or not path().exists():  # a damaged file is replaced even by a save that changes nothing
            _write(new)
        return new, diff


def _write(settings: dict[str, Any]) -> None:
    write_json(path(), settings)


def write_json(target, settings: dict[str, Any]) -> None:
    """Replace the JSON file `target` atomically (temp file, fsync, rename). Also used by the package policy (app/sandbox/packages/policy.py)."""
    tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    payload = (json.dumps(settings, indent=2, sort_keys=True) + "\n").encode()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        dir_fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass
