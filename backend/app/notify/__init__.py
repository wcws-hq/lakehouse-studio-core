# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Notification service: `emit(event, payload)` from anywhere in the backend reaches users through their own channels
(in-app, email through Apprise, personal Apprise destinations, Web Push). See `app.notify.service`."""
from app.notify.service import emit

__all__ = ["emit"]
