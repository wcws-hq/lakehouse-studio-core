# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Diagnostics: errors, activity and traces for every user, stored per environment (see docs/diagnostics.md).

The public surface for the rest of the application is two calls, `capture(kind, error, source=...)` and `succeeded(source, group)`, plus `start()` for the
lifespan hook. Everything else (store, API, middleware) is internal to this package and `app/routers/diagnostics.py`.
"""
from app.diagnostics.failures import capture, succeeded
from app.diagnostics.hooks import start

__all__ = ["capture", "succeeded", "start"]
