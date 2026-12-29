# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import math
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any


def json_safe(v: Any) -> Any:
    """Make a driver value serialisable as JSON without losing information that JSON can express."""
    if v is None or isinstance(v, (bool, int, str, Decimal, datetime, date, time, timedelta)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "0x" + bytes(v).hex()
    if isinstance(v, dict):
        return {str(k): json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [json_safe(x) for x in v]
    return str(v)
