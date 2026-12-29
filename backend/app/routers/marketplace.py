# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Marketplace: consume Delta Sharing providers and public open datasets into the DuckDB warehouse.

Provider access uses the open-source `delta-sharing` client (SharingClient, DeltaSharingReader, DataSharingRestClient) on connections made by app.netsafe.
Open datasets are read straight from public https URLs with DuckDB's httpfs extension.
An install never holds the table in memory: it is staged to one parquet file in batches within the limits of app/limits.py (app/marketplace_stage.py) and DuckDB loads that file.
All network-heavy endpoints are plain `def` so FastAPI runs them in its thread pool.
"""
import contextlib
import json
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import delta_sharing
import duckdb
import pandas as pd
import requests
from delta_sharing.protocol import DeltaSharingProfile, Table
from delta_sharing.reader import DeltaSharingReader
from delta_sharing.rest_client import DataSharingRestClient
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from app import marketplace_stage, netsafe
from app.auth import rbac
from app.engines import EngineError, get_engine
from app.engines.duckdb_engine import DB_PATH, DuckDBEngine, duckdb_lock
from app.governance import context as governance
from app.governance import write_access
from app.governance.rewrite import DataPolicyDenied
from app.limits import install_limits
from app.pagination_routes import bounded, paged
from app.paths import data_dir
from app.routers.settings import current_principal, require
from app.sharing import example
from app.stores import catalog as catalog_store
from app.stores import history
from app.stores import marketplace as store
from app.stores.settings import record_audit

router = APIRouter(prefix="/api/marketplace", tags=["marketplace"])
create_provider = require("catalog.write")  # Databricks: CREATE PROVIDER on the metastore, which only a metastore admin holds unless delegated

CATALOG = DB_PATH.stem  # DuckDB names the catalog after the database file: "warehouse"
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
PREVIEW_ROWS = 20
MAX_PROFILE_CHARS = 64_000
STAGING_MAX_AGE_SECONDS = 24 * 3600
_installing: set[str] = set()  # targets with an install running, as lower-case schema.table
_installing_lock = threading.Lock()

# Public datasets, each verified on 2026-10-14 with curl (HTTP 200) and a real DuckDB read of the rows below.
DATASETS: list[dict[str, Any]] = [
    {"id": "nyc-yellow-taxi-2024-01", "name": "NYC yellow taxi trips, January 2024", "publisher": "nyc-tlc", "categories": ["Transportation and logistics"],
     "description": "Every yellow cab trip in New York City for one month: pickup and dropoff times, zones, distances, fares and tips.",
     "source": "NYC Taxi & Limousine Commission", "format": "parquet", "size": "50 MB", "rows": 2964624,
     "license": "NYC open data terms of use", "default_limit": 100000, "default_table": "nyc_yellow_taxi_2024_01",
     "url": "https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2024-01.parquet",
     "page": "https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page"},
    {"id": "nyc-taxi-zones", "name": "NYC taxi zone lookup", "publisher": "nyc-tlc", "categories": ["Transportation and logistics", "Geospatial", "Lookup tables"],
     "description": "Maps the numeric location IDs in the taxi trips to borough, zone name and service zone.",
     "source": "NYC Taxi & Limousine Commission", "format": "csv", "size": "12 KB", "rows": 265,
     "license": "NYC open data terms of use", "default_limit": None, "default_table": "nyc_taxi_zones",
     "url": "https://d37ci6vzurychx.cloudfront.net/misc/taxi_zone_lookup.csv",
     "page": "https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page"},
    {"id": "owid-co2", "name": "CO2 and greenhouse gas emissions", "publisher": "our-world-in-data", "categories": ["Climate and environment", "Economics"],
     "description": "Annual emissions, energy, GDP and population by country since 1750, compiled by Our World in Data.",
     "source": "Our World in Data", "format": "csv", "size": "14 MB", "rows": 50411,
     "license": "CC BY 4.0", "default_limit": None, "default_table": "owid_co2",
     "url": "https://raw.githubusercontent.com/owid/co2-data/master/owid-co2-data.csv",
     "page": "https://github.com/owid/co2-data"},
    {"id": "world-gdp", "name": "Country GDP, 1960 onwards", "publisher": "datahub", "categories": ["Economics"],
     "description": "Gross domestic product in current US dollars by country and year.",
     "source": "World Bank and OECD, via datahub.io", "format": "csv", "size": "560 KB", "rows": 13979,
     "license": "CC BY 4.0", "default_limit": None, "default_table": "world_gdp",
     "url": "https://raw.githubusercontent.com/datasets/gdp/master/data/gdp.csv",
     "page": "https://github.com/datasets/gdp"},
    {"id": "sp500-companies", "name": "S&P 500 companies", "publisher": "datahub", "categories": ["Financial"],
     "description": "Current constituents of the S&P 500 with ticker, sector, sub-industry, headquarters and founding year.",
     "source": "Wikipedia, via datahub.io", "format": "csv", "size": "54 KB", "rows": 503,
     "license": "ODC PDDL 1.0", "default_limit": None, "default_table": "sp500_companies",
     "url": "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv",
     "page": "https://github.com/datasets/s-and-p-500-companies"},
    {"id": "airport-codes", "name": "Airport codes", "publisher": "datahub", "categories": ["Transportation and logistics", "Geospatial", "Travel and tourism"],
     "description": "Airports and heliports worldwide with IATA and ICAO codes, type, elevation, country and coordinates.",
     "source": "OurAirports, via datahub.io", "format": "csv", "size": "8.8 MB", "rows": 86242,
     "license": "ODC PDDL 1.0", "default_limit": None, "default_table": "airport_codes",
     "url": "https://raw.githubusercontent.com/datasets/airport-codes/main/data/airport-codes.csv",
     "page": "https://github.com/datasets/airport-codes"},
    {"id": "palmer-penguins", "name": "Palmer penguins", "publisher": "palmer-station", "categories": ["Science and research"],
     "description": "Size measurements for three penguin species observed on the Palmer Archipelago, Antarctica. A friendly dataset for first queries.",
     "source": "Palmer Station LTER, via seaborn-data", "format": "csv", "size": "13 KB", "rows": 344,
     "license": "CC0 1.0", "default_limit": None, "default_table": "palmer_penguins",
     "url": "https://raw.githubusercontent.com/mwaskom/seaborn-data/master/penguins.csv",
     "page": "https://github.com/allisonhorst/palmerpenguins"},
    {"id": "vega-movies", "name": "Movies", "publisher": "vega-datasets", "categories": ["Media"],
     "description": "About 3,200 films with release date, genre, budget, gross, running time and IMDB and Rotten Tomatoes ratings.",
     "source": "vega-datasets", "format": "json", "size": "1.4 MB", "rows": 3201,
     "license": None, "default_limit": None, "default_table": "vega_movies",
     "url": "https://raw.githubusercontent.com/vega/vega-datasets/main/data/movies.json",
     "page": "https://github.com/vega/vega-datasets"},
    {"id": "rotten-tomatoes-reviews", "name": "Rotten Tomatoes review snippets", "publisher": "hugging-face", "categories": ["Media", "Science and research"],
     "description": "8,530 labelled movie review sentences (positive or negative), the training split of a standard sentiment dataset.",
     "source": "Hugging Face, cornell-movie-review-data/rotten_tomatoes", "format": "parquet", "size": "700 KB", "rows": 8530,
     "license": None, "default_limit": None, "default_table": "rotten_tomatoes_reviews",
     "url": "https://huggingface.co/datasets/cornell-movie-review-data/rotten_tomatoes/resolve/refs%2Fconvert%2Fparquet/default/train/0000.parquet",
     "page": "https://huggingface.co/datasets/cornell-movie-review-data/rotten_tomatoes"},
]

# Organizations that publish the open datasets above. Shown as providers in the marketplace.
PUBLISHERS: list[dict[str, Any]] = [
    {"id": "nyc-tlc", "name": "NYC Taxi & Limousine Commission", "website": "https://www.nyc.gov/site/tlc",
     "about": "The Taxi and Limousine Commission licenses and regulates New York City's medallion taxis, for-hire vehicles, commuter vans and paratransit vehicles, and publishes anonymized trip record data every month."},
    {"id": "our-world-in-data", "name": "Our World in Data", "website": "https://ourworldindata.org",
     "about": "Our World in Data is a project of the Global Change Data Lab. It publishes research and open data on the world's largest problems, from climate change to poverty, with full source documentation."},
    {"id": "datahub", "name": "Datahub Core Datasets", "website": "https://datahub.io",
     "about": "A collection of curated, openly licensed reference datasets maintained on GitHub and published through datahub.io: country indicators, company lists and lookup tables."},
    {"id": "palmer-station", "name": "Palmer Station LTER", "website": "https://pal.lternet.edu",
     "about": "The Palmer Station Long Term Ecological Research program studies the marine ecosystem west of the Antarctic Peninsula. The penguin measurements are distributed through the palmerpenguins and seaborn-data projects."},
    {"id": "vega-datasets", "name": "Vega Datasets", "website": "https://github.com/vega/vega-datasets",
     "about": "Sample datasets bundled with the Vega and Vega-Lite visualization libraries, widely used in tutorials and examples."},
    {"id": "hugging-face", "name": "Hugging Face", "website": "https://huggingface.co",
     "about": "Hugging Face hosts open models and datasets for machine learning. The dataset here is the Parquet conversion of a standard movie review sentiment benchmark."},
]
_READERS = {"parquet": "read_parquet", "csv": "read_csv", "json": "read_json"}


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ident(value: str, what: str) -> str:
    if not IDENT.match(value):
        raise HTTPException(400, f"{what} must start with a letter or underscore and contain only letters, digits and underscores")
    return value


# ---------- delta sharing helpers ----------

def _scrub(message: str, token: str | None = None) -> str:
    message = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._\-~+/=]+", r"\1***", message)
    message = re.sub(r"(https?://[^\s'\"?]+)\?[^\s'\"]+", r"\1?***", message)  # pre-signed file URLs carry their signature in the query
    if token and len(token) >= 8:  # shorter strings would mangle unrelated text
        message = message.replace(token, "***")
    return message[:600]


def _explain(e: Exception, token: str | None = None) -> str:
    """Turn a delta-sharing or network failure into an honest one-line message."""
    if isinstance(e, (requests.ConnectionError, requests.Timeout)):
        host = re.search(r"host='([^']+)'", str(e))
        reason = re.search(r"\[Errno -?\d+\] ([^'\")]+)", str(e))
        timed_out = isinstance(e, requests.Timeout) or "timed out" in str(e).lower()
        return (f"Could not reach {host.group(1) if host else 'the provider'}: "
                f"{'the request timed out' if timed_out else reason.group(1) if reason else 'connection failed'}.")
    text = _scrub(str(e) or type(e).__name__, token)
    low = text.lower()
    if "401" in low or "unauthorized" in low:
        return f"The provider rejected the credentials (HTTP 401). Check the bearerToken in the profile. {text}"
    if "403" in low or "forbidden" in low:
        return f"The provider denied access (HTTP 403). The token may have expired or may not cover this share. {text}"
    if "404" in low or "not found" in low:
        return f"The provider answered 404. Check the endpoint URL and that the share or table exists. {text}"
    return text


def _rest(profile_file: str) -> DataSharingRestClient:
    """REST client for one provider profile. Every connection (the profile endpoint, redirects and the data files a listing names) goes through
    app.netsafe: the address is resolved once, judged and pinned, requests carry a timeout, and the data-file URLs of every listing are judged before
    delta-sharing downloads them. The default client sets no timeout and would retry for about 100 seconds."""
    rest = DataSharingRestClient(DeltaSharingProfile.read_from_file(profile_file), num_retries=2)
    rest._session.trust_env = False
    for scheme in ("http://", "https://"):
        rest._session.mount(scheme, netsafe.SafeAdapter())
    listing = rest.list_files_in_table

    def guarded(*args: Any, **kwargs: Any) -> Any:
        response = listing(*args, **kwargs)
        for url in _file_urls(response):
            netsafe.check_url(url, allow_credentials=False)
        return response

    rest.list_files_in_table = guarded  # type: ignore[method-assign]
    return rest


def _file_urls(response: Any) -> list[str]:
    """Every URL a file listing points at: the parquet-format actions, and any string in the delta-format log lines."""
    urls = [f.url for f in response.add_files]

    def walk(node: Any) -> None:
        if isinstance(node, str):
            if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", node):
                urls.append(node)
        elif isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for line in response.lines or []:
        try:
            walk(json.loads(line))
        except ValueError:
            continue
    return urls


def _client(profile_file: str) -> delta_sharing.SharingClient:
    """SharingClient for browsing, on a guarded REST client."""
    client = delta_sharing.SharingClient(profile_file)
    client._rest_client = _rest(profile_file)
    return client


def _check_endpoint(url: str) -> None:
    """Refuse endpoints the server must never call on a user's behalf: credentials in the URL, and link-local, metadata, loopback and private addresses
    (see app.netsafe; a Delta Sharing server on the same machine or network, such as the reference server of the Provider console, is allowed by listing
    its host in LAKEHOUSE_FETCH_ALLOW_HOSTS)."""
    try:
        netsafe.check_url(url)
    except netsafe.Unresolvable:
        return  # unresolvable names are reported by the client with its own message
    except netsafe.UnsafeTarget as e:
        raise HTTPException(400, f"endpoint {e}.") from e


def _token_of(profile_file: str | None) -> str | None:
    if profile_file is None:
        return None
    try:
        with open(profile_file) as f:
            return json.load(f).get("bearerToken")
    except (OSError, ValueError, AttributeError):
        return None


def _profile_for(provider_id: str, p: dict[str, Any], *, refresh: bool = False) -> tuple[dict[str, Any], str | None]:
    """The provider and its stored profile file (None for the local example). A provider is known to the person who added it and to administrators only (Databricks: a provider is seen by its owner,
    by metastore admins and by whoever holds USE PROVIDER, which is not modelled here), so anyone else gets 404, as for a provider that does not exist. `refresh` is a refresh of
    a table the caller may already modify: it reads that one shared table again, which the caller is allowed to hold a copy of."""
    provider = store.get_provider(provider_id)
    if not provider or not (refresh or _may_use(p, provider)):
        raise HTTPException(404, "Provider not found")
    if provider["endpoint"] == store.EXAMPLE_ENDPOINT:
        return provider, None
    path = store.profile_path(provider_id)
    if not path.exists():
        raise HTTPException(404, "Provider not found")
    _check_endpoint(provider["endpoint"])  # the name may resolve elsewhere now than when the provider was added
    return provider, str(path)


def _table_ref(share: str, schema: str, table: str) -> Table:
    for part in (share, schema, table):
        if not part or "#" in part:
            raise HTTPException(400, "Invalid share, schema or table name")
    return Table(name=table, share=share, schema=schema)


def _metadata(rest: DataSharingRestClient, table: Table, *, delta_format: bool) -> Any:
    """Table metadata in the parquet response format, or with the delta capabilities header for tables that need it."""
    if not delta_format:
        return rest.query_table_metadata(table).metadata
    rest.set_sharing_capabilities_header()
    try:
        return rest.query_table_metadata(table).metadata
    finally:
        rest.remove_sharing_capabilities_header()


def _parse_profile(raw: str | dict) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as e:
            raise HTTPException(400, f"That is not valid JSON ({e.msg} at line {e.lineno}). Paste the contents of the .share profile file.")
    if not isinstance(raw, dict):
        raise HTTPException(400, "A Delta Sharing profile is a JSON object with shareCredentialsVersion, endpoint and bearerToken.")
    missing = [k for k in ("shareCredentialsVersion", "endpoint") if k not in raw]
    if missing:
        raise HTTPException(400, f"The profile is missing {', '.join(missing)}.")
    if not isinstance(raw["endpoint"], str) or not re.match(r"^https?://", raw["endpoint"]):
        raise HTTPException(400, "endpoint must be an http or https URL.")
    for key in ("type", "bearerToken"):
        if key in raw and not isinstance(raw[key], str):
            raise HTTPException(400, f"{key} must be text.")
    _check_endpoint(raw["endpoint"])
    auth_type = raw.get("type", "bearer_token")
    if auth_type == "bearer_token" and not raw.get("bearerToken"):
        raise HTTPException(400, "The profile is missing bearerToken.")
    return raw


def _validate_and_store(name: str | None, profile: dict[str, Any], actor: dict[str, Any]) -> dict[str, Any]:
    token = profile.get("bearerToken")
    if token is not None:
        for known in (k for k in store.list_providers() if _may_use(actor, k)):
            if known["endpoint"] == profile["endpoint"] and _token_of(str(store.profile_path(known["id"]))) == token:
                raise HTTPException(409, f"This profile is already added as '{known['name']}'.")
    provider_id = store.new_provider_id()
    path = store.write_profile(provider_id, profile)
    try:
        shares = _client(str(path)).list_shares()
    except Exception as e:  # the client surfaces HTTP, DNS, TLS and profile errors as many different types
        store.profile_path(provider_id).unlink(missing_ok=True)
        raise HTTPException(400, f"The provider did not accept this profile. {_explain(e, token)}")
    host = re.sub(r"^https?://", "", profile["endpoint"]).split("/")[0]
    provider = store.add_provider(provider_id, (name or "").strip() or host, profile["endpoint"],
                                  profile.get("type", "bearer_token"), profile.get("expirationTime"), actor["username"])
    record_audit(actor["username"], "marketplace.provider.add", "provider", provider_id, provider["name"],
                 {"endpoint": provider["endpoint"], "shares": len(shares)}, actor_id=actor["id"])
    return {**provider, "share_count": len(shares)}


class ProviderIn(BaseModel):
    name: str | None = Field(None, max_length=120)
    profile: str | dict[str, Any]

    @field_validator("profile")
    @classmethod
    def _small(cls, value: str | dict[str, Any]) -> str | dict[str, Any]:
        if len(value if isinstance(value, str) else json.dumps(value)) > MAX_PROFILE_CHARS:
            raise ValueError(f"A Delta Sharing profile is a few hundred characters; this one is longer than {MAX_PROFILE_CHARS:,}")
        return value


@router.get("/providers", **paged("items"))
def list_providers(p: dict[str, Any] = Depends(current_principal)):
    return {"items": [x for x in store.list_providers() if _may_use(p, x)]}


@router.post("/providers")
def add_provider(body: ProviderIn, p: dict[str, Any] = Depends(create_provider)):
    return _validate_and_store(body.name, _parse_profile(body.profile), p)


@router.post("/providers/demo")
def add_demo_provider(p: dict[str, Any] = Depends(create_provider)):
    """Open the built-in Delta Sharing example without sending data or downloading a profile."""
    example.snapshot()
    provider_id, created = store.connect_example(p["username"])
    provider = store.get_provider(provider_id)
    if not provider:
        raise HTTPException(409, "The example provider was removed. Connect it again.")
    if created:
        record_audit(p["username"], "marketplace.provider.add", "provider", provider_id, provider["name"],
                     {"endpoint": provider["endpoint"], "shares": 1}, actor_id=p["id"])
    return {**provider, "share_count": 1}


def _is_admin(p: dict[str, Any]) -> bool:
    return rbac.has_permission(p["id"], "admin.manage")


def _may_use(p: dict[str, Any], provider: dict[str, Any]) -> bool:
    return _is_admin(p) or bool(provider["added_by"] and provider["added_by"] == p["username"])


@router.delete("/providers/{provider_id}")
def delete_provider(provider_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Removing a provider also deletes its stored profile (the token) and stops every refresh of what was installed from it: the person who added it or an administrator."""
    provider = store.get_provider(provider_id)
    if not provider:
        raise HTTPException(404, "Provider not found")
    if not (_is_admin(p) or (provider["added_by"] and provider["added_by"] == p["username"])):
        raise HTTPException(403, "Only the person who added this provider or a workspace administrator can remove it.")
    store.remove_provider(provider_id)
    record_audit(p["username"], "marketplace.provider.remove", "provider", provider_id, provider["name"], actor_id=p["id"])
    return {"id": provider_id, "removed": True}


