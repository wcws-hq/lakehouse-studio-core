# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""App entry. Routers are auto-discovered: any module in app/routers exposing `router` is mounted.

Run on its own (`uvicorn app.main:app`) this is a single workspace, as before. Under the launcher (backend/run.sh) the same app runs once
per environment behind the control-plane proxy; the environment middleware below is installed only then (LAKEHOUSE_ENV is set).
"""
import importlib
import pkgutil
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import concurrency, errorbody, migrations, pagination_routes, routers, validation, workers, workspace_settings
from app.ai.governance import guard as ai_guard
from app.aiprotect import migrate as ai_migrate
from app.aiprotect import errors as ai_protect_errors
from app.stores import jobs as jobs_store
from app.auth import config as auth_config
from app.auth import hashgate
from app.auth import store as auth_store
from app.auth.middleware import AuthMiddleware, HostGuardMiddleware
from app.diagnostics import hooks as diagnostics_hooks
from app.diagnostics import middleware as diagnostics_middleware
from app.env import instance
from app.env.gate import EnvGateMiddleware
from app.env.protection import EnvGuardMiddleware
from app.governance import write_access
from app.governance.context import PrincipalContextMiddleware
from app.governance.rewrite import DataPolicyDenied
from app.lakebase import deps as lakebase_deps
from app.lakebase import instances as lakebase_instances
from app.limits import BodyLimitMiddleware
from app.pagination_routes import PageMiddleware
from app import ml  # noqa: F401 - imports mlflow now: the Prometheus collector of ops/metrics reaches app.ml while `instrument` holds the registry lock, and mlflow registers counters of its own
from app.ops import lifecycle as ops_lifecycle, limits as ops_limits, metrics as ops_metrics, quotas as ops_quotas, tracing as ops_tracing
from app.paths import env_slug
from app.security_headers import SecurityHeadersMiddleware


@asynccontextmanager
async def lifespan(_app: FastAPI):
    concurrency.configure()  # the thread pool of this process and its lane for long requests (app/concurrency.py)
    if not workers.is_primary():  # a front process (LAKEHOUSE_WORKERS > 1): the primary has already done the start-up work, and nothing here may run twice
        workers.install_front_guards()
        instance.start_parent_watch()
        yield
        return
    migrations.run()
    jobs_store.init_interrupted()  # only a real server start may close out runs left by a dead process
    auth_config.warn_if_disabled()
    if not env_slug():
        auth_store.announce_setup()  # under the launcher the proxy announces it once for everyone
    instance.start_parent_watch()
    ops_lifecycle.start()
    lakebase_instances.run_startup()  # Managed PostgreSQL services that were enabled (PostgREST, PgBouncer) and its backup scheduler
    ai_migrate.on_startup()  # resume an AI content migration a restart interrupted, or start the one-time sealing of legacy plaintext
    ai_guard.prewarm()  # load the PII analyzer in the background when the workspace policy needs it
    yield
    lakebase_instances.run_shutdown()


# The interactive docs live under /api so the authentication middleware covers them (everything outside /api is public).
app = FastAPI(title="Lakehouse Studio", lifespan=lifespan, docs_url="/api/docs", redoc_url="/api/redoc", openapi_url="/api/openapi.json")
# Added first so it sits inside CORS: 401 and 403 responses still carry the CORS headers the browser needs.
# Environment rules sit innermost: they need the principal the auth middleware resolved, and run before any route. Without the launcher there are no
# environment rules, but the guard still refuses SQL that changes data when the request's API token lacks the sql.write scope.
# The principal context is added before auth so it runs inside it and sees the resolved user (data policies read it).
app.add_middleware(concurrency.LaneMiddleware)  # innermost of all: a slow route (SQL, export, a table read, a model call) waits here for a place in its lane, so a few long requests never fill the thread pool the light calls need (app/concurrency.py)
app.add_middleware(diagnostics_middleware.RouteTagMiddleware)  # next to innermost: learns the route template and is the one place an exception that escaped a route is caught, captured and answered with a 500 that carries the trace id (app/diagnostics/middleware.py)
app.add_middleware(PageMiddleware)  # page_size / page_token on list routes that declare `paged(...)`; inside auth so it knows the person (app/pagination_routes.py)
app.add_middleware(EnvGuardMiddleware)
app.add_middleware(validation.SurrogateGuardMiddleware)  # outside the environment rules (they may read the body), inside auth and rate limits: a JSON body with an unpaired surrogate is a 422, never a 500
app.add_middleware(ops_limits.RateLimitMiddleware)  # inside auth, so it counts per principal (app/ops/limits.py)
app.add_middleware(PrincipalContextMiddleware)
app.add_middleware(AuthMiddleware)
# The browser may read the export headers of a download (row count, truncation notice).
app.add_middleware(CORSMiddleware, allow_origins=auth_config.allowed_origins(), allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"], expose_headers=["Content-Disposition", "X-Export-Rows", "X-Export-Truncated", "X-Export-Max-Rows", "X-Export-Statement-Id",
                                                                                                                  "X-Export-Notes", "X-Next-Page-Token", "X-Trace-Id", "X-Request-Id", "Retry-After"])
if env_slug():
    app.add_middleware(EnvGateMiddleware)  # nothing is served without the proxy's signature
else:
    app.add_middleware(HostGuardMiddleware)  # standalone with sign-in off: refuse foreign Host names (DNS rebinding); under the launcher the proxy does it
app.add_middleware(BodyLimitMiddleware)  # request bodies are capped while they stream in (app/limits.py)
app.add_middleware(SecurityHeadersMiddleware)  # outermost, so the gate's refusals and auth's 401/403 carry the headers too
app.add_middleware(diagnostics_middleware.ActivityMiddleware)  # one activity row per API request (metadata only) and a capture of any 5xx nobody recorded; sits inside the request-id layer so it knows the trace id
app.add_middleware(ops_tracing.RequestContextMiddleware)  # request id and X-Trace-Id on every response; inside the OpenTelemetry middleware added next
app.add_middleware(errorbody.ErrorBodyMiddleware)  # outside the request-id layer: every JSON error also carries Databricks' error_code, message and details next to detail (app/errorbody.py)
ops_metrics.instrument(app)  # Prometheus request metrics (app/ops/metrics.py)
ops_tracing.instrument(app)  # last: every other middleware then runs inside the request span (app/ops/tracing.py)
lakebase_deps.register(app)  # LakebaseError answers {detail, code, request_id} with its own status
app.add_exception_handler(hashgate.Busy, hashgate.handler)  # no password-hash slot became free in time: 503 with Retry-After (app/auth/hashgate.py)
app.add_exception_handler(ops_quotas.QuotaExceeded, ops_quotas.handler)  # a refused quota answers 429 with {detail, code, quota, limit, used, scope, resets_at}
app.add_exception_handler(ai_protect_errors.AiProtectError, ai_protect_errors.handler)  # Locked answers 403, Erased 410, key store trouble 503: {detail, code, request_id}
app.add_exception_handler(workspace_settings.WorkspaceSettingDisabled, workspace_settings.handler)  # a download an administrator turned off answers 403 {detail, code: workspace_setting_disabled, setting}
app.add_exception_handler(DataPolicyDenied, write_access.handler)  # a write or read refused by table grants or a data policy that no route caught answers 403 with the reason (app/governance/write_access.py)
app.add_exception_handler(RequestValidationError, validation.handler)  # 422 lists what is wrong, never the rejected values: NaN, a lone surrogate or a password cannot break or leak through it (app/validation.py)
app.add_exception_handler(OverflowError, validation.overflow_handler)  # a 65-bit id in a path, query or body: 422 instead of SQLite's "Python int too large" as a 500
app.add_exception_handler(StarletteHTTPException, diagnostics_hooks.http_exception_handler)  # a handled 5xx (HTTPException 500 to 599) is captured with its message before the usual JSON answer


@app.get("/api/health", tags=["health"])
def health():
    return {"status": "ok"}


for mod in pkgutil.iter_modules(routers.__path__):
    m = importlib.import_module(f"app.routers.{mod.name}")
    if hasattr(m, "router"):
        app.include_router(m.router)
pagination_routes.install(app)
validation.document_error_body(app)
