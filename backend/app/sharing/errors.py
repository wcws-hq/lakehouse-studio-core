# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Protocol errors: every failure answers with `{"errorCode": ..., "message": ...}` and a status the spec lists (400, 401, 403, 404, 500)."""
from typing import Any

from fastapi.responses import JSONResponse

BAD_REQUEST = "INVALID_PARAMETER_VALUE"
UNAUTHENTICATED = "UNAUTHENTICATED"
FORBIDDEN = "PERMISSION_DENIED"
NOT_FOUND = "RESOURCE_DOES_NOT_EXIST"
UNSUPPORTED = "UNSUPPORTED_TABLE_FEATURE"
INTERNAL = "INTERNAL_ERROR"


class SharingError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, Any] | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.headers = status, code, message, headers

    def response(self) -> JSONResponse:
        return JSONResponse({"errorCode": self.code, "message": self.message}, status_code=self.status, headers=self.headers)


def bad_request(message: str) -> SharingError:
    return SharingError(400, BAD_REQUEST, message)


def not_found(message: str) -> SharingError:
    return SharingError(404, NOT_FOUND, message)
