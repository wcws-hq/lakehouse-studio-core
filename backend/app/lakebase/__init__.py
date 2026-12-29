# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Managed PostgreSQL: what the workspace adds around a managed PostgreSQL instance.

One package, one module per capability, all keyed by an instance id (see `instances.py`):
    confd.py        server settings the features need, written to an include file of the cluster's postgresql.conf
    instances.py    the instances (primary, clones restored from a backup, remote worker servers), their ports and directories, and start-up, shutdown and drop hooks
    store.py        the SQLite file every capability keeps its rows in, and the sealed secrets (vault `lakebase`)
    sql.py          administrator (platform role) connections to an instance, for the modules below; user SQL never uses them (see `app/engines/pg_sandbox.py`)
    tools.py        the external programs (pgBackRest, PgBouncer, PostgREST), found and described truthfully
    deps.py, errors.py   what every route needs: instance lookup, permission, audit, structured errors
    extensions.py, pgvector.py         extension catalogue and installs, vector index helpers
    dataapi.py, rls.py, restproxy.py   PostgREST per instance, row-level security, the authenticated proxy and its short-lived tokens
    backrest.py, restore.py            pgBackRest: archiving, backups, schedule, health, point-in-time restore
    pooler.py, tls.py, credentials.py, activity.py   PgBouncer, certificates, per-user database credentials, sessions and the connection log
    rotation.py     the one-time replacement of the passwords and logins that user SQL could read before it ran as its own role
Nothing here imports a router; routers import this package.
"""
