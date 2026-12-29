# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""About: version, copyright and the license documents shipped with the product.

Behind sign-in like the rest of /api (nothing here is public). The login page shows only build-time constants from frontend/src/lib/brand.ts.
"""
from typing import Any

from fastapi import APIRouter, HTTPException

from app import licensing

router = APIRouter(prefix="/api/about", tags=["about"])


@router.get("")
def get_about() -> dict[str, Any]:
    return licensing.about()


@router.get("/documents/{doc_id}")
def get_document(doc_id: str) -> dict[str, str]:
    found = licensing.document(doc_id)
    if not found:
        raise HTTPException(status_code=404, detail="Document not found")
    return found
