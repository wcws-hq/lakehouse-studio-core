# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The shape of one AI governance policy: the controls a template sets. Pure data and validation, no storage and no enforcement.

A template (see `templates.py`) keeps immutable versions of a `PolicyBody`. `effective.py` resolves which body applies to a call, and `guard.py` enforces it.
The body is a plain JSON document so templates export to YAML, diff line by line and travel through asset promotion unchanged. `PolicyBody.model_validate`
is the only parser: every boundary (API, YAML import, promotion) goes through it, and unknown fields are rejected.
"""
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MODEL_MODES = ("local_only", "approved_providers", "any")
EXTERNAL_GATES = ("allow", "clean_only", "deny")
DLP_MODES = ("off", "warn", "redact", "block")
DLP_APPLIES = ("all", "external")
SQL_WRITES = ("never", "ask", "auto_read")
AUDIT_LEVELS = ("metadata", "full_sealed", "none")
REVIEW_MODES = ("off", "queue")
CLASSIFICATIONS = ("open", "internal", "confidential", "regulated")
PRESIDIO_ENTITIES = ("PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "US_SSN", "IP_ADDRESS", "LOCATION", "DATE_TIME", "URL",
                     "US_PASSPORT", "US_DRIVER_LICENSE", "MEDICAL_LICENSE", "NRP", "CRYPTO", "UK_NHS")

MAX_ROWS_CEILING = 1_000_000
MAX_CELLS_CEILING = 100_000_000
MAX_PROMPT_CHARS_CEILING = 10_000_000
MAX_RETENTION_DAYS = 3650
MAX_CUSTOM_PATTERNS = 50
MAX_PATTERN_CHARS = 500
MAX_LIST = 200
Name = Annotated[str, Field(min_length=1, max_length=120)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class ModelRules(_Strict):
    """Which models may answer. `local_only`: only models whose connection is local. `approved_providers`: local models and the connections named in
    `approved_providers` (connection names). `any`: every enabled model. `external_gate` adds a rule for external models on top: `clean_only` lets a call
    through only when the prompt held no sensitive entity (after redaction there is nothing to restore either), `deny` refuses all external calls."""
    mode: Literal["local_only", "approved_providers", "any"] = "approved_providers"
    approved_providers: list[Name] = Field(default_factory=list, max_length=MAX_LIST)
    external_gate: Literal["allow", "clean_only", "deny"] = "allow"


class CustomPattern(_Strict):
    name: Annotated[str, Field(min_length=1, max_length=60, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")]
    pattern: Annotated[str, Field(min_length=1, max_length=MAX_PATTERN_CHARS)]


class DlpRules(_Strict):
    """Prompt data loss prevention. `warn` records a finding and sends the prompt unchanged; `redact` replaces each finding with a placeholder such as
    `<PERSON_1>`; `block` refuses the call. With `restore_placeholders` the placeholders are put back in the answer, so the model never sees the value and
    the user still reads a natural reply. `apply_to` limits DLP to calls that go to external models."""
    mode: Literal["off", "warn", "redact", "block"] = "off"
    apply_to: Literal["all", "external"] = "all"
    presidio_entities: list[str] = Field(default_factory=list, max_length=MAX_LIST)
    secrets: bool = True
    credit_cards: bool = True
    custom: list[CustomPattern] = Field(default_factory=list, max_length=MAX_CUSTOM_PATTERNS)
    restore_placeholders: bool = True
    scan_responses: bool = True  # post-response check: a secret or card number in the answer is flagged (and masked for `redact` and `block`)

    @field_validator("presidio_entities")
    @classmethod
    def _known_entities(cls, v: list[str]) -> list[str]:
        bad = sorted(set(v) - set(PRESIDIO_ENTITIES))
        if bad:
            raise ValueError(f"unknown entity: {', '.join(bad)}")
        return sorted(set(v))


class DataRules(_Strict):
    """What data may go into a prompt. Columns tagged `pii.*` in the catalog and columns a data policy masks never enter a prompt when the switches are
    on; their values are replaced with a marker. `max_rows` and `max_cells` cap table data attached to a prompt (0 means no cap)."""
    exclude_pii_columns: bool = True
    exclude_masked_columns: bool = True
    max_rows: Annotated[int, Field(ge=0, le=MAX_ROWS_CEILING)] = 0
    max_cells: Annotated[int, Field(ge=0, le=MAX_CELLS_CEILING)] = 0
    max_prompt_chars: Annotated[int, Field(ge=0, le=MAX_PROMPT_CHARS_CEILING)] = 0


class ToolRules(_Strict):
    """`None` means every tool or server is allowed; a list allows exactly those names. MCP entries are server names."""
    allowed_tools: list[Name] | None = Field(default=None, max_length=MAX_LIST)
    allowed_mcp_servers: list[Name] | None = Field(default=None, max_length=MAX_LIST)


class RetentionRules(_Strict):
    """Days to keep AI content, 0 keeps it for ever. `legal_hold` stops every purge of this policy's content."""
    chat_days: Annotated[int, Field(ge=0, le=MAX_RETENTION_DAYS)] = 0
    run_days: Annotated[int, Field(ge=0, le=MAX_RETENTION_DAYS)] = 0
    trace_days: Annotated[int, Field(ge=0, le=MAX_RETENTION_DAYS)] = 0
    legal_hold: bool = False


class RouteConstraint(_Strict):
    """A constraint on one routing purpose (see app/ai/routing.PURPOSES). `allowed_models` None means any model the rest of the policy allows."""
    allowed_models: list[Name] | None = Field(default=None, max_length=MAX_LIST)
    local_only: bool = False


class PolicyBody(_Strict):
    classification: Literal["open", "internal", "confidential", "regulated"] = "internal"
    models: ModelRules = Field(default_factory=ModelRules)
    dlp: DlpRules = Field(default_factory=DlpRules)
    data: DataRules = Field(default_factory=DataRules)
    sql_writes: Literal["never", "ask", "auto_read"] = "ask"
    tools: ToolRules = Field(default_factory=ToolRules)
    retention: RetentionRules = Field(default_factory=RetentionRules)
    audit_level: Literal["metadata", "full_sealed", "none"] = "metadata"
    review: Literal["off", "queue"] = "off"
    allow_export: bool = True
    routing: dict[str, RouteConstraint] = Field(default_factory=dict)
    residency: Annotated[str, Field(max_length=500)] = ""

    @field_validator("routing")
    @classmethod
    def _purposes(cls, v: dict[str, RouteConstraint]) -> dict[str, RouteConstraint]:
        from app.ai.routing import PURPOSES  # local: routing imports the stores

        bad = sorted(set(v) - set(PURPOSES))
        if bad:
            raise ValueError(f"unknown routing purpose: {', '.join(bad)}")
        return v


def parse(body: dict[str, Any]) -> PolicyBody:
    """Validate a policy document. Raises pydantic.ValidationError."""
    return PolicyBody.model_validate(body)


def dump(body: PolicyBody) -> dict[str, Any]:
    """The canonical JSON form that is stored, hashed and diffed: every field present, defaults filled in."""
    return body.model_dump(mode="json")
