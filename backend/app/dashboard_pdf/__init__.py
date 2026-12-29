# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""PDF snapshots of published dashboards (docs/dashboard-pdf.md). Start one with `service.start`; `service` and `render` load matplotlib, so import them
where they are used, not at start up."""


class Cancelled(Exception):
    """The snapshot was abandoned: its time ran out, the request ended, or the schedule run was cancelled."""
