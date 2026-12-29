# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace file ceilings. Databricks caps a workspace file at 500 MB (docs.databricks.com/gcp/en/files/workspace); this server keeps its files on the platform's own
disk next to the databases, so the ceiling is lower. `GET /api/workspace/files/limits` shows these numbers to every signed-in person and the file screens use them."""

MIB = 1024 * 1024

WORKSPACE_FILE_MAX_BYTES = 50 * MIB  # largest file that can be uploaded or saved
EDITOR_MAX_BYTES = 2 * MIB  # largest text file the in-browser editor opens and saves (bigger ones are downloaded)
UPLOAD_REQUEST_MAX_FILES = 200  # files in one upload request
UPLOAD_REQUEST_MAX_BYTES = 200 * MIB  # bytes in one upload request
SNAPSHOT_MAX_FILES = 5000  # files one run snapshot carries (see snapshot.build)
SNAPSHOT_MAX_BYTES = 500 * MIB  # bytes one run snapshot carries


def as_dict() -> dict[str, int]:
    return {"max_file_bytes": WORKSPACE_FILE_MAX_BYTES, "editor_max_bytes": EDITOR_MAX_BYTES, "upload_max_files": UPLOAD_REQUEST_MAX_FILES,
            "upload_max_bytes": UPLOAD_REQUEST_MAX_BYTES, "snapshot_max_files": SNAPSHOT_MAX_FILES, "snapshot_max_bytes": SNAPSHOT_MAX_BYTES}
