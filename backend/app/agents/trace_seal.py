# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""AI content in MLflow traces: sealed when a trace is written, opened for the owner when it is read, sealed in place for traces that already exist.

What is sealed: the inputs and outputs of every span, the attributes that are not on the clear list, and a small preview of the first request and the last
response (tag `lakehouse.ai.preview`, so a trace list can show the owner a preview without opening any span). A sealed payload is stored as `{"sealed": "<token>"}`
where the token holds the JSON of the original value. What stays in clear: span names and types, times, status, token usage, the model, tool kind and source,
the trace name and the tags (`user`, `user_id`, `scope`, agent name, run id, source). The subject is the person in the `user_id` tag (the `user` tag for a trace
written before it existed); traces without a user (MLflow evaluation traces) belong to the workspace.

Sealing never raises into a run: a payload that cannot be sealed is replaced by `{"dropped": true}` and the trace says so in its state tag. Nothing is ever
written in clear because a seal failed. When the workspace turned sealing off, payloads are written as they were (the administrator's choice).
"""
import json
import logging
import re
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterator

from app import aiprotect
from app.agents import protect
from app.aiprotect import authz, migrate
from app.brand import AI_SLUG
from app.stores import settings as settings_store

log = logging.getLogger(__name__)
SEALED_KEY = "sealed"
DROPPED_KEY = "dropped"
PREVIEW_TAG = "lakehouse.ai.preview"
STATE_TAG = "lakehouse.ai.content"  # `sealed.<data key version>` or `dropped`; absent on a trace that holds its content in clear
USER_ID_TAG = "user_id"
STATE_DROPPED = "dropped"
SEALED_ATTRIBUTES_KEY = "lakehouse.ai.sealed_attributes"
CLEAR_ATTRIBUTES = frozenset({"model", "source", "mlflow.chat.tokenUsage", "mlflow.trace.tokenUsage", "tool.kind", "tool.source"})
PREVIEW_CHARS = 300  # each of request and response; a tag value holds at most 4096 characters once sealed
PREVIEW_STORED_CHARS = 1000  # what MLflow keeps as request_preview and response_preview
METADATA_STORED_CHARS = 250  # MLflow's limit for the trace input/output metadata values
TRACE_INPUTS_KEY, TRACE_OUTPUTS_KEY = "mlflow.traceInputs", "mlflow.traceOutputs"
SPAN_INPUTS_KEY, SPAN_OUTPUTS_KEY = "mlflow.spanInputs", "mlflow.spanOutputs"
RESEAL_REASON = "seal or re-seal MLflow trace payloads"
PRIVATE_PREFIXES = ("agents/", f"{AI_SLUG}/")
EVAL_PREFIX = "evals/"
TABLE_FILE = "eval_results_table.json"
TABLE_FIELD = "table"
PAGE_TRACES = 100
LEGAL_TITLE_CHARS = 80
_INLINE_TOKEN = re.compile(r"ai1\.\d{1,9}\.[A-Za-z0-9_-]+")
_INLINE_VERSION = re.compile(r"ai1\.(\d{1,9})\.")
VACUUM_TIMEOUT_SECONDS = 5
KEY_MISSING_STATUS = 409  # `open` of a token whose subject has no key in this workspace's keyring
COUNT_MAX_TRACES = 50000  # a count stops here; the verifier then reports what it saw
SCAN_MAX_FILES = 20000
SCAN_SUFFIXES = (".json",)


# ---------------------------------------------------------------------------------------------------------------------------------- writing

def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str)


class TraceSealer:
    """Seals the payloads of one trace for its owner. One per trace written."""

    def __init__(self, owner_id: str) -> None:
        self.owner_id = owner_id
        self.subject = protect.subject_of(owner_id)
        self.dropped = False
        try:
            self.on = aiprotect.sealing_enabled()
        except Exception:  # noqa: BLE001 - fail closed: when the setting cannot be read, seal
            log.exception("could not read the sealing setting; sealing the trace")
            self.on = True

    def payload(self, value: Any, field: str) -> Any:
        """`{"sealed": token}` for an inputs, outputs or attributes value (clip it first). Empty values are left alone: there is nothing to protect."""
        if value is None or value == "" or value == {} or value == []:
            return value
        if not self.on:
            return value
        try:
            return {SEALED_KEY: protect.seal_json(value, subject=self.subject, label=f"mlflow_traces.{field}")}
        except Exception:  # noqa: BLE001 - tracing must never fail a run; the payload is dropped, never written in clear
            log.exception("could not seal the %s of a trace: dropped", field)
            self.dropped = True
            return {DROPPED_KEY: True}

    def attributes(self, attributes: dict[str, Any]) -> dict[str, Any]:
        """The clear metadata attributes as they are, everything else in one sealed attribute."""
        clear = {k: v for k, v in attributes.items() if k in CLEAR_ATTRIBUTES or v is None}
        rest = {k: v for k, v in attributes.items() if k not in clear}
        if rest:
            clear[SEALED_ATTRIBUTES_KEY] = self.payload(rest, "attributes")
        return clear

    def tags(self, inputs: Any, output: Any) -> dict[str, str]:
        """The tags a sealed trace carries on top of its own: whose it is, its state, and the sealed preview for the owner's list."""
        if not self.on:
            return {}
        tags = {USER_ID_TAG: self.owner_id, STATE_TAG: STATE_DROPPED if self.dropped else f"sealed.{aiprotect.current_version()}"}
        if not self.dropped:
            try:
                tags[PREVIEW_TAG] = protect.seal_json({"request": _text(inputs)[:PREVIEW_CHARS], "response": _text(output)[:PREVIEW_CHARS] if output is not None else None},
                                                      subject=self.subject, label=f"mlflow_traces.{PREVIEW_TAG}") or ""
            except Exception:  # noqa: BLE001 - a trace without a preview is still a trace
                log.exception("could not seal the preview of a trace")
        return {k: v for k, v in tags.items() if v}


# ---------------------------------------------------------------------------------------------------------------------------------- reading

def trace_subject(tags: dict[str, str]) -> str:
    """Whose subject a trace is sealed for: its `user_id` tag, else the `user` tag, else the workspace (evaluation traces)."""
    uid = tags.get(USER_ID_TAG)
    if uid:
        return protect.subject_of(uid)
    if tags.get("user"):
        return protect.subject_of(protect.owner_id_of(tags["user"]))
    return protect.WORKSPACE


def open_value(value: Any, rd: protect.Reader, field: str) -> Any:
    """`value` with every `{"sealed": token}` and every bare token inside it opened for the current caller; what is refused becomes None (`rd.refused`)."""
    label = f"mlflow_traces.{field}"
    if isinstance(value, dict):
        if set(value) == {SEALED_KEY} and aiprotect.is_sealed(value[SEALED_KEY]):
            text = rd.text(value[SEALED_KEY], label)
            return json.loads(text) if text is not None else None
        return {k: open_value(v, rd, field) for k, v in value.items()}
    if isinstance(value, list):
        return [open_value(v, rd, field) for v in value]
    if isinstance(value, str) and aiprotect.is_sealed(value):
        return rd.text(value, label)
    return value


def open_span(span: dict[str, Any], rd: protect.Reader) -> dict[str, Any]:
    """A span as `get_trace` shows it, with inputs, outputs and the sealed attributes opened for the current caller."""
    span["inputs"] = open_value(span["inputs"], rd, "inputs")
    span["outputs"] = open_value(span["outputs"], rd, "outputs")
    attrs = span["attributes"]
    if SEALED_ATTRIBUTES_KEY in attrs:
        extra = open_value(attrs.pop(SEALED_ATTRIBUTES_KEY), rd, "attributes")
        if isinstance(extra, dict):
            attrs.update(extra)
    return span


def open_preview(tags: dict[str, str], rd: protect.Reader) -> tuple[str | None, str | None] | None:
    """(request, response) previews opened for the current caller; None when the trace has no sealed preview (its own previews are plain or absent)."""
    token = tags.get(PREVIEW_TAG)
    if not token:
        return None
    text = rd.text(token, f"mlflow_traces.{PREVIEW_TAG}")
    if text is None:
        return None, None
    data = json.loads(text)
    return data.get("request"), data.get("response")


def public_tags(tags: dict[str, str]) -> dict[str, str]:
    """The tags a trace row shows: MLflow's own and the sealed preview and state are internal."""
    return {k: v for k, v in tags.items() if not k.startswith("mlflow.") and k not in (PREVIEW_TAG, STATE_TAG)}


def _open_inline(text: str | None, rd: protect.Reader, field: str) -> str | None:
    """A preview MLflow derived from a payload that holds bare tokens (evaluation traces): complete tokens are opened, a token cut by MLflow's truncation is dropped."""
    if not text or aiprotect.SEALED_PREFIX not in text:
        return text
    label = f"mlflow_traces.{field}"

    def one(m: re.Match[str]) -> str:
        try:
            return aiprotect.open(m.group(0), subject=rd.subject, label=label)
        except aiprotect.Locked:
            rd.refused = True
        except aiprotect.AiProtectError:  # erased, damaged or its key is missing here: a preview shows nothing rather than failing the list
            rd.refused = True
        return ""
    return _INLINE_TOKEN.sub(one, text)


def row_previews(tags: dict[str, str], request: str | None, response: str | None) -> tuple[str | None, str | None, bool]:
    """(request, response, content_locked) of a trace row for the current caller. A trace this module sealed shows its sealed preview opened for the owner and nothing
    for anyone else; MLflow's own preview of it (a cut token) is never shown."""
    rd = protect.Reader(trace_subject(tags), lenient=True)
    if STATE_TAG in tags:
        pv = open_preview(tags, rd)
        return (pv[0], pv[1], rd.refused) if pv else (None, None, rd.refused)
    return _open_inline(request, rd, "inputs"), _open_inline(response, rd, "outputs"), rd.refused


def open_cell(value: Any, rd: protect.Reader) -> Any:
    """A cell of an evaluation table: a bare token is opened (workspace subject), anything else is shown as stored."""
    return rd.text(value, f"mlflow_traces.{TABLE_FIELD}") if isinstance(value, str) and aiprotect.is_sealed(value) else value


# ---------------------------------------------------------------------------------------------------------------------------------- sealing what exists

def _walk_tokens(value: Any, fn: Callable[[str], str]) -> Any:
    if isinstance(value, dict):
        return {k: _walk_tokens(v, fn) for k, v in value.items()}
    if isinstance(value, list):
        return [_walk_tokens(v, fn) for v in value]
    if isinstance(value, str) and aiprotect.is_sealed(value):
        return fn(value)
    return value


def _has_token(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_has_token(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_token(v) for v in value)
    return isinstance(value, str) and aiprotect.is_sealed(value)


def _current(token: str, subject: str, label: str) -> str:
    """`token` under the current data key. Only under `authz.system`."""
    if aiprotect.token_version(token) == aiprotect.current_version():
        return token
    return aiprotect.seal(aiprotect.open(token, subject=subject, label=label), subject=subject, label=label)


def _resealed_payload(value: Any, subject: str, field: str) -> Any:
    """`value` in the current sealed form: plain content is sealed, tokens of an older data key are re-sealed. Only under `authz.system`."""
    label = f"mlflow_traces.{field}"
    if value is None or value == "" or value == {} or value == []:
        return value
    if isinstance(value, dict) and set(value) == {DROPPED_KEY}:
        return value
    if isinstance(value, dict) and set(value) == {SEALED_KEY} and aiprotect.is_sealed(value[SEALED_KEY]):
        return {SEALED_KEY: _current(value[SEALED_KEY], subject, label)}
    if _has_token(value):
        return _walk_tokens(value, lambda t: _current(t, subject, label))
    return {SEALED_KEY: aiprotect.seal(json.dumps(value, default=str), subject=subject, label=label)}


def _plain(value: Any, subject: str, field: str) -> Any:
    return open_value(value, protect.Reader(subject), field)


def _json_attr(attrs: dict[str, Any], key: str) -> Any:
    raw = attrs.get(key)
    return json.loads(raw) if isinstance(raw, str) else raw


def _span_in_current_form(span: Any, subject: str) -> tuple[Any, Any, Any]:
    """The span with sealed payloads (a new `Span`) and its plain inputs and outputs, for the trace's preview."""
    from mlflow.entities import Span
    d = span.to_dict()
    attrs = d["attributes"]
    plain: dict[str, Any] = {}
    for key, field in ((SPAN_INPUTS_KEY, "inputs"), (SPAN_OUTPUTS_KEY, "outputs")):
        if key in attrs:
            value = json.loads(attrs[key])
            plain[field] = _plain(value, subject, field)
            attrs[key] = json.dumps(_resealed_payload(value, subject, field))
    sealed_extra = _json_attr(attrs, SEALED_ATTRIBUTES_KEY)
    loose = {k: json.loads(v) for k, v in attrs.items() if not k.startswith("mlflow.") and k not in CLEAR_ATTRIBUTES and k != SEALED_ATTRIBUTES_KEY}
    for k in loose:
        del attrs[k]
    if loose:
        merged = {**(_plain(sealed_extra, subject, "attributes") or {}), **loose}
        attrs[SEALED_ATTRIBUTES_KEY] = json.dumps(_resealed_payload(merged, subject, "attributes"))
    elif sealed_extra is not None:
        attrs[SEALED_ATTRIBUTES_KEY] = json.dumps(_resealed_payload(sealed_extra, subject, "attributes"))
    return Span.from_dict(d), plain.get("inputs"), plain.get("outputs")


def _seal_assessments(client: Any, info: Any, subject: str) -> None:
    """Judge rationales and expected answers of evaluation traces are content too: they are sealed where they are."""
    from mlflow.entities import Expectation, Feedback
    for a in info.assessments or []:
        if a.feedback is not None and a.rationale:
            new = Feedback(name=a.name, value=a.feedback.value, rationale=_resealed_text(a.rationale, subject))
        elif a.expectation is not None and isinstance(a.expectation.value, str):
            new = Expectation(name=a.name, value=_resealed_text(a.expectation.value, subject))
        else:
            continue
        client._tracing_client.update_assessment(info.trace_id, a.assessment_id, new)  # noqa: SLF001 - MLflow has no public call that rewrites an assessment's text


def _resealed_text(text: str, subject: str) -> str:
    label = "mlflow_traces.assessments"
    if aiprotect.is_sealed(text):
        return _current(text, subject, label)
    return aiprotect.seal(text, subject=subject, label=label)


def _stored_preview(value: Any) -> str:
    return json.dumps(value)[:PREVIEW_STORED_CHARS]


def rewrite_trace(client: Any, trace_id: str) -> None:
    """Seals one trace in place: spans, the previews and metadata MLflow derived from them, assessments, and the stored copy of the trace data. Run under
    `authz.system`; a trace already sealed under the current key is rewritten to the same content (idempotent)."""
    from mlflow.entities.trace_data import TraceData
    tracing_client = client._tracing_client  # noqa: SLF001 - the public client has no call that updates a finished trace
    trace = client.get_trace(trace_id)
    info = trace.info
    tags = dict(info.tags or {})
    owner = tags.get(USER_ID_TAG) or (protect.owner_id_of(tags["user"]) if tags.get("user") else None)
    subject = protect.subject_of(owner) if owner else protect.WORKSPACE
    spans, root_in, root_out, root_sealed_in, root_sealed_out = [], None, None, None, None
    for s in trace.data.spans:
        new, plain_in, plain_out = _span_in_current_form(s, subject)
        spans.append(new)
        if s.parent_id is None:
            root_in, root_out = plain_in, plain_out
            root_sealed_in, root_sealed_out = _json_attr(new.to_dict()["attributes"], SPAN_INPUTS_KEY), _json_attr(new.to_dict()["attributes"], SPAN_OUTPUTS_KEY)
    tracing_client.log_spans(info.experiment_id, spans)
    info.request_preview = _stored_preview(root_sealed_in) if root_sealed_in is not None else info.request_preview
    info.response_preview = _stored_preview(root_sealed_out) if root_sealed_out is not None else info.response_preview
    metadata = info.trace_metadata
    for key, sealed in ((TRACE_INPUTS_KEY, root_sealed_in), (TRACE_OUTPUTS_KEY, root_sealed_out)):
        if sealed is not None:
            metadata[key] = json.dumps(sealed)[:METADATA_STORED_CHARS]
    info.tags[STATE_TAG] = f"sealed.{aiprotect.current_version()}"
    if owner:
        info.tags[USER_ID_TAG] = owner
    if root_in is not None or root_out is not None:
        info.tags[PREVIEW_TAG] = protect.seal_json({"request": _text(root_in)[:PREVIEW_CHARS] if root_in is not None else None,
                                                    "response": _text(root_out)[:PREVIEW_CHARS] if root_out is not None else None},
                                                   subject=subject, label=f"mlflow_traces.{PREVIEW_TAG}") or ""
    tracing_client.start_trace(info)
    tracing_client._upload_trace_data(info, TraceData(spans=spans))  # noqa: SLF001 - overwrites the stored copy that held the plain payloads
    _seal_assessments(client, info, subject)


def _table_in_current_form(raw: Any, subject: str) -> Any:
    """A JSON table (pandas split, columnar or records) with every text cell sealed or re-sealed; the shape is kept."""
    def cell(v: Any) -> Any:
        if isinstance(v, str) and v:
            return _resealed_text_for(v, subject)
        return v
    if isinstance(raw, dict) and isinstance(raw.get("data"), list) and isinstance(raw.get("columns"), list):
        return {**raw, "data": [[cell(v) for v in row] for row in raw["data"]]}
    if isinstance(raw, dict) and raw and all(isinstance(v, list) for v in raw.values()):
        return {k: [cell(v) for v in col] for k, col in raw.items()}
    if isinstance(raw, list):
        return [{k: cell(v) for k, v in row.items()} if isinstance(row, dict) else row for row in raw]
    return raw


def _resealed_text_for(text: str, subject: str) -> str:
    label = f"mlflow_traces.{TABLE_FIELD}"
    if aiprotect.is_sealed(text):
        return _current(text, subject, label)
    return aiprotect.seal(text, subject=subject, label=label)


def rewrite_table(client: Any, run_id: str) -> None:
    """Seals the cells of a run's evaluation results table in place (workspace subject) and marks the run."""
    state = f"sealed.{aiprotect.current_version()}"
    with tempfile.TemporaryDirectory(prefix="eval-table-") as tmp:
        local = Path(client.download_artifacts(run_id, TABLE_FILE, tmp))
        sealed = _table_in_current_form(json.loads(local.read_text(encoding="utf-8")), protect.WORKSPACE)
        out = Path(tmp) / "out" / TABLE_FILE
        out.parent.mkdir()
        out.write_text(json.dumps(sealed), encoding="utf-8")
        client.log_artifact(run_id, str(out))
    client.set_tag(run_id, STATE_TAG, state)


# ---------------------------------------------------------------------------------------------------------------------------------- the target

def _in_scope(name: str) -> bool:
    return name.startswith((*PRIVATE_PREFIXES, EVAL_PREFIX))


def _experiments(client: Any) -> list[Any]:
    from mlflow.entities import ViewType
    found, token = [], None
    while True:
        page = client.search_experiments(view_type=ViewType.ALL, max_results=PAGE_TRACES, page_token=token)
        found += [e for e in page if _in_scope(e.name)]
        token = page.token
        if not token:
            return sorted(found, key=lambda e: int(e.experiment_id))


def _trace_pages(client: Any, experiment_id: str, token: str | None, size: int) -> Any:
    return client.search_traces(locations=[experiment_id], max_results=size, order_by=["timestamp_ms ASC"], page_token=token, include_spans=False)


def _needs_work(tags: dict[str, str]) -> bool:
    state = tags.get(STATE_TAG)
    if state == STATE_DROPPED:
        return False
    return state != f"sealed.{aiprotect.current_version()}"


def _table_runs(client: Any, experiment_id: str, token: str | None, size: int) -> Any:
    return client.search_runs([experiment_id], max_results=size, order_by=["attributes.start_time ASC"], page_token=token)


def _has_table(client: Any, run_id: str) -> bool:
    return any(f.path == TABLE_FILE for f in client.list_artifacts(run_id))


def _store_exists() -> bool:
    """No tracking database means no traces: nothing to count or seal, and no reason to start the tracking server just to find that out."""
    from app.ml import ML_DIR
    return (ML_DIR / "mlflow.db").exists()


def _undecryptable(error: aiprotect.AiProtectError) -> bool:
    """Content sealed for a subject this workspace holds no key for (status 409), erased, or damaged cannot be sealed again by anyone: it is left as it is."""
    return isinstance(error, (aiprotect.Erased, aiprotect.Corrupt)) or (isinstance(error, aiprotect.KeyringError) and error.status == KEY_MISSING_STATUS)


def _rewrite_or_skip(rewrite: Callable[[Any, str], None], client: Any, object_id: str) -> None:
    try:
        rewrite(client, object_id)
    except aiprotect.AiProtectError as e:
        if not _undecryptable(e):
            raise  # a key provider that is down is a failure of the job, not of one trace
        log.warning("%s cannot be opened by this workspace (%s): left as it is", object_id, e.code)


def _states(client: Any) -> Iterator[str | None]:
    """The `lakehouse.ai.content` state of every trace and every evaluation results table (None: held in clear), as far as COUNT_MAX_TRACES lets one look."""
    seen = 0
    for e in _experiments(client):
        token = None
        while seen < COUNT_MAX_TRACES:
            page = _trace_pages(client, e.experiment_id, token, PAGE_TRACES)
            for t in page:
                yield (t.info.tags or {}).get(STATE_TAG) or _inline_state(t.info)
            seen += len(page)
            token = page.token
            if not token:
                break
        if e.name.startswith(EVAL_PREFIX):
            token = None
            while True:
                page = _table_runs(client, e.experiment_id, token, PAGE_TRACES)
                for r in page:
                    if _has_table(client, r.info.run_id):
                        yield r.data.tags.get(STATE_TAG)
                token = page.token
                if not token:
                    break


def _is_sealed_state(state: str | None) -> bool:
    return state == STATE_DROPPED or (state or "").startswith("sealed.")


def count() -> tuple[int, int]:
    """(sealed, plaintext) traces and evaluation tables, as far as COUNT_MAX_TRACES lets one count look."""
    from app.ml import tracking
    if not _store_exists():
        return 0, 0
    sealed = plain = 0
    for state in _states(tracking.client()):
        if _is_sealed_state(state):
            sealed += 1
        else:
            plain += 1
    return sealed, plain


def version_counts() -> dict[int, int]:
    """Traces and evaluation tables per data key version they were sealed under (a dropped trace holds no sealed content and counts for none)."""
    from app.ml import tracking
    if not _store_exists():
        return {}
    out: dict[int, int] = {}
    for state in _states(tracking.client()):
        if (state or "").startswith("sealed."):
            version = int(state.removeprefix("sealed."))
            out[version] = out.get(version, 0) + 1
    return out


def _inline_state(info: Any) -> str | None:
    """`sealed.<version>` for a trace that carries no state tag but whose inputs hold a bare token: evaluation traces, written by the MLflow worker, which holds no
    keys and receives every text cell already sealed. None for a trace that holds its content in clear."""
    m = _INLINE_VERSION.search(info.request_preview or "") or _INLINE_VERSION.search((info.trace_metadata or {}).get(TRACE_INPUTS_KEY) or "")
    return f"sealed.{m.group(1)}" if m else None


def reseal_batch(limit: int, cursor: str | None) -> tuple[int, str | None]:
    """Seals or re-seals up to `limit` traces (then evaluation tables) through the tracking client. The cursor is `[phase, experiment id, MLflow page token]` as
    JSON (phase `t` traces, `r` run tables); None starts over; the returned cursor is None when everything was visited. A trace already under the current data
    key is looked at and left alone, so a restarted or repeated migration changes nothing."""
    from mlflow.exceptions import MlflowException

    from app.ml import tracking
    if not _store_exists():
        return 0, None
    client = tracking.client()
    experiments = _experiments(client)
    items = [("t", e) for e in experiments] + [("r", e) for e in experiments if e.name.startswith(EVAL_PREFIX)]
    order = {"t": 0, "r": 1}
    pos, token = 0, None
    if cursor is not None:
        phase, exp_id, token = json.loads(cursor)
        want = (order[phase], int(exp_id))
        pos = next((i for i, (ph, e) in enumerate(items) if (order[ph], int(e.experiment_id)) >= want), len(items))
        if pos < len(items) and (order[items[pos][0]], int(items[pos][1].experiment_id)) != want:
            token = None  # the experiment the cursor named is gone: carry on with the next one from its start
    processed = 0
    with authz.system(RESEAL_REASON):
        while pos < len(items) and processed < limit:
            phase, e = items[pos]
            try:
                if phase == "t":
                    page = _trace_pages(client, e.experiment_id, token, limit - processed)
                    for t in page:
                        if _needs_work(dict(t.info.tags or {})):
                            _rewrite_or_skip(rewrite_trace, client, t.info.trace_id)
                else:
                    page = _table_runs(client, e.experiment_id, token, limit - processed)
                    for r in page:
                        if _has_table(client, r.info.run_id) and (r.data.tags.get(STATE_TAG) or "") != f"sealed.{aiprotect.current_version()}":
                            _rewrite_or_skip(rewrite_table, client, r.info.run_id)
            except MlflowException:
                log.warning("experiment %s could not be read while sealing traces: skipped", e.experiment_id, exc_info=True)
                pos, token = pos + 1, None
                continue
            processed += len(page)
            token = page.token or None
            if token is None:
                pos += 1
    if pos >= len(items):
        _compact_store()
        return processed, None
    return processed, json.dumps([items[pos][0], items[pos][1].experiment_id, token])


def _compact_store() -> None:
    """Old payloads can linger in free pages of the tracking database after rows were rewritten; a final VACUUM drops them. Best effort: a busy database is left."""
    import sqlite3
    from app.ml import ML_DIR
    path = ML_DIR / "mlflow.db"
    if not path.exists():
        return
    try:
        conn = sqlite3.connect(path, timeout=VACUUM_TIMEOUT_SECONDS)
        try:
            conn.execute("pragma wal_checkpoint(truncate)")
            conn.execute("vacuum")
        finally:
            conn.close()
    except sqlite3.Error:
        log.warning("could not compact the MLflow database after sealing: it was busy", exc_info=True)


def _scan_files() -> Iterator[Path]:
    from app.ml import ML_DIR
    for p in sorted(ML_DIR.glob("mlflow.db*")):
        if p.is_file():
            yield p
    artifacts = ML_DIR / "artifacts"
    n = 0
    if artifacts.is_dir():
        for p in artifacts.rglob("*"):
            if p.is_file() and p.suffix in SCAN_SUFFIXES:
                n += 1
                if n > SCAN_MAX_FILES:
                    return
                yield p


def _file_has(path: Path, needle: bytes) -> bool:
    """Bounded read: chunks of SCAN_CHUNK_BYTES overlapping by the marker length, at most SCAN_MAX_FILE_BYTES of one file."""
    keep = len(needle) - 1
    tail = b""
    read = 0
    with path.open("rb") as f:
        while read < migrate.SCAN_MAX_FILE_BYTES:
            chunk = f.read(migrate.SCAN_CHUNK_BYTES)
            if not chunk:
                return False
            read += len(chunk)
            if needle in tail + chunk:
                return True
            tail = chunk[-keep:] if keep else b""
    return False


def plaintext_scan(marker: str) -> list[str]:
    """Files of the MLflow store (tracking database with its journal, trace and table JSON in the artifact store) that still hold `marker` in clear."""
    from app.ml import ML_DIR
    needle = marker.encode()
    return [str(p.relative_to(ML_DIR)) for p in _scan_files() if _file_has(p, needle)]


aiprotect.register_target(aiprotect.Target(name="mlflow_traces", label="MLflow traces and evaluation tables", count=count, reseal_batch=reseal_batch, plaintext_scan=plaintext_scan,
                                           version_counts=version_counts))


# ---------------------------------------------------------------------------------------------------------------------------------- legal access

def _username_of(owner_id: str) -> str | None:
    try:
        name = settings_store.get_principal(owner_id)["username"]
    except settings_store.StoreError:
        return None
    return name if re.fullmatch(r"[\w.@+-]+", name) else None


def owner_traces(client: Any, owner_id: str, limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    """One page of a person's traces in agent and Vyx experiments, newest first, for legal access (inside `authz.break_glass`): id and a title taken from the opened preview."""
    username = _username_of(owner_id)
    ids = [e.experiment_id for e in _experiments(client) if e.name.startswith(PRIVATE_PREFIXES) and e.lifecycle_stage == "active"]
    if username is None or not ids:
        return [], None
    page = client.search_traces(locations=ids, filter_string=f"tag.user = '{username}'", max_results=limit, order_by=["timestamp_ms DESC"], page_token=cursor, include_spans=False)
    items = []
    for t in page:
        tags = dict(t.info.tags or {})
        request, _, _ = row_previews(tags, t.info.request_preview, t.info.response_preview)
        items.append({"id": t.info.trace_id, "name": tags.get("mlflow.traceName"), "request_time": t.info.request_time, "title": (request or tags.get("mlflow.traceName") or "")[:LEGAL_TITLE_CHARS]})
    return items, page.token or None


def is_owned_by(tags: dict[str, str], owner_id: str) -> bool:
    username = _username_of(owner_id)
    return tags.get(USER_ID_TAG) == owner_id or (USER_ID_TAG not in tags and username is not None and tags.get("user") == username)
