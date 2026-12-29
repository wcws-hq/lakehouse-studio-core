# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Errors of AI data protection. Each carries an HTTP `status`, a machine readable `code` and a message that is safe to show to any signed-in user: it names no
key, subject or content. `app.main` maps `AiProtectError` to `{detail, code, request_id}` with that status."""


class AiProtectError(Exception):
    status = 500
    code = "ai_protect_error"

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None) -> None:
        super().__init__(message)
        if status is not None:
            self.status = status
        if code is not None:
            self.code = code

    @property
    def message(self) -> str:
        return str(self)


class Locked(AiProtectError):
    """The caller may not decrypt this content (not the owner, no active legal access grant, not a system task)."""
    status = 403
    code = "content_locked"

    def __init__(self, message: str = "This content is encrypted and you are not authorized to read it", **kw: object) -> None:
        super().__init__(message, **kw)  # type: ignore[arg-type]


class Erased(AiProtectError):
    """The content belongs to a subject whose key was destroyed (crypto-erase). It can never be read again."""
    status = 410
    code = "content_erased"

    def __init__(self, message: str = "This content was permanently erased and can no longer be read", **kw: object) -> None:
        super().__init__(message, **kw)  # type: ignore[arg-type]


class KeyringError(AiProtectError):
    """The key store or the key provider could not do what was asked (provider unreachable, a key missing, a refused change). Default 503; callers that
    refuse a request pass status=409 or 400."""
    status = 503
    code = "key_store_unavailable"


class Corrupt(AiProtectError):
    """A sealed value failed authentication: it was altered, or it was moved to another subject or field."""
    status = 500
    code = "content_corrupt"

    def __init__(self, message: str = "This content could not be decrypted: it is damaged, or it was moved to another owner or field", **kw: object) -> None:
        super().__init__(message, **kw)  # type: ignore[arg-type]


async def handler(_request: object, exc: Exception) -> object:
    """Exception handler for the app (registered in app/main.py): `{detail, code, request_id}` with the error's own status (Locked 403, Erased 410, ...)."""
    from starlette.responses import JSONResponse

    from app.ops import tracing
    assert isinstance(exc, AiProtectError)
    return JSONResponse({"detail": exc.message, "code": exc.code, "request_id": tracing.request_id()}, status_code=exc.status)
