# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Workspace files: arbitrary files that live next to notebooks in the workspace tree (Python modules, CSV, JSON, YAML, Markdown, small binaries).

The tree row is an ordinary workspace node of kind `file` (stores/workspace.py); this package holds everything that is about the bytes:

    limits    the size and count ceilings, in one place
    sniff     language and content-type hints, and the text-or-binary decision
    blobs     the content on disk, one directory per file id, written atomically
    snapshot  a read-only copy of the files a person may read, for the sandboxed runs (kernels, jobs) that put them on sys.path

Nothing here decides who may see a file: that is `rbac.can_object` on kind `file`, asked by the routers and by `snapshot`.
"""
