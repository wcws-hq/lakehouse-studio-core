# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Which catalog volume a file path in a SQL statement belongs to.

A volume is the directory `<volumes root>/<engine>/<catalog>/<schema>/<volume>`; a statement that reads or writes a file in it names the path on disk. READ VOLUME
and WRITE VOLUME are decided on the volume (`catalog.schema.volume`), so the path has to be traced to exactly one volume before the resolver can be asked. `locate`
does that and refuses everything it cannot trace with certainty:

* a path outside the volumes root, a remote address (`s3://`, `https://`, `file:`) and a `~` path;
* a path that stops above a volume (the volumes root, an engine, a catalog or a schema folder, or a pattern that begins to match there): it could cover several volumes;
* a path whose real location, with every link resolved, is another volume than the one it is spelled in (`..` through a link, a link planted in one volume that leads
  into another, a link that leads out of the volumes root);
* a pattern (`*`, `?`, `[`, `**`) any of whose matches lies outside the volume it starts in. Every match is looked at, within a bound: more matches than `GLOB_LIMIT`, or
  more than `GLOB_SECONDS` of walking, is refused, never passed unchecked.
"""
import glob
import os
import re
import time

from app.stores import catalog as catalog_store

GLOB_LIMIT, GLOB_SECONDS = 200_000, 3.0  # files a pattern may match, and seconds spent walking them, while it is checked
_GLOB = re.compile(r"[*?\[]")
_SCHEME = re.compile(r"^[a-z][a-z0-9+.\-]*:", re.I)  # s3://, https://, hf://, file:


class NotInVolume(ValueError):
    """The path cannot be shown to lie inside one volume. The message says why."""


def _below(path: str, roots: set[str]) -> tuple[str, ...] | None:
    """The components of `path` below the first of `roots` it lies under, or None."""
    for root in roots:
        if path == root or path.startswith(root + os.sep):
            return tuple(p for p in path[len(root):].split(os.sep) if p)
    return None


def locate(path: str, *, write: bool = False) -> str:
    """`catalog.schema.volume` of the one volume `path` lies in (a pattern: every file it matches), else raises `NotInVolume`. `write`: the path is a file to create or
    replace, so it may not be a pattern."""
    if not path or "\x00" in path:
        raise NotInVolume("the file name is empty or has an invalid character")
    if path.startswith("~") or _SCHEME.match(path):
        raise NotInVolume("only a path on this server inside a volume is allowed, not a remote address, a file: address or a ~ path")
    parts = path.split(os.sep)
    fixed = []
    for part in parts:
        if _GLOB.search(part):
            break
        fixed.append(part)
    pattern = parts[len(fixed):]
    if pattern and write:
        raise NotInVolume("a file to write cannot be a pattern")
    static = os.path.abspath(os.sep.join(fixed) or (os.sep if path.startswith(os.sep) else "."))  # the part before the first wildcard, `..` collapsed by name
    real = os.path.realpath(static)  # and with every link followed, the way the file system opens it
    volumes = os.path.realpath(catalog_store.VOLUMES_ROOT)
    spelled = _below(static, {os.path.abspath(catalog_store.VOLUMES_ROOT), volumes})
    opened = _below(real, {volumes})
    if spelled is None or opened is None:
        raise NotInVolume("only files inside catalog volumes are allowed, and this path is not inside one (or a link or `..` leads out of it)")
    if len(spelled) < 4 or len(opened) < 4:
        raise NotInVolume("the path must lie inside one volume (<volumes>/<engine>/<catalog>/<schema>/<volume>/...); this one can cover several")
    if [p.lower() for p in spelled[:4]] != [p.lower() for p in opened[:4]]:  # lower case: macOS opens one file under any spelling
        raise NotInVolume("the path leads out of its volume through a link or `..`")
    catalog, schema, volume = opened[1:4]
    if "." in catalog + schema + volume:
        raise NotInVolume("the volume's name contains a dot, so the privilege cannot be looked up for it")
    if pattern:
        _matches_stay_in(os.path.join(volumes, *opened[:4]), os.sep.join([static, *pattern]))
    return f"{catalog}.{schema}.{volume}"


def _matches_stay_in(volume_dir: str, pattern: str) -> None:
    """Raises `NotInVolume` unless every file `pattern` matches really lies inside `volume_dir` (links followed)."""
    started = time.monotonic()
    for n, match in enumerate(glob.iglob(pattern, recursive=True, include_hidden=True)):
        if n >= GLOB_LIMIT or (n % 512 == 0 and time.monotonic() - started > GLOB_SECONDS):
            raise NotInVolume(f"the pattern matches more than {GLOB_LIMIT:,} files or takes too long to check. Name a narrower folder")
        found = os.path.realpath(match)
        if found != volume_dir and not found.startswith(volume_dir + os.sep):
            raise NotInVolume("the pattern matches a file outside the volume it starts in (through a link)")
