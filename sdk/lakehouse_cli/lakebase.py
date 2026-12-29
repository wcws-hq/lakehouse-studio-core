# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`lakehouse lakebase instances|extensions|backup|restore|connect-info|credentials|replication`: the managed PostgreSQL instances from a terminal or a CI job."""
from typing import Annotated

import typer

from . import output
from .common import EnvOpt, JsonOpt, ProfileOpt, UrlOpt, open_client, wants_json

app = typer.Typer(help="Managed PostgreSQL: instances, extensions, backups and point-in-time restore, connection details and database credentials.", no_args_is_help=True)
extensions_app = typer.Typer(help="List, install, update and drop PostgreSQL extensions.", no_args_is_help=True)
backup_app = typer.Typer(help="Run, list, check and expire backups.", no_args_is_help=True)
credentials_app = typer.Typer(help="Database logins for native clients (psql, JDBC, BI tools).", no_args_is_help=True)
replication_app = typer.Typer(help="Logical replication: publish changes out, or migrate an external PostgreSQL in and keep it in sync until cutover.", no_args_is_help=True)
app.add_typer(extensions_app, name="extensions")
app.add_typer(backup_app, name="backup")
app.add_typer(credentials_app, name="credentials")
app.add_typer(replication_app, name="replication")

InstanceOpt = Annotated[str, typer.Option("--instance", "-i", help="Instance: postgres (the primary), postgres-<name> (a clone) or postgres:<host>.")]
DatabaseOpt = Annotated[str | None, typer.Option("--database", "-d", help="Database. Default: the instance's own database.")]
WaitOpt = Annotated[bool, typer.Option("--wait", help="Wait for it to finish and exit non-zero when it fails.")]
PRIMARY = "postgres"


