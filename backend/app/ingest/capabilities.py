# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What this installation can actually ingest, so the UI only offers what works and says why when it does not."""
import importlib.util
from typing import Any


def _has(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def database_dialects() -> list[dict[str, Any]]:
    return [
        {"value": "postgresql", "label": "PostgreSQL", "default_port": 5432, "available": _has("psycopg") or _has("psycopg2"),
         "hint": "Needs the psycopg package."},
        {"value": "mysql", "label": "MySQL / MariaDB", "default_port": 3306, "available": _has("pymysql"),
         "hint": "Needs the pymysql package, which is not installed in the backend environment. Add it with `uv add pymysql`."},
        {"value": "sqlite", "label": "SQLite", "default_port": None, "available": True, "hint": ""},
    ]


def cloud_providers() -> list[dict[str, Any]]:
    return [
        {"value": "s3", "label": "Amazon S3 or S3 compatible", "scheme": "s3://", "available": _has("s3fs"),
         "hint": "Needs the s3fs package."},
        {"value": "gcs", "label": "Google Cloud Storage", "scheme": "gs://", "available": _has("gcsfs"),
         "hint": "Needs the gcsfs package, which is not installed in the backend environment. Add it with `uv add gcsfs`."},
        {"value": "azure", "label": "Azure Blob Storage", "scheme": "az://", "available": _has("adlfs"),
         "hint": "Needs the adlfs package, which is not installed in the backend environment. Add it with `uv add adlfs`."},
    ]


def provider_for(location: str) -> dict[str, Any] | None:
    for p in cloud_providers():
        if location.startswith(p["scheme"]):
            return p
    return None


def all_capabilities() -> dict[str, Any]:
    return {"dialects": database_dialects(), "cloud_providers": cloud_providers(),
            "formats": ["csv", "tsv", "json", "jsonl", "parquet", "xlsx"]}