@router.get("/providers/{provider_id}/tables", **paged("items", ident=("name",)))
def provider_tables(provider_id: str, p: dict[str, Any] = Depends(current_principal)):
    _, path = _profile_for(provider_id, p)
    try:
        tables = [example.TABLE] if path is None else _client(path).list_all_tables()
    except Exception as e:
        raise HTTPException(502, f"Could not list the provider's tables. {_explain(e, _token_of(path))}")
    return {"items": sorted(({"share": t.share, "schema": t.schema, "name": t.name} for t in tables), key=lambda t: (t["share"], t["schema"], t["name"]))}


def _spark_type(t: Any) -> str:
    """Compact label for a Spark SQL JSON type (string or nested dict)."""
    if isinstance(t, str):
        return t
    if not isinstance(t, dict):
        return str(t)
    kind = t.get("type")
    if kind == "array":
        return f"array<{_spark_type(t.get('elementType'))}>"
    if kind == "map":
        return f"map<{_spark_type(t.get('keyType'))},{_spark_type(t.get('valueType'))}>"
    if kind == "struct":
        return "struct<" + ",".join(f"{f['name']}:{_spark_type(f['type'])}" for f in t.get("fields", [])) + ">"
    return str(kind)


def _frame_to_json(df: pd.DataFrame) -> tuple[list[str], list[list[Any]]]:
    parsed = json.loads(df.to_json(orient="split", date_format="iso", default_handler=str))
    return [str(c) for c in parsed["columns"]], parsed["data"]


