# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The one error type of the Managed PostgreSQL modules. `main.py` turns it into `{detail, code, request_id}` with its status (see `deps.handler`)."""


class LakebaseError(Exception):
    """A refusal or failure with a plain message for the person, a machine-readable `code` and the HTTP status it maps to."""

    def __init__(self, message: str, *, status: int = 400, code: str = "invalid"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


class NotFound(LakebaseError):
    def __init__(self, message: str, code: str = "not_found"):
        super().__init__(message, status=404, code=code)


class Conflict(LakebaseError):
    def __init__(self, message: str, code: str = "conflict"):
        super().__init__(message, status=409, code=code)


class Unavailable(LakebaseError):
    """A prerequisite is missing (a binary, a running server): the message says what to install or start. 503 with code `unavailable`."""

    def __init__(self, message: str, code: str = "unavailable"):
        super().__init__(message, status=503, code=code)


class Unsupported(LakebaseError):
    """The capability does not exist for this kind of instance (for example pgBackRest on a remote worker server)."""

    def __init__(self, message: str, code: str = "unsupported"):
        super().__init__(message, status=409, code=code)
