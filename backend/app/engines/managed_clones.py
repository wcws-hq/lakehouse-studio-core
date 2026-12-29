# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Importing this module registers an engine "postgres-<slug>" for every Managed PostgreSQL clone (a managed cluster restored from a backup). The registration itself
runs at the end of `app/lakebase/instances.py`, which either side of the import cycle reaches first."""
from app.lakebase import instances  # noqa: F401