def _preview_share(path: str | None, ref: Table) -> tuple[Any, pd.DataFrame]:
    if path is None:
        snapshot = example.read(ref)
        return snapshot.metadata, snapshot.rows.slice(0, PREVIEW_ROWS).to_pandas()
    try:
        with contextlib.closing(_rest(path)) as rest:
            try:
                meta = _metadata(rest, ref, delta_format=False)
            except requests.HTTPError as e:
                if e.response is None or e.response.status_code not in (400, 422):
                    raise
                # Tables with newer Delta features (deletion vectors, column mapping) are only served in the delta response format.
                meta = _metadata(rest, ref, delta_format=True)
            return meta, DeltaSharingReader(table=ref, rest_client=rest, limit=PREVIEW_ROWS).to_pandas()
    except Exception as e:
        raise HTTPException(502, f"Could not read the shared table. {_explain(e, _token_of(path))}")


@router.get("/providers/{provider_id}/table", **paged("columns", ident=("name",)))
def table_detail(provider_id: str, share: str, schema: str, table: str, p: dict[str, Any] = Depends(current_principal)):
    """Column list from the table metadata plus a small sample of rows."""
    _, path = _profile_for(provider_id, p)
    meta, sample = _preview_share(path, _table_ref(share, schema, table))
    fields = json.loads(meta.schema_string).get("fields", []) if meta.schema_string else []
    columns = [{"name": f["name"], "type": _spark_type(f["type"]), "nullable": f.get("nullable", True),
                "partition": f["name"] in (meta.partition_columns or [])} for f in fields]
    names, rows = _frame_to_json(sample)
    return {"share": share, "schema": schema, "table": table, "description": meta.description,
            "columns": columns, "preview": {"columns": names, "rows": rows[:PREVIEW_ROWS]}}


