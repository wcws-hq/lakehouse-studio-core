# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Data contracts API: one contract per table with versions, drift checks, consumers and a CI check. Logic lives in `app.quality.contracts`."""
import sqlite3
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app import pagination as pg
from app.auth import rbac
from app.governance.rewrite import DataPolicyDenied
from app.engines import EngineError
from app.kg.access import Gate
from app.pagination_routes import paged
from app.quality import common, contracts, expectations, scheduler
from app.quality.common import QualityError
from app.routers.ml_permissions import require_level
from app.routers.settings import require
from app.stores import contracts as store
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/contracts", tags=["contracts"])

BY_TABLE_TTL_S = 5

_by_table_cache: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}


class ColumnIn(BaseModel):
    name: str
    type: str
    nullable: bool = True
    description: str = ""
    pii: bool = False


class SlaIn(BaseModel):
    column: str
    max_age_hours: float


class ConsumerIn(BaseModel):
    name: str
    contact: str = ""
    note: str = ""


class ContractBody(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    description: str = ""
    owner: str = ""
    status: Literal["draft", "active", "deprecated"] = "draft"
    schema_: list[ColumnIn] = Field(alias="schema")
    expectations: list[dict[str, Any]] = []
    freshness_sla: SlaIn | None = None
    schedule: str | None = contracts.DEFAULT_SCHEDULE
    timezone: str = "UTC"
    allow_additional_columns: bool = False
    consumers_manual: list[ConsumerIn] = []
    change_note: str = Field(default="", max_length=500)

    def content(self, engine: str) -> dict[str, Any]:
        raw = self.model_dump(by_alias=True)
        return contracts.normalize(raw, engine)


class ContractCreate(ContractBody):
    table: str
    engine: str | None = None


class CheckIn(BaseModel):
    tables: list[str] | None = Field(default=None, max_length=200)
    fail_on: Literal["breaking", "drift", "any"] = "breaking"
    engine: str | None = None


def _forget(engine: str, fqn: str) -> None:
    _by_table_cache.pop((engine, fqn), None)


def _row(contract_id: int) -> dict[str, Any]:
    c = store.get(contract_id)
    if c is None:
        raise QualityError(f"contract {contract_id} does not exist", 404)
    return c


def _row_at(p: dict[str, Any], contract_id: int, level: str) -> dict[str, Any]:
    """The contract, after a 404 for an unknown one and a 403 unless `p` holds `level` on its table (the resolver in auth/rbac.py)."""
    c = _row(contract_id)
    require_level(p, "table", c["fqn"], level)
    return c


def _shown(c: dict[str, Any], gate: Gate) -> dict[str, Any]:
    """The contract with only the discovered consumers `gate`'s person may see: the list is stored for everyone, read as the workspace owner sees lineage."""
    return {**c, "consumers_auto": [x for x in c["consumers_auto"] if gate.sees_asset(x["id"])]}


def _detail(c: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    out = contracts.public(_shown(c, Gate(p)))
    if not rbac.can_object(p["id"], "table", c["fqn"], "CAN_READ"):
        out["expectations"] = expectations.outline(out["expectations"])
    last = store.last_check(c["id"])
    if last:
        hidden = common.numbers_hidden(p, c["fqn"])
        last = {k: last[k] for k in ("id", "checked_at", "trigger", "actor", "status", "version")} | {"report": contracts.redact(last["report"], hidden)}
    out["last_check"] = last
    return out


def _item(c: dict[str, Any]) -> dict[str, Any]:
    return {"id": c["id"], "table": c["fqn"], "engine": c["engine"], "version": c["version"], "status": c["status"], "owner": c["owner"],
            "description": c["description"], "columns": len(c["columns"]), "expectations": len(c["expectations"]),
            "consumers": len(c["consumers_auto"]) + len(c["consumers_manual"]), "schedule": c["schedule"], "timezone": c["timezone"],
            "next_check_at": c["next_check_at"], "last_status": c["last_status"], "last_checked_at": c["last_checked_at"], "updated_at": c["updated_at"]}


# ---------------------------------------------------------------- collection

@router.get("", **paged("contracts", ident=("id",)))
def list_contracts(p: dict[str, Any] = Depends(require("catalog.read"))):
    gate = Gate(p)
    return {"contracts": [_item(_shown(c, gate)) for c in store.list_contracts() if rbac.can_object(p["id"], "table", c["fqn"], "CAN_VIEW")]}


@router.post("", status_code=201)
def create_contract(body: ContractCreate, p: dict[str, Any] = Depends(require("catalog.write"))):
    require_level(p, "table", body.table.strip(), "CAN_MANAGE")  # a contract is enforced by scheduled checks, so setting one is part of managing the table
    with common.errors():
        eng = common.engine(body.engine)
        fqn = body.table.strip()
        common.split_fqn(fqn)
        common.table_kind(eng, fqn)
        content = body.content(eng.name)
        if store.get_by_table(eng.name, fqn):
            raise QualityError(f"{fqn} already has a contract; edit it instead", 409)
        now = common.now_ms()
        try:
            cid = store.create(eng.name, fqn, content, contracts.consumers(fqn), p["username"], contracts.changes_between(None, content), now,
                               contracts.next_check_for(content, now), run_as=p["username"] if expectations.adds_custom_sql([], content["expectations"]) else "")
        except sqlite3.IntegrityError as e:
            raise QualityError(f"{fqn} already has a contract; edit it instead", 409) from e
        _forget(eng.name, fqn)
        record_audit(p["username"], "contracts.create", "contract", str(cid), fqn, {"table": fqn, "engine": eng.name, "status": content["status"],
                                                                                   "columns": len(content["columns"]), "expectations": len(content["expectations"])}, actor_id=p["id"])
        return _detail(_row(cid), p)


@router.get("/by-table")
def contract_of_table(table: str, engine: str | None = None, p: dict[str, Any] = Depends(require("catalog.read"))):
    """The light badge data for a table page: the contract's version, status and last check, or null."""
    require_level(p, "table", table.strip(), "CAN_VIEW")
    with common.errors():
        name = common.engine(engine).name
        key = (name, table.strip())
        hit = _by_table_cache.get(key)
        if hit and time.monotonic() - hit[0] < BY_TABLE_TTL_S:
            c = hit[1]
        else:
            c = store.get_by_table(*key)
            _by_table_cache[key] = (time.monotonic(), c)
        if c is None:
            return {"contract": None}
        c = _shown(c, Gate(p))
        return {"contract": {"id": c["id"], "version": c["version"], "status": c["status"], "owner": c["owner"], "last_status": c["last_status"],
                             "last_checked_at": c["last_checked_at"], "consumers": len(c["consumers_auto"]) + len(c["consumers_manual"]), "expectations": len(c["expectations"])}}


@router.get("/propose")
def propose_contract(table: str, engine: str | None = None, p: dict[str, Any] = Depends(require("catalog.read"))):
    require_level(p, "table", table.strip(), "CAN_READ")
    with common.errors():
        return contracts.propose(common.engine(engine), table.strip())


@router.post("/check")
def ci_check(body: CheckIn, p: dict[str, Any] = Depends(require("catalog.write"))):
    """CI style check of the named tables, or of every active contract: `ok` is false (exit_code 1) when any result reaches `fail_on`."""
    with common.errors():
        if body.tables:
            eng = common.engine(body.engine).name
            targets = []
            for t in dict.fromkeys(name.strip() for name in body.tables):  # one check per table, however often it is listed
                require_level(p, "table", t.strip(), "CAN_READ")
                c = store.get_by_table(eng, t.strip())
                if c is None:
                    raise QualityError(f"{t} has no contract", 404)
                targets.append(c)
        else:
            targets = [c for c in store.list_contracts() if c["status"] == "active" and (not body.engine or c["engine"] == common.engine(body.engine).name)
                       and rbac.can_object(p["id"], "table", c["fqn"], "CAN_READ")]  # the ones this caller may read; a CI run with a narrow account checks those
    results = []
    for c in targets:
        try:
            report = contracts.run_check(c, "ci", p["username"])
        except (QualityError, EngineError, DataPolicyDenied, LookupError) as e:
            report = contracts.error_report(c, str(e).strip("'\""))
        _forget(c["engine"], c["fqn"])
        record_audit(p["username"], "contracts.check", "contract", str(c["id"]), c["fqn"], {"trigger": "ci", "status": report["status"], "fail_on": body.fail_on}, actor_id=p["id"])
        results.append({"id": c["id"], **report, "summary": contracts.summary(report), "failed": contracts.fails(report, body.fail_on)})
    failing = sum(1 for r in results if r["failed"])
    ok = failing == 0
    counts = {s: sum(1 for r in results if r["status"] == s) for s in ("compatible", "drift", "breaking")}
    return {"ok": ok, "exit_code": 0 if ok else 1, "fail_on": body.fail_on,
            "summary": {"contracts": len(results), "failing": failing, **counts},
            "results": results, "text": contracts.render_text(results, body.fail_on, ok)}


# ---------------------------------------------------------------- one contract

@router.get("/{contract_id}")
def get_contract(contract_id: int, p: dict[str, Any] = Depends(require("catalog.read"))):
    with common.errors():
        return _detail(_row_at(p, contract_id, "CAN_VIEW"), p)


@router.put("/{contract_id}")
def update_contract(contract_id: int, body: ContractBody, p: dict[str, Any] = Depends(require("catalog.write"))):
    with common.errors():
        c = _row_at(p, contract_id, "CAN_MANAGE")
        content = body.content(c["engine"])
        changes = contracts.changes_between(store.snapshot_of(c), content)
        bump = contracts.bump_of(changes)
        now = common.now_ms()
        rescheduled = any(content[k] != c[k] for k in ("schedule", "timezone", "status")) or (c["next_check_at"] is None and content["status"] == "active")
        store.update(contract_id, content, new_version=contracts.next_version(c["version"], bump) if bump else None, bump=bump, author=p["username"], note=body.change_note,
                     changes=changes, consumers_auto=contracts.consumers(c["fqn"]) if bump else None, now=now,
                     next_check_at=contracts.next_check_for(content, now) if rescheduled else c["next_check_at"],
                     run_as=p["username"] if expectations.adds_custom_sql(c["expectations"], content["expectations"]) else None)
        _forget(c["engine"], c["fqn"])
        updated = _row(contract_id)
        if bump:
            record_audit(p["username"], "contracts.update", "contract", str(contract_id), c["fqn"],
                         {"version": updated["version"], "bump": bump, "changes": [ch["kind"] for ch in changes]}, actor_id=p["id"])
        return {**_detail(updated, p), "version_created": bool(bump), "bump": bump}


@router.delete("/{contract_id}")
def delete_contract(contract_id: int, p: dict[str, Any] = Depends(require("catalog.write"))):
    with common.errors():
        c = _row_at(p, contract_id, "CAN_MANAGE")
        store.delete(contract_id)
        _forget(c["engine"], c["fqn"])
        record_audit(p["username"], "contracts.delete", "contract", str(contract_id), c["fqn"], {"version": c["version"]}, actor_id=p["id"])
        return {"ok": True}


@router.post("/{contract_id}/check")
def check_contract(contract_id: int, p: dict[str, Any] = Depends(require("catalog.write"))):
    """Compare the live table with the contract now, as the caller; the result is stored in the check history."""
    with common.errors():
        c = _row_at(p, contract_id, "CAN_READ")
        report = contracts.run_check(c, "manual", p["username"])
        _forget(c["engine"], c["fqn"])
        record_audit(p["username"], "contracts.check", "contract", str(contract_id), c["fqn"], {"trigger": "manual", "status": report["status"],
                                                                                              "violations": len(report["violations"])}, actor_id=p["id"])
        return {**report, "summary": contracts.summary(report)}


@router.get("/{contract_id}/checks", **paged("checks", mode="native", default=50, maximum=199))
def check_history(request: Request, contract_id: int, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), p: dict[str, Any] = Depends(require("catalog.read"))):
    """Past check results, newest first: status, who or what ran it and the violation counts (no values)."""
    pager = pg.from_request(request, default=50, maximum=199, exclusive=("offset",))
    with common.errors():
        c = _row_at(p, contract_id, "CAN_VIEW")
        hidden = common.numbers_hidden(p, c["fqn"])
        if pager.active:  # newest first by the unique id: checks recorded while someone pages never shift a page
            rows, token = pg.keyset_finish(pager, store.checks(contract_id, pager.size + 1, after=pg.sql_after(["id"], pager)), lambda r: [r["id"]])
        else:
            rows, token = store.checks(contract_id, limit, offset), None
        return {"checks": [{"id": r["id"], "checked_at": r["checked_at"], "trigger": r["trigger"], "actor": r["actor"], "status": r["status"], "version": r["version"],
                            "summary": contracts.summary(r["report"]), "violations": contracts.redact(r["report"], hidden)["violations"]}
                           for r in rows], **({pg.NEXT_TOKEN: token} if token else {})}


@router.get("/{contract_id}/versions", **paged("versions", ident=("version",)))
def version_history(contract_id: int, p: dict[str, Any] = Depends(require("catalog.read"))):
    with common.errors():
        _row_at(p, contract_id, "CAN_VIEW")
        return {"versions": store.versions(contract_id)}


@router.get("/{contract_id}/diff")
def version_diff(contract_id: int, from_version: str = Query(alias="from"), to_version: str = Query(alias="to"), p: dict[str, Any] = Depends(require("catalog.read"))):
    """What changed from one version to another, with the semantic bump that change would be."""
    with common.errors():
        _row_at(p, contract_id, "CAN_VIEW")
        a, b = store.get_version(contract_id, from_version), store.get_version(contract_id, to_version)
        if a is None or b is None:
            raise QualityError(f"version {from_version if a is None else to_version} does not exist", 404)
        return {"from": from_version, "to": to_version, **contracts.diff(a["snapshot"], b["snapshot"])}


@router.post("/{contract_id}/consumers/refresh")
def refresh_consumers(contract_id: int, p: dict[str, Any] = Depends(require("catalog.write"))):
    """Rebuild the lineage model and store the contract's discovered consumers."""
    with common.errors():
        c = _row_at(p, contract_id, "CAN_EDIT")
        found = contracts.consumers(c["fqn"], refresh=True)
        store.set_consumers(contract_id, found)
        _forget(c["engine"], c["fqn"])
        gate = Gate(p)
        return {"consumers": [x for x in found if gate.sees_asset(x["id"])]}


scheduler.start()
