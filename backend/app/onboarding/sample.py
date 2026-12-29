# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sample content for the setup companion: a small demo dataset of synthetic data (tables, a saved query, a dashboard, a notebook, glossary terms and a manual job).

Everything is created through the same functions the feature routers call, as the person who asked, and every object is written to the manifest
(`store.sample_record`) the moment it exists, so `remove` can clean up after a load that stopped half way. `remove` deletes only what the manifest lists and
only what still carries the sample tag the loader puts on every table, schema and catalog it makes: a table someone made later under the same name is never dropped.
A load checks the caller's right to create the schema and tables (`governance/write_access.py`) before it makes anything, so a refusal leaves nothing behind.

Where the catalog lives: an engine that can create catalogs (Unity Catalog) gets its own catalog `sample_<dataset>` with a schema `demo`. DuckDB, the default
engine, has one fixed catalog, so there the schema is `sample_<dataset>` inside it. A name already taken by something that is not in the manifest is never touched:
the next free name (`..._2`, `..._3`) is used instead.
"""
from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass
from typing import Any, Callable

from fastapi import HTTPException

from app.onboarding import presets_data, profile as profile_mod, store
from app.onboarding.model import Ctx, StepError

DATASETS: dict[str, dict[str, str]] = {
    "retail": {"title": "Retail orders", "description": "Synthetic customers, products and orders for a small shop. All data is made up."},
    "finance": {"title": "Finance transactions", "description": "Synthetic accounts and card transactions. All names and amounts are made up."},
    "healthcare": {"title": "Healthcare visits", "description": "Synthetic patients and clinic visits. All names are made up and no real person is described."},
    "saas": {"title": "SaaS product usage", "description": "Synthetic customer accounts and product usage events. All data is made up."},
    "operations": {"title": "Operations and machines", "description": "Synthetic machines and their daily readings. All data is made up."},
}
TAG_KEY = "sample"
_STORAGE_ESTIMATE = 1_000_000

# ------------------------------------------------------------------------------------------------------------------------------------------- data

_FIRST = ["Ada", "Bram", "Cleo", "Dara", "Eli", "Fenn", "Gia", "Hale", "Isla", "Jory", "Kit", "Lena", "Milo", "Nia", "Orin", "Pia", "Quin", "Rae", "Sol", "Tove"]
_LAST = ["Quillfeather", "Brightwater", "Marlowe-Test", "Oakhaven", "Pennyroyal", "Stillmeadow", "Thistledown", "Underhill", "Vexley", "Wrenfield"]
_BASE = dt.date(2025, 1, 1)


def _name(rng: random.Random) -> str:
    return f"{rng.choice(_FIRST)} {rng.choice(_LAST)}"


def _day(rng: random.Random, span: int = 330) -> dt.date:
    return _BASE + dt.timedelta(days=rng.randrange(span))


@dataclass(frozen=True)
class _Table:
    name: str
    columns: tuple[tuple[str, str], ...]
    rows: list[tuple]
    comment: str


def _retail() -> list[_Table]:
    rng = random.Random(101)
    cities, segments = ["Northport", "Eastvale", "Southbay", "Westfield"], ["consumer", "business", "student"]
    customers = [(i, _name(rng), rng.choice(cities), rng.choice(segments)) for i in range(1, 41)]
    cats = ["tools", "garden", "kitchen", "toys"]
    products = [(f"SKU-{i:03d}", f"Sample product {i}", cats[i % 4], round(4 + rng.random() * 46, 2)) for i in range(1, 13)]
    orders = []
    for i in range(1, 201):
        sku = rng.choice(products)
        qty = rng.randint(1, 5)
        orders.append((i, rng.randint(1, 40), sku[0], qty, _day(rng), rng.choice(["web", "store", "app"]), round(qty * sku[3], 2)))
    return [
        _Table("customers", (("customer_id", "INTEGER"), ("name", "VARCHAR"), ("city", "VARCHAR"), ("segment", "VARCHAR")), customers, "Synthetic customers. Names are made up."),
        _Table("products", (("sku", "VARCHAR"), ("product_name", "VARCHAR"), ("category", "VARCHAR"), ("unit_price", "DOUBLE")), products, "Synthetic products."),
        _Table("orders", (("order_id", "INTEGER"), ("customer_id", "INTEGER"), ("sku", "VARCHAR"), ("quantity", "INTEGER"), ("order_date", "DATE"),
                          ("channel", "VARCHAR"), ("amount", "DOUBLE")), orders, "Synthetic orders. One row per order."),
    ]


def _finance() -> list[_Table]:
    rng = random.Random(202)
    accounts = [(i, _name(rng), rng.choice(["checking", "savings", "credit"]), _day(rng, 700) - dt.timedelta(days=400)) for i in range(1, 41)]
    cats = ["groceries", "rent", "travel", "dining", "utilities", "salary"]
    txns = []
    for i in range(1, 221):
        cat = rng.choice(cats)
        amount = round(rng.uniform(1200, 3200), 2) if cat == "salary" else -round(rng.uniform(5, 900), 2)
        txns.append((i, rng.randint(1, 40), _day(rng), cat, amount))
    return [
        _Table("accounts", (("account_id", "INTEGER"), ("holder", "VARCHAR"), ("account_type", "VARCHAR"), ("opened_on", "DATE")), accounts, "Synthetic accounts. Holder names are made up."),
        _Table("transactions", (("txn_id", "INTEGER"), ("account_id", "INTEGER"), ("txn_date", "DATE"), ("category", "VARCHAR"), ("amount", "DOUBLE")), txns,
               "Synthetic transactions. One row per transaction."),
    ]


def _healthcare() -> list[_Table]:
    rng = random.Random(303)
    patients = [(i, _name(rng), rng.choice(["0-17", "18-39", "40-64", "65+"]), rng.choice(["north", "south", "east", "west"])) for i in range(1, 41)]
    depts = ["general", "cardiology", "orthopedics", "pediatrics", "emergency"]
    visits = [(i, rng.randint(1, 40), rng.choice(depts), _day(rng), round(rng.uniform(40, 1800), 2), rng.randint(0, 6)) for i in range(1, 181)]
    return [
        _Table("patients", (("patient_id", "INTEGER"), ("name", "VARCHAR"), ("age_band", "VARCHAR"), ("region", "VARCHAR")), patients,
               "Synthetic patients. Names are made up and no real person is described."),
        _Table("visits", (("visit_id", "INTEGER"), ("patient_id", "INTEGER"), ("department", "VARCHAR"), ("visit_date", "DATE"), ("cost", "DOUBLE"),
                          ("length_of_stay_days", "INTEGER")), visits, "Synthetic clinic visits. One row per visit."),
    ]


def _saas() -> list[_Table]:
    rng = random.Random(404)
    accounts = [(i, f"Sample Company {i}", rng.choice(["free", "team", "business"]), rng.choice(["us", "eu", "apac"])) for i in range(1, 41)]
    events = [(i, rng.randint(1, 40), rng.choice(["login", "export", "query", "share", "invite"]), _day(rng), rng.randint(1, 30)) for i in range(1, 201)]
    return [
        _Table("accounts", (("account_id", "INTEGER"), ("company", "VARCHAR"), ("plan", "VARCHAR"), ("region", "VARCHAR")), accounts, "Synthetic customer accounts."),
        _Table("usage_events", (("event_id", "INTEGER"), ("account_id", "INTEGER"), ("event_type", "VARCHAR"), ("event_date", "DATE"), ("units", "INTEGER")), events,
               "Synthetic product usage events."),
    ]


def _operations() -> list[_Table]:
    rng = random.Random(505)
    machines = [(i, f"Machine {i:02d}", rng.choice(["plant a", "plant b"])) for i in range(1, 11)]
    readings = [(i, rng.randint(1, 10), _day(rng), rng.choice(["day", "evening", "night"]), round(rng.uniform(55, 95), 1), rng.randint(50, 400), rng.randint(0, 90))
                for i in range(1, 201)]
    return [
        _Table("machines", (("machine_id", "INTEGER"), ("machine_name", "VARCHAR"), ("site", "VARCHAR")), machines, "Synthetic machines."),
        _Table("readings", (("reading_id", "INTEGER"), ("machine_id", "INTEGER"), ("reading_date", "DATE"), ("shift", "VARCHAR"), ("temperature_c", "DOUBLE"),
                            ("output_units", "INTEGER"), ("downtime_minutes", "INTEGER")), readings, "Synthetic machine readings. One row per reading."),
    ]


@dataclass(frozen=True)
class _Spec:
    build: Callable[[], list[_Table]]
    main: str
    dim: str
    measure: str
    measure_label: str
    terms: tuple[tuple[str, str], ...]


_SPECS: dict[str, _Spec] = {
    "retail": _Spec(_retail, "orders", "channel", "amount", "revenue",
                    (("Order value (sample)", "The money amount of one order in the sample retail data. Synthetic."),
                     ("Sales channel (sample)", "Where an order was placed: web, store or app. Synthetic."))),
    "finance": _Spec(_finance, "transactions", "category", "amount", "net amount",
                     (("Net amount (sample)", "Money in minus money out for a group of transactions in the sample data. Synthetic."),
                      ("Spending category (sample)", "The kind of spending a transaction belongs to. Synthetic."))),
    "healthcare": _Spec(_healthcare, "visits", "department", "cost", "cost",
                        (("Visit cost (sample)", "The cost of one clinic visit in the sample data. Synthetic, describes no real person."),
                         ("Length of stay (sample)", "Days a patient stayed after a visit in the sample data. Synthetic."))),
    "saas": _Spec(_saas, "usage_events", "event_type", "units", "units",
                  (("Usage units (sample)", "How much of the product one event used in the sample data. Synthetic."),
                   ("Event type (sample)", "The kind of action a person took in the product, such as login or export. Synthetic."))),
    "operations": _Spec(_operations, "readings", "shift", "output_units", "output units",
                        (("Output units (sample)", "Units a machine produced in one reading in the sample data. Synthetic."),
                         ("Downtime minutes (sample)", "Minutes a machine was stopped in one reading in the sample data. Synthetic."))),
}

# ------------------------------------------------------------------------------------------------------------------------------------------- helpers


def _http(fn: Callable[..., Any], *args: Any) -> Any:
    """Call a router function directly (same guards as the route) and turn its HTTP refusals into StepError."""
    from app.engines import EngineError
    from app.governance.rewrite import DataPolicyDenied
    from app.ops.quotas import QuotaExceeded

    try:
        return fn(*args)
    except HTTPException as e:
        raise StepError(e.status_code, str(e.detail)) from e
    except QuotaExceeded as e:
        raise StepError(429, str(e), "quota_exceeded") from e
    except DataPolicyDenied as e:
        raise StepError(403, str(e), "forbidden") from e
    except EngineError as e:
        raise StepError(400, str(e)) from e


def _lit(v: Any) -> str:
    if isinstance(v, dt.date):
        return f"DATE '{v.isoformat()}'"
    if isinstance(v, str):
        return "'" + v.replace("'", "''") + "'"
    return repr(v)


def _q(*parts: str) -> str:
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts)


def _href_table(fqn: str) -> str:
    return "/catalog?obj=" + fqn.replace(".", "/")


def _manifest_by(manifest: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [m for m in manifest if m["kind"] == kind]


def _inventory() -> dict[str, dict[str, list[dict]]]:
    from app.engines import get_engine
    from app.routers import catalog as cr

    return cr._inventory(get_engine(None), True)


def _made_here(fqn: str) -> bool:
    """Does the catalog object carry the sample tag the loader puts on every table, schema and catalog it makes? A same-named object made by someone else does not."""
    from app.stores import catalog as catalog_store

    return any(t["key"] == TAG_KEY for t in catalog_store.tags_for(fqn))


def _exists(m: dict[str, Any], inv: dict[str, dict[str, list[dict]]]) -> bool:
    from app.stores import dashboards as dashboards_store
    from app.stores import jobs as jobs_store
    from app.stores import kg as kg_store
    from app.stores import queries as queries_store
    from app.stores import workspace as workspace_store

    kind, ref = m["kind"], m["ref"]
    if kind == "dataset":
        return True
    if kind == "catalog":
        return ref in inv and _made_here(ref)
    if kind == "schema":
        cat, _, sch = ref.partition(".")
        return sch in inv.get(cat, {}) and _made_here(ref)
    if kind == "table":
        cat, sch, tbl = ref.split(".", 2)
        return any(t["name"] == tbl for t in inv.get(cat, {}).get(sch, [])) and _made_here(ref)
    if kind == "query":
        return queries_store.get(ref) is not None
    if kind == "dashboard":
        try:
            dashboards_store.summary(ref)
            return True
        except LookupError:
            return False
    if kind == "notebook":
        try:
            return workspace_store.get_node(ref)["kind"] == "notebook"
        except LookupError:
            return False
    if kind == "job":
        return ref.isdigit() and jobs_store.get_job(int(ref)) is not None
    if kind == "term":
        return kg_store.get_term(ref) is not None
    return False


def _dataset_of(manifest: list[dict[str, Any]]) -> str | None:
    ds = _manifest_by(manifest, "dataset")
    return ds[0]["ref"] if ds and ds[0]["ref"] in DATASETS else None


def status() -> dict[str, Any]:
    manifest = store.sample_manifest()
    if not manifest:
        return {"loaded": False, "items": []}
    inv = _inventory()
    live = [m for m in manifest if _exists(m, inv)]
    ds = _dataset_of(manifest)
    main = f".{_SPECS[ds].main}" if ds else None
    loaded = bool(main) and any(m["kind"] == "table" and m["name"].endswith(main) for m in live)
    items = [{"kind": m["kind"], "name": m["name"], "href": m["href"]} for m in live if m["kind"] != "dataset"]
    return {"loaded": loaded, "items": items}


# ------------------------------------------------------------------------------------------------------------------------------------------- dashboard definition


def _field(name: str, agg: str = "none") -> dict[str, Any]:
    return {"field": name, "agg": agg, "label": "", "sort": "none", "bin": "none",
            "format": {"type": "auto", "decimals": None, "thousands": True, "prefix": "", "suffix": ""}}


def _viz(chart: str, **patch: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "chart": chart, "x": None, "y": [], "series_kind": {}, "color": None, "size": None, "tooltip": [], "facet": None, "labels": False, "stacking": "grouped",
        "swap_axes": False, "color_scheme": "blues", "series_colors": {}, "x_title": "", "y_title": "", "y_min": None, "y_max": None, "y_log": False, "legend": "auto",
        "bins": 10, "counter_row": "first", "counter_compare": None, "columns": [], "page_size": 25, "pivot_rows": [], "pivot_cols": [], "pivot_values": [], "pivot_totals": False}
    base.update(patch)
    return base


def _widget(wid: str, kind: str, rect: tuple[int, int, int, int], **extra: Any) -> dict[str, Any]:
    x, y, w, h = rect
    return {"id": wid, "type": kind, "title": "", "show_title": kind == "visualization", "description": "", "show_description": False, "x": x, "y": y, "w": w, "h": h, **extra}


def _dashboard_definition(spec: _Spec, title: str, fqn: str) -> dict[str, Any]:
    by_dim = (f"select {_q(spec.dim)} as {_q(spec.dim)}, count(*) as rows_count, round(sum({_q(spec.measure)}), 2) as total "
              f"from {_q(*fqn.split('.'))} group by 1 order by 3 desc")
    total = f"select round(sum({_q(spec.measure)}), 2) as total from {_q(*fqn.split('.'))}"
    ds_dim = {"id": "by_dim", "name": f"By {spec.dim}", "sql": by_dim, "catalog": "", "schema": "", "params": []}
    ds_total = {"id": "total", "name": "Total", "sql": total, "catalog": "", "schema": "", "params": []}
    widgets = [
        _widget("intro", "text", (0, 0, 6, 1), text=f"## {title}\nSynthetic sample data made by the setup companion. Safe to delete.", show_title=False),
        _widget("kpi", "visualization", (0, 1, 2, 2), title=f"Total {spec.measure_label}", dataset_id="total", viz=_viz("counter", y=[_field("total", "sum")])),
        _widget("chart", "visualization", (2, 1, 4, 5), title=f"{spec.measure_label.capitalize()} by {spec.dim}", dataset_id="by_dim",
                viz=_viz("bar", x=_field(spec.dim), y=[_field("total", "sum")])),
        _widget("grid", "visualization", (0, 6, 6, 4), title="Details", dataset_id="by_dim", viz=_viz("table")),
    ]
    return {"version": 2, "datasets": [ds_dim, ds_total], "pages": [{"id": "page-1", "name": title, "widgets": widgets}], "global_filters": [],
            "settings": {"canvas_width": "fluid"}}


# ------------------------------------------------------------------------------------------------------------------------------------------- load


def _free(base: str, taken: set[str]) -> str:
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"


def _record(created: list[dict[str, Any]], kind: str, ref: str, name: str, href: str | None) -> None:
    store.sample_record(kind, ref, name, href)
    created.append({"kind": kind, "name": name, "href": href})


def _preflight(eng: Any, inv: dict[str, dict[str, list[dict]]], manifest: list[dict[str, Any]], have: dict[tuple[str, str], dict[str, Any]], tables: list[_Table]) -> None:
    """403 before anything is made unless the caller may make it: CREATE SCHEMA on the catalog for a new schema, CREATE TABLE on one that exists. A new catalog (the caller will
    own it) is for the catalog router and the engine to decide, as is a shared metastore."""
    from app.governance import write_access
    from app.governance.rewrite import DataPolicyDenied

    schemas = _manifest_by(manifest, "schema")
    if schemas:
        cat, _, sch = schemas[0]["ref"].partition(".")
    elif hasattr(eng, "create_catalog") and not _manifest_by(manifest, "catalog"):
        return
    else:
        cat, sch = (_manifest_by(manifest, "catalog")[0]["name"] if hasattr(eng, "create_catalog") else _default_catalog(eng, inv)), None
    try:
        for t in tables:
            if sch is not None and ("table", f"{cat}.{sch}.{t.name}") in have:
                continue
            write_access.create_table(cat, sch or "-", t.name, schema_exists=sch is not None, engine=eng.name)
            if sch is None:
                break  # the creator of a new schema may make tables in it
    except DataPolicyDenied as e:
        raise StepError(403, str(e), "forbidden") from e


def load(ctx: Ctx, dataset: str | None) -> dict[str, Any]:
    from app.engines import get_engine
    from app.governance import context as governance
    from app.ops import quotas

    ctx.require("catalog.write")
    ctx.require("sql.execute")
    manifest = store.sample_manifest()
    ds = _dataset_of(manifest)
    if ds is None:
        if dataset is None:
            dataset = presets_data.INDUSTRIES.get(profile_mod.effective()["industry"] or "other", presets_data.INDUSTRIES["other"])["sample_dataset"]
        if dataset not in DATASETS:
            raise StepError(422, "dataset must be one of " + ", ".join(DATASETS) + ".")
        ds = dataset
    spec, meta = _SPECS[ds], DATASETS[ds]
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    p = ctx.principal

    with governance.as_principal(p):
        eng = get_engine(None)
        inv = _inventory()
        # forget manifest rows whose object is gone, so the loader recreates them
        for m in manifest:
            if not _exists(m, inv):
                store.sample_forget(m["kind"], m["ref"])
        manifest = store.sample_manifest()
        have = {(m["kind"], m["name"]): m for m in manifest}
        tables = spec.build()
        _preflight(eng, inv, manifest, have, tables)
        if not have:
            _http(quotas.check_storage, _STORAGE_ESTIMATE)
        if ("dataset", ds) not in have:
            store.sample_record("dataset", ds, ds, None)

        container_c, container_s = _container(ctx, eng, inv, ds, manifest, created)
        fqn_of = {t.name: f"{container_c}.{container_s}.{t.name}" for t in tables}
        for t in tables:
            fqn = fqn_of[t.name]
            if ("table", fqn) in have:
                continue
            if any(x["name"] == t.name for x in _inventory().get(container_c, {}).get(container_s, [])):
                skipped.append({"kind": "table", "name": fqn, "reason": "A table with this name already exists and was not made by the setup companion."})
                continue
            _create_table(ctx, eng, container_c, container_s, t, ds, fqn, created)
        main = fqn_of[spec.main]
        if any(s["name"] == main for s in skipped):
            raise StepError(409, f"The sample table {main} already exists and was not made here. Nothing else was created.")
        _content(ctx, spec, meta, ds, main, have, created, skipped)
    if created or skipped:
        ctx.audit("onboarding.sample.load", "sample_content", ds, meta["title"], {"created": len(created), "skipped": len(skipped)})
    return {"loaded": True, "changed": bool(created), "created": created, "skipped": skipped}


def _container(ctx: Ctx, eng: Any, inv: dict[str, dict[str, list[dict]]], ds: str, manifest: list[dict[str, Any]], created: list[dict[str, Any]]) -> tuple[str, str]:
    from app.routers import catalog as cr

    p = ctx.principal
    if hasattr(eng, "create_catalog"):
        cats = _manifest_by(manifest, "catalog")
        cat = cats[0]["name"] if cats else None
        if cat is None:
            cat = _free(f"sample_{ds}", set(inv))
            _http(cr.catalog_create, cr.NewCatalog(name=cat, comment=f"Synthetic {DATASETS[ds]['title']} sample data."), None, p)
            _record(created, "catalog", cat, cat, _href_table(cat))
            _http(cr.tags_set, cr.TagsBody(fqn=cat, tags=[cr.TagItem(key=TAG_KEY, value=ds)]), None, p)
        sch = "demo"
        schemas = _manifest_by(manifest, "schema")
        if not schemas:
            if sch not in inv.get(cat, {}):
                _http(cr.schema_create, cr.NewSchema(catalog=cat, name=sch), None, p)
                _record(created, "schema", f"{cat}.{sch}", f"{cat}.{sch}", _href_table(f"{cat}.{sch}"))
                _http(cr.tags_set, cr.TagsBody(fqn=f"{cat}.{sch}", tags=[cr.TagItem(key=TAG_KEY, value=ds)]), None, p)
            else:
                sch = _free("demo", set(inv.get(cat, {})))
                _http(cr.schema_create, cr.NewSchema(catalog=cat, name=sch), None, p)
                _record(created, "schema", f"{cat}.{sch}", f"{cat}.{sch}", _href_table(f"{cat}.{sch}"))
                _http(cr.tags_set, cr.TagsBody(fqn=f"{cat}.{sch}", tags=[cr.TagItem(key=TAG_KEY, value=ds)]), None, p)
        else:
            sch = schemas[0]["ref"].partition(".")[2]
        return cat, sch
    schemas = _manifest_by(manifest, "schema")
    if schemas:
        cat, _, sch = schemas[0]["ref"].partition(".")
        return cat, sch
    cat = _default_catalog(eng, inv)
    sch = _free(f"sample_{ds}", set(inv.get(cat, {})))
    _http(cr.schema_create, cr.NewSchema(catalog=cat, name=sch), None, p)
    _record(created, "schema", f"{cat}.{sch}", f"{cat}.{sch}", _href_table(f"{cat}.{sch}"))
    _http(cr.comment_set, cr.CommentBody(fqn=f"{cat}.{sch}", text=f"Synthetic sample data ({DATASETS[ds]['title']}) made by the setup companion."), None, p)
    _http(cr.tags_set, cr.TagsBody(fqn=f"{cat}.{sch}", tags=[cr.TagItem(key=TAG_KEY, value=ds)]), None, p)
    return cat, sch


def _default_catalog(eng: Any, inv: dict[str, dict[str, list[dict]]]) -> str:
    from app.routers import catalog as cr

    name = _http(cr._scalar, eng, "select current_database()")
    if name in inv:
        return str(name)
    if not inv:
        raise StepError(409, "This engine has no catalog to put sample data in.")
    return next(iter(inv))


def _create_table(ctx: Ctx, eng: Any, cat: str, sch: str, t: _Table, ds: str, fqn: str, created: list[dict[str, Any]]) -> None:
    from app.routers import catalog as cr

    p = ctx.principal
    _http(cr.table_create, cr.NewTable(catalog=cat, schema=sch, name=t.name, columns=[cr.NewColumn(name=n, type=ty) for n, ty in t.columns]), None, p)
    _record(created, "table", fqn, fqn, _href_table(fqn))
    _http(cr.tags_set, cr.TagsBody(fqn=fqn, tags=[cr.TagItem(key=TAG_KEY, value=ds)]), None, p)  # the tag is what makes the table the sample's: first, so a failed insert still leaves it removable
    values = ", ".join("(" + ", ".join(_lit(v) for v in row) + ")" for row in t.rows)
    _http(eng.execute, f"insert into {_q(cat, sch, t.name)} values {values}", 100000)
    _http(cr.comment_set, cr.CommentBody(fqn=fqn, text=t.comment + " Made by the setup companion."), None, p)


def _content(ctx: Ctx, spec: _Spec, meta: dict[str, str], ds: str, main: str, have: dict[tuple[str, str], dict[str, Any]],
             created: list[dict[str, Any]], skipped: list[dict[str, Any]]) -> None:
    from app.routers import jobs as jobs_router
    from app.routers import queries as queries_router
    from app.routers.ml_permissions import require_level
    from app.stores import dashboards as dashboards_store
    from app.stores import kg as kg_store
    from app.stores import workspace as workspace_store

    p = ctx.principal
    title = meta["title"]
    mq = _q(*main.split("."))

    # saved query
    qname = f"Sample: {title} by {spec.dim}"
    if ("query", qname) not in have:
        sql = f"select {_q(spec.dim)}, count(*) as rows_count, round(sum({_q(spec.measure)}), 2) as total from {mq} group by 1 order by 3 desc"
        q = _http(queries_router.create_query, queries_router.QueryCreate(name=qname, statement=sql, tags=[TAG_KEY]), p)
        _record(created, "query", q["id"], qname, f"/sql?saved={q['id']}")

    # dashboard (a draft: nobody gets a published copy they did not ask for)
    dname = f"Sample: {title} dashboard"
    if ("dashboard", dname) not in have:
        d = _http(lambda: dashboards_store.create(dname, _dashboard_definition(spec, title, main), owner=p["username"]))
        _record(created, "dashboard", d["id"], dname, f"/dashboards/{d['id']}")

    # notebook in the person's home
    nname = f"Sample: {title} notebook"
    if ("notebook", nname) not in have:
        folder = workspace_store.home_for(p["username"])
        _http(require_level, p, "folder", folder, "CAN_EDIT")
        cells = [
            {"id": "intro", "language": "sql", "source": f"-- Synthetic sample data made by the setup companion.\nselect * from {mq} limit 20", "output": None},
            {"id": "agg", "language": "sql", "source": f"select {_q(spec.dim)}, count(*) as rows_count, round(sum({_q(spec.measure)}), 2) as total\nfrom {mq}\ngroup by 1 order by 3 desc", "output": None},
        ]
        try:
            n = workspace_store.create(folder, workspace_store.unique_name(folder, nname), "notebook", "sql", content={"language": "sql", "cells": cells}, owner=p["username"])
        except (ValueError, FileExistsError, LookupError) as e:
            raise StepError(409, f"The sample notebook could not be created: {e}") from e
        _record(created, "notebook", n["id"], nname, f"/workspace/notebook/{n['id']}")

    # job: one SQL task, no schedule (runs only when someone presses Run now)
    jname = f"Sample: {title} row count"
    if ("job", jname) not in have:
        body = jobs_router.JobIn(name=jname, description="Counts the rows of the sample table. Manual only: it never runs by itself. Made by the setup companion.",
                                 tasks=[jobs_router.TaskIn(task_key="count_rows", type="sql", config={"statement": f"select count(*) as row_count from {mq}"})],
                                 tags={TAG_KEY: ds})
        j = _http(jobs_router.create_job, body, p)
        _record(created, "job", str(j["id"]), jname, f"/jobs/{j['id']}")

    # glossary terms
    for tname, definition in spec.terms:
        if ("term", tname) in have:
            continue
        try:
            t = kg_store.create_term(name=tname, definition=definition, synonyms=[], owner=p["username"], status="draft", parent_id=None, actor=p["username"])
        except kg_store.GlossaryError as e:
            skipped.append({"kind": "term", "name": tname, "reason": str(e)})
            continue
        _record(created, "term", t["id"], tname, f"/graph?tab=glossary&term={t['id']}")


# ------------------------------------------------------------------------------------------------------------------------------------------- remove

_ORDER = ("dashboard", "query", "notebook", "job", "term", "table", "schema", "catalog")
_BELOW = {"schema": ("table",), "catalog": ("table", "schema")}  # what a container may not be forgotten before


def remove(ctx: Ctx) -> dict[str, Any]:
    from app.governance import context as governance

    ctx.require("catalog.write")
    manifest = store.sample_manifest()
    removed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    if not manifest:
        return {"loaded": False, "changed": False, "removed": removed, "skipped": skipped}
    with governance.as_principal(ctx.principal):
        for kind in _ORDER:
            for m in [x for x in manifest if x["kind"] == kind]:
                inv = _inventory() if kind in ("table", "schema", "catalog") else {}
                try:
                    if _exists(m, inv):
                        _drop(ctx, m, inv)
                        removed.append({"kind": kind, "name": m["name"]})
                except StepError as e:
                    skipped.append({"kind": kind, "name": m["name"], "reason": str(e)})
                    if e.status == 403 or any(x["kind"] in _BELOW.get(kind, ()) for x in store.sample_manifest()):
                        continue  # refused for lack of a privilege, or still holding sample content that was: it is still the sample's, so it stays listed for someone who can finish
                store.sample_forget(kind, m["ref"])
        left = [m for m in store.sample_manifest() if m["kind"] != "dataset"]
        if not left:
            for m in _manifest_by(store.sample_manifest(), "dataset"):
                store.sample_forget("dataset", m["ref"])
    ctx.audit("onboarding.sample.remove", "sample_content", None, None, {"removed": len(removed), "skipped": len(skipped)})
    return {"loaded": bool(left), "changed": True, "removed": removed, "skipped": skipped}


def _drop(ctx: Ctx, m: dict[str, Any], inv: dict[str, dict[str, list[dict]]]) -> None:
    from app.routers import catalog as cr
    from app.routers import dashboards as dash_router
    from app.routers import jobs as jobs_router
    from app.routers.ml_permissions import require_level
    from app.stores import kg as kg_store
    from app.stores import workspace as workspace_store

    p, kind, ref = ctx.principal, m["kind"], m["ref"]
    if kind == "dashboard":
        _http(dash_router.delete, ref, p)
    elif kind in ("query", "notebook"):
        _http(require_level, p, kind, ref, "CAN_EDIT")
        workspace_store.trash(ref)
        workspace_store.delete_permanently(ref)
    elif kind == "job":
        _http(jobs_router.delete_job, int(ref), p)
    elif kind == "term":
        kg_store.delete_term(ref)
    elif kind == "table":
        cat, sch, tbl = ref.split(".", 2)
        _http(cr.table_drop, cat, sch, tbl, None, p)
    elif kind == "schema":
        cat, _, sch = ref.partition(".")
        _http(cr.schema_drop, cat, sch, None, p)  # refuses a schema that still holds something else
    elif kind == "catalog":
        left = [s for s, ts in inv.get(ref, {}).items() if ts]
        if left:
            raise StepError(409, "The catalog still holds other objects, so it was left in place.")
        _http(cr.catalog_drop, ref, False, None, p)