# ---------- writing into the warehouse ----------

class InstallIn(BaseModel):
    target_schema: str = "main"
    target_table: str
    mode: Literal["create", "replace"] = "create"
    row_limit: int | None = Field(None, ge=1, le=100_000_000)


def _state(c: duckdb.DuckDBPyConnection, schema: str, table: str) -> tuple[bool, bool]:
    """(the schema exists, a table or view of that name exists) in the warehouse. DuckDB names are case-insensitive."""
    schema_exists = c.execute("select 1 from information_schema.schemata where catalog_name = ? and lower(schema_name) = lower(?)",
                              [CATALOG, schema]).fetchone() is not None
    table_exists = c.execute("select 1 from information_schema.tables where table_catalog = ? and lower(table_schema) = lower(?) and lower(table_name) = lower(?)",
                             [CATALOG, schema, table]).fetchone() is not None
    return schema_exists, table_exists


def _authorize_target(schema: str, table: str, mode: str) -> bool:
    """403 unless the caller may make `schema.table` (CREATE SCHEMA on the catalog when the schema is new, CREATE TABLE on it) or replace it (MODIFY on the existing table
    as well). Runs before anything is downloaded. Returns whether the table exists."""
    try:
        with duckdb_lock(what="a Marketplace install"), DuckDBEngine._connect() as c:
            schema_exists, table_exists = _state(c, schema, table)
    except (duckdb.Error, EngineError) as e:
        raise HTTPException(400, str(e))
    write_access.create_table(CATALOG, schema, table, replace=mode == "replace", schema_exists=schema_exists, table_exists=table_exists)
    return table_exists


