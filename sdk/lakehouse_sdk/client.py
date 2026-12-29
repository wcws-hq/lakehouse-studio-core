# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client`: a thin hand-written layer over the HTTP API.

Authentication is an API token (`Authorization: Bearer lks_...`), OAuth client credentials of a service principal (`client_id` and `client_secret`, exchanged lazily at
`/oidc/v1/token` for one-hour access tokens that are refreshed by themselves, see `oauth.py`), a person's browser sign-in (`refresh_token` from `oauth_browser.login`, refreshed
the same way and acting as that person), or a session cookie from `login`. The environment is chosen with
the `/__env/<slug>` path prefix the control-plane proxy understands: an unknown name is a 404, never a silent fall back to the
default environment. The generated, fully typed client for every route is available as `Client.api` and shares this client's
connection, credentials and environment.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from json import loads as json_loads
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from . import config
from ._version import __version__
from .errors import ApiError, ConnectionFailed, LakehouseError, MfaRequired, NotFound, api_error
from .oauth import ClientCredentials, TokenStore, UserCredentials

SESSION_COOKIE = "lh_session"  # the cookie the server sets on sign-in
_ACTIVE = {"pending", "running"}  # run states that are not final, for dbt runs and job runs alike
_CONTROL_PLANE = ("/api/environments", "/api/account")
DEFAULT_TIMEOUT = httpx.Timeout(30.0, read=600.0)
STREAM_TIMEOUT = httpx.Timeout(30.0, read=None)


@dataclass
class QueryResult:
    columns: list[str]
    types: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    duration_ms: int
    statement_id: str
    governed: bool = False
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def to_dicts(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, row)) for row in self.rows]

    def __iter__(self) -> Iterator[list[Any]]:
        return iter(self.rows)

    def __len__(self) -> int:
        return len(self.rows)


def _token_body(**fields: Any) -> dict[str, Any]:
    """A create or rotate body: only the fields that were chosen. The false switches are left out so the server's defaults apply."""
    return {k: v for k, v in fields.items() if v is not None and v is not False}


def _seg(value: str) -> str:
    return quote(value, safe="")


def _param(value: Any) -> dict[str, Any]:
    """A bind parameter for `:name` markers in a statement: numbers become number widgets, everything else text; a dict is sent as is."""
    if isinstance(value, dict):
        return value
    if isinstance(value, bool):
        return {"type": "text", "value": str(value).lower()}
    return {"type": "number" if isinstance(value, (int, float)) else "text", "value": str(value)}


