# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Seed of the `zgov` area for scripts/check_pagination.py: one AI governance template with a history of versions, for the keyset arrival check of
/api/ai-governance/templates/{template_id}/versions."""

VERSIONS = "/api/ai-governance/templates/{template_id}/versions"
N = 12


def _body(n: int) -> dict:
    """Each number gives a different policy body, so every save is a new version."""
    return {"data": {"max_rows": 10 + n}}


def seed(ctx) -> None:
    made = ctx.post("/api/ai-governance/templates", {"name": "pagination versions", "description": "versions for the paging check", "body": _body(0)})
    template_id = made["id"]
    saved = [0]

    def save() -> None:
        saved[0] += 1
        r = ctx.client.put(f"/api/ai-governance/templates/{template_id}", headers=ctx.OWNER, json={"body": _body(saved[0]), "note": f"seed {saved[0]:02d}"})
        assert r.status_code == 200, f"PUT template -> {r.status_code} {r.text[:120]}"
        assert r.json()["current_version"] == saved[0] + 1, "the edit did not add a version"

    ctx.seed("governance template versions", lambda i: save(), N)
    ctx.bind[f"{VERSIONS}:template_id"] = template_id
    ctx.arrive[VERSIONS] = save
