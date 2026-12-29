# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The batch run behind the SQL functions: one `Executor.run(function, columns)` per vector of rows the engine hands over (DuckDB: up to 2048 rows; the dbt
plugin and the callback endpoint send the same vectors).

Per run: prepare once (options, the caller's project, the schema / taxonomy / policy, permissions, the daily limit), deduplicate identical rows, run the distinct ones on the
Document Intelligence loop with bounded concurrency, a time limit and a retry policy for transient failures per row, and render one JSON text per row. A failing document is a
row whose result is `{"error": ...}`; only a problem that would fail every row the same way (an invalid schema, a missing permission) fails the statement, with its own message.

Results are cached by the service, by the content of the file and the exact configuration (`parse_hash`, schema content hash, options, model, prompt version), so repeated
and overlapping queries do not pay twice. Every call runs as the caller and goes through the same permission checks, external-model gate and daily limits as the REST API.
"""
import asyncio
import concurrent.futures
import contextvars
import json
import random
import threading
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.docintel import access, config, configs, runtime, service
from app.docintel.errors import DocIntelError
from app.docintel.models import (ClassifyOptions, ConfigKind, ConfigRef, ExtractOptions, Facts, ParseOptions, ProjectIn, ProjectSettings)
from app.docintel.sqlfuncs import catalog, compact, dbx, errors, images, textai
from app.docintel.sqlfuncs import options as opt
from app.docintel.sqlfuncs import sources
from app.engines.statement import FunctionError, Statement, StatementCancelled

_CONFIG_KIND: dict[str, ConfigKind] = {"extract": "schema", "classify": "taxonomy", "decide": "policy"}
_OPTION_MODEL: dict[str, Any] = {"parse": ParseOptions, "parse_text": ParseOptions, "extract": ExtractOptions, "classify": ClassifyOptions}
_COMPACT = {"schema": compact.schema, "taxonomy": compact.taxonomy}
_BACKOFF = 0.5
_UNWIND_SECONDS = 15.0  # how long a cancelled run may take to let go of its model calls
_RETRIEVAL_KINDS = frozenset({"search", "enrich", "vector_search"})  # the functions of retrieval.py (AI Search indexes: ai_search, ai_enrich, vector_search)
_TEXT_KINDS = frozenset({"generate", "query", "text", "similarity"}) | _RETRIEVAL_KINDS  # the functions that call a chat or embedding model with `Call`s of their own: textai.py and retrieval.py


@dataclass(frozen=True)
class Limits:
    concurrency: int
    timeout: float
    max_calls: int  # 0: unlimited


def limits() -> Limits:
    return Limits(int(config.setting("sql_concurrency")), float(config.setting("sql_row_timeout_seconds")), int(config.setting("sql_max_calls")))


@dataclass
class Plan:
    """What every row that shares one options text and one configuration text has in common, prepared once per statement."""
    kind: str
    opts: opt.CallOptions
    project_id: str | None
    config: Any  # a ConfigRef, a normalized inline body (dict), or None
    service_opts: Any  # the operation's options model, or None to use the project's defaults
    parse_opts: ParseOptions | None
    concurrency: int
    timeout: float
    retries: int


@dataclass
class Outcome:
    value: Any = None
    error: dict[str, Any] | None = None


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _validation_message(name: str, e: ValidationError) -> str:
    first = e.errors()[0]
    where = ".".join(str(x) for x in first["loc"])
    return f"Invalid options for {name}: {where + ': ' if where else ''}{first['msg']}"


# ---------------------------------------------------------------------------- the caller's project

def _private_project() -> str:
    """The id of the caller's own project for documents that SQL reads from volumes or receives as bytes, created on first use. Only its owner (and administrators) can see
    it: the documents were readable by the caller, which says nothing about anyone else."""
    from app.governance import context as governance
    from app.stores import ml as ml_store

    me = access.principal()
    if not me.get("id") or me.get("anonymous"):
        raise FunctionError("Sign in to run document functions")
    name = f"sql-{me['username']}"[:80]
    for _ in range(2):
        try:
            return service.find_project(name).id
        except DocIntelError as e:
            if e.code == "forbidden":
                raise FunctionError(f"A project named '{name}' exists and you cannot run in it. Pass the project in the options, for example '{{\"project\": \"<name>\"}}'") from e
            if e.code != "not_found":
                raise
        with governance.as_workspace_owner():
            try:
                rec = service.create_project(ProjectIn(name=name, description=f"Documents that SQL functions read for {me['username']}. Created automatically; only {me['username']} and administrators see it.",
                                                       settings=ProjectSettings(write_results=False)))
            except DocIntelError as e:
                if e.code == "conflict":
                    continue
                raise
        ml_store.replace_acl(access.PROJECT, rec.id, [{"principal_kind": "user", "principal_id": me["id"], "level": "CAN_MANAGE"}])
        return rec.id
    raise FunctionError(f"Could not create the project '{name}'")


def _lookup_config(kind: ConfigKind, text: str, project: str | None, databricks: dbx.Dbx) -> tuple[Any, str | None]:
    """(what the service takes as a configuration, the project that owns it or None) for a JSON body (full, or the compact Databricks form), an id, `id@version` or a name.
    The Databricks options `instructions` and `multilabel` change a body given as text; a stored configuration carries its own, so asking for them there is an error."""
    body = text.strip()
    if body.startswith(("{", "[")):
        try:
            parsed = json.loads(body)
        except ValueError as e:
            raise FunctionError(f"The {kind} is not valid JSON: {e}") from e
        if kind not in _COMPACT and not isinstance(parsed, dict):
            raise FunctionError(f"The {kind} must be a JSON object")
        try:
            if kind in _COMPACT:
                parsed = _COMPACT[kind](parsed)
            if databricks.instructions is not None:
                parsed = {**parsed, "instructions": databricks.instructions}
            if databricks.multilabel:
                parsed = {**parsed, "multi_label": True}
            return service.validate_config_body(kind, parsed), None
        except compact.CompactError as e:
            raise FunctionError(f"Invalid {kind}: {e}") from e
        except DocIntelError as e:
            raise FunctionError(f"Invalid {kind}: {e.message}") from e
    if databricks.instructions is not None or databricks.multilabel:
        raise FunctionError(f"The options 'instructions' and 'multilabel' change a {kind} given as JSON text or as a list of {'field' if kind == 'schema' else 'label'}s; "
                            f"a stored {kind} carries its own. Edit the stored {kind}, or pass it as text")
    try:
        ref, version = configs.parse_ref(body)
        try:
            rec = service.get_config(ref, kind)
        except DocIntelError as e:
            if e.code != "not_found":
                raise
            found, _ = service.list_configs(kind, project_id=project, q=ref, limit=50)
            same = [c for c in found if c.name.lower() == ref.lower()]
            if not same:
                raise FunctionError(f"No {kind} named '{ref}'. Give its id, its exact name, or the {kind} as JSON text") from e
            if len(same) > 1:
                raise FunctionError(f"Several {kind}s are named '{ref}' ({', '.join(c.id for c in same)}). Use the id of the one you mean") from e
            rec = same[0]
        access.require_level(access.CONFIG_ACL[kind], rec.id, "CAN_USE")
    except DocIntelError as e:
        raise FunctionError(e.message) from e
    return ConfigRef(id=rec.id, version=version), rec.project_id


# ---------------------------------------------------------------------------- facts for decisions

def _kind_of(piece: dict[str, Any]) -> str:
    """What a JSON object is: an extraction result, a classification result, or plain facts."""
    version = str(piece.get("schema_version") or "")
    fields = piece.get("fields")
    if version.startswith("docintel.extraction") or (isinstance(fields, dict) and bool(fields) and all(isinstance(v, dict) and "name" in v and ("status" in v or "confidence" in v) for v in fields.values())):
        return "extraction"
    if version.startswith("docintel.classification") or (isinstance(piece.get("labels"), list) and "scores" in piece):
        return "classification"
    return "facts"


def _facts_from(result: dict[str, Any]) -> Facts:
    """The facts of an extraction result, a classification result, an object holding either (`{"extraction": ..., "classification": ...}`), or facts given directly
    (`{"label": ..., "fields": {...}}`; given facts override what the results say). The same builder the pipeline uses, so a policy sees the same variables."""
    from app.docintel.decide import facts as decide_facts
    from app.docintel.models import ClassificationResult, ExtractionResult

    pieces = [p for p in (result.get("extraction"), result.get("classification"), result.get("facts")) if isinstance(p, dict)] \
        if any(k in result for k in ("extraction", "classification", "facts")) else [result]
    extraction = classification = None
    given: dict[str, Any] = {}
    for piece in pieces:
        kind = _kind_of(piece)
        if kind == "extraction":
            extraction = ExtractionResult.model_validate(piece)
        elif kind == "classification":
            classification = ClassificationResult.model_validate(piece)
        else:
            given.update(piece)
    document_id = next((x for x in (extraction and extraction.document_id, classification and classification.document_id, given.get("document_id")) if x), None)
    built = decide_facts.build(None, {"id": document_id, "filename": given.get("filename") or "", "pages": given.get("pages") or 0, "language": given.get("language")},
                               classification, extraction, None)
    return Facts.model_validate({**built.model_dump(), **{k: v for k, v in given.items() if k in Facts.model_fields}})


# ---------------------------------------------------------------------------- the executor

class Executor:
    """The batch runs of one statement (one DuckDB connection) or one callback request. Created inside the caller's context: every run executes in a copy of it."""

    def __init__(self, st: Statement) -> None:
        self.st = st
        self._ctx = contextvars.copy_context()
        self._lock = threading.Lock()
        self._plans: dict[tuple, Plan] = {}
        self._calls = 0  # distinct computations started by this statement, against the workspace's per-statement limit
        self._stopped: dict[str, Any] | None = None  # an error that makes every later row pointless (a daily limit, the external-model gate)
        self._unavailable = 0  # consecutive `model_unavailable` rows
        self._lim: Limits | None = None
        self._checked: set[tuple[str | None, str]] = set()  # (endpoint, kind) the text functions already found usable in this statement
        self._text_gate: asyncio.Semaphore | None = None  # bounds the model calls of the whole statement, whatever the number of vectors
        self.image_budget = images.Budget()  # the image bytes ai_query may still read for this statement (images.py)

    def run(self, function: str, columns: list[list[Any]]) -> list[str | None]:
        """One JSON text (or markdown text, or generated text) per row; None for a NULL input. Raises FunctionError for a problem of the statement and
        StatementCancelled when the statement was cancelled."""
        return self._ctx.copy().run(self._run, function, columns)

    def limits(self) -> Limits:
        if self._lim is None:
            self._lim = limits()
        return self._lim

    # -- preparation

    def _plan(self, fn: catalog.Function, options_text: str | None, config_text: str | None) -> Plan:
        key = (fn.kind, options_text, config_text)
        plan = self._plans.get(key)
        if plan is not None:
            return plan
        document = fn.kind != "decide"
        parsed = opt.parse(options_text, takes_parse=fn.kind in ("extract", "classify"), takes_input=document, service_keys=fn.kind in _OPTION_MODEL,
                           dbx_kind=fn.kind if fn.kind in ("extract", "classify") else None)
        model = _OPTION_MODEL.get(fn.kind)
        service_opts = None
        if model is not None and parsed.service:
            try:
                service_opts = model.model_validate(parsed.service)
            except ValidationError as e:
                raise FunctionError(_validation_message(fn.name, e)) from e
        parse_opts = None
        if fn.kind in ("parse", "parse_text"):
            parse_opts = service_opts
        elif parsed.parse is not None:
            try:
                parse_opts = ParseOptions.model_validate(parsed.parse)
            except ValidationError as e:
                raise FunctionError(_validation_message(f"{fn.name} (parse)", e)) from e
        try:
            access.require_perm("docintel.read" if fn.kind == "decide" else "docintel.run")
            cfg, cfg_project = None, None
            if config_text is not None and fn.kind in _CONFIG_KIND:
                scope = parsed.project and service.find_project(parsed.project).id
                cfg, cfg_project = _lookup_config(_CONFIG_KIND[fn.kind], config_text, scope, parsed.dbx)
            project_id: str | None
            if parsed.project:
                project_id = service.find_project(parsed.project).id
            elif cfg_project:
                project_id = cfg_project
            else:
                project_id = _private_project() if document else None
            if project_id and (document or parsed.project):
                access.require_level(access.PROJECT, project_id, "CAN_RUN")
        except DocIntelError as e:
            raise FunctionError(e.message) from e
        lim = limits()
        plan = Plan(fn.kind, parsed, project_id, cfg, service_opts, parse_opts, min(parsed.concurrency or lim.concurrency, lim.concurrency),
                    min(parsed.timeout_seconds or lim.timeout, lim.timeout), 2 if parsed.retries is None else parsed.retries)
        self._plans[key] = plan
        return plan

    def precheck(self, fn: catalog.Function, plans: list[Plan] | None = None) -> None:
        """The daily token limit refuses the whole statement up front when it is already used up (a model is going to be called for every row)."""
        if not fn.uses_model:
            return
        if plans and all(p.service_opts is not None and getattr(p.service_opts, "engine", None) in ("rules", "local") for p in plans):
            return  # no chat model is called
        from app.ops import quotas

        try:
            quotas.check_docintel_tokens()
        except Exception as e:  # noqa: BLE001 - QuotaExceeded carries the plain message
            raise FunctionError(str(e)) from e

    # -- the run

    def _run(self, function: str, columns: list[list[Any]]) -> list[str | None]:
        fn = catalog.BY_NAME[function]
        n = len(columns[0])
        meter = self.st.meter
        if self.st.token.cancelled:
            raise self.st.token.failure()
        if fn.kind in _RETRIEVAL_KINDS:
            from app.docintel.sqlfuncs import retrieval  # local: it reads the AI Search indexes, which pull in LanceDB

            return retrieval.run(self, fn, columns)
        if fn.kind in _TEXT_KINDS:
            return textai.run(self, fn, columns)
        rows: list[tuple[Plan, Any] | None] = [None] * n
        row_errors: dict[int, dict[str, Any]] = {}
        used: list[Plan] = []
        for i in range(n):
            value, second, third = columns[0][i], columns[1][i] if len(columns) > 1 else None, columns[2][i] if len(columns) > 2 else None
            options_text, config_text = (third, second) if fn.kind in _CONFIG_KIND else (second, None)
            if value is None or (fn.kind in _CONFIG_KIND and config_text is None):
                continue
            plan = self._plan(fn, options_text, config_text)
            if all(p is not plan for p in used):
                used.append(plan)
            if fn.kind == "decide":
                rows[i] = (plan, value)
                continue
            try:
                src = sources.classify(value, plan.opts.input, plan.opts.filename)
            except ValueError as e:
                row_errors[i] = errors.make("invalid_input", str(e))
                continue
            rows[i] = (plan, src)
        self.precheck(fn, used)
        distinct: dict[tuple, tuple[Plan, Any]] = {}
        keys: list[tuple | None] = [None] * n
        for i, row in enumerate(rows):
            if row is None:
                continue
            plan, subject = row
            key = (id(plan), subject.key() if isinstance(subject, sources.Source) else subject)
            keys[i] = key
            distinct.setdefault(key, (plan, subject))
        outcomes = self._drive(self._run_all(fn, list(distinct.items()))) if distinct else {}
        out: list[str | None] = []
        failed = 0
        for i in range(n):
            if i in row_errors:
                out.append(_dump(self._failed(fn, row_errors[i])))
                failed += 1
                meter.error(row_errors[i]["message"])
                continue
            key = keys[i]
            if key is None:
                out.append(None)
                continue
            o = outcomes[key]
            if o.error is not None:
                failed += 1
                meter.error(o.error["message"])
                out.append(None if fn.returns == "VARCHAR" else _dump(self._failed(fn, o.error)))
            elif fn.kind == "parse_text":
                out.append(o.value)
            else:
                out.append(_dump(o.value))
        meter.add(fn.name, rows=sum(1 for r in rows if r is not None) + len(row_errors), deduped=sum(1 for r in rows if r is not None) - len(distinct))
        if self.st.token.cancelled:
            raise self.st.token.failure()
        return out

    def _drive(self, coro: Any) -> Any:
        """Runs `coro` on the Document Intelligence loop and waits for it, watching the statement's cancel token."""
        fut = runtime.spawn(coro)
        token = self.st.token
        while True:
            try:
                return fut.result(timeout=0.05)
            except concurrent.futures.TimeoutError:
                if token.cancelled:
                    break
        try:
            fut.result(timeout=_UNWIND_SECONDS)
        except concurrent.futures.TimeoutError:
            pass
        raise token.failure() if token.cancelled else StatementCancelled("The statement was cancelled")

    def compute(self, fn: catalog.Function, subjects: list[Any]) -> dict[Any, Outcome]:
        """Runs the distinct computations of a text function (textai.py) with the statement's concurrency, time limit, retries and call cap. Returns each subject's outcome."""
        lim = self.limits()
        plan = Plan(fn.kind, opt.CallOptions(), None, None, None, None, lim.concurrency, lim.timeout, 2)
        return self._drive(self._run_all(fn, [(s, (plan, s)) for s in subjects]))

    def check_model(self, function: str, endpoint: str | None, kind: str) -> None:
        """Fails the statement when no model of `kind` can answer for `endpoint` (once per endpoint and statement)."""
        if (endpoint, kind) not in self._checked:
            textai.check_endpoint(function, endpoint, kind)
            self._checked.add((endpoint, kind))

    def _failed(self, fn: catalog.Function, error: dict[str, Any]) -> dict[str, Any]:
        """The JSON of a row that could not be processed: `error` always, and the Databricks `response` and `error_message` for ai_extract and ai_classify."""
        return dbx.failed(error) if fn.kind in ("extract", "classify") else {"error": error}

    async def _run_all(self, fn: catalog.Function, items: list[tuple[Any, tuple[Plan, Any]]]) -> dict[Any, Outcome]:
        plans = {id(p): p for _, (p, _) in items}
        if fn.kind in _TEXT_KINDS and self._text_gate is None:
            self._text_gate = asyncio.Semaphore(self.limits().concurrency)
        sems = {pid: (self._text_gate if fn.kind in _TEXT_KINDS else asyncio.Semaphore(p.concurrency)) for pid, p in plans.items()}
        tasks = {key: asyncio.ensure_future(self._one(fn, plan, subject, sems[id(plan)])) for key, (plan, subject) in items}
        event = self.st.token.event

        async def watch() -> None:
            while not event.is_set():
                await asyncio.sleep(0.05)
            for t in tasks.values():
                t.cancel()

        watcher = asyncio.ensure_future(watch())
        try:
            await asyncio.gather(*tasks.values(), return_exceptions=True)
        finally:
            watcher.cancel()
        out: dict[Any, Outcome] = {}
        for key, t in tasks.items():
            if t.cancelled() or t.exception() is not None:
                out[key] = Outcome(error=errors.make("cancelled", "The statement was cancelled") if t.cancelled() else errors.from_exception(t.exception()))  # type: ignore[arg-type]
            else:
                out[key] = t.result()
        return out

    def _admit(self) -> dict[str, Any] | None:
        """None when one more computation may start, else the error of the row that must not."""
        max_calls = self.limits().max_calls
        with self._lock:
            if self.st.token.cancelled:
                return errors.make("cancelled", "The statement was cancelled")
            if self._stopped is not None:
                return errors.make("skipped", f"Skipped: {self._stopped['message']}", details={"cause": self._stopped["code"]})
            if max_calls and self._calls >= max_calls:
                return errors.make("statement_limit", f"This statement already made {max_calls} calls, the most a statement may make (Settings, Document Intelligence). Narrow the query or ask an administrator to raise the limit")
            self._calls += 1
        return None

    def _note(self, err: dict[str, Any], fail_fast: bool = False) -> None:
        """`fail_fast`: the row's failure fails the statement (a text function), so no later row is worth a model call."""
        with self._lock:
            if (fail_fast or err["code"] in errors.STOPS_STATEMENT) and self._stopped is None:
                self._stopped = err
            self._unavailable = self._unavailable + 1 if err["code"] == "model_unavailable" else 0
            if self._unavailable >= 3 and self._stopped is None:
                self._stopped = err

    async def _one(self, fn: catalog.Function, plan: Plan, subject: Any, sem: asyncio.Semaphore) -> Outcome:
        async with sem:
            refused = self._admit()
            if refused is not None:
                return Outcome(error=refused)
            attempt = 0
            while True:
                try:
                    value = await asyncio.wait_for(self._call(fn, plan, subject), plan.timeout)
                    with self._lock:
                        self._unavailable = 0
                    return Outcome(value=value)
                except asyncio.CancelledError:
                    if self.st.token.cancelled:
                        return Outcome(error=errors.make("cancelled", "The statement was cancelled"))
                    raise
                except Exception as e:  # noqa: BLE001 - every failure of one document becomes that row's error
                    err = errors.from_exception(e)
                    if err["code"] in errors.TRANSIENT and err["retryable"] and attempt < plan.retries and not self.st.token.cancelled and self._stopped is None:
                        attempt += 1
                        await asyncio.sleep(_BACKOFF * 2 ** (attempt - 1) * (0.5 + random.random()))
                        continue
                    self._note(err, getattr(subject, "fail", False))
                    return Outcome(error=err)

    async def _call(self, fn: catalog.Function, plan: Plan, subject: Any) -> Any:
        cancel = self.st.token.event
        meter = self.st.meter
        if fn.kind in _RETRIEVAL_KINDS:
            from app.docintel.sqlfuncs import retrieval

            return await retrieval.call(self, subject)
        if fn.kind in _TEXT_KINDS:
            return await textai.call(self, subject)
        if fn.kind == "decide":
            return await self._decide(plan, subject)
        project = None if subject.kind == "document_id" else plan.project_id  # a document id belongs to its own project
        doc = sources.document_source(subject)
        if fn.kind in ("parse", "parse_text"):
            res = await service.parse(doc, plan.service_opts, project_id=project, include_document=True, cancel=cancel)
            meter.add(fn.name, calls=1, pages=0 if res.summary.cached else res.summary.page_count, cache_hits=int(res.summary.cached))
            if fn.kind == "parse_text":
                return res.document.markdown  # type: ignore[union-attr]
            body = res.document.model_dump(mode="json")  # type: ignore[union-attr]
            body["document_id"] = res.document_record.id if res.document_record else None
            body["error"] = None
            return body
        if fn.kind == "extract":
            result = await service.extract(doc, plan.config, plan.service_opts, project_id=project, parse_options=plan.parse_opts, cancel=cancel)
        else:
            result = await service.classify(doc, plan.config, plan.service_opts, project_id=project, parse_options=plan.parse_opts, cancel=cancel)
        u = result.usage
        meter.add(fn.name, calls=1, pages=u.pages, tokens_in=u.tokens_in, tokens_out=u.tokens_out, model_calls=u.model_calls, cache_hits=u.cache_hits, cost_usd=u.cost_usd or 0)
        body = result.model_dump(mode="json")
        body["error"] = None
        if fn.kind == "extract":
            return dbx.extract(body, plan.opts.dbx, str(subject.value) if subject.kind == "text" else None)
        return dbx.classify(body, plan.opts.dbx)

    async def _decide(self, plan: Plan, subject: str) -> dict[str, Any]:
        try:
            parsed = json.loads(subject)
        except ValueError as e:
            raise DocIntelError("invalid_input", f"The result is not valid JSON: {e}") from e
        if not isinstance(parsed, dict):
            raise DocIntelError("invalid_input", "The result must be a JSON object: an ai_extract or ai_classify result, or facts")
        if parsed.get("error"):
            return {"error": parsed["error"]}  # the document failed upstream: keep that error as it was
        result = await service.decide(plan.config, facts=_facts_from(parsed), dry_run=True, project_id=plan.project_id, record=False)
        self.st.meter.add("ai_decide", calls=1)
        body = result.model_dump(mode="json")
        body["error"] = None
        return body
