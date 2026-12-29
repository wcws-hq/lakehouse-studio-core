# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.ai_governance`: AI governance templates and where they apply, the effective policy, prompt tests, AI activity and the encryption of AI content.

    with Client.from_config() as lh:
        lh.ai_governance.template_assign("Confidential", workspace=True)
        print(lh.ai_governance.test_prompt("my card is 4111 1111 1111 1111")["decision"])

Every method returns the server's JSON as plain dicts and lists (shapes: `/api/ai-governance/*` and `/api/ai-protection/*`, see docs/ai-governance.md).
Templates can be named instead of given by id. Changing anything needs `ai.governance.manage`; the activity needs `ai.activity.read`. Key rotation
and legal access are for password sessions, never for API tokens (the server answers 403 `token_scope`). Errors are the SDK's usual ones."""
from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from .errors import LakehouseError, NotFound

if TYPE_CHECKING:
    from .client import Client

GOVERNANCE = "/api/ai-governance"
PROTECTION = "/api/ai-protection"
PAGE_SIZE = 200  # the server's largest page
SCOPE_KINDS = ("workspace", "space", "agent", "endpoint")
WORKSPACE_SCOPE_ID = "*"
CONFIRM_ROTATE_DATA, CONFIRM_ROTATE_MASTER = "rotate_data_key", "rotate_master_key"  # what the server wants typed in `confirm`


def _seg(value: str) -> str:
    return quote(value, safe="")


def _body(**fields: Any) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if v is not None}


def scope_of(*, workspace: bool = False, space: str | None = None, agent: str | None = None, endpoint: str | None = None) -> tuple[str, str]:
    """(scope kind, scope id) of exactly one target: the workspace, a Vyx space, an agent or a gateway endpoint."""
    given = [(k, v) for k, v in (("workspace", WORKSPACE_SCOPE_ID if workspace else None), ("space", space), ("agent", agent), ("endpoint", endpoint)) if v]
    if len(given) != 1:
        raise LakehouseError("name exactly one target: the workspace, a space, an agent or an endpoint.")
    return given[0]