def _require_free(schema: str, table: str, mode: str, table_exists: bool) -> None:
    """Fail a create-only install before anything is downloaded when the table name is taken."""
    if mode == "create" and table_exists:
        raise HTTPException(409, f"{schema}.{table} already exists. Choose another name or switch to Replace.")


def _record_owners(actor: dict[str, Any], schema: str, table: str, schema_made: bool, table_made: bool) -> None:
    """Whoever makes a schema or table here owns it, like a CREATE statement (an owner that exists is kept), so table access counts them as its owner afterwards."""
    if actor.get("anonymous") or not actor.get("id"):
        return
    if schema_made:
        catalog_store.set_owner_if_new(f"{CATALOG}.{schema}".lower(), actor["username"])
    if table_made:
        catalog_store.set_owner_if_new(f"{CATALOG}.{schema}.{table}".lower(), actor["username"])


@contextlib.contextmanager
def _exclusive(schema: str, table: str) -> Iterator[None]:
    """One install into a table at a time: a second request for the same target (a double click, a refresh during an install) is 409, not a second download."""
    key = f"{schema}.{table}".lower()
    with _installing_lock:
        if key in _installing:
            raise HTTPException(409, f"An install into {schema}.{table} is already running. Wait for it to finish.")
        _installing.add(key)
    try:
        yield
    finally:
        with _installing_lock:
            _installing.discard(key)


