# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Product feedback from the ML pages ("Send feedback" next to page titles), recorded in the audit log."""
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.routers.settings import audit, current_principal

router = APIRouter(prefix="/api/ml-feedback", tags=["feedback"])


class FeedbackBody(BaseModel):
    area: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=4000)


@router.post("", status_code=201)
def submit(body: FeedbackBody, p: dict[str, Any] = Depends(current_principal)):
    audit(p, "feedback.submit", "feedback", body.area, body.area, {"text": body.text.strip()})
    return {"ok": True}
