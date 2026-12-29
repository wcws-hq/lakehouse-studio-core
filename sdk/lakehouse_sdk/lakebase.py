# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`Client.lakebase`: the managed PostgreSQL instances (Compute > Managed PostgreSQL) from Python.

    with Client.from_config() as lh:
        lh.lakebase.extension_install("vector", database="lakehouse")
        job = lh.lakebase.restore(name="before-incident", at="2026-10-16T09:30:00Z", wait=True)
        secret = lh.lakebase.credential_create("reporting", database="lakehouse", schemas=["public"], days=7)["secret"]

Every method returns the server's JSON as plain dicts and lists (routes: `/api/lakebase/{instance}/...`, see docs/managed-postgresql.md). `instance` defaults to the
primary instance, `postgres`; a clone is `postgres-<name>`. Errors are the SDK's usual ones. A password is returned once, by `credential_create` and
`credential_rotate`: keep it, the server cannot show it again."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from .errors import LakehouseError

if TYPE_CHECKING:
    from .client import Client

BASE = "/api/lakebase"
PRIMARY = "postgres"
POLL_SECONDS = 2.0
WAIT_SECONDS = 3600.0
MINUTES_PER_DAY = 24 * 60


def _seg(value: str) -> str:
    return quote(value, safe="")


def _body(**fields: Any) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if v is not None}


