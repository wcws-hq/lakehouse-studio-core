# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Build metadata and license documents for About."""
import platform
import sys
from functools import lru_cache
from typing import Any

from app.paths import BACKEND_ROOT

REPO_ROOT = BACKEND_ROOT.parent

# Documents the About dialog may show. Fixed names only: nothing the caller sends ever becomes a path.
DOCUMENTS: dict[str, tuple[str, str]] = {
    "license": ("License", "LICENSE"),
    "notice": ("Notice", "NOTICE"),
    "third-party": (
        "Third-party licenses",
        "THIRD_PARTY_LICENSES.linux-x86_64.md" if sys.platform == "linux" and platform.machine() == "x86_64" else "THIRD_PARTY_LICENSES.md",
    ),
}


def about() -> dict[str, Any]:
    """The facts shown in About. Copyright text comes from the root `.copyright` file (the same one the header script reads)."""
    meta: dict[str, str] = {}
    try:
        for line in (REPO_ROOT / ".copyright").read_text("utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not line.lstrip().startswith("#"):
                meta[key.strip()] = value.strip()
    except OSError:
        pass
    owner, year = meta.get("owner"), meta.get("year")
    return {
        "name": "Lakehouse Studio",
        "version": version(),
        "copyright": f"Copyright (c) {year} {owner}" if owner and year else None,
        "license_name": meta.get("license_name"),
        "license_id": meta.get("license_id"),
        "documents": [{"id": key, "title": title, "available": (REPO_ROOT / filename).is_file()} for key, (title, filename) in DOCUMENTS.items()],
    }


@lru_cache(maxsize=1)
def version() -> str | None:
    import tomllib

    try:
        return tomllib.loads((BACKEND_ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    except (OSError, KeyError, ValueError):
        return None


def document(doc_id: str) -> dict[str, str] | None:
    """Text of one of the fixed documents, or None when the id is unknown or the file is not shipped."""
    entry = DOCUMENTS.get(doc_id)
    path = REPO_ROOT / entry[1] if entry else None
    if not entry or not path or not path.is_file():
        return None
    return {"id": doc_id, "title": entry[0], "text": path.read_text("utf-8", errors="replace")}