@app.command("instances")
def instances(ctx: typer.Context, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """List the instances with their status."""
    with open_client(ctx, url, env, profile) as lh:
        rows = lh.lakebase.instances()
    output.print_records(rows, ["id", "kind", "status", "version", "detail"], as_json=wants_json(ctx, as_json))


# ------------------------------------------------------------------------------------------------ extensions


@extensions_app.command("list")
def extensions_list(ctx: typer.Context, database: DatabaseOpt = None, q: Annotated[str | None, typer.Option("--search", "-q", help="Match name or description.")] = None,
                    state: Annotated[str | None, typer.Option("--state", help="installed, available, not_installed_on_server or update_available.")] = None,
                    instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """List the extensions of a database: installed, available on the server, and missing from the server (with the package to install)."""
    with open_client(ctx, url, env, profile) as lh:
        page = lh.lakebase.extensions(database=database, q=q, state=state, instance=instance)
    output.print_records(page["items"], ["name", "state", "installed_version", "default_version", "category"], as_json=wants_json(ctx, as_json))


@extensions_app.command("install")
def extensions_install(ctx: typer.Context, name: Annotated[str, typer.Argument(help="Extension name, for example vector or postgis.")], database: DatabaseOpt = None,
                       schema: Annotated[str | None, typer.Option("--schema", help="Schema to install into.")] = None, instance: InstanceOpt = PRIMARY,
                       url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Install an extension and the ones it requires. Installing it again changes nothing."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.extension_install(name, database=database, schema=schema, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Extension '{name}' {'was already installed' if result.get('already_installed') else 'installed'}.")


@extensions_app.command("update")
def extensions_update(ctx: typer.Context, name: Annotated[str, typer.Argument()], database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY,
                      url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Update an installed extension to the version the server ships."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.extension_update(name, database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Extension '{name}' {'updated to ' + str(result.get('version')) if result.get('updated') else 'is already current'}.")


@extensions_app.command("drop")
def extensions_drop(ctx: typer.Context, name: Annotated[str, typer.Argument()], database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY,
                    url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Drop an extension. Refused (with what uses it) while anything depends on it."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.extension_drop(name, database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Extension '{name}' {'dropped' if result.get('dropped') else 'was not installed'}.")


# ------------------------------------------------------------------------------------------------ backups


@backup_app.command("status")
def backup_status(ctx: typer.Context, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Archiving state, last good backup, WAL lag and repository size."""
    with open_client(ctx, url, env, profile) as lh:
        s = lh.lakebase.backup_status(instance)
    if wants_json(ctx, as_json):
        output.print_json(s)
    else:
        output.print_fields([(k, v) for k, v in s.items() if not isinstance(v, (dict, list))])


@backup_app.command("list")
def backup_list(ctx: typer.Context, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """The run history: manual, scheduled and pre-restore backups."""
    with open_client(ctx, url, env, profile) as lh:
        page = lh.lakebase.backup_runs(instance=instance)
    output.print_records(page["items"], ["id", "type", "trigger", "status", "started_at", "finished_at", "size_bytes", "error"], as_json=wants_json(ctx, as_json))


@backup_app.command("run")
def backup_run(ctx: typer.Context, type: Annotated[str, typer.Option("--type", "-t", help="full, diff or incr.")] = "full", wait: WaitOpt = False,
               instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Start a backup. Needs WAL archiving to be on (`lakehouse lakebase backup enable-archiving`)."""
    with open_client(ctx, url, env, profile) as lh:
        run = lh.lakebase.backup_run(type, wait=wait, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(run)
    else:
        output.info(f"Backup {run['id']} ({run['type']}) is {run['status']}.")


@backup_app.command("enable-archiving")
def backup_enable_archiving(ctx: typer.Context, restart: Annotated[bool, typer.Option("--restart", help="Confirm the one restart of the instance this needs.")] = False,
                            instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Turn on WAL archiving for point-in-time recovery. Restarts the instance once when archiving was off."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.archiving_enable(restart=restart, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info("WAL archiving turned on." if result["changed"] else "WAL archiving was already on.")


@backup_app.command("check")
def backup_check(ctx: typer.Context, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Confirm that WAL reaches the repository (pgBackRest check)."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.backup_check(instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Check {result['status']}.")
        if result.get("output"):
            output.info(result["output"])
    if result["status"] == "failed":
        raise typer.Exit(1)


@backup_app.command("verify")
def backup_verify(ctx: typer.Context, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Read the whole repository and verify it (pgBackRest verify). Can take a while."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.backup_verify(instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Verify {result['status']}.")
    if result["status"] == "failed":
        raise typer.Exit(1)


@backup_app.command("expire")
def backup_expire(ctx: typer.Context, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Remove the backups the retention policy no longer keeps."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.backup_expire(instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Expire {result['status']}.")


@app.command("restore")
def restore(ctx: typer.Context, name: Annotated[str | None, typer.Option("--name", "-n", help="Name of the new instance (it becomes postgres-<name>).")] = None,
            at: Annotated[str | None, typer.Option("--at", help="Restore to this time (ISO 8601, UTC), for example 2026-10-16T09:30:00Z.")] = None,
            backup: Annotated[str | None, typer.Option("--backup", help="Restore to the state at the end of this backup label.")] = None,
            in_place: Annotated[bool, typer.Option("--in-place", help="Replace the instance itself instead of creating a new one. Takes a safety backup first.")] = False,
            confirm: Annotated[str | None, typer.Option("--confirm", help="With --in-place: the instance id again.")] = None, wait: WaitOpt = False,
            instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Restore to a point in time as a new instance (never in place unless --in-place and --confirm say so)."""
    with open_client(ctx, url, env, profile) as lh:
        job = lh.lakebase.restore(name=name, at=at, backup=backup, in_place=in_place, confirm=confirm, wait=wait, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(job)
    else:
        output.info(f"Restore {job['id']} is {job['status']}" + (f": new instance {job['clone_id']}." if job.get("clone_id") else "."))


# ------------------------------------------------------------------------------------------------ connect and credentials


@app.command("connect-info")
def connect_info(ctx: typer.Context, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Host, port, database and TLS mode of the connection endpoint, and where to get the CA certificate."""
    with open_client(ctx, url, env, profile) as lh:
        info = lh.lakebase.connect_info(instance)
    if wants_json(ctx, as_json):
        output.print_json(info)
        return
    c = info["connection"]
    output.print_fields([("state", info["state"]), ("host", c["host"]), ("port", c["port"]), ("database", c["database"]), ("sslmode", c["sslmode"]),
                         ("pooling", c["pooling_mode"]), ("exposed", c["exposed"]), ("detail", info.get("detail"))])


@credentials_app.command("list")
def credentials_list(ctx: typer.Context, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Your database logins (everyone's for an administrator)."""
    with open_client(ctx, url, env, profile) as lh:
        page = lh.lakebase.credentials(instance=instance)
    output.print_records(page["credentials"], ["name", "kind", "profile", "database", "state", "expires_at", "last_used_at"], as_json=wants_json(ctx, as_json))


@credentials_app.command("create")
def credentials_create(ctx: typer.Context, name: Annotated[str, typer.Argument(help="Login name, 2 to 40 characters.")],
                       database: Annotated[str, typer.Option("--database", "-d", help="The one database the login may use.")] = "lakehouse",
                       schemas: Annotated[list[str] | None, typer.Option("--schemas", "-s", help="Required. Schemas it may use, comma separated or repeated.")] = None,
                       access: Annotated[str, typer.Option("--access", "-a", help="read_only or read_write.")] = "read_only",
                       token: Annotated[bool, typer.Option("--token", help="A short-lived token (15 minutes to 30 days) instead of a password.")] = False,
                       days: Annotated[float | None, typer.Option("--days", help="Lifetime in days.")] = None,
                       minutes: Annotated[int | None, typer.Option("--minutes", help="Lifetime in minutes.")] = None,
                       allow: Annotated[list[str] | None, typer.Option("--allow", help="Allowed client address or CIDR, repeated.")] = None,
                       instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Issue a login. The password is printed once, to standard output: nothing else shows it again."""
    wanted = list(dict.fromkeys(s.strip() for v in schemas or [] for s in v.split(",") if s.strip()))
    if not wanted:
        raise typer.BadParameter("name the schemas the login may use, for example --schemas sales (public is never assumed)", param_hint="--schemas")
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.credential_create(name, database=database, schemas=wanted, profile=access, token=token, allowed_addresses=allow, days=days,
                                               minutes=minutes, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
        return
    if not result["created"]:
        output.info(f"A login named '{name}' already exists; nothing changed. Use `credentials rotate` for a new password.")
        return
    output.info(f"Login '{result['credential']['role']}' created. The password is shown once:")
    typer.echo(result["secret"])


@credentials_app.command("rotate")
def credentials_rotate(ctx: typer.Context, name: Annotated[str, typer.Argument()], instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None,
                       profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Issue a new password for a login. The old one stops working and its sessions end."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.credential_rotate(name, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
        return
    output.info(f"New password for '{name}', shown once:")
    typer.echo(result["secret"])


@credentials_app.command("revoke")
def credentials_revoke(ctx: typer.Context, name: Annotated[str, typer.Argument()], instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None,
                       profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Revoke a login and end its sessions."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.credential_revoke(name, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Login '{name}' {'revoked' if result.get('revoked') else 'was already revoked'}.")


# ------------------------------------------------------------------------------------------------ logical replication


@replication_app.command("status")
def replication_status(ctx: typer.Context, database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
                       as_json: JsonOpt = False) -> None:
    """Whether the instance publishes, whether a restart is waiting, and who can reach it as a subscriber."""
    with open_client(ctx, url, env, profile) as lh:
        s = lh.lakebase.replication_status(database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(s)
        return
    output.print_fields([("available", s["available"]), ("publishing", s["settings"]["publishing"]), ("wal_level", s["wal_level"]), ("restart_required", s["restart_required"]),
                         ("subscribers", s["reach"]["detail"])])


@replication_app.command("publish")
def replication_publish(ctx: typer.Context, on: Annotated[bool, typer.Option("--on/--off", help="Turn publishing (wal_level logical) on or off.")] = True,
                        restart: Annotated[bool, typer.Option("--restart", help="Confirm the restart that applies it. Without it the setting waits for one.")] = False,
                        instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Turn publishing on or off. The server applies it after a restart, which only happens with --restart."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.replication_settings_set(publishing=on, instance=instance)
        if restart and result["restart_required"]:
            result = lh.lakebase.replication_restart(instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    elif result["restart_required"]:
        output.info("Saved. The server applies it after a restart: run again with --restart.")
    else:
        output.info(f"Publishing is {'on' if on else 'off'} (wal_level {result['wal_level']}).")


@replication_app.command("publications")
def replication_publications(ctx: typer.Context, database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
                             as_json: JsonOpt = False) -> None:
    """List the publications of a database."""
    with open_client(ctx, url, env, profile) as lh:
        page = lh.lakebase.publications(database=database, instance=instance)
    output.print_records(page["items"], ["name", "owner", "all_tables", "table_count", "insert", "update", "delete", "truncate"], as_json=wants_json(ctx, as_json))


@replication_app.command("publication-create")
def replication_publication_create(ctx: typer.Context, name: Annotated[str, typer.Argument(help="Lower-case letters, digits and underscores.")],
                                   tables: Annotated[list[str] | None, typer.Option("--table", "-t", help="schema.table, repeated.")] = None,
                                   schemas: Annotated[list[str] | None, typer.Option("--schema", "-s", help="Publish every table of this schema, repeated.")] = None,
                                   all_tables: Annotated[bool, typer.Option("--all-tables", help="Publish every table of the database.")] = False, database: DatabaseOpt = None,
                                   instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Create a publication as the administrator role. Updates and deletes of a table without a primary key are reported."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.publication_create(name, tables=tables, schemas=schemas, all_tables=all_tables, database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
        return
    output.info(f"Publication '{name}' {'created' if result['created'] else 'already exists; nothing changed'}.")
    for warning in result["warnings"]:
        output.info(f"Warning: {warning}")


@replication_app.command("publication-drop")
def replication_publication_drop(ctx: typer.Context, name: Annotated[str, typer.Argument()], database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY, url: UrlOpt = None,
                                 env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Drop a publication. Subscribers that still use it report an error."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.publication_drop(name, database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Publication '{name}' {'dropped' if result['dropped'] else 'was already gone'}.")


@replication_app.command("slots")
def replication_slots(ctx: typer.Context, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Replication slots with their reader's lag in bytes."""
    with open_client(ctx, url, env, profile) as lh:
        page = lh.lakebase.replication_slots(instance=instance)
    output.print_records(page["items"], ["name", "type", "active", "wal_status", "lag_bytes"], as_json=wants_json(ctx, as_json))


@replication_app.command("login")
def replication_login(ctx: typer.Context, drop: Annotated[bool, typer.Option("--drop", help="Drop the login instead.")] = False, instance: InstanceOpt = PRIMARY,
                      url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Create the subscriber login, or give it a new password. The password is printed once, to standard output."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.replication_login_drop(instance=instance) if drop else lh.lakebase.replication_login_issue(instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    elif drop:
        output.info(f"Login '{result['role']}' {'dropped' if result['dropped'] else 'was already gone'}.")
    else:
        output.info(f"Login '{result['role']}' {'created' if result['created'] else 'has a new password'}. The password is shown once:")
        typer.echo(result["password"])


SourceHost = Annotated[str, typer.Option("--host", help="Host of the external PostgreSQL (a private address needs LAKEHOUSE_FETCH_ALLOW_HOSTS on the server).")]
SourceDatabase = Annotated[str, typer.Option("--source-database", help="Database on the source.")]
SourceUser = Annotated[str, typer.Option("--user", help="A role on the source with the REPLICATION attribute.")]
SourcePort = Annotated[int, typer.Option("--port", help="Port of the source.")]
SourcePassword = Annotated[str, typer.Option("--password", envvar="LAKEHOUSE_SOURCE_PASSWORD", prompt=True, hide_input=True,
                                             help="Password of that role. Read from LAKEHOUSE_SOURCE_PASSWORD or asked for; it is stored in the vault.")]
SourceSsl = Annotated[str, typer.Option("--sslmode", help="disable, prefer, require, verify-ca or verify-full.")]
PublicationsOpt = Annotated[list[str], typer.Option("--publication", "-p", help="A publication on the source, repeated.")]


@replication_app.command("subscriptions")
def replication_subscriptions(ctx: typer.Context, database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
                              as_json: JsonOpt = False) -> None:
    """List the subscriptions of a database with their state and tables ready."""
    with open_client(ctx, url, env, profile) as lh:
        page = lh.lakebase.subscriptions(database=database, instance=instance)
    rows = [{"name": s["name"], "state": s["state"], "tables": f"{s['tables']['ready']}/{s['tables']['total']}", "source": f"{s['source']['host']}:{s['source']['port']}", "slot": s["slot_name"]}
            for s in page["items"]]
    output.print_records(rows, ["name", "state", "tables", "source", "slot"], as_json=wants_json(ctx, as_json))


@replication_app.command("subscription-create")
def replication_subscription_create(ctx: typer.Context, name: Annotated[str, typer.Argument(help="Also the name of its slot on the source.")], host: SourceHost, source_database: SourceDatabase,
                                    user: SourceUser, publications: PublicationsOpt, password: SourcePassword, port: SourcePort = 5432, sslmode: SourceSsl = "require",
                                    copy_data: Annotated[bool, typer.Option("--copy-data/--no-copy-data", help="Copy the existing rows first.")] = True, database: DatabaseOpt = None,
                                    instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Copy the published tables of an external PostgreSQL here and follow it. The tables must exist here already."""
    source = {"host": host, "port": port, "database": source_database, "user": user, "password": password, "sslmode": sslmode}
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.subscription_create(name, source, publications, copy_data=copy_data, database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
        return
    output.info(f"Subscription '{name}' created (slot {result['slot_name']}).")
    for warning in result["warnings"]:
        output.info(f"Warning: {warning}")


@replication_app.command("subscription-enable")
def replication_subscription_enable(ctx: typer.Context, name: Annotated[str, typer.Argument()], off: Annotated[bool, typer.Option("--off", help="Disable instead of enable.")] = False,
                                    database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
                                    as_json: JsonOpt = False) -> None:
    """Enable a subscription, or disable it with --off."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.subscription_enable(name, not off, database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Subscription '{name}' {'enabled' if result['enabled'] else 'disabled'}.")


@replication_app.command("subscription-refresh")
def replication_subscription_refresh(ctx: typer.Context, name: Annotated[str, typer.Argument()], database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY, url: UrlOpt = None,
                                     env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Pick up tables added to the source's publication (they must exist here first)."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.subscription_refresh(name, database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        output.info(f"Subscription '{name}' refreshed.")


@replication_app.command("cutover")
def replication_cutover(ctx: typer.Context, name: Annotated[str, typer.Argument()], database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY, url: UrlOpt = None,
                        env: EnvOpt = None, profile: ProfileOpt = None, as_json: JsonOpt = False) -> None:
    """Check whether a subscription has caught up before you stop the source. Exits 1 when it has not; it changes nothing."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.subscription_cutover(name, database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
    else:
        for check in result["checks"]:
            output.info(f"{'ok  ' if check['ok'] else 'FAIL'} {check['id']}{': ' + check['detail'] if check['detail'] else ''}")
        for statement in result["sequences"]:
            typer.echo(statement)
    if not result["ready"]:
        raise typer.Exit(1)


@replication_app.command("subscription-drop")
def replication_subscription_drop(ctx: typer.Context, name: Annotated[str, typer.Argument()],
                                  force_local: Annotated[bool, typer.Option("--force-local", help="The source is gone: drop only the subscription here and leave its slot on the source.")] = False,
                                  database: DatabaseOpt = None, instance: InstanceOpt = PRIMARY, url: UrlOpt = None, env: EnvOpt = None, profile: ProfileOpt = None,
                                  as_json: JsonOpt = False) -> None:
    """Drop a subscription and its slot on the source."""
    with open_client(ctx, url, env, profile) as lh:
        result = lh.lakebase.subscription_drop(name, force_local=force_local, database=database, instance=instance)
    if wants_json(ctx, as_json):
        output.print_json(result)
        return
    output.info(f"Subscription '{name}' {'dropped' if result['dropped'] else 'was already gone'}.")
    if result.get("slot_left_on_source"):
        output.info(f"Drop the slot '{result['slot_left_on_source']}' on the source yourself: it holds WAL back there until you do.")
