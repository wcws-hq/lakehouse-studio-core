# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Python client for Lakehouse Studio.

    from lakehouse_sdk import Client

    with Client.from_config() as lh:          # LAKEHOUSE_URL / LAKEHOUSE_TOKEN / LAKEHOUSE_ENV, or the saved profile
        print(lh.query("select 1 as one").to_dicts())
"""
from ._version import __version__
from .client import Client, QueryResult
from .errors import ApiError, AuthError, BrowserLoginError, ConfirmationRequired, ConnectionFailed, LakehouseError, MfaRequired, NotFound, PermissionDenied, TokenScopeError

__all__ = [
    "ApiError", "AuthError", "BrowserLoginError", "Client", "ConfirmationRequired", "ConnectionFailed", "LakehouseError", "MfaRequired", "NotFound",
    "PermissionDenied", "QueryResult", "TokenScopeError", "__version__",
]