class Lakebase:
    def __init__(self, client: "Client") -> None:
        self._c = client

    def _call(self, method: str, instance: str, path: str, **kwargs: Any) -> Any:
        return self._c.call(method, f"{BASE}/{_seg(instance)}{path}", **kwargs)

    def _wait(self, fetch: Any, done: tuple[str, ...], what: str, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            row = fetch()
            if row["status"] in done:
                return row
            if time.monotonic() > deadline:
                raise LakehouseError(f"{what} did not finish within {int(timeout)} seconds; it keeps running on the server")
            time.sleep(POLL_SECONDS)

    # ------------------------------------------------------------------ instances, databases, schemas

    def instances(self) -> list[dict[str, Any]]:
        """Every instance with its status and which features exist for it."""
        return self._c.call("GET", f"{BASE}/instances")["instances"]

    def overview(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("GET", instance, "/overview")

    def start(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, "/start")

    def stop(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, "/stop")

    def restart(self, instance: str = PRIMARY) -> dict[str, Any]:
        """Stops and starts the server; open connections are dropped."""
        return self._call("POST", instance, "/restart")

    def clone_delete(self, instance: str) -> dict[str, Any]:
        """Deletes a clone and its data for good. The confirmation is the instance name itself."""
        return self._c.call("DELETE", f"{BASE}/{_seg(instance)}", params={"confirm": instance})

    def databases(self, instance: str = PRIMARY) -> list[dict[str, Any]]:
        return self._call("GET", instance, "/databases")["databases"]

    def database_create(self, name: str, *, owner: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Creates a database; `created` is false when it already exists."""
        return self._call("POST", instance, "/databases", json=_body(name=name, owner=owner))

    def database_drop(self, name: str, *, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("DELETE", instance, f"/databases/{_seg(name)}", params={"confirm": name})

    def schemas(self, database: str, *, instance: str = PRIMARY) -> list[dict[str, Any]]:
        return self._call("GET", instance, f"/databases/{_seg(database)}/schemas")["schemas"]

    def schema_create(self, database: str, name: str, *, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, f"/databases/{_seg(database)}/schemas", json={"name": name})

    def schema_drop(self, database: str, name: str, *, cascade: bool = False, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("DELETE", instance, f"/databases/{_seg(database)}/schemas/{_seg(name)}",
                          params={"confirm": name, "cascade": "true" if cascade else None})

    # ------------------------------------------------------------------ extensions

    def extensions(self, *, database: str | None = None, q: str | None = None, category: str | None = None, state: str | None = None,
                   limit: int | None = None, offset: int | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """The extension catalogue of one database: what the server offers and what is installed."""
        return self._call("GET", instance, "/extensions", params=_body(database=database, q=q, category=category, state=state, limit=limit, offset=offset))

    def extension_install(self, name: str, *, database: str | None = None, schema: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Installs an extension and the ones it requires. Installing it again changes nothing."""
        return self._call("POST", instance, "/extensions", json=_body(name=name, database=database, schema=schema))

    def extension_update(self, name: str, *, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, f"/extensions/{_seg(name)}/update", json=_body(database=database))

    def extension_drop(self, name: str, *, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Drops an extension (RESTRICT: refused with the list of dependents when something uses it)."""
        return self._call("DELETE", instance, f"/extensions/{_seg(name)}", params=_body(confirm=name, database=database))

    # ------------------------------------------------------------------ logical replication

    def replication_status(self, *, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Publishing settings, whether a restart is waiting, who can reach the server as a subscriber and the state of the subscriber login."""
        return self._call("GET", instance, "/replication", params=_body(database=database))

    def replication_settings_set(self, *, publishing: bool | None = None, max_wal_senders: int | None = None, max_replication_slots: int | None = None,
                                 max_slot_wal_keep_gb: int | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Chooses whether the instance publishes (`wal_level = logical`) and the limits. The server applies them after `replication_restart`; nothing restarts by itself."""
        return self._call("PUT", instance, "/replication/settings", json=_body(publishing=publishing, max_wal_senders=max_wal_senders,
                                                                               max_replication_slots=max_replication_slots, max_slot_wal_keep_gb=max_slot_wal_keep_gb))

    def replication_restart(self, *, instance: str = PRIMARY) -> dict[str, Any]:
        """Restarts the server so pending replication settings apply. Every connection is dropped; refused (409) when nothing is waiting."""
        return self._call("POST", instance, "/replication/restart", json={"confirm": True})

    def publications(self, *, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("GET", instance, "/replication/publications", params=_body(database=database))

    def publication_create(self, name: str, *, tables: list[str] | None = None, schemas: list[str] | None = None, all_tables: bool = False, publish: list[str] | None = None,
                           via_root: bool = False, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Creates a publication for `tables` (`schema.table`), every table of `schemas`, or all tables. `publish` lists the changes sent (insert, update, delete, truncate)."""
        if sum(bool(x) for x in (tables, schemas, all_tables)) != 1:
            raise LakehouseError("Name tables, schemas or all_tables, one of them.")
        refs = [{"schema": t.partition(".")[0], "name": t.partition(".")[2]} for t in tables or []]
        if any(not r["name"] for r in refs):
            raise LakehouseError("A table is written schema.table.")
        mode = "tables" if tables else "schemas" if schemas else "all_tables"
        return self._call("POST", instance, "/replication/publications", json=_body(name=name, database=database, mode=mode, tables=refs, schemas=schemas or [], publish=publish, via_root=via_root))

    def publication_drop(self, name: str, *, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("DELETE", instance, f"/replication/publications/{_seg(name)}", params=_body(confirm=name, database=database))

    def replication_slots(self, *, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("GET", instance, "/replication/slots")

    def slot_drop(self, name: str, *, instance: str = PRIMARY) -> dict[str, Any]:
        """Drops a slot nobody reads (a slot in use is refused)."""
        return self._call("DELETE", instance, f"/replication/slots/{_seg(name)}", params={"confirm": name})

    def replication_login_issue(self, *, instance: str = PRIMARY) -> dict[str, Any]:
        """Creates the subscriber login or gives it a new password. The answer carries `password`, once."""
        return self._call("POST", instance, "/replication/role")

    def replication_login_drop(self, *, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("DELETE", instance, "/replication/role", params={"confirm": "lakebase_replication"})

    def source_test(self, source: dict[str, Any], *, publications: list[str] | None = None, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Read-only checks of an external PostgreSQL. `source` has host, database, user, password and optionally port and sslmode."""
        return self._call("POST", instance, "/replication/source/test", json=_body(source=source, publications=publications or [], database=database))

    def subscriptions(self, *, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("GET", instance, "/replication/subscriptions", params=_body(database=database))

    def subscription_create(self, name: str, source: dict[str, Any], publications: list[str], *, copy_data: bool = True, enabled: bool = True, slot_name: str | None = None,
                            database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Copies the published tables of an external PostgreSQL (they must exist here already) and follows its changes. The source's password is stored in the vault, never in the connection string."""
        return self._call("POST", instance, "/replication/subscriptions", json=_body(name=name, source=source, publications=publications, copy_data=copy_data, enabled=enabled,
                                                                                    slot_name=slot_name, database=database))

    def subscription_enable(self, name: str, enabled: bool = True, *, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("PATCH", instance, f"/replication/subscriptions/{_seg(name)}", json=_body(enabled=enabled, database=database))

    def subscription_refresh(self, name: str, *, copy_data: bool = True, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Picks up tables added to the source's publication (they must exist here first)."""
        return self._call("POST", instance, f"/replication/subscriptions/{_seg(name)}/refresh", json=_body(copy_data=copy_data, database=database))

    def subscription_cutover(self, name: str, *, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """The cutover check: tables ready, worker running, lag from the source and the setval statements for the sequences. It changes nothing."""
        return self._call("GET", instance, f"/replication/subscriptions/{_seg(name)}/cutover", params=_body(database=database))

    def subscription_drop(self, name: str, *, force_local: bool = False, database: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Drops the subscription and its slot on the source. `force_local` leaves the slot there (source gone) and the answer names it."""
        return self._call("DELETE", instance, f"/replication/subscriptions/{_seg(name)}", params=_body(confirm=name, database=database, force_local="true" if force_local else None))

    # ------------------------------------------------------------------ backups and recovery

    def backup_status(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("GET", instance, "/backups/status")

    def backups(self, instance: str = PRIMARY) -> dict[str, Any]:
        """The backup sets in the repository (pgBackRest info) with sizes and the WAL range."""
        return self._call("GET", instance, "/backups/list")

    def backup_runs(self, *, limit: int | None = None, offset: int | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """The run history: manual, scheduled and pre-restore backups."""
        return self._call("GET", instance, "/backups/runs", params=_body(limit=limit, offset=offset))

    def backup_run(self, type: str = "full", *, wait: bool = False, timeout: float = WAIT_SECONDS, request_key: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Starts a backup (`full`, `diff` or `incr`). With `wait` it polls until the run is `ok` or `failed` and raises when it failed. A repeated
        `request_key` returns the first run instead of starting another."""
        row = self._call("POST", instance, "/backups/run", json=_body(type=type, request_key=request_key))["run"]
        if not wait:
            return row
        done = self._wait(lambda: self._call("GET", instance, f"/backups/runs/{row['id']}"), ("ok", "failed"), "the backup", timeout)
        if done["status"] == "failed":
            raise LakehouseError(f"the backup failed: {done.get('error') or 'no reason recorded'}")
        return done

    def backup_check(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, "/backups/check")

    def backup_verify(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, "/backups/verify")

    def backup_expire(self, *, full: int | None = None, diff: int | None = None, confirm: bool = False, instance: str = PRIMARY) -> dict[str, Any]:
        """Applies the retention policy. Keeping fewer sets than the policy (`full`, `diff`) needs `confirm=True`."""
        return self._call("POST", instance, "/backups/expire", json=_body(full=full, diff=diff, confirm=confirm))

    def archiving_enable(self, *, restart: bool = False, instance: str = PRIMARY) -> dict[str, Any]:
        """Turns on WAL archiving. The server restarts once when archiving was off, so that needs `restart=True`."""
        return self._call("POST", instance, "/backups/archiving", json={"restart": restart})

    def backup_settings(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("GET", instance, "/backups/settings")

    def backup_settings_set(self, *, repo: dict[str, Any] | None = None, encrypted: bool | None = None, retention: dict[str, Any] | None = None,
                            schedule: dict[str, Any] | None = None, archive_timeout_seconds: int | None = None, secrets: dict[str, str] | None = None,
                            instance: str = PRIMARY) -> dict[str, Any]:
        """Changes the repository, encryption, retention, schedule or secrets (the cipher passphrase, cloud keys). Secrets are write-only."""
        return self._call("PUT", instance, "/backups/settings", json=_body(repo=repo, encrypted=encrypted, retention=retention, schedule=schedule,
                                                                            archive_timeout_seconds=archive_timeout_seconds, secrets=secrets))

    def restore(self, *, name: str | None = None, at: str | None = None, backup: str | None = None, in_place: bool = False, confirm: str | None = None,
                wait: bool = False, timeout: float = WAIT_SECONDS, request_key: str | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Restores to a new instance `postgres-<name>` at the time `at` (ISO, UTC), at the backup labelled `backup`, or, with neither, to the latest archived data.
        `in_place=True` replaces the instance itself and needs `confirm` equal to the instance id. With `wait` it polls the job and raises when it failed."""
        if at and backup:
            raise LakehouseError("give a time or a backup label, not both")
        if in_place and confirm != instance:
            raise LakehouseError(f"an in-place restore needs confirm='{instance}'")
        if not in_place and not name:
            raise LakehouseError("a restore to a new instance needs a name")
        target_type = "time" if at else "backup" if backup else "latest"
        job = self._call("POST", instance, "/backups/restore", json=_body(
            mode="in_place" if in_place else "new_instance", target_type=target_type, target=at or backup, name=None if in_place else name,
            confirm=confirm if in_place else None, request_key=request_key))["job"]
        if not wait:
            return job
        done = self._wait(lambda: self.restore_job(job["id"], instance=instance), ("succeeded", "failed"), "the restore", timeout)
        if done["status"] == "failed":
            raise LakehouseError(f"the restore failed: {done.get('error') or 'no reason recorded'}")
        return done

    def restore_job(self, job_id: str, *, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("GET", instance, f"/backups/restores/{_seg(job_id)}")

    def restores(self, *, limit: int | None = None, offset: int | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("GET", instance, "/backups/restores", params=_body(limit=limit, offset=offset))

    # ------------------------------------------------------------------ connection endpoint, credentials, activity

    def connect_info(self, instance: str = PRIMARY) -> dict[str, Any]:
        """Where and how to connect through the endpoint: host, port, database, TLS mode and the pooling mode."""
        return self._call("GET", instance, "/connect")

    def connect_enable(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, "/connect/enable")

    def connect_disable(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, "/connect/disable")

    def ca_pem(self, instance: str = PRIMARY) -> str:
        """The CA certificate (public) to verify the endpoint with sslmode=verify-full."""
        return self._c.request("GET", f"{BASE}/{_seg(instance)}/connect/ca.pem").text

    def credentials(self, *, q: str | None = None, state: str | None = None, page: int | None = None, page_size: int | None = None,
                    instance: str = PRIMARY) -> dict[str, Any]:
        """Your database credentials (everyone's for an administrator)."""
        return self._call("GET", instance, "/connect/credentials", params=_body(q=q, state=state, page=page, page_size=page_size))

    def credential_create(self, name: str, *, database: str, schemas: list[str], profile: str = "read_only", token: bool = False,
                          allowed_addresses: list[str] | None = None, days: float | None = None, minutes: int | None = None,
                          connection_limit: int | None = None, instance: str = PRIMARY) -> dict[str, Any]:
        """Issues a login that may reach only the named `schemas` of `database` (`public` is never assumed). The answer carries `secret`, the generated password, once.
        `token=True` makes a short-lived login (15 minutes to 30 days). Creating the same name again changes nothing and answers `created: false` without a secret."""
        lifetime = minutes if minutes is not None else (round(days * MINUTES_PER_DAY) if days is not None else None)
        return self._call("POST", instance, "/connect/credentials", json=_body(
            name=name, kind="token" if token else "password", profile=profile, database=database, schemas=schemas,
            allowed_addresses=allowed_addresses or [], lifetime_minutes=lifetime, connection_limit=connection_limit))

    def credential_rotate(self, name: str, *, instance: str = PRIMARY) -> dict[str, Any]:
        """A new generated password (in `secret`, once); the old one stops working and open sessions end."""
        return self._call("POST", instance, f"/connect/credentials/{_seg(name)}/rotate", json={})

    def credential_revoke(self, name: str, *, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("DELETE", instance, f"/connect/credentials/{_seg(name)}")

    def sessions(self, *, instance: str = PRIMARY, **filters: Any) -> dict[str, Any]:
        """The sessions of the instance (pg_stat_activity). Filters are passed on as query parameters."""
        return self._call("GET", instance, "/activity/sessions", params=_body(**filters))

    def session_terminate(self, pid: int, *, instance: str = PRIMARY) -> dict[str, Any]:
        """Ends a session (administrators). `gone` is true when it had already ended."""
        return self._call("POST", instance, f"/activity/sessions/{pid}/terminate")

    # ------------------------------------------------------------------ Data API

    def data_api(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("GET", instance, "/data-api")

    def data_api_enable(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, "/data-api/enable")

    def data_api_disable(self, instance: str = PRIMARY) -> dict[str, Any]:
        return self._call("POST", instance, "/data-api/disable")

    def rest(self, method: str, path: str, *, instance: str = PRIMARY, **kwargs: Any) -> Any:
        """A request to the Data API as the token's owner, for example `rest("GET", "orders", params={"status": "eq.paid", "limit": 5})`."""
        return self._c.call(method, f"{BASE}/{_seg(instance)}/rest/{path.lstrip('/')}", **kwargs)
