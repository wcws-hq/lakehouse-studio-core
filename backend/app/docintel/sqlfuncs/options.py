# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The options JSON of a call.

`ai_extract(path, 'invoice', '{"engine": "rules", "parse": {"strategy": "fast"}, "concurrency": 4}')`: the keys of the operation's own options model (`ExtractOptions`,
`ClassifyOptions`, `ParseOptions`) sit next to the keys that only concern the SQL call, which are read here. A misspelled key is an error of the statement, never ignored.

    project          project id or name to keep documents and runs in (default: the project of the schema, taxonomy or policy, else the caller's private SQL project)
    concurrency      documents processed at the same time by this call, at most the workspace setting
    timeout_seconds  time limit of one document (default and maximum: the workspace setting)
    retries          extra attempts after a transient failure, 0 to 5 (default 2)
    input            auto (default): a volume path, a document id or text is recognised; text: the argument is plain text; path: the argument is a volume path
    filename         file name for a BLOB argument whose type cannot be told from its content
    parse            ParseOptions of the parse step (extract and classify)
"""
import json
from dataclasses import dataclass, field
from typing import Any

from app.docintel.sqlfuncs import dbx as databricks
from app.engines.statement import FunctionError

CALL_KEYS = ("project", "concurrency", "timeout_seconds", "retries", "input", "filename")
INPUTS = ("auto", "text", "path")
MAX_RETRIES = 5


@dataclass(frozen=True)
class CallOptions:
    project: str | None = None
    concurrency: int | None = None
    timeout_seconds: float | None = None
    retries: int | None = None
    input: str = "auto"
    filename: str | None = None
    parse: dict[str, Any] | None = None
    service: dict[str, Any] = field(default_factory=dict)  # the keys of the operation's options model
    dbx: databricks.Dbx = databricks.Dbx()  # the Databricks option keys of ai_extract and ai_classify


def _number(name: str, value: Any, low: float, high: float, integer: bool) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (integer and int(value) != value):
        raise FunctionError(f"The option '{name}' must be {'a whole number' if integer else 'a number'}")
    if not low <= value <= high:
        raise FunctionError(f"The option '{name}' must be between {low:g} and {high:g}")
    return int(value) if integer else float(value)


def parse(text: str | None, *, takes_parse: bool, takes_input: bool, service_keys: bool, dbx_kind: str | None = None) -> CallOptions:
    """The options of one call. `takes_parse`: the function runs a parse step whose options may be given under `parse`. `takes_input`: its first argument is a document
    (`input`, `filename` apply). `service_keys`: keys that are not call keys belong to the operation's options model (parse, extract, classify); without it they are errors.
    `dbx_kind` ("extract" or "classify"): the Databricks option keys (`version`, `instructions`, ...) are read first (dbx.py)."""
    if text is None or not str(text).strip():
        return CallOptions()
    try:
        raw = json.loads(text)
    except ValueError as e:
        raise FunctionError(f"The options are not valid JSON: {e}") from e
    if not isinstance(raw, dict):
        raise FunctionError("The options must be a JSON object such as '{\"engine\": \"rules\"}'")
    rest = dict(raw)
    dbx = databricks.pop(dbx_kind, rest) if dbx_kind else databricks.Dbx()
    if dbx.rationales:
        rest.setdefault("rationale", True)
    if dbx.precision:
        rest.setdefault("second_pass", "always")
    out: dict[str, Any] = {}
    for key in CALL_KEYS:
        if key in rest:
            out[key] = rest.pop(key)
    parse_opts = rest.pop("parse", None) if takes_parse else None
    if takes_parse and parse_opts is not None and not isinstance(parse_opts, dict):
        raise FunctionError("The option 'parse' must be a JSON object of parse options")
    if not takes_input:
        bad = [k for k in ("input", "filename") if k in out]
        if bad:
            raise FunctionError(f"The option '{bad[0]}' does not apply to this function")
    if rest and not service_keys:
        raise FunctionError(f"Unknown option '{next(iter(rest))}'. This function takes: {', '.join(k for k in CALL_KEYS if takes_input or k not in ('input', 'filename'))}")
    project = out.get("project")
    if project is not None and (not isinstance(project, str) or not project.strip()):
        raise FunctionError("The option 'project' must be the id or name of a project")
    filename = out.get("filename")
    if filename is not None and (not isinstance(filename, str) or not filename.strip()):
        raise FunctionError("The option 'filename' must be a file name")
    mode = out.get("input", "auto")
    if mode not in INPUTS:
        raise FunctionError(f"The option 'input' must be one of {', '.join(INPUTS)}")
    return CallOptions(
        project=project.strip() if project else None,
        concurrency=_number("concurrency", out["concurrency"], 1, 64, True) if "concurrency" in out else None,  # type: ignore[arg-type]
        timeout_seconds=_number("timeout_seconds", out["timeout_seconds"], 1, 3600, False) if "timeout_seconds" in out else None,
        retries=_number("retries", out["retries"], 0, MAX_RETRIES, True) if "retries" in out else None,  # type: ignore[arg-type]
        input=mode, filename=filename.strip() if filename else None, parse=parse_opts, service=rest, dbx=dbx)
