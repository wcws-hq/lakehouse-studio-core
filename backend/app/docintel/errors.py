# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Structured errors of Document Intelligence.

Every failure that reaches a caller is a `DocIntelError`: a stable machine-readable `code`, an HTTP status, a plain message and optional `details`.
The REST API renders it as `{"detail": message, "code": code, "details": {...}, "retryable": bool}` (the shape the rest of the platform uses, plus
`code`), runs and batch items store the same three fields, and notifications carry the code. Add a code here once, never invent one at a call site.
"""
from typing import Any

# code -> (HTTP status, retryable)
CODES: dict[str, tuple[int, bool]] = {
    "invalid_input": (400, False),
    "confirm_required": (400, False),
    "unsupported_type": (415, False),
    "file_too_large": (413, False),
    "too_many_pages": (413, False),
    "decompression_bomb": (413, False),
    "encrypted_pdf": (422, False),
    "corrupt_file": (422, False),
    "parse_failed": (422, False),
    "parse_timeout": (504, True),
    "parse_memory": (422, False),
    "parser_unavailable": (503, True),
    "ocr_unavailable": (503, True),
    "url_blocked": (400, False),
    "fetch_failed": (502, True),
    "not_found": (404, False),
    "conflict": (409, False),
    "version_conflict": (409, False),
    "forbidden": (403, False),
    "external_model_blocked": (403, False),
    "quota_exceeded": (429, True),
    "model_unavailable": (503, True),
    "model_failed": (502, True),
    "model_output_invalid": (502, True),
    "schema_invalid": (422, False),
    "taxonomy_invalid": (422, False),
    "policy_invalid": (422, False),
    "expression_invalid": (422, False),
    "no_training_data": (422, False),
    "cancelled": (409, False),
    "interrupted": (503, True),
    "pending": (202, True),
    "internal": (500, False),
}


class DocIntelError(Exception):
    """A failure with a stable code. `message` is shown to the person; `details` carries structured context (limits, field names, model ids)."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None, status: int | None = None, retryable: bool | None = None) -> None:
        if code not in CODES:
            raise ValueError(f"unknown Document Intelligence error code: {code}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.status = status if status is not None else CODES[code][0]
        self.retryable = CODES[code][1] if retryable is None else retryable

    def body(self) -> dict[str, Any]:
        return {"detail": self.message, "code": self.code, "details": self.details, "retryable": self.retryable}

    def record(self) -> dict[str, Any]:
        """The form stored on a run or batch item."""
        return {"code": self.code, "message": self.message, "details": self.details, "retryable": self.retryable}


def from_record(rec: dict[str, Any] | None) -> DocIntelError | None:
    if not rec:
        return None
    code = rec.get("code") if rec.get("code") in CODES else "internal"
    return DocIntelError(code, rec.get("message") or "Failed", details=rec.get("details") or {}, retryable=rec.get("retryable"))


def wrap(e: BaseException) -> DocIntelError:
    """Any exception as a DocIntelError (gateway, quota and netsafe errors keep their meaning; the rest is `internal`)."""
    if isinstance(e, DocIntelError):
        return e
    name = type(e).__name__
    if name == "QuotaExceeded":
        return DocIntelError("quota_exceeded", str(e), details=getattr(e, "body", lambda: {})())
    if name == "GatewayError":
        return DocIntelError("model_failed", str(e), details={"failed": getattr(e, "failed", [])})
    if name in ("UnsafeTarget", "Unresolvable"):
        return DocIntelError("url_blocked", str(e))
    if isinstance(e, TimeoutError):
        return DocIntelError("parse_timeout", "The operation timed out")
    return DocIntelError("internal", f"{name}: {e}")