@contextlib.contextmanager
def _staging() -> Iterator[Path]:
    """The parquet file an install is staged in, in a folder of its own under the state directory that is removed afterwards. Folders that a killed process left behind are removed here."""
    root = data_dir("marketplace", "staging")
    for old in root.glob("install-*"):
        try:
            if time.time() - old.stat().st_mtime > STAGING_MAX_AGE_SECONDS:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            continue
    folder = Path(tempfile.mkdtemp(prefix="install-", dir=root))
    try:
        yield folder / "table.parquet"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _stage_share(profile_file: str | None, share: str, schema: str, table: str, row_limit: int | None, dest: Path) -> int:
    """Stage the requested rows within the install limits. Remote providers always use the guarded REST client."""
    ref = _table_ref(share, schema, table)
    try:
        if profile_file is None:
            return example.read(ref).stage(dest, row_limit)
        with contextlib.closing(_rest(profile_file)) as rest:
            return marketplace_stage.copy_table(rest, ref, row_limit, dest)
    except marketplace_stage.Refused as e:
        raise HTTPException(e.status, str(e)) from e


def _write_warehouse_table(staged: Path, schema: str, table: str, mode: str, actor: dict[str, Any]) -> tuple[int, bool]:
    """Materialize a staged parquet file as schema.table in the warehouse in one transaction (a failure leaves no new schema, no half-written table and, on replace, the old table as it was)
    and return the row count and whether the table is new. DuckDB reads the file as a stream. The caller's rights are checked again under the lock, because the answer from before the download may be stale."""
    verb = "create or replace table" if mode == "replace" else "create table"
    target = f"{_q(schema)}.{_q(table)}"
    try:
        with duckdb_lock(what="a Marketplace install"), DuckDBEngine._connect() as c:
            schema_exists, table_exists = _state(c, schema, table)
            write_access.create_table(CATALOG, schema, table, replace=mode == "replace", schema_exists=schema_exists, table_exists=table_exists)
            _require_free(schema, table, mode, table_exists)
            c.execute("begin transaction")
            try:
                c.execute(f"create schema if not exists {_q(schema)}")
                c.execute(f"{verb} {target} as select * from read_parquet({_lit(str(staged))})")
                rows = c.execute(f"select count(*) from {target}").fetchone()[0]
                c.execute("commit")
            except BaseException:
                try:
                    c.execute("rollback")
                except duckdb.Error:
                    pass  # the failed statement already ended the transaction
                raise
    except DataPolicyDenied:
        raise
    except duckdb.CatalogException as e:
        if mode == "create" and "already exists" in str(e):
            raise HTTPException(409, f"{schema}.{table} already exists. Choose another name or switch to Replace.")
        raise HTTPException(400, str(e))
    except (duckdb.Error, EngineError) as e:
        raise HTTPException(400, str(e))
    _record_owners(actor, schema, table, not schema_exists, not table_exists)
    return rows, not table_exists


def _finish_install(*, statement: str, started_at: str, t0: float, rows: int, schema: str, table: str, audit_target: dict[str, Any],
                    actor: dict[str, Any]) -> None:
    history.record(statement=statement, status="FINISHED", error=None, duration_ms=round((time.perf_counter() - t0) * 1000),
                   row_count=rows, truncated=False, engine="duckdb", schema_name=schema, source="Marketplace",
                   user=governance.current_principal()["username"], started_at=started_at)
    record_audit(actor["username"], "marketplace.install", "table", f"{CATALOG}.{schema}.{table}", table, audit_target, actor_id=actor["id"])


def _log_failure(statement: str, started_at: str, t0: float, schema: str, error: str) -> None:
    history.record(statement=statement, status="FAILED", error=error, duration_ms=round((time.perf_counter() - t0) * 1000),
                   row_count=0, truncated=False, engine="duckdb", schema_name=schema, source="Marketplace",
                   user=governance.current_principal()["username"], started_at=started_at)


