# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Server settings Managed PostgreSQL features need, kept in one include file instead of edits to postgresql.conf.

`ensure_include` appends one `include_if_exists = 'lakebase.conf'` line to the cluster's postgresql.conf (once, when the cluster starts), and one more for the file named by
`LAKEHOUSE_PG_TUNING_FILE` when that is set (server sizing from the operator; it must not set what the sections below set). Each feature owns a
named section of `lakebase.conf` (`extensions`, `backrest`, ...) and rewrites only its own block with `write_section`; blocks never share a setting. The
file is rewritten atomically. Whether a change needs a restart is the caller's business (`pg_settings.context` tells: `postmaster` means restart).

`postmaster_env` is the environment the postmaster starts with. pgBackRest's archive command runs inside the server and needs its repository passphrase and
cloud keys, which live only in the vault; the modules that need them register a provider with `register_env_provider`, and the engine asks for the merged
result whenever it starts the cluster.
"""
import importlib
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Callable

CONF_NAME = "lakebase.conf"
TUNING_FILE_ENV = "LAKEHOUSE_PG_TUNING_FILE"  # an absolute path of a postgresql.conf fragment the operator owns
INCLUDE_LINE = f"include_if_exists = '{CONF_NAME}'"
_SECTION = re.compile(r"^# BEGIN (?P<name>[a-z_]+)\n(?P<body>.*?)^# END (?P=name)\n", re.S | re.M)
_KEY = re.compile(r"^[a-z_][a-z0-9_.]*$")
_lock = threading.Lock()

Value = str | int | bool
EnvProvider = Callable[[str], dict[str, str]]
_providers: list[EnvProvider] = []
PROVIDER_MODULES = ("app.lakebase.backrest",)  # imported on demand so a cluster started outside a request still gets its secrets


class ConfError(ValueError):
    """A setting the include file cannot hold."""


def _quote(value: Value) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, int):
        return str(value)
    if "\n" in value or "\x00" in value:
        raise ConfError("a setting value cannot contain a line break")
    return "'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def ensure_include(cluster_dir: Path) -> None:
    """Make the cluster read `lakebase.conf` (idempotent). The file itself is created empty so `include_if_exists` has something to read."""
    conf = cluster_dir / "postgresql.conf"
    if not conf.exists():
        return
    with _lock:
        text = conf.read_text()
        if INCLUDE_LINE not in text:
            conf.write_text(text.rstrip("\n") + f"\n\n# Lakehouse Studio: settings of the Managed PostgreSQL features\n{INCLUDE_LINE}\n")
        tuning = os.environ.get(TUNING_FILE_ENV, "").strip()
        if tuning and os.path.isabs(tuning) and "\n" not in tuning and "'" not in tuning:
            line = f"include_if_exists = '{tuning}'"
            text = conf.read_text()
            if line not in text:
                conf.write_text(text.rstrip("\n") + f"\n\n# Lakehouse Studio: operator tuning file named by {TUNING_FILE_ENV} (server sizing; no setting the features above write)\n{line}\n")
        target = cluster_dir / CONF_NAME
        if not target.exists():
            _atomic(target, "")


def _atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_sections(cluster_dir: Path) -> dict[str, dict[str, str]]:
    """{section: {setting: raw value}} as written (values keep their quotes)."""
    path = cluster_dir / CONF_NAME
    text = path.read_text() if path.exists() else ""
    out: dict[str, dict[str, str]] = {}
    for m in _SECTION.finditer(text):
        settings: dict[str, str] = {}
        for line in m["body"].splitlines():
            key, sep, raw = line.partition(" = ")
            if sep:
                settings[key.strip()] = raw.strip()
        out[m["name"]] = settings
    return out


def get_setting(cluster_dir: Path, section: str, key: str) -> str | None:
    """The value of one setting with quotes removed, None when the section or key is absent."""
    raw = read_sections(cluster_dir).get(section, {}).get(key)
    if raw is None:
        return None
    return raw[1:-1].replace("''", "'").replace("\\\\", "\\") if raw.startswith("'") else raw


def write_section(cluster_dir: Path, section: str, settings: dict[str, Value]) -> bool:
    """Replace the block `section` with `settings` (an empty dict removes the block). Returns True when the file changed. Idempotent."""
    if not re.fullmatch(r"[a-z_]+", section):
        raise ConfError(f"invalid section name {section!r}")
    for key in settings:
        if not _KEY.match(key):
            raise ConfError(f"invalid setting name {key!r}")
    ensure_include(cluster_dir)
    path = cluster_dir / CONF_NAME
    with _lock:
        text = path.read_text() if path.exists() else ""
        block = "".join(f"{k} = {_quote(v)}\n" for k, v in sorted(settings.items()))
        wanted = f"# BEGIN {section}\n{block}# END {section}\n" if settings else ""
        present = any(m["name"] == section for m in _SECTION.finditer(text))
        # A block that exists keeps its place: with two blocks rewritten one after the other, moving each to the end would change the file on every call.
        new = _SECTION.sub(lambda m: wanted if m["name"] == section else m.group(0), text) if present else text + wanted
        if new == text:
            return False
        _atomic(path, new)
        return True


def register_env_provider(fn: EnvProvider) -> None:
    if fn not in _providers:
        _providers.append(fn)


def postmaster_env(instance_id: str) -> dict[str, str]:
    """Extra environment for the postmaster of `instance_id`, merged from every provider."""
    for name in PROVIDER_MODULES:
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as e:
            if e.name != name:
                raise
    merged: dict[str, str] = {}
    for fn in _providers:
        merged.update(fn(instance_id))
    return merged
