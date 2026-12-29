# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Effective limits and switches of Document Intelligence: workspace settings (`docintel.*`, Settings page) refined by a project's own settings and capped by hard ceilings.

Nothing else reads these settings directly; engines receive a `Limits` and ask `allow_external_models()`.
"""
from dataclasses import dataclass

from app.docintel.models import ProjectSettings
from app.stores import settings as settings_store

HARD_MAX_FILE_MB = 1024
HARD_MAX_PAGES = 5000
MAX_UNCOMPRESSED_FACTOR = 100  # an Office/zip container may not expand more than this many times its size ...
MAX_UNCOMPRESSED_MB = 2048  # ... nor beyond this many MB, nor hold more than the entries below
MAX_ARCHIVE_ENTRIES = 20000
MAX_IMAGE_PIXELS = 120_000_000  # a raster image above this is refused before it is decoded (decompression bomb)
MAX_URL_FETCH_MB = 100


@dataclass(frozen=True)
class Limits:
    max_file_bytes: int
    max_pages: int
    parse_timeout_seconds: int
    workers: int
    inline_max_pages: int
    max_uncompressed_bytes: int = MAX_UNCOMPRESSED_MB * 1024 * 1024
    max_uncompressed_factor: int = MAX_UNCOMPRESSED_FACTOR
    max_archive_entries: int = MAX_ARCHIVE_ENTRIES
    max_image_pixels: int = MAX_IMAGE_PIXELS


def setting(key: str):
    """A workspace setting `docintel.<key>`."""
    return settings_store.get_setting(f"docintel.{key}")


def limits(project: ProjectSettings | None = None) -> Limits:
    """Workspace limits, overridden by the project's (both capped by the hard ceilings)."""
    mb = (project.max_file_mb if project and project.max_file_mb else None) or int(setting("max_file_mb"))
    pages = (project.max_pages if project and project.max_pages else None) or int(setting("max_pages"))
    return Limits(max_file_bytes=min(mb, HARD_MAX_FILE_MB) * 1024 * 1024, max_pages=min(pages, HARD_MAX_PAGES), parse_timeout_seconds=int(setting("parse_timeout_seconds")),
                  workers=int(setting("parse_workers")), inline_max_pages=int(setting("inline_max_pages")))


def allow_external_models() -> bool:
    """Whether document text may be sent to a model that does not run on this machine. Off by default: only a local model (Ollama on localhost) is used until an administrator allows more."""
    return bool(setting("allow_external_models"))


def encrypt_at_rest(project: ProjectSettings | None = None) -> bool:
    if project is not None and project.encrypt_at_rest is not None:
        return project.encrypt_at_rest
    return bool(setting("encrypt_at_rest"))


def retention_days(project: ProjectSettings | None = None) -> int:
    if project is not None and project.retention_days:
        return project.retention_days
    return int(setting("retention_days"))