def _install_share(provider_id: str, share: str, schema: str, table: str, body: InstallIn, actor: dict[str, Any], *, refresh: bool = False) -> dict[str, Any]:
    table_exists = _authorize_target(body.target_schema, body.target_table, body.mode)
    _ident(body.target_schema, "Schema")
    _ident(body.target_table, "Table name")
    provider, path = _profile_for(provider_id, actor, refresh=refresh)
    _require_free(body.target_schema, body.target_table, body.mode, table_exists)
    shared = f"{share}.{schema}.{table}"
    limit_sql = f" limit {body.row_limit}" if body.row_limit else ""
    statement = (f"-- Marketplace: copy {shared} from Delta Sharing provider '{provider['name']}'\n"
                 f"{'create or replace table' if body.mode == 'replace' else 'create table'} "
                 f"{_q(body.target_schema)}.{_q(body.target_table)} as select * from <{shared}>{limit_sql}")
    started_at, t0 = history.now_iso(), time.perf_counter()
    try:
        with _exclusive(body.target_schema, body.target_table), _staging() as staged:
            _stage_share(path, share, schema, table, body.row_limit, staged)
            rows, new_table = _write_warehouse_table(staged, body.target_schema, body.target_table, body.mode, actor)
    except (HTTPException, DataPolicyDenied) as e:
        _log_failure(statement, started_at, t0, body.target_schema, str(getattr(e, "detail", e)))
        raise
    except Exception as e:
        message = f"Could not read the shared table. {_explain(e, _token_of(path))}"
        _log_failure(statement, started_at, t0, body.target_schema, message)
        raise HTTPException(502, message)
    _finish_install(statement=statement, started_at=started_at, t0=t0, rows=rows, schema=body.target_schema, actor=actor,
                    table=body.target_table, audit_target={"provider": provider["name"], "shared_table": shared, "rows": rows})
    return {"catalog": CATALOG, **store.record_install(kind="delta_share", provider_id=provider_id, provider_name=provider["name"], source=shared,
                                share=share, schema_name=schema, table_name=table, local_schema=body.target_schema,
                                local_table=body.target_table, row_limit=body.row_limit, rows=rows, installed_by=actor["username"], new_table=new_table)}


class ShareInstallIn(InstallIn):
    share: str
    schema_name: str = Field(alias="schema")
    table: str


@router.post("/providers/{provider_id}/install")
def install_shared_table(provider_id: str, body: ShareInstallIn, p: dict[str, Any] = Depends(current_principal)):
    return _install_share(provider_id, body.share, body.schema_name, body.table, body, p)


# ---------- open datasets ----------

def _dataset(dataset_id: str) -> dict[str, Any]:
    for d in DATASETS:
        if d["id"] == dataset_id:
            return d
    raise HTTPException(404, "Unknown dataset")


def _http_connection() -> duckdb.DuckDBPyConnection:
    """In-memory DuckDB with httpfs, kept separate from the warehouse so downloads never hold its lock."""
    c = duckdb.connect(":memory:")
    try:
        c.execute("install httpfs")
        c.execute("load httpfs")
    except duckdb.Error as e:
        c.close()
        raise HTTPException(502, f"DuckDB could not load its httpfs extension, which needs a one-time download. {e}")
    return c


def _source_sql(d: dict[str, Any]) -> str:
    return f"{_READERS[d['format']]}({_lit(d['url'])})"


@router.get("/datasets", **bounded("fixed catalogue of open datasets and publishers (DATASETS, PUBLISHERS)"))
def list_datasets():
    return {"items": DATASETS, "publishers": PUBLISHERS}


@router.get("/datasets/{dataset_id}/preview", **bounded("columns of one catalogue dataset and a sample of at most PREVIEW_ROWS rows"))
def preview_dataset(dataset_id: str):
    d = _dataset(dataset_id)
    c = _http_connection()
    try:
        schema = c.execute(f"describe select * from {_source_sql(d)}").fetchall()
        sample = c.execute(f"select * from {_source_sql(d)} limit {PREVIEW_ROWS}").df()
    except duckdb.Error as e:
        raise HTTPException(502, f"DuckDB could not read {d['url']}. {e}")
    finally:
        c.close()
    names, rows = _frame_to_json(sample)
    return {"columns": [{"name": r[0], "type": r[1]} for r in schema], "preview": {"columns": names, "rows": rows}}


def _stage_dataset(d: dict[str, Any], row_limit: int | None, dest: Path) -> int:
    """Write the rows of an open dataset (at most `row_limit`) to the parquet file `dest` with DuckDB, which streams them, and return how many. A dataset over the row ceiling is refused."""
    _, max_rows = install_limits()
    c = _http_connection()
    try:
        rows = c.execute(f"copy (select * from {_source_sql(d)} limit {min(row_limit or max_rows + 1, max_rows + 1)}) to {_lit(str(dest))} (format parquet)").fetchone()[0]
    finally:
        c.close()
    if rows > max_rows:
        raise HTTPException(413, f"'{d['name']}' has more than {max_rows:,} rows, which is over the install limit. Set row_limit to copy only the first rows, "
                                 "or raise LAKEHOUSE_MAX_INSTALL_ROWS on the server.")
    return rows