class Client:
    def __init__(self, url: str = config.DEFAULT_URL, *, token: str | None = None, client_id: str | None = None, client_secret: str | None = None, refresh_token: str | None = None,
                 token_store: TokenStore | None = None, env: str | None = None, session_cookie: str | None = None, session: str | None = None,
                 timeout: httpx.Timeout | float | None = DEFAULT_TIMEOUT, verify: bool = True, transport: httpx.BaseTransport | None = None) -> None:
        self.url = config.normalize_url(url)
        self.token = token or None
        self.client_id = client_id or None
        self.user_oauth = bool(refresh_token)  # signed in as a person in the browser (`oauth_browser.login`): acts as them with the access tokens a refresh token yields
        if bool(self.client_id) != bool(client_secret):
            raise config.ConfigError("OAuth client credentials need both a client id and a client secret")
        if self.token and self.client_id:
            raise config.ConfigError("give an API token or OAuth client credentials, not both")
        if refresh_token and (self.token or self.client_id):
            raise config.ConfigError("give a browser sign-in (refresh_token) or an API token or OAuth client credentials, not both")
        self._env = env or None
        parts = urlsplit(self.url)
        headers = {"User-Agent": f"lakehouse-sdk/{__version__}", "Accept": "application/json",
                   "Origin": f"{parts.scheme}://{parts.netloc}"}  # the server's cross-site check accepts its own origin on state-changing calls
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        auth: httpx.Auth | None = None  # the OAuth token is fetched with the first request, from the server's own URL
        if self.client_id and client_secret:
            auth = ClientCredentials(self.url, self.client_id, client_secret)
        elif refresh_token:
            auth = UserCredentials(self.url, refresh_token, store=token_store)
        self._http = httpx.Client(base_url=self._base(), headers=headers, timeout=timeout, verify=verify, transport=transport, follow_redirects=False, auth=auth)
        if session and not self.token and not self.client_id and not refresh_token:
            self._http.cookies.set(session_cookie or SESSION_COOKIE, session, domain=parts.hostname or "")
        self._generated: Any = None
        self._docintel: Any = None
        self._rbac: Any = None
        self._access_requests: Any = None
        self._diagnostics: Any = None
        self._ai_governance: Any = None
        self._lakebase: Any = None

    # ------------------------------------------------------------------ construction

    @classmethod
    def from_config(cls, *, profile: str | None = None, url: str | None = None, env: str | None = None, token: str | None = None,
                    client_id: str | None = None, client_secret: str | None = None, **kwargs: Any) -> "Client":
        """Arguments, then LAKEHOUSE_URL / LAKEHOUSE_ENV / LAKEHOUSE_TOKEN / LAKEHOUSE_CLIENT_ID / LAKEHOUSE_CLIENT_SECRET / LAKEHOUSE_PROFILE, then the saved profile, then the defaults.
        The credential comes from the highest of those with one; where a source has an API token and client credentials, the token is used (`config.resolve`). A profile that
        holds a browser sign-in (`lakehouse login --browser`) is used when nothing else gives a credential; its refresh token is kept up to date in the profile as it rotates."""
        s = config.resolve(profile, url, env, token, client_id, client_secret)
        store = config.ProfileStore(s.profile, s.url) if s.refresh_token else None
        return cls(s.url, token=s.token, client_id=s.client_id, client_secret=s.client_secret, refresh_token=s.refresh_token, token_store=store, env=s.env,
                   session_cookie=s.session_cookie, session=s.session, **kwargs)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------ environment and generated client

    def _base(self) -> str:
        return f"{self.url}/__env/{quote(self._env, safe='')}" if self._env else self.url

    def _target(self, path: str) -> str:
        """What to request for `path`. The control plane (environments, account) is not per environment and the proxy does not
        accept the `/__env/<slug>` prefix on it, so those routes use the bare server URL."""
        return self.url + path if path.startswith(_CONTROL_PLANE) else path

    @property
    def env(self) -> str | None:
        """The environment calls go to; None means the server's default environment."""
        return self._env

    @env.setter
    def env(self, slug: str | None) -> None:
        self._env = slug or None
        self._http.base_url = httpx.URL(self._base())

    @property
    def api(self) -> Any:
        """The generated client (`lakehouse_sdk._generated.lakehouse_api`) bound to this connection: pass it as `client=` to any
        function under `lakehouse_sdk._generated.lakehouse_api.api`. It follows `env` changes because it shares the HTTP client."""
        if self._generated is None:
            from ._generated.lakehouse_api import AuthenticatedClient  # imported on first use: it is a large package
            self._generated = AuthenticatedClient(base_url=self._base(), token=self.token or "", raise_on_unexpected_status=True)
            self._generated.set_httpx_client(self._http)
        return self._generated

    @property
    def docintel(self) -> Any:
        """Document Intelligence: projects, documents, parse, extract, classify, decide, process, schemas, review, evaluation and batches (`lakehouse_sdk.docintel.DocIntel`)."""
        if self._docintel is None:
            from .docintel import DocIntel
            self._docintel = DocIntel(self)
        return self._docintel

    @property
    def rbac(self) -> Any:
        """Roles, assignments, explanations, access reviews, approvals and config as code (`lakehouse_sdk.rbac.Rbac`)."""
        if self._rbac is None:
            from .rbac import Rbac
            self._rbac = Rbac(self)
        return self._rbac

    @property
    def access_requests(self) -> Any:
        """Requests for access from the public request form: list, get, approve, decline (`lakehouse_sdk.access_requests.AccessRequests`)."""
        if self._access_requests is None:
            from .access_requests import AccessRequests
            self._access_requests = AccessRequests(self)
        return self._access_requests

    @property
    def diagnostics(self) -> Any:
        """Grouped errors, request activity, traces and per-person timelines (`lakehouse_sdk.diagnostics.Diagnostics`)."""
        if self._diagnostics is None:
            from .diagnostics import Diagnostics
            self._diagnostics = Diagnostics(self)
        return self._diagnostics

    @property
    def ai_governance(self) -> Any:
        """AI governance templates, assignments, the effective policy, prompt tests, AI activity and encryption of AI content (`lakehouse_sdk.ai_governance.AiGovernance`)."""
        if self._ai_governance is None:
            from .ai_governance import AiGovernance
            self._ai_governance = AiGovernance(self)
        return self._ai_governance

    @property
    def lakebase(self) -> Any:
        """The managed PostgreSQL instances: databases, extensions, backups and restore, database credentials, activity and the Data API (`lakehouse_sdk.lakebase.Lakebase`)."""
        if self._lakebase is None:
            from .lakebase import Lakebase
            self._lakebase = Lakebase(self)
        return self._lakebase

    def session(self) -> tuple[str, str] | None:
        """The (cookie name, value) of the signed-in session, if `login` ran on this client."""
        value = self._http.cookies.get(SESSION_COOKIE)
        return (SESSION_COOKIE, value) if value else None

    # ------------------------------------------------------------------ transport

    @staticmethod
    def _error(r: httpx.Response) -> ApiError:
        try:
            body = r.json()
        except ValueError:
            body = None
        return api_error(r.status_code, body, r.text, {k.lower(): v for k, v in r.headers.items()})

    def _unreachable(self, e: httpx.HTTPError) -> ConnectionFailed:
        return ConnectionFailed(f"cannot reach {self.url}: {e or type(e).__name__}")

    def request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None, data: dict[str, Any] | None = None,
                files: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
                timeout: httpx.Timeout | float | None | object = httpx.USE_CLIENT_DEFAULT) -> httpx.Response:
        """One call (`data` and `files` make it a multipart form). Raises `AuthError`, `PermissionDenied`, `NotFound`, `ConfirmationRequired` or `ApiError` on an error status and
        `ConnectionFailed` when the server cannot be reached."""
        try:
            r = self._http.request(method, self._target(path), params=_clean(params), json=json, data=data, files=files, headers=headers, timeout=timeout)
        except httpx.HTTPError as e:
            raise self._unreachable(e) from e
        if r.is_error:
            raise self._error(r)
        return r

    def call(self, method: str, path: str, **kwargs: Any) -> Any:
        """`request`, then the decoded JSON body (None when the answer has no body)."""
        r = self.request(method, path, **kwargs)
        return r.json() if r.content else None

    def page(self, path: str, *, params: dict[str, Any] | None = None, items: str | None = None, page_size: int | None = None,
             page_token: str | None = None) -> tuple[list[Any], str | None]:
        """One page of a list route as (items, next_page_token); the token is None on the last page. `items` names the list inside an object answer (`items`, `runs`, ...);
        left out it is found by itself: the answer itself when it is a JSON array, else the `items` key or the only list in the object. A bare array carries its token in the
        `X-Next-Page-Token` response header, an object in `next_page_token`."""
        query = {**(params or {}), "page_size": page_size, "page_token": page_token}
        r = self.request("GET", path, params=query)
        body = r.json() if r.content else None
        token = r.headers.get("x-next-page-token")
        if isinstance(body, list):
            return body, token or None
        if not isinstance(body, dict):
            raise LakehouseError(f"{path} did not answer a list")
        key = items or ("items" if isinstance(body.get("items"), list) else next((k for k, v in body.items() if isinstance(v, list)), None))
        if key is None or not isinstance(body.get(key), list):
            raise LakehouseError(f"{path} did not answer a list: name it with items=")
        return body[key], body.get("next_page_token") or token or None

    def paginate(self, path: str, *, params: dict[str, Any] | None = None, items: str | None = None, page_size: int | None = None,
                 max_items: int | None = None) -> Iterator[Any]:
        """Every item of a list route, one page at a time, following `next_page_token` until it is absent (and stopping after `max_items`, when given).
        The pages are requested lazily: breaking out of the loop stops the requests."""
        token: str | None = None
        seen = 0
        while True:
            page, token = self.page(path, params=params, items=items, page_size=page_size, page_token=token)
            for item in page:
                if max_items is not None and seen >= max_items:
                    return
                seen += 1
                yield item
            if not token:
                return

    def list_all(self, path: str, *, params: dict[str, Any] | None = None, items: str | None = None, page_size: int | None = None,
                 max_items: int | None = None) -> list[Any]:
        """`paginate` collected into a list."""
        return list(self.paginate(path, params=params, items=items, page_size=page_size, max_items=max_items))

    @contextmanager
    def _stream(self, method: str, path: str, *, json: Any = None, params: dict[str, Any] | None = None,
                headers: dict[str, str] | None = None) -> Iterator[httpx.Response]:
        try:
            with self._http.stream(method, self._target(path), params=_clean(params), json=json, headers=headers, timeout=STREAM_TIMEOUT) as r:
                if r.is_error:
                    r.read()
                    raise self._error(r)
                yield r
        except httpx.HTTPError as e:
            raise self._unreachable(e) from e

    def _events(self, method: str, path: str, *, json: Any = None, params: dict[str, Any] | None = None) -> Iterator[tuple[str, Any]]:
        """Server-sent events as (event name, decoded data)."""
        with self._stream(method, path, json=json, params=params, headers={"Accept": "text/event-stream"}) as r:
            event, data = "message", []
            for line in r.iter_lines():
                if line == "":
                    if data:
                        text = "\n".join(data)
                        try:
                            yield event, json_loads(text)
                        except ValueError:
                            yield event, text
                    event, data = "message", []
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].removeprefix(" "))

    # ------------------------------------------------------------------ server and session

    def health(self) -> dict[str, Any]:
        """Public. The proxy's own answer: {"status": "ok", ...}."""
        return self.call("GET", "/api/health")

    def about(self) -> dict[str, Any]:
        """Name, version and license of the server (needs sign-in when authentication is on)."""
        return self.call("GET", "/api/about")

    def auth_status(self) -> dict[str, Any]:
        """Public. `mode` (enabled or disabled), `setup_required`, `authenticated` and the `user` when there is one."""
        return self.call("GET", "/api/auth/status")

    def whoami(self) -> dict[str, Any]:
        """The signed-in user: username, roles, groups and permissions in the selected environment."""
        return self.call("GET", "/api/auth/me")

    def login(self, username: str, password: str) -> dict[str, Any]:
        """Password sign-in; the session cookie stays on this client (see `session()`). Raises `MfaRequired` for an account with a
        second factor, `AuthError` for a wrong password."""
        body = self.call("POST", "/api/auth/login", json={"username": username, "password": password})
        if isinstance(body, dict) and body.get("mfa_required"):
            raise MfaRequired(body["mfa_token"], list(body.get("methods") or []))
        return body

    def login_mfa(self, mfa_token: str, code: str) -> dict[str, Any]:
        """Second step after `MfaRequired`: an authenticator code or an unused recovery code."""
        return self.call("POST", "/api/auth/login/mfa", json={"mfa_token": mfa_token, "code": code})

    def logout(self) -> None:
        self.call("POST", "/api/auth/logout")

    # ------------------------------------------------------------------ SQL

    def query(self, sql: str, *, engine: str | None = None, schema: str | None = None, limit: int = 1000,
              params: dict[str, Any] | None = None, source: str = "SDK") -> QueryResult:
        """Runs one statement through the governed engine and waits for the rows (the server answers when it finishes).
        `limit` caps the rows returned (1 to 100000); `result.truncated` says when more existed. `params` fill `:name` markers."""
        body: dict[str, Any] = {"statement": sql, "row_limit": limit, "source": source}
        if engine:
            body["engine"] = engine
        if schema:
            body["schema_name"] = schema
        if params:
            body["params"] = {k: _param(v) for k, v in params.items()}
        r = self.call("POST", "/api/sql/execute", json=body)
        return QueryResult(columns=[c["name"] for c in r["columns"]], types=[c.get("type", "") for c in r["columns"]], rows=r["rows"],
                           row_count=r["row_count"], truncated=r["truncated"], duration_ms=r["duration_ms"], statement_id=r["statement_id"],
                           governed=bool(r.get("governed")), raw=r)

    def export(self, sql: str, path: str | Path, *, format: str = "csv", engine: str | None = None, schema: str | None = None,
               max_rows: int | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Writes the full result of a read-only statement to `path` (formats: see `export_formats`). Returns {path, bytes, truncated, statement_id}."""
        body: dict[str, Any] = {"statement": sql, "format": format}
        if engine:
            body["engine"] = engine
        if schema:
            body["schema_name"] = schema
        if max_rows:
            body["max_rows"] = max_rows
        if params:
            body["params"] = {k: _param(v) for k, v in params.items()}
        target = Path(path)
        written = 0
        with self._stream("POST", "/api/export/query", json=body, headers={"Accept": "*/*"}) as r:
            partial = target.with_name(target.name + ".part")
            try:
                with partial.open("wb") as f:
                    for chunk in r.iter_bytes():
                        written += f.write(chunk)
                partial.replace(target)
            except BaseException:
                partial.unlink(missing_ok=True)
                raise
            return {"path": str(target), "bytes": written, "truncated": r.headers.get("x-export-truncated") == "true",
                    "statement_id": r.headers.get("x-export-statement-id")}

    def export_formats(self) -> dict[str, Any]:
        return self.call("GET", "/api/export/formats")

    # ------------------------------------------------------------------ catalog

    def engines(self) -> dict[str, Any]:
        """{"default": name, "engines": [...]}"""
        return self.call("GET", "/api/catalog/engines")

    def catalog_list(self, path: str | None = None, *, engine: str | None = None) -> list[dict[str, Any]]:
        """Children of `path`: nothing lists catalogs, `catalog` its schemas, `catalog.schema` its tables, views, volumes and functions.
        Every entry has `name`, `fqn`, `kind`, `owner` and `comment`."""
        params = {"engine": engine}
        parts = _fqn(path, 2) if path else []
        if not parts:
            tree = self.call("GET", "/api/catalog/tree", params=params)
            return [{"name": c["name"], "fqn": c["name"], "kind": "catalog", "owner": c.get("owner"), "comment": None} for c in tree["catalogs"]]
        if len(parts) == 1:
            info = self.call("GET", f"/api/catalog/catalogs/{_seg(parts[0])}", params=params)
            return [{"name": s["name"], "fqn": s["fqn"], "kind": "schema", "owner": s.get("owner"), "comment": s.get("comment")} for s in info["schemas"]]
        info = self.call("GET", f"/api/catalog/schemas/{_seg(parts[0])}/{_seg(parts[1])}", params=params)
        tables = info["tables"]
        token = info.get("next_page_token")
        while token:  # a schema with many tables pages them: volumes and functions come whole with the first answer
            more = self.call("GET", f"/api/catalog/schemas/{_seg(parts[0])}/{_seg(parts[1])}", params={**(params or {}), "page_token": token})
            tables += more["tables"]
            token = more.get("next_page_token")
        out = [{"name": t["name"], "fqn": t["fqn"], "kind": str(t["kind"]).lower(), "owner": t.get("owner"), "comment": t.get("comment")} for t in tables]
        out += [{"name": v["name"], "fqn": v["fqn"], "kind": "volume", "owner": v.get("owner"), "comment": v.get("comment")} for v in info["volumes"]]
        out += [{"name": f["name"], "fqn": f["fqn"], "kind": "function", "owner": f.get("owner"), "comment": f.get("comment")} for f in info["functions"]]
        return out

    def catalog_describe(self, fqn: str, *, engine: str | None = None) -> dict[str, Any]:
        """Everything the catalog page shows for a catalog, schema, table, view, volume or function. The result carries `kind`."""
        parts = _fqn(fqn, 3)
        params = {"engine": engine}
        if len(parts) == 1:
            return {**self.call("GET", f"/api/catalog/catalogs/{_seg(parts[0])}", params=params), "kind": "catalog"}
        if len(parts) == 2:
            return {**self.call("GET", f"/api/catalog/schemas/{_seg(parts[0])}/{_seg(parts[1])}", params=params), "kind": "schema"}
        kind = self.call("GET", "/api/catalog/kind", params={"fqn": ".".join(parts), "engine": engine})["kind"]
        c, s, n = (_seg(p) for p in parts)
        route = {"volume": f"/api/catalog/volumes/{c}/{s}/{n}", "function": f"/api/catalog/functions/{c}/{s}/{n}"}.get(kind, f"/api/catalog/table/{c}/{s}/{n}")
        return {**self.call("GET", route, params=params), "kind": kind}

    # ------------------------------------------------------------------ dbt

    def dbt_start(self, command: str = "build", *, select: str | None = None, exclude: str | None = None, full_refresh: bool = False,
                  vars: str | None = None, threads: int | None = None) -> dict[str, Any]:
        """Starts a dbt command on the server (seed, snapshot, run, test, build, compile, ...). Returns the run record (`id`, `status`)."""
        body = {"command": command, "select": select, "exclude": exclude, "full_refresh": full_refresh, "vars": vars, "threads": threads}
        return self.call("POST", "/api/dbt/runs", json={k: v for k, v in body.items() if v not in (None, False)})

    def dbt_get(self, run_id: int) -> dict[str, Any]:
        """A run with its log and per-node results."""
        return self.call("GET", f"/api/dbt/runs/{run_id}")

    def dbt_cancel(self, run_id: int) -> None:
        self.call("POST", f"/api/dbt/runs/{run_id}/cancel")

    def dbt_stream(self, run_id: int, *, start: int = 0) -> Iterator[tuple[str, Any]]:
        """Server-sent events of a run: `log` ({lines, next}), `status` ({status, progress}) and a final `done` (the run record)."""
        return self._events("GET", f"/api/dbt/runs/{run_id}/stream", params={"start": start})

    def dbt_wait(self, run_id: int, *, poll_interval: float = 1.0, on_log: Callable[[list[str]], None] | None = None) -> dict[str, Any]:
        """Polls until the run ends, passing new log lines to `on_log`. Returns the final run record."""
        seen = 0
        while True:
            run = self.dbt_get(run_id)
            lines = run["log"].split("\n") if run.get("log") else []
            if on_log and len(lines) > seen:
                on_log(lines[seen:])
            seen = len(lines)
            if run["status"] not in _ACTIVE:
                return run
            time.sleep(poll_interval)

    # ------------------------------------------------------------------ jobs

    def jobs_list(self, *, q: str | None = None, kind: str | None = None) -> list[dict[str, Any]]:
        return self.list_all("/api/jobs", params={"q": q, "kind": kind})

    def job_get(self, job_id: int) -> dict[str, Any]:
        return self.call("GET", f"/api/jobs/{job_id}")

    def find_job(self, ref: str) -> dict[str, Any]:
        """A job by id or by name (exact, case-insensitive, or the only name that contains `ref`)."""
        if ref.isdigit():
            return self.job_get(int(ref))
        found = self.jobs_list(q=ref)
        exact = [j for j in found if j["name"].lower() == ref.lower()]
        if len(exact) == 1 or len(found) == 1:
            return (exact or found)[0]
        if not found:
            raise NotFound(404, f"no job matches '{ref}'")
        raise LakehouseError(f"'{ref}' matches several jobs: " + ", ".join(f"{j['name']} (#{j['id']})" for j in found[:10]) + ". Use the id.")

    def job_run(self, job_id: int, parameters: dict[str, str] | None = None) -> dict[str, Any]:
        """Starts a run now. Returns the run record (`id`, `status`, `tasks`)."""
        return self.call("POST", f"/api/jobs/{job_id}/run", json={"parameters": parameters or {}})

    def job_runs(self, *, job_id: int | None = None, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        return self.call("GET", "/api/jobs/runs", params={"job_id": job_id, "status": status, "limit": limit})

    def job_run_get(self, run_id: int) -> dict[str, Any]:
        return self.call("GET", f"/api/jobs/runs/{run_id}")

    def job_log(self, run_id: int, task_key: str, offset: int = 0) -> dict[str, Any]:
        """{"status", "offset", "text"}: the log of one task from `offset` (pass the returned offset to read on)."""
        return self.call("GET", f"/api/jobs/runs/{run_id}/tasks/{_seg(task_key)}/log", params={"offset": offset})

    def job_cancel(self, run_id: int) -> None:
        self.call("POST", f"/api/jobs/runs/{run_id}/cancel")

    def job_wait(self, run_id: int, *, poll_interval: float = 2.0, on_update: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
        """Polls until the run ends. Returns the final run record."""
        while True:
            run = self.job_run_get(run_id)
            if on_update:
                on_update(run)
            if run["status"] not in _ACTIVE:
                return run
            time.sleep(poll_interval)

    # ------------------------------------------------------------------ knowledge graph

    def graph_path(self, source: str, target: str, *, k: int = 3) -> dict[str, Any]:
        """Up to `k` shortest connections between two assets, data flow first. Names are ids, `catalog.schema.table` or an unambiguous name.
        {"from", "to", "paths": [{"mode", "length", "nodes", "edges"}]}"""
        return self.call("GET", "/api/graph/path", params={"source": source, "target": target, "k": k})

    def graph_impact(self, node: str, *, column: str | None = None, direction: str = "down", change: str = "drop") -> dict[str, Any]:
        """What depends on an asset (`direction="down"`) or what it depends on (`"up"`); with `column`, what breaks when that column is
        dropped, renamed or retyped (`change`). {"target", "affected": [{"node", "distance", "severity", "reason"}], "summary"}"""
        return self.call("GET", "/api/graph/impact", params={"node": node, "column": column, "direction": direction, "change": change})

    # ------------------------------------------------------------------ Vyx

    def vyx_spaces(self) -> list[dict[str, Any]]:
        return self.call("GET", "/api/vyx/spaces")["items"]

    def find_space(self, ref: str | None) -> dict[str, Any]:
        """A Vyx space by id or name. With no `ref` the only space you can use."""
        spaces = self.vyx_spaces()
        if ref:
            hit = [s for s in spaces if ref in (s["id"], s["name"]) or s["name"].lower() == ref.lower()]
            if not hit:
                raise NotFound(404, f"no Vyx space named '{ref}'")
            return hit[0]
        if len(spaces) == 1:
            return spaces[0]
        names = ", ".join(s["name"] for s in spaces) or "none yet"
        raise LakehouseError(f"say which Vyx space to ask (spaces: {names})" if spaces else "there are no Vyx spaces to ask yet")

    def vyx_ask(self, question: str, *, space: str | None = None, conversation_id: str | None = None) -> Iterator[dict[str, Any]]:
        """Asks a question and yields the progress events: {"type": "conversation"}, {"type": "step", "label"} and last
        {"type": "message", "message": {...}} with `content`, `sql`, `columns`, `rows` and `error`."""
        sp = self.find_space(space)
        body = {"question": question, **({"conversation_id": conversation_id} if conversation_id else {})}
        for _, event in self._events("POST", f"/api/vyx/spaces/{_seg(sp['id'])}/chat", json=body):
            yield event

    def vyx_answer(self, question: str, *, space: str | None = None, conversation_id: str | None = None,
                   on_step: Callable[[str], None] | None = None) -> dict[str, Any]:
        """`vyx_ask` to the end. Returns the answer message plus `conversation_id` to continue the chat."""
        conv = conversation_id
        message: dict[str, Any] | None = None
        for event in self.vyx_ask(question, space=space, conversation_id=conversation_id):
            if event.get("type") == "conversation":
                conv = event["conversation"]["id"]
            elif event.get("type") == "step" and on_step:
                on_step(event.get("label", ""))
            elif event.get("type") == "message":
                message = event["message"]
        if message is None:
            raise LakehouseError("Vyx ended without an answer")
        return {**message, "conversation_id": conv}

    # ------------------------------------------------------------------ environments

    def environments(self) -> dict[str, Any]:
        """{"items": [...], "current": slug, "managed": bool} for the environments this account may enter."""
        return self.call("GET", "/api/environments")

    def switch_environment(self, slug: str) -> dict[str, Any]:
        """Starts the environment when it is stopped and makes this client use it (the server also moves its browser cookie)."""
        r = self.call("POST", "/api/environments/switch", json={"slug": slug})
        self.env = slug
        return r

    def environment(self) -> dict[str, Any]:
        """What the selected environment says about itself: name, protection rules and the caller's permissions there."""
        return self.call("GET", "/api/environment/current")

    # ------------------------------------------------------------------ API tokens

    def tokens_list(self, *, everyone: bool = False, principal_id: str | None = None) -> list[dict[str, Any]]:
        """Your tokens; `everyone=True` lists all of them and `principal_id` those of one service principal (both need admin.manage).
        Tokens are never shown again after creation."""
        return self.list_all("/api/settings/tokens", params={"all": True if everyone else None, "principal_id": principal_id})

    def token_scopes(self) -> dict[str, Any]:
        """The scope registry (areas, scopes, presets, rate classes, expiry presets). Public; signed in, it adds `grantable` and `policy`."""
        return self.call("GET", "/api/auth/scopes")

    def token_create(self, comment: str = "", *, lifetime_days: int | None = None, no_expiry: bool = False, preset: str | None = None,
                     scopes: list[str] | None = None, all_permissions: bool = False, allow_admin_scopes: bool = False,
                     ip_allowlist: list[str] | None = None, environments: list[str] | None = None, rate_class: str | None = None,
                     principal_id: str | None = None) -> dict[str, Any]:
        """Creates a token for the signed-in user (or for the service principal `principal_id`, which needs admin.manage).
        Expiry is a required choice: `lifetime_days` or `no_expiry=True` (only when the workspace policy allows it). Scopes come from
        `scopes`, a `preset` or `all_permissions=True`. The server refuses this call from an API token: sign in with `login` first.
        The secret is in the `token` field of the answer and is shown once."""
        return self.call("POST", "/api/settings/tokens", json=_token_body(
            comment=comment, principal_id=principal_id, lifetime_days=lifetime_days, no_expiry=no_expiry, preset=preset, scopes=scopes,
            all_permissions=all_permissions, allow_admin_scopes=allow_admin_scopes, ip_allowlist=ip_allowlist, environments=environments,
            rate_class=rate_class))

    def token_edit(self, token_id: str, *, comment: str | None = None, scopes: list[str] | None = None, ip_allowlist: list[str] | None = None,
                   environments: list[str] | None = None, rate_class: str | None = None, lifetime_days: int | None = None) -> dict[str, Any]:
        """Narrows a token: fewer scopes, a shorter life, tighter limits. Widening is refused. Needs a session, like `token_create`."""
        body = {"comment": comment, "scopes": scopes, "ip_allowlist": ip_allowlist, "environments": environments,
                "rate_class": rate_class, "lifetime_days": lifetime_days}
        return self.call("PATCH", f"/api/settings/tokens/{_seg(token_id)}", json={k: v for k, v in body.items() if v is not None})

    def token_rotate(self, token_id: str, *, lifetime_days: int | None = None, no_expiry: bool = False, preset: str | None = None, scopes: list[str] | None = None,
                     all_permissions: bool = False, allow_admin_scopes: bool = False, ip_allowlist: list[str] | None = None,
                     environments: list[str] | None = None, rate_class: str | None = None, comment: str | None = None) -> dict[str, Any]:
        """Replaces a token's secret: the old one stops working at once. Scopes and limits carry over, except that a legacy
        token must choose `scopes` or a `preset`. The new secret is in the `token` field of the answer. Needs a session."""
        return self.call("POST", f"/api/settings/tokens/{_seg(token_id)}/rotate", json=_token_body(
            comment=comment, lifetime_days=lifetime_days, no_expiry=no_expiry, preset=preset, scopes=scopes,
            all_permissions=all_permissions, allow_admin_scopes=allow_admin_scopes, ip_allowlist=ip_allowlist, environments=environments, rate_class=rate_class))

    def token_revoke(self, token_id: str) -> None:
        self.call("DELETE", f"/api/settings/tokens/{_seg(token_id)}")

    # ------------------------------------------------------------------ assets and promotion

    def asset_kinds(self) -> list[dict[str, Any]]:
        """The kinds of asset that can be exported, applied and promoted (queries, notebooks, jobs, ...)."""
        return self.call("GET", "/api/environments/promotions/kinds")["items"]

    def assets_export(self, kinds: list[str], names: dict[str, list[str]] | None = None) -> list[dict[str, Any]]:
        """Assets of the selected environment as bundle items {kind, name, payload}. Secrets are never included."""
        return self.call("POST", "/api/environment/assets/export", json={"kinds": kinds, "names": names})["items"]

    def assets_apply(self, items: list[dict[str, Any]], *, mapping: dict[str, Any] | None = None, dry_run: bool = False) -> list[dict[str, Any]]:
        """Upserts bundle items into the selected environment (idempotent). With `dry_run` nothing is written and each result says
        whether the item would be created, updated or is unchanged."""
        return self.call("POST", "/api/environment/assets/import", json={"items": items, "mapping": mapping, "dry_run": dry_run})["items"]

    def promote_preview(self, source: str, target: str, kinds: list[str], *, mapping: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.call("POST", "/api/environments/promotions/preview", json={"source": source, "target": target, "kinds": kinds, "mapping": mapping})

    def promote(self, source: str, target: str, kinds: list[str], *, mapping: dict[str, Any] | None = None, selected: list[dict[str, str]] | None = None,
                dry_run: bool = False, confirm: str | None = None, note: str = "") -> dict[str, Any]:
        """Promotes assets from one environment to another. A protected target asks for its name: that raises `ConfirmationRequired`
        (`.required` holds the name); call again with `confirm=`."""
        return self.call("POST", "/api/environments/promotions", json={
            "source": source, "target": target, "kinds": kinds, "mapping": mapping, "selected": selected, "dry_run": dry_run, "confirm": confirm, "note": note})

    def promotions(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.call("GET", "/api/environments/promotions", params={"limit": limit})["items"]

    def promotion_rollback(self, promotion_id: str, *, confirm: str | None = None) -> dict[str, Any]:
        return self.call("POST", f"/api/environments/promotions/{_seg(promotion_id)}/rollback", json={"confirm": confirm})


def _clean(params: dict[str, Any] | None) -> dict[str, Any] | None:
    """Drops unset values and writes booleans the way the API expects."""
    if params is None:
        return None
    return {k: (str(v).lower() if isinstance(v, bool) else v) for k, v in params.items() if v is not None}


def _fqn(name: str, depth: int) -> list[str]:
    parts = [p.strip() for p in name.split(".")]
    if not 1 <= len(parts) <= depth or not all(parts):
        raise LakehouseError(f"'{name}' is not a catalog name: use catalog, catalog.schema" + (", or catalog.schema.object" if depth == 3 else ""))
    return parts