class AiGovernance:
    def __init__(self, client: "Client") -> None:
        self._c = client

    def _gov(self, method: str, path: str, **kwargs: Any) -> Any:
        return self._c.call(method, GOVERNANCE + path, **kwargs)

    def _prot(self, method: str, path: str, **kwargs: Any) -> Any:
        return self._c.call(method, PROTECTION + path, **kwargs)

    def _all(self, path: str, **params: Any) -> list[dict[str, Any]]:
        """Every item of a paginated list."""
        items: list[dict[str, Any]] = []
        while True:
            page = self._gov("GET", path, params={**params, "limit": PAGE_SIZE, "offset": len(items)})
            items.extend(page["items"])
            if not page["items"] or len(items) >= page["total"]:
                return items

    # ------------------------------------------------------------------ templates

    def templates(self, *, include_archived: bool = False) -> list[dict[str, Any]]:
        return self._all("/templates", include_archived=include_archived or None)

    def template_id(self, ref: str) -> str:
        """The id of a template given by name or id."""
        found = [t for t in self.templates() if ref in (t["id"], t["name"])]
        if not found:
            raise NotFound(404, f"no template '{ref}'")
        return found[0]["id"]

    def template(self, ref: str) -> dict[str, Any]:
        """One template with its current version and body."""
        return self._gov("GET", f"/templates/{_seg(self.template_id(ref))}")

    def template_versions(self, ref: str) -> list[dict[str, Any]]:
        return self._all(f"/templates/{_seg(self.template_id(ref))}/versions")

    def template_export(self, ref: str, *, fmt: str = "yaml", version: int | None = None) -> str:
        """The document of one version (default: the current one), YAML or JSON. Importing it again changes nothing."""
        r = self._c.request("GET", f"{GOVERNANCE}/templates/{_seg(self.template_id(ref))}/export", params=_body(format=fmt, version=version))
        return r.text

    def template_import(self, document: str, *, dry_run: bool = False) -> dict[str, Any]:
        """Creates or versions a custom template by name from an exported document. `status` is created, updated or unchanged; `diff` is what changes."""
        return self._gov("POST", "/templates/import", json={"text": document, "dry_run": dry_run})

    def template_diff(self, ref: str, from_version: int, to_version: int) -> dict[str, Any]:
        return self._gov("GET", f"/templates/{_seg(self.template_id(ref))}/diff", params={"from": from_version, "to": to_version})

    def template_rollback(self, ref: str, to_version: int, *, expected_version: int | None = None) -> dict[str, Any]:
        """A new version with the body of an older one. History is never rewritten; rolling back to what is current changes nothing."""
        return self._gov("POST", f"/templates/{_seg(self.template_id(ref))}/rollback", json=_body(to_version=to_version, expected_version=expected_version))

    # ------------------------------------------------------------------ where a template applies

    def assignments(self) -> list[dict[str, Any]]:
        return self._all("/assignments")

    def template_assign(self, ref: str, *, workspace: bool = False, space: str | None = None, agent: str | None = None, endpoint: str | None = None,
                        pinned_version: int | None = None) -> dict[str, Any]:
        """Points the workspace, a space, an agent or an endpoint at a template (the latest version, or `pinned_version`). Setting what is set changes nothing."""
        kind, scope_id = scope_of(workspace=workspace, space=space, agent=agent, endpoint=endpoint)
        return self._gov("PUT", "/assignments", json=_body(scope_kind=kind, scope_id=scope_id, template_id=self.template_id(ref), pinned_version=pinned_version))

    def template_unassign(self, *, workspace: bool = False, space: str | None = None, agent: str | None = None, endpoint: str | None = None) -> dict[str, Any]:
        """Removes the target's own assignment so it follows the next scope up. `removed` is false when there was none."""
        kind, scope_id = scope_of(workspace=workspace, space=space, agent=agent, endpoint=endpoint)
        return self._gov("DELETE", f"/assignments/{_seg(kind)}/{_seg(scope_id)}")

    def effective(self, *, space: str | None = None, agent: str | None = None, endpoint: str | None = None) -> dict[str, Any]:
        """The policy that applies for a space, agent and endpoint (all optional), where it comes from and which scopes were looked at."""
        return self._gov("GET", "/effective", params=_body(space=space, agent=agent, endpoint=endpoint))

    def test_prompt(self, texts: list[str], *, template: str | None = None, body: dict[str, Any] | None = None, model: str | None = None,
                    space: str | None = None, agent: str | None = None, endpoint: str | None = None, purpose: str | None = None) -> dict[str, Any]:
        """A dry run: what the policy would do with these texts, without calling any model. The policy is `body` (an unsaved draft, which wins), the named
        `template`, or the one that applies for the space, agent and endpoint. Returns `decision` (allow, warn, redact or block), `reasons`, `findings`,
        `entity_counts`, `redacted_texts`, `models` (each with `eligible` and why) and `policy`."""
        if template is not None and body is not None:
            raise LakehouseError("give a template or a policy body, not both.")
        payload = _body(texts=texts, model=model, space=space, agent=agent, endpoint=endpoint, purpose=purpose, body=body,
                        template_id=self.template_id(template) if template else None)
        return self._gov("POST", "/test-prompt", json=payload)

    # ------------------------------------------------------------------ activity

    def activity_summary(self, *, days: int | None = None) -> dict[str, Any]:
        """Counts and timings of AI calls over the last `days` days: calls, tokens, decisions, models, templates, sources, blocked reasons, entities. Metadata only, never prompts."""
        return self._gov("GET", "/activity/summary", params=_body(days=days))

    # ------------------------------------------------------------------ encryption of AI content

    def protection_status(self) -> dict[str, Any]:
        """Sealing switches, the key provider and its health, data key versions, search key, per store sealed and plaintext rows, and the re-seal job."""
        return self._prot("GET", "/status")

    def rotation_state(self) -> dict[str, Any]:
        """`data_key` (current, in_flight, last), `master` (key_ref, unwrapped_keys_on_older_master, last) and `job` (the re-seal or migration job)."""
        return self._prot("GET", "/rotation")

    def rotate_data_key(self, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Creates the next data key version (new content uses it at once) and starts re-sealing older content. Repeating the call with the same
        `idempotency_key`, or while a rotation is unfinished, returns that rotation. Password sessions only."""
        return self._prot("POST", "/rotate/data-key", json={"confirm": CONFIRM_ROTATE_DATA}, headers=_idempotency(idempotency_key))

    def rotate_master_key(self, *, retire_old: bool = False, idempotency_key: str | None = None) -> dict[str, Any]:
        """Rotates the provider's master key and re-wraps every data key under it; content is not rewritten. Password sessions only."""
        return self._prot("POST", "/rotate/master-key", json={"confirm": CONFIRM_ROTATE_MASTER, "retire_old": retire_old}, headers=_idempotency(idempotency_key))

    def verify(self, *, marker: str | None = None) -> dict[str, Any]:
        """Checks that no target holds plaintext rows and, with a `marker`, that the text is found nowhere in the stores or the raw database files."""
        return self._prot("POST", "/verify", json=_body(marker=marker))

    def migration(self, job_id: str | None = None) -> dict[str, Any]:
        """The running migration job, else the last one (`state` is `none` when none ever ran)."""
        return self._prot("GET", "/migration", params=_body(id=job_id))

    def migrate(self, *, kind: str = "migrate", dry_run: bool = False) -> dict[str, Any]:
        """Starts sealing existing plaintext (`migrate`) or re-sealing older key versions (`reseal`). A dry run only counts. A running job is returned as it is."""
        return self._prot("POST", "/migration", json=_body(kind=kind, dry_run=dry_run, confirm=None if dry_run else kind))

    def migration_cancel(self, job_id: str | None = None) -> dict[str, Any]:
        return self._prot("POST", "/migration/cancel", json=_body(id=job_id))


def _idempotency(key: str | None) -> dict[str, str]:
    return {"Idempotency-Key": key or uuid.uuid4().hex}