def _install_dataset(d: dict[str, Any], body: InstallIn, actor: dict[str, Any]) -> dict[str, Any]:
    table_exists = _authorize_target(body.target_schema, body.target_table, body.mode)
    _ident(body.target_schema, "Schema")
    _ident(body.target_table, "Table name")
    _require_free(body.target_schema, body.target_table, body.mode, table_exists)
    limit_sql = f" limit {body.row_limit}" if body.row_limit else ""
    verb = "create or replace table" if body.mode == "replace" else "create table"
    statement = (f"-- Marketplace: copy open dataset '{d['name']}'\n{verb} {_q(body.target_schema)}.{_q(body.target_table)} "
                 f"as select * from {_source_sql(d)}{limit_sql}")
    started_at, t0 = history.now_iso(), time.perf_counter()
    try:
        with _exclusive(body.target_schema, body.target_table), _staging() as staged:
            _stage_dataset(d, body.row_limit, staged)
            rows, new_table = _write_warehouse_table(staged, body.target_schema, body.target_table, body.mode, actor)
    except (HTTPException, DataPolicyDenied) as e:
        _log_failure(statement, started_at, t0, body.target_schema, str(getattr(e, "detail", e)))
        raise
    except duckdb.Error as e:
        message = f"DuckDB could not read {d['url']}. {e}"
        _log_failure(statement, started_at, t0, body.target_schema, message)
        raise HTTPException(502, message)
    _finish_install(statement=statement, started_at=started_at, t0=t0, rows=rows, schema=body.target_schema, actor=actor,
                    table=body.target_table, audit_target={"dataset": d["id"], "url": d["url"], "rows": rows})
    return {"catalog": CATALOG, **store.record_install(kind="open_dataset", provider_id=None, provider_name=d["name"], source=d["id"],
                                share=None, schema_name=None, table_name=None, local_schema=body.target_schema,
                                local_table=body.target_table, row_limit=body.row_limit, rows=rows, installed_by=actor["username"], new_table=new_table)}


@router.post("/datasets/{dataset_id}/install")
def install_dataset(dataset_id: str, body: InstallIn, p: dict[str, Any] = Depends(current_principal)):
    return _install_dataset(_dataset(dataset_id), body, p)


# ---------- installed tables ----------

@router.get("/limits")
def install_ceilings(p: dict[str, Any] = Depends(current_principal)):
    """What one install may copy (LAKEHOUSE_MAX_INSTALL_MB and LAKEHOUSE_MAX_INSTALL_ROWS), so the dialog can say so before a table is refused."""
    max_bytes, max_rows = install_limits()
    return {"max_mb": max_bytes // (1024 * 1024), "max_rows": max_rows}


@router.get("/warehouse/schemas", **paged("schemas"))
def warehouse_schemas(p: dict[str, Any] = Depends(current_principal)):
    """The schemas of the warehouse the caller may browse."""
    try:
        schemas = get_engine("duckdb").schemas()
    except EngineError as e:
        raise HTTPException(400, str(e))
    names = sorted(s["schema"] for s in schemas if s["catalog"] == CATALOG)
    seen = rbac.visible(p["id"], "schema", [f"{CATALOG}.{n}".lower() for n in names])
    return {"catalog": CATALOG, "schemas": [n for n in names if f"{CATALOG}.{n}".lower() in seen]}


@router.get("/installed", **paged("items"))
def list_installed(p: dict[str, Any] = Depends(current_principal)):
    """The installed tables the caller may browse (CAN_VIEW on the local table)."""
    items = store.list_installed()
    seen = rbac.visible(p["id"], "table", [f"{CATALOG}.{i['local_schema']}.{i['local_table']}".lower() for i in items])
    items = [i for i in items if f"{CATALOG}.{i['local_schema']}.{i['local_table']}".lower() in seen]
    present: set[tuple[str, str]] = set()
    if items:
        try:
            res = get_engine("duckdb").execute(
                f"select table_schema, table_name from information_schema.tables where table_catalog = {_lit(CATALOG)}", 100000)
            present = {(r[0], r[1]) for r in res.rows}
        except EngineError as e:
            raise HTTPException(400, str(e))
    provider_ids = {p["id"] for p in store.list_providers()}
    for i in items:
        i["catalog"] = CATALOG
        i["table_exists"] = (i["local_schema"], i["local_table"]) in present
        i["provider_available"] = i["kind"] == "open_dataset" or i["provider_id"] in provider_ids
    return {"items": items}


@router.post("/installed/{install_id}/refresh")
def refresh_installed(install_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Copy the source again with the settings used the first time, replacing the local table. Runs as the caller, who needs MODIFY on the table (CREATE TABLE and
    CREATE SCHEMA when it or its schema is gone), whoever installed it first."""
    rec = store.get_install(install_id)
    if not rec:
        raise HTTPException(404, "Installed table not found")
    _authorize_target(rec["local_schema"], rec["local_table"], "replace")
    body = InstallIn(target_schema=rec["local_schema"], target_table=rec["local_table"], mode="replace", row_limit=rec["row_limit"])
    if rec["kind"] == "open_dataset":
        return _install_dataset(_dataset(rec["source"]), body, p)
    if not rec["provider_id"] or not store.get_provider(rec["provider_id"]):
        raise HTTPException(409, "The provider this table came from has been removed, so it cannot be refreshed.")
    return _install_share(rec["provider_id"], rec["share"], rec["schema_name"], rec["table_name"], body, p, refresh=True)


@router.delete("/installed/{install_id}")
def forget_installed(install_id: str, p: dict[str, Any] = Depends(current_principal)):
    """Stop tracking the table (it stays in the warehouse): the person who installed it, an administrator, or anyone who holds MANAGE on the table."""
    rec = store.get_install(install_id)
    if not rec:
        raise HTTPException(404, "Installed table not found")
    if not (_is_admin(p) or (rec["installed_by"] and rec["installed_by"] == p["username"])):
        write_access.manage_table(CATALOG, rec["local_schema"], rec["local_table"])
    store.forget_install(install_id)
    return {"id": install_id, "removed": True}
