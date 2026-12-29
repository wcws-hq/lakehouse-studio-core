#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for Managed PostgreSQL backups and point-in-time restore (pgBackRest). Exits non-zero when any check fails.

    cd backend && uv run python scripts/check_lakebase_pitr.py

Runs the real app in-process (FastAPI TestClient, API tokens, LAKEHOUSE_AUTH=enabled) against a throwaway LAKEHOUSE_HOME and port offset, with the managed
PostgreSQL cluster, pgBackRest and the restored clones started as real processes. Covers: setup (encrypted repository, archiving with the restart
confirmation, twice), full backup, 409 while one runs, request keys, point-in-time restore into a new instance (t1 rows present, t2 rows absent, primary
untouched), restore to a backup label, refused targets, atomic cleanup of a failed restore, verify/check/list, scheduler (due and missed slots), failing backup
with retries and notification, WAL archive failure alert and health, wrong passphrase, in-place restore with the safety backup, expire, clone deletion, a
Viewer refused everywhere, audit rows, and no secret in pgbackrest.conf, logs, API answers, history rows or audit details. An in place restore to a backup older
than a Data API enablement and some Connect logins leaves the Data API answering and every login in the state PostgreSQL really holds (kept, pending, revoked).
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

HOME = tempfile.mkdtemp(prefix="lh-pitr-")
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_PORT_OFFSET"] = "300"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import retry  # noqa: E402
from app.lakebase import backrest, confd, credentials, dataapi, instances, restore, store, tools  # noqa: E402
from app.lakebase import sql as lbsql  # noqa: E402
from app.main import app  # noqa: E402
from app.stores import compute  # noqa: E402
from app.stores import notify as notify_store  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402

PASSPHRASE = "pitr-check-passphrase-4242"
WRONG_PASSPHRASE = "not-the-right-passphrase-9999"
PRIMARY = "postgres"
BASE = f"/api/lakebase/{PRIMARY}/backups"
POLL_SECONDS = 1.0
BURST = 6  # requests with one request key sent at once
failures: list[str] = []
bodies: list[str] = []  # every API answer, scanned for secrets at the end


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + ("" if ok or not detail else f"   [{detail}]"))
    if not ok:
        failures.append(name)


def person(username: str, role: str) -> tuple[dict, dict[str, str]]:
    role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
    p = settings_store.create_principal("user", username, username, [role_id], [])
    token = settings_store.create_token(p["id"], creator=p, comment="pitr check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    return p, {"Authorization": f"Bearer {token}"}


client = TestClient(app)


def call(method: str, url: str, headers: dict[str, str], **kw):
    r = client.request(method, url, headers=headers, **kw)
    bodies.append(r.text)
    return r


def until(fn, timeout: float, what: str):
    """Poll `fn` until it returns something truthy; the failure message names what we waited for."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"timed out waiting for {what}")


def wait_run(h: dict[str, str], run_id: int, timeout: float = 300) -> dict:
    return until(lambda: (r := call("GET", f"{BASE}/runs/{run_id}", h).json())["status"] != "running" and r, timeout, f"backup run {run_id}")


def wait_job(h: dict[str, str], job_id: str, timeout: float = 300) -> dict:
    return until(lambda: (j := call("GET", f"{BASE}/restores/{job_id}", h).json())["status"] != "running" and j, timeout, f"restore {job_id}")


def run_backup(h: dict[str, str], kind: str = "full", **extra) -> dict:
    r = call("POST", f"{BASE}/run", h, json={"type": kind, **extra})
    assert r.status_code in (200, 202), r.text
    return wait_run(h, r.json()["run"]["id"])


def rows_of(inst_id: str, statement: str) -> list[dict]:
    return lbsql.query(instances.get(inst_id), statement)


def notifications(owner_id: str, event: str) -> list[dict]:
    return [n for n in notify_store.list_notifications(owner_id, False, 500, None)["items"] if n["event"] == event]


def tree_text(root: Path) -> str:
    """Every readable text file under `root` joined (pgbackrest.conf, logs); binary and unreadable files are skipped."""
    out = []
    for path in root.rglob("*"):
        if path.is_file() and path.stat().st_size < 5_000_000:
            try:
                out.append(path.read_text())
            except (OSError, UnicodeDecodeError):
                continue
    return "\n".join(out)


def utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def archived_through(stats: dict | None, wal: str) -> bool:
    """True when pg_stat_archiver says the segment `wal` (24 hex digits) or a later one of the same timeline reached the archive (a .history file is not a segment)."""
    last = (stats or {}).get("last_archived_wal") or ""
    return len(last) >= 24 and last[:8] == wal[:8] and last[:24] >= wal


def main() -> int:
    owner = settings_store.owner()
    settings_store.update_token_policy({"allow_admin_scopes": True})
    admin_token = settings_store.create_token(owner["id"], creator=owner, comment="pitr check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
    h = {"Authorization": f"Bearer {admin_token}"}
    _viewer, v = person("viewer@example.com", "Viewer")
    primary = instances.get(PRIMARY)

    # ---- tool state and permissions before anything is set up
    real_search = tools._search
    tools._search = lambda name: None if name == "pgbackrest" else real_search(name)
    missing = call("GET", f"{BASE}/status", h).json()
    check("tool missing: status says tool_missing with the install hint", missing["state"] == "tool_missing" and "pgBackRest" in (missing["message"] or "")
          and missing["tool"]["found"] is False)
    check("tool missing: run answers 503 tool_missing, not a crash", (r := call("POST", f"{BASE}/run", h, json={"type": "full"})).status_code == 503 and r.json().get("code") == "tool_missing")
    tools._search = real_search

    check("viewer: can read status", call("GET", f"{BASE}/status", v).status_code == 200)
    for label, method, path, body in (("settings", "GET", "/settings", None), ("save settings", "PUT", "/settings", {"encrypted": False}), ("enable archiving", "POST", "/archiving", {"restart": True}),
                                      ("run backup", "POST", "/run", {"type": "full"}), ("check", "POST", "/check", None), ("verify", "POST", "/verify", None),
                                      ("expire", "POST", "/expire", {}), ("restore", "POST", "/restore", {"mode": "new_instance", "target_type": "latest", "name": "viewer-try"})):
        r = call(method, BASE + path, v, **({"json": body} if body is not None else {}))
        check(f"viewer: {label} is refused (403)", r.status_code == 403, str(r.status_code))
    check("not set up: status state is not_enabled", call("GET", f"{BASE}/status", h).json()["state"] == "not_enabled")
    check("not set up: run is refused (409 archiving_not_enabled)", (r := call("POST", f"{BASE}/run", h, json={"type": "full"})).status_code == 409 and r.json()["code"] == "archiving_not_enabled")
    check("not set up: summary answers enabled false", call("GET", f"{BASE}/summary", h).json()["enabled"] is False)
    remote = call("GET", "/api/lakebase/postgres:nowhere/backups/status", h)
    check("unknown or remote instance: truthful refusal, not a crash", remote.status_code in (404, 409))

    # ---- start the primary, validation of settings
    started = call("POST", f"/api/lakebase/{PRIMARY}/start", h)
    check("primary starts", started.status_code == 200, started.text[:200])
    for label, body in (("short passphrase", {"encrypted": True, "secrets": {"cipher": "short"}}), ("relative repository path", {"repo": {"type": "posix", "path": "relative/dir"}}),
                        ("parent-directory path", {"repo": {"type": "posix", "path": "/tmp/../etc"}}), ("s3 without a bucket", {"repo": {"type": "s3", "endpoint": "s3.example.com", "region": "us-east-1"}}),
                        ("retention of zero full backups", {"retention": {"full": 0, "diff": 1, "archive": 1}}), ("bad time of day", {"schedule": {"enabled": True, "time_utc": "25:99", "full_weekday": 1, "diff_daily": True, "incr_every_hours": 0}})):
        r = call("PUT", f"{BASE}/settings", h, json=body)
        check(f"settings validation: {label} is refused", r.status_code in (400, 422), str(r.status_code))
    saved = call("PUT", f"{BASE}/settings", h, json={"encrypted": True, "secrets": {"cipher": PASSPHRASE}, "retention": {"full": 3, "diff": 3, "archive": 3}, "archive_timeout_seconds": 10})
    check("settings: encrypted repository with a passphrase is saved", saved.status_code == 200 and saved.json()["settings"]["secrets"] == {"cipher": True}, saved.text[:300])
    again = call("PUT", f"{BASE}/settings", h, json={"encrypted": True, "secrets": {"cipher": PASSPHRASE}, "retention": {"full": 3, "diff": 3, "archive": 3}, "archive_timeout_seconds": 10})
    check("settings: saving the same values again changes nothing", again.status_code == 200 and again.json()["changed"] is False)
    shown = call("GET", f"{BASE}/settings", h).json()
    check("settings: the passphrase is never returned", PASSPHRASE not in json.dumps(shown) and shown["secrets"]["cipher"] is True)
    s3 = call("PUT", f"{BASE}/settings", h, json={"repo": {"type": "s3", "bucket": "my-bucket", "endpoint": "s3.example.com", "region": "us-east-1"}, "secrets": {"s3_key": "AKIAEXAMPLE", "s3_key_secret": "example-secret-value"}})
    check("settings: an s3 repository is stored and reported as not verified here",
          s3.status_code == 200 and s3.json()["settings"]["repo"]["verified"] is False and s3.json()["settings"]["repo"]["verification"], s3.text[:300])
    check("settings: a posix repository is reported as verified", call("PUT", f"{BASE}/settings", h, json={"repo": {"type": "posix"}}).json()["settings"]["repo"]["verified"] is True)
    paths = backrest.paths(primary)
    conf_text = paths["conf"].read_text()
    check("config: pgbackrest.conf has the stanza, the port and no secret", "[lakebase-postgres]" in conf_text and "pg1-port=" in conf_text and "repo1-cipher-type=aes-256-cbc" in conf_text
          and PASSPHRASE not in conf_text and "s3-key" not in conf_text and "password" not in conf_text.lower())
    check("config: pgbackrest.conf is owner-only", paths["conf"].stat().st_mode & 0o077 == 0)

    # ---- archiving: the restart needs confirmation, a second call changes nothing
    r = call("POST", f"{BASE}/archiving", h, json={"restart": False})
    check("archiving: without the restart confirmation answers 409 restart_required", r.status_code == 409 and r.json()["code"] == "restart_required", r.text[:200])
    check("archiving: nothing was written before the confirmation", confd.get_setting(primary.cluster_dir, "backrest", "archive_mode") is None)
    r = call("POST", f"{BASE}/archiving", h, json={"restart": True})
    check("archiving: enabled with the restart (stanza created, check passed)", r.status_code == 200 and r.json()["restarted"] is True, r.text[:300])
    check("archiving: server settings are in the backrest block of lakebase.conf",
          confd.get_setting(primary.cluster_dir, "backrest", "archive_mode") == "on" and "archive-push" in (confd.get_setting(primary.cluster_dir, "backrest", "archive_command") or "")
          and confd.get_setting(primary.cluster_dir, "backrest", "archive_timeout") == "10")
    check("archiving: the archive command carries no secret", PASSPHRASE not in (confd.get_setting(primary.cluster_dir, "backrest", "archive_command") or ""))
    check("archiving: the server really archives", backrest.server_setting(primary, "archive_mode") == "on")
    r = call("POST", f"{BASE}/archiving", h, json={"restart": False})
    check("archiving: enabling twice answers changed false without a restart", r.status_code == 200 and r.json()["changed"] is False and r.json()["restarted"] is False, r.text[:200])
    st = call("GET", f"{BASE}/status", h).json()
    check("status: ok with archiving active", st["state"] == "ok" and st["archiving"]["active"] and st["repo"]["encrypted"] and st["repo"]["verified"], json.dumps(st)[:300])

    # ---- data, first backup, 409 while running, request keys
    lbsql.execute(primary, "create table pitr_rows (id serial primary key, note text not null, at timestamptz not null default clock_timestamp())")
    lbsql.execute(primary, "insert into pitr_rows (note) select 'base ' || g from generate_series(1, 50) g")
    key = uuid.uuid4().hex
    gate = threading.Barrier(BURST)

    def request_run():
        gate.wait()  # every thread sends the same key at the same moment, before any of them has inserted a run
        return call("POST", f"{BASE}/run", h, json={"type": "full", "request_key": key})
    with ThreadPoolExecutor(BURST) as pool:
        burst = [f.result() for f in [pool.submit(request_run) for _ in range(BURST)]]
    started = [r for r in burst if r.status_code == 202]
    first = started[0] if started else burst[0]
    check("backup: one request key sent several times at once starts exactly one run and every caller gets it (never 409 backup_running)",
          len(started) == 1 and all(r.status_code in (200, 202) for r in burst) and len({r.json()["run"]["id"] for r in burst}) == 1 and sum(r.json()["created"] for r in burst) == 1,
          str([(r.status_code, r.text[:80]) for r in burst]))
    check("backup: started in the background (202)", first.status_code == 202 and first.json()["created"] is True, first.text[:200])
    second = call("POST", f"{BASE}/run", h, json={"type": "full"})
    check("backup: a second one while it runs answers 409 backup_running", second.status_code == 409 and second.json()["code"] == "backup_running", second.text[:200])
    done = wait_run(h, first.json()["run"]["id"])
    check("backup: the first one finishes ok with a label and a size", done["status"] == "ok" and done["label"] and (done["size_bytes"] or 0) > 0, str(done))
    replay = call("POST", f"{BASE}/run", h, json={"type": "full", "request_key": key})
    check("backup: the same request key answers the first run, no new one", replay.status_code == 200 and replay.json()["created"] is False and replay.json()["run"]["id"] == first.json()["run"]["id"])
    base_label = done["label"]

    # ---- rows at t1, a gap, rows at t2; both reach the archive
    lbsql.execute(primary, "insert into pitr_rows (note) select 'one ' || g from generate_series(1, 10) g")
    t1 = rows_of(PRIMARY, "select clock_timestamp() as t")[0]["t"]
    time.sleep(4)
    lbsql.execute(primary, "insert into pitr_rows (note) select 'two ' || g from generate_series(1, 10) g")
    t2 = rows_of(PRIMARY, "select clock_timestamp() as t")[0]["t"]
    lbsql.execute(primary, "select pg_switch_wal()")
    until(lambda: (a := backrest.archiver(primary, fresh=True)) and a["last_archived_at"] and backrest.parse_iso(a["last_archived_at"]) > t2, 90, "the WAL segment with the t2 rows to be archived")
    target = t1 + timedelta(seconds=2)
    listing = call("GET", f"{BASE}/list", h).json()
    check("list: the backup set has type, label, times, sizes and WAL range", len(listing["backups"]) == 1 and {"label", "type", "started_at", "finished_at", "size_bytes", "repo_size_bytes", "wal_start", "wal_stop", "reference"} <= set(listing["backups"][0]))
    check("list: the restore window starts at the backup end and reaches the archived WAL", listing["window"]["earliest"] and listing["window"]["latest"]
          and backrest.parse_iso(listing["window"]["earliest"]) < target < backrest.parse_iso(listing["window"]["latest"]))
    check("list: the repository reports a size", (listing["repo_bytes"] or 0) > 0 and listing["cipher"] != "none")

    # ---- refused targets
    def restore_req(**body):
        return call("POST", f"{BASE}/restore", h, json=body)
    early = restore_req(target_type="time", target=utc(backrest.parse_iso(listing["window"]["earliest"]) - timedelta(hours=1)), name="too-early")
    check("restore: a time before the oldest backup is refused", early.status_code == 400 and early.json()["code"] == "target_too_early", early.text[:200])
    late = restore_req(target_type="time", target=utc(datetime.now(timezone.utc) + timedelta(days=1)), name="too-late")
    check("restore: a time after the newest archived WAL is refused", late.status_code == 400 and late.json()["code"] == "target_too_late", late.text[:200])
    last_change = backrest.parse_iso(listing["window"]["latest"])
    archived_at = backrest.parse_iso(backrest.archiver(primary, fresh=True)["last_archived_at"])
    # the platform itself commits now and then (the pooler's login maintenance pass), so "quiet" is read from the window the server reports, never from a timestamp taken earlier
    check("restore window: the newest time ends just before the last change in the archived WAL (not at the time the segment was archived)",
          last_change is not None and t1 < last_change < archived_at and listing["window"]["latest_note"] is None, str(listing["window"]))
    quiet = restore_req(target_type="time", target=utc(last_change + timedelta(seconds=1)), name="quiet")
    check("restore: a quiet database refuses a time after its last change (400 target_too_late naming the newest time, not a failed recovery)",
          quiet.status_code == 400 and quiet.json()["code"] == "target_too_late" and "newest time a restore can reach" in quiet.json()["detail"], quiet.text[:300])
    check("restore: the refusal creates nothing", [i.id for i in instances.list_all()] == [PRIMARY])
    inplace_quiet = restore_req(mode="in_place", target_type="time", target=utc(last_change + timedelta(seconds=1)), confirm=PRIMARY)
    check("restore: in place refuses it the same way before the safety backup or any change", inplace_quiet.status_code == 400 and inplace_quiet.json()["code"] == "target_too_late"
          and not [x for x in call("GET", f"{BASE}/runs?limit=100", h).json()["items"] if x["trigger"] == "pre-restore"], inplace_quiet.text[:300])
    edge = restore_req(target_type="time", target=utc(last_change), name="atedge")
    edge_job = wait_job(h, edge.json()["job"]["id"]) if edge.status_code == 202 else {"status": "refused", "error": edge.text}
    edge_notes = {r["note"] for r in rows_of("postgres-atedge", "select note from pitr_rows")} if edge_job["status"] == "succeeded" else set()
    check("restore: the newest time the window offers recovers (the instance reaches it and holds everything before the last change)",
          edge_job["status"] == "succeeded" and {f"one {i}" for i in (1, 10)} <= edge_notes, edge_job.get("error") or "")
    call("DELETE", "/api/lakebase/postgres-atedge?confirm=postgres-atedge", h)
    check("restore: a time that is not a time is refused", restore_req(target_type="time", target="yesterday-ish", name="bad").json()["code"] == "invalid_target")
    check("restore: an unknown backup label is refused", restore_req(target_type="backup", target="20200101-000000F", name="bad").json()["code"] == "invalid_target")
    check("restore: a bad instance name is refused", restore_req(target_type="latest", name="Bad Name!").status_code == 400)
    check("restore: no name is refused", restore_req(target_type="latest").json()["code"] == "name_required")
    check("restore: nothing was created by the refused requests", [i.id for i in instances.list_all()] == [PRIMARY])
    check("restore: in place without the typed name is refused", restore_req(mode="in_place", target_type="latest").json()["code"] == "confirmation_required")

    # ---- point-in-time restore into a new instance
    rkey = uuid.uuid4().hex
    gate = threading.Barrier(BURST)

    def request_restore():
        gate.wait()
        return restore_req(target_type="time", target=utc(target), name="pitr1", request_key=rkey)
    with ThreadPoolExecutor(BURST) as pool:
        burst = [f.result() for f in [pool.submit(request_restore) for _ in range(BURST)]]
    accepted = [r for r in burst if r.status_code == 202]
    first_restore = accepted[0] if accepted else burst[0]
    check("restore: one request key sent several times at once starts exactly one restore and every caller gets its job (never 409 name_taken)",
          len(accepted) == 1 and all(r.status_code in (200, 202) for r in burst) and len({r.json()["job"]["id"] for r in burst}) == 1, str([(r.status_code, r.text[:80]) for r in burst]))
    check("restore: request accepted (202) with a job and a new instance id", first_restore.status_code == 202 and first_restore.json()["job"]["clone_id"] == "postgres-pitr1", first_restore.text[:300])
    again = restore_req(target_type="time", target=utc(target), name="pitr1", request_key=rkey)
    check("restore: the same request key answers the same job (200), no second clone", again.status_code == 200 and again.json()["created"] is False
          and again.json()["job"]["id"] == first_restore.json()["job"]["id"])
    job = wait_job(h, first_restore.json()["job"]["id"])
    check("restore: the job succeeds with every step done", job["status"] == "succeeded" and all(s["status"] == "done" for s in job["steps"]), json.dumps(job)[:500])
    check("restore: exactly one clone exists", [i.id for i in instances.list_all()] == [PRIMARY, "postgres-pitr1"])
    clone = instances.get("postgres-pitr1")
    check("restore: the clone is running on its own port", clone.engine.health()["status"] == "ready" and clone.ports.postgres != primary.ports.postgres)
    notes = {r["note"] for r in rows_of("postgres-pitr1", "select note from pitr_rows")}
    check("restore: the clone has the base and t1 rows", {f"base {i}" for i in (1, 50)} <= notes and {f"one {i}" for i in (1, 10)} <= notes)
    check("restore: the clone has none of the t2 rows", not any(n.startswith("two ") for n in notes))
    primary_notes = {r["note"] for r in rows_of(PRIMARY, "select note from pitr_rows")}
    check("restore: the primary still has both t1 and t2 rows", any(n.startswith("one ") for n in primary_notes) and any(n.startswith("two ") for n in primary_notes))
    check("restore: the clone is promoted and does not archive", rows_of("postgres-pitr1", "select pg_is_in_recovery() as r, current_setting('archive_mode') as m")[0] == {"r": False, "m": "off"})
    auto = (clone.cluster_dir / "postgresql.auto.conf").read_text()
    check("restore: restore_command and recovery targets are gone from the clone", "restore_command" not in auto and "recovery_target" not in auto)
    check("restore: the clone has no backrest block (never archives into the source)", "backrest" not in confd.read_sections(clone.cluster_dir))
    ccfg, pcfg = compute.get_engine_config("postgres-pitr1"), compute.get_engine_config(PRIMARY)
    check("restore: the clone has its own engine config with a new admin password", ccfg["managed"] is True and ccfg["host"] == "127.0.0.1" and ccfg["port"] == clone.ports.postgres
          and ccfg["user"] == pcfg["user"] and ccfg["database"] == pcfg["database"] and ccfg["password"] != pcfg["password"])
    try:
        import psycopg
        psycopg.connect(host="127.0.0.1", port=ccfg["port"], dbname="postgres", user=ccfg["user"], password=pcfg["password"], connect_timeout=5).close()
        check("restore: the source's admin password no longer opens the clone", False)
    except Exception:  # noqa: BLE001 - any refusal is the expected outcome
        check("restore: the source's admin password no longer opens the clone", True)
    check("restore: a restore notification was delivered", until(lambda: notifications(owner["id"], "lakebase.restore.finished"), 20, "the restore notification") is not None)
    listed = call("GET", f"{BASE}/restores", h).json()
    check("restore: the jobs list is paginated and has the job", listed["total"] >= 1 and listed["items"][0]["id"] == job["id"] and listed["limit"] > 0)

    # ---- restore to a backup label
    by_label = restore_req(target_type="backup", target=base_label, name="atbackup")
    label_job = wait_job(h, by_label.json()["job"]["id"])
    base_only = {r["note"] for r in rows_of("postgres-atbackup", "select note from pitr_rows")}
    check("restore: a backup label restores the data as of that backup", label_job["status"] == "succeeded" and len(base_only) == 50 and not any(n.startswith(("one ", "two ")) for n in base_only), label_job.get("error") or "")

    # ---- a failed restore leaves nothing behind
    real_start = restore._start
    restore._start = lambda inst: (_ for _ in ()).throw(restore.LakebaseError("simulated start failure", status=409, code="start_failed"))
    failed_req = restore_req(target_type="latest", name="willfail")
    failed_job = wait_job(h, failed_req.json()["job"]["id"])
    restore._start = real_start
    check("restore failure: the job ends failed with the reason", failed_job["status"] == "failed" and "simulated start failure" in failed_job["error"], failed_job.get("error") or "")
    check("restore failure: the step that was running is shown as failed, none keeps spinning", any(s["status"] == "failed" for s in failed_job["steps"]) and not any(s["status"] == "running" for s in failed_job["steps"]), str(failed_job["steps"]))
    check("restore failure: the half-built clone is gone (registry, files, rows)", "postgres-willfail" not in [i.id for i in instances.list_all()]
          and not (Path(HOME) / "lakebase" / "clones" / "willfail").exists() and "willfail" not in [c["slug"] for c in instances.clones()])
    check("restore failure: a failure notification was delivered", any("failed" in n["title"].lower() for n in notifications(owner["id"], "lakebase.restore.finished")))
    retry_req = restore_req(target_type="latest", name="willfail")
    check("restore failure: the same name can be used again afterwards", retry_req.status_code == 202)
    wait_job(h, retry_req.json()["job"]["id"])

    # ---- check, verify
    c = call("POST", f"{BASE}/check", h)
    check("check: passes and the result is stored", c.status_code == 200 and c.json()["status"] == "ok", c.text[:200])
    vf = call("POST", f"{BASE}/verify", h)
    check("verify: passes and the result is stored", vf.status_code == 200 and vf.json()["status"] == "ok", vf.text[:300])
    ops = call("GET", f"{BASE}/operations", h).json()
    check("operations: results are listed newest first with output", ops["total"] >= 2 and ops["items"][0]["kind"] == "verify" and ops["items"][0]["output"])
    check("operations: results need engines.manage", call("GET", f"{BASE}/operations", v).status_code == 403)
    check("summary: set up, with age and next run keys", (s := call("GET", f"{BASE}/summary", h).json())["enabled"] is True and s["last_ok_at"] and s["age_hours"] is not None and "next_run_at" in s)

    # ---- scheduler: a due slot starts a backup, a handled slot does not, a missed slot runs once
    moment = datetime.now(timezone.utc) + timedelta(days=2)
    sched = {"enabled": True, "time_utc": "00:00", "full_weekday": moment.weekday(), "diff_daily": True, "incr_every_hours": 0}
    check("schedule: saved", call("PUT", f"{BASE}/settings", h, json={"schedule": sched}).status_code == 200)
    before = call("GET", f"{BASE}/runs?limit=100", h).json()["total"]
    backrest._tick(datetime.now(timezone.utc))
    check("scheduler: nothing runs before a slot is due", call("GET", f"{BASE}/runs?limit=100", h).json()["total"] == before)
    check("schedule: the next run is reported", call("GET", f"{BASE}/status", h).json()["schedule"]["next_run_at"])
    backrest._tick(moment)
    scheduled = until(lambda: next((x for x in call("GET", f"{BASE}/runs?limit=100", h).json()["items"] if x["trigger"] == "scheduled"), None), 30, "the scheduled run")
    finished = wait_run(h, scheduled["id"])
    check("scheduler: the missed slot started a full backup that finished ok", finished["status"] == "ok" and finished["type"] == "full" and finished["actor"] == "system", str(finished))
    backrest._tick(moment)
    check("scheduler: a handled slot does not run again", len([x for x in call("GET", f"{BASE}/runs?limit=100", h).json()["items"] if x["trigger"] == "scheduled"]) == 1)

    # ---- a failing backup retries, then notifies; WAL archiving failure is reported once
    real_policy = backrest.RETRY
    backrest.RETRY = retry.RetryPolicy(max_attempts=2, initial_delay_seconds=0, backoff_multiplier=1, max_delay_seconds=0, jitter=False, retry_on="all")
    repo_dir = paths["default_repo"]
    moved = repo_dir.with_name("repo.moved")
    repo_dir.rename(moved)
    failed_before = len(notifications(owner["id"], "lakebase.backup.failed"))
    bad = run_backup(h, "incr")
    check("failure: the backup failed after its retries with a plain error", bad["status"] == "failed" and bad["attempts"] == 2 and bad["error"], str(bad))
    check("failure: each attempt is recorded", len(bad["attempt_log"]) == 2 and all(a["status"] == "failed" for a in bad["attempt_log"]) and bad["attempt_log"][0]["retry_at"] is not None)
    check("failure: nothing in the error leaks the passphrase", PASSPHRASE not in (bad["error"] or ""))
    check("failure: lakebase.backup.failed was notified", until(lambda: len(notifications(owner["id"], "lakebase.backup.failed")) > failed_before, 20, "the failure notification"))
    real_grace = backrest.ARCHIVE_FAIL_GRACE_SECONDS
    backrest.ARCHIVE_FAIL_GRACE_SECONDS = 0
    lbsql.execute(primary, "insert into pitr_rows (note) values ('during outage')")
    lbsql.execute(primary, "select pg_switch_wal()")
    until(lambda: (a := backrest.archiver(primary, fresh=True)) and a["failing"], 60, "pg_stat_archiver to report the failure")
    alerts_before = len(notifications(owner["id"], "lakebase.backup.failed"))
    backrest._tick()
    until(lambda: len(notifications(owner["id"], "lakebase.backup.failed")) > alerts_before, 20, "the archive failure notification")
    backrest._tick()
    backrest._tick()
    time.sleep(2)
    check("archive failure: notified once however many ticks see it", len(notifications(owner["id"], "lakebase.backup.failed")) == alerts_before + 1)
    health = backrest.health()
    entry = next(e for e in health["instances"] if e["id"] == PRIMARY)
    check("health: shape for ops", {"id", "enabled", "last_ok_at", "age_hours", "last_failed_at", "last_error", "next_run_at", "wal_lag_bytes", "wal_lag_seconds", "archive_failing", "repo_bytes", "healthy"} <= set(entry)
          and set(health) == {"instances", "age_hours", "failing"})
    check("health: failing archive and a failed backup make the instance unhealthy", entry["archive_failing"] is True and entry["healthy"] is False and health["failing"] >= 1 and entry["last_error"])
    check("status: reports failing", call("GET", f"{BASE}/status", h).json()["state"] == "failing")
    moved.rename(repo_dir)
    backrest.ARCHIVE_FAIL_GRACE_SECONDS = real_grace
    until(lambda: lbsql.execute(primary, "select pg_switch_wal()") is None and not (backrest.archiver(primary, fresh=True) or {"failing": True})["failing"], 150, "archiving to recover")
    backrest._tick()
    check("archive failure: recovery clears the alert", store.kv_get(PRIMARY, backrest.ALERT_KEY) is None and store.kv_get(PRIMARY, backrest.WATCH_KEY) is None)
    good = run_backup(h, "incr")
    backrest.RETRY = real_policy
    entry = next(e for e in backrest.health()["instances"] if e["id"] == PRIMARY)
    check("failure: the repaired repository takes a backup again and health recovers", good["status"] == "ok" and entry["healthy"] is True and entry["archive_failing"] is False, str(entry))
    check("health: schedule enabled gives the worst age", isinstance(backrest.health()["age_hours"], float))

    # ---- wrong passphrase fails, the right one works again
    bad_pass = call("PUT", f"{BASE}/settings", h, json={"secrets": {"cipher": WRONG_PASSPHRASE}})
    check("passphrase: a changed passphrase on a running server asks for a restart", bad_pass.status_code == 200 and bad_pass.json()["restart_required"] is True, bad_pass.text[:200])
    wrong = call("POST", f"{BASE}/check", h)
    check("passphrase: pgBackRest refuses the wrong one (409, plain message)", wrong.status_code == 409 and wrong.json()["detail"] and WRONG_PASSPHRASE not in wrong.text, wrong.text[:300])
    wrong_run = call("GET", f"{BASE}/list", h)
    check("passphrase: listing with the wrong one fails the same way", wrong_run.status_code == 409 and WRONG_PASSPHRASE not in wrong_run.text)
    call("PUT", f"{BASE}/settings", h, json={"secrets": {"cipher": PASSPHRASE}})
    check("passphrase: the right one works again", call("POST", f"{BASE}/check", h).status_code == 200)
    check("passphrase: encryption cannot be switched off on a repository that has backups", call("PUT", f"{BASE}/settings", h, json={"encrypted": False}).json().get("code") == "encryption_locked")

    # ---- in-place restore: safety backup first, then the data goes back to the target
    r = restore_req(mode="in_place", target_type="time", target=utc(target), confirm="wrong-name")
    check("in place: a wrong typed name is refused", r.status_code == 400 and r.json()["code"] == "confirmation_required")
    runs_before = call("GET", f"{BASE}/runs?limit=100", h).json()["total"]
    placed = restore_req(mode="in_place", target_type="time", target=utc(target), confirm=PRIMARY)
    check("in place: accepted (202)", placed.status_code == 202, placed.text[:200])
    during = call("POST", f"{BASE}/run", h, json={"type": "incr"})
    check("in place: a backup while it runs answers 409", during.status_code == 409 and during.json()["code"] == "backup_running", during.text[:200])
    place_job = wait_job(h, placed.json()["job"]["id"], 420)
    check("in place: the job succeeds", place_job["status"] == "succeeded", place_job.get("error") or "")
    pre = [x for x in call("GET", f"{BASE}/runs?limit=100", h).json()["items"] if x["trigger"] == "pre-restore"]
    check("in place: the safety backup is in the history as pre-restore and ok", len(pre) == 1 and pre[0]["status"] == "ok" and call("GET", f"{BASE}/runs?limit=100", h).json()["total"] == runs_before + 1)
    after_notes = {r["note"] for r in rows_of(PRIMARY, "select note from pitr_rows")}
    check("in place: the primary is back at the target (t1 rows, no t2 rows)", any(n.startswith("one ") for n in after_notes) and not any(n.startswith("two ") for n in after_notes) and "during outage" not in after_notes)
    check("in place: recovery settings are cleaned and archiving continues", "restore_command" not in (primary.cluster_dir / "postgresql.auto.conf").read_text()
          and backrest.server_setting(primary, "archive_mode") == "on" and call("POST", f"{BASE}/check", h).status_code == 200)

    # ---- a restore that fails after the files were replaced rolls back to the safety backup and never leaves the instance stopped. The request-time check
    # refuses a time past the last change, so the failure is forced by handing the restore such a target directly: the server then really fails recovery.
    def pre_restore_runs() -> int:
        return len([x for x in call("GET", f"{BASE}/runs?limit=100", h).json()["items"] if x["trigger"] == "pre-restore"])

    def primary_notes() -> set[str]:
        return {r["note"] for r in rows_of(PRIMARY, "select note from pitr_rows")}

    real_resolve, real_start_step = restore.resolve_target, restore._start
    beyond = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S.000+00")
    restore.resolve_target = lambda inst, kind, value: (["--type=time", f"--target={beyond}", "--target-action=promote"], "a time past the last change")
    held, safety_before = primary_notes(), pre_restore_runs()
    forced = restore_req(mode="in_place", target_type="time", target=utc(t1), confirm=PRIMARY)
    forced_job = wait_job(h, forced.json()["job"]["id"], 420) if forced.status_code == 202 else {"status": "refused", "steps": [], "error": forced.text}
    restore.resolve_target = real_resolve
    by_key = {s["key"]: s["status"] for s in forced_job["steps"]}
    check("rollback: a recovery that cannot reach its target fails the job and says the instance was restored to its previous state",
          forced_job["status"] == "failed" and "failed, instance restored to its previous state" in (forced_job["error"] or ""), forced_job.get("error") or "")
    check("rollback: the steps show recovery failed and the rollback done, none left running", by_key.get("recover") == "failed" and by_key.get("rollback") == "done"
          and "running" not in by_key.values(), str(forced_job["steps"]))
    check("rollback: the instance is running, out of recovery, with its data as before the restore",
          primary.engine.health()["status"] == "ready" and rows_of(PRIMARY, "select pg_is_in_recovery() as r")[0]["r"] is False and primary_notes() == held)
    check("rollback: a safety backup was taken, recovery settings are cleaned and archiving works again", pre_restore_runs() == safety_before + 1
          and "restore_command" not in (primary.cluster_dir / "postgresql.auto.conf").read_text() and call("POST", f"{BASE}/check", h).status_code == 200)
    lbsql.execute(primary, "insert into pitr_rows (note) values ('after rollback')")
    held = primary_notes()
    check("rollback: the instance takes writes again", "after rollback" in held)
    # when the rollback itself cannot start the server the message says so and the instance is reported stopped: nothing claims a state it is not in
    restore.resolve_target = lambda inst, kind, value: (["--type=time", f"--target={beyond}", "--target-action=promote"], "a time past the last change")
    restore._start = lambda inst: (_ for _ in ()).throw(restore.LakebaseError("simulated start failure", status=409, code="start_failed"))
    stuck = restore_req(mode="in_place", target_type="time", target=utc(t1), confirm=PRIMARY)
    stuck_job = wait_job(h, stuck.json()["job"]["id"], 420) if stuck.status_code == 202 else {"status": "refused", "steps": [], "error": stuck.text}
    restore.resolve_target, restore._start = real_resolve, real_start_step
    check("rollback: when putting the data back fails too, the job says so and names the safety backup", stuck_job["status"] == "failed"
          and "could not be put back" in (stuck_job["error"] or "") and "safety backup" in (stuck_job["error"] or "") and "restored to its previous state" not in (stuck_job["error"] or ""),
          stuck_job.get("error") or "")
    check("rollback: a rollback that could not start the server reports the instance as stopped", primary.engine.health()["status"] != "ready")
    restore._start(primary)  # what an administrator does next: start it; the safety backup's data is in place and recovery finishes
    restore._wait_recovered(primary)
    restore._clear_recovery_settings(primary)
    restore._sync_access(primary)
    check("rollback: after starting the instance the data is as it was before the failed restore", primary_notes() == held and call("POST", f"{BASE}/check", h).status_code == 200)

    # ---- in place, to a backup older than a Data API enablement and some logins: PostgreSQL's roles go back, the application brings them in step again
    DA = f"/api/lakebase/{PRIMARY}/data-api"
    CN = f"/api/lakebase/{PRIMARY}/connect/credentials"
    admin_cfg = lbsql.admin_config(primary)

    def logs_in(role: str, secret: str) -> bool:
        try:
            with psycopg.connect(host=admin_cfg["host"], port=admin_cfg["port"], dbname="postgres", user=role, password=secret, connect_timeout=5) as conn:
                return conn.execute("select 1").fetchone() is not None
        except psycopg.Error:
            return False

    def issue(name: str) -> str:
        body = call("POST", CN, h, json={"name": name, "profile": "read_only", "database": "postgres", "schemas": ["public"]}).json()
        return body["secret"]

    def rotate(name: str) -> str:
        return call("POST", f"{CN}/{name}/rotate", h).json()["secret"]

    def states() -> dict[str, str]:
        return {c["name"]: c["state"] for c in call("GET", f"{CN}?page_size=100", h).json()["credentials"]}

    def role_exists(role: str) -> bool:
        return bool(rows_of(PRIMARY, f"select 1 from pg_roles where rolname = '{role}'"))

    def rest_ok() -> bool:
        r = call("GET", f"/api/lakebase/{PRIMARY}/rest/pitr_api", h)
        return r.status_code == 200 and [x["note"] for x in r.json()] == ["visible"]

    lbsql.execute(primary, "create table pitr_api (id serial primary key, note text)")
    lbsql.execute(primary, "insert into pitr_api (note) values ('visible')")
    secrets_kept = {"pitr_keep": issue("pitr_keep"), "pitr_rot": issue("pitr_rot"), "pitr_gone": issue("pitr_gone")}
    anchor = run_backup(h, "full")
    check("in place + access: the anchor backup is taken before the Data API and the later logins exist", anchor["status"] == "ok" and logs_in("lbu_pitr_keep", secrets_kept["pitr_keep"]))
    enabled = call("POST", f"{DA}/enable", h)
    check("in place + access: the Data API is enabled after the backup", enabled.status_code == 200 and call("PUT", f"{DA}/settings", h, json={"exposed_schemas": ["public"]}).status_code == 200, enabled.text[:200])
    grant = call("PUT", f"{DA}/objects", h, json={"schema": "public", "name": "pitr_api", "kind": "table", "signature": "", "enabled": True,
                                                  "grants": [{"role": r, "privileges": ["SELECT"]} for r in ("lbapi_owner", "lbapi_admin", "lbapi_editor", "lbapi_viewer")]})
    check("in place + access: a table is exposed and answers before the restore", grant.status_code == 200 and rest_ok(), grant.text[:200])
    secrets_kept["pitr_new"] = issue("pitr_new")
    secrets_kept["pitr_rot_after"] = rotate("pitr_rot")
    check("in place + access: a login rotated after the backup works with its new password only", logs_in("lbu_pitr_rot", secrets_kept["pitr_rot_after"]) and not logs_in("lbu_pitr_rot", secrets_kept["pitr_rot"]))
    revoked = call("DELETE", f"{CN}/pitr_gone", h)
    check("in place + access: a login revoked after the backup is gone", revoked.status_code == 200 and not role_exists("lbu_pitr_gone"))

    def restore_to_anchor(label: str = anchor["label"]) -> dict:
        placed = restore_req(mode="in_place", target_type="backup", target=label, confirm=PRIMARY)
        assert placed.status_code == 202, placed.text
        return wait_job(h, placed.json()["job"]["id"], 420)

    def after_restore(label: str, new_secret: str, rot_secret: str) -> None:
        until(lambda: call("GET", DA, h).json()["state"] == "running", 30, "the Data API to run again")
        check(f"{label}: the Data API answers again and the authenticator exists with a login", rest_ok() and bool(rows_of(PRIMARY, "select 1 from pg_roles where rolname = 'lbapi_authenticator' and rolcanlogin")))
        check(f"{label}: the grants recorded on the Objects tab are applied again", rows_of(PRIMARY, "select has_table_privilege('lbapi_viewer', 'public.pitr_api', 'select') as ok")[0]["ok"] is True)
        seen = states()
        check(f"{label}: a login from before the backup still works with its own password", seen["pitr_keep"] == "active" and logs_in("lbu_pitr_keep", secrets_kept["pitr_keep"]), str(seen))
        check(f"{label}: logins whose role or password is not the issued one are not active", seen["pitr_new"] == "pending" and seen["pitr_rot"] == "pending", str(seen))
        check(f"{label}: no password of a pending login works", not logs_in("lbu_pitr_new", new_secret) and not logs_in("lbu_pitr_rot", rot_secret)
              and not logs_in("lbu_pitr_rot", secrets_kept["pitr_rot"]))
        check(f"{label}: the revoked login did not come back", seen["pitr_gone"] == "revoked" and not role_exists("lbu_pitr_gone") and not logs_in("lbu_pitr_gone", secrets_kept["pitr_gone"]))

    job1 = restore_to_anchor()
    check("in place + access: the restore succeeds and reports the sync step", job1["status"] == "succeeded" and any(s["key"] == "sync" and s["status"] == "done" for s in job1["steps"]), str(job1))
    after_restore("in place + access", secrets_kept["pitr_new"], secrets_kept["pitr_rot_after"])
    check("in place + access: rotating a pending login issues a password that works", (lambda s: logs_in("lbu_pitr_new", s) and states()["pitr_new"] == "active")(rotate("pitr_new")))
    check("in place + access: creating a pending name again resumes it", (lambda s: logs_in("lbu_pitr_rot", s) and states()["pitr_rot"] == "active")(issue("pitr_rot")))
    new_secret, rot_secret = rotate("pitr_new"), rotate("pitr_rot")
    check("in place + access: both work before the second restore", logs_in("lbu_pitr_new", new_secret) and logs_in("lbu_pitr_rot", rot_secret))
    job2 = restore_to_anchor()
    check("in place + access: a second restore to the same backup succeeds", job2["status"] == "succeeded", job2.get("error") or "")
    after_restore("in place + access, second restore", new_secret, rot_secret)
    before = states()
    again = (credentials.resync(primary), credentials.resync(primary))
    check("in place + access: syncing again changes nothing", again[0] == again[1] and states() == before and rest_ok() and dataapi.resync(primary)["enabled"] is True and rest_ok(), str(again))
    with_api = run_backup(h, "incr")
    check("in place + access: a disabled Data API gets its authenticator blocked after a restore to a backup that had it on", with_api["status"] == "ok" and call("POST", f"{DA}/disable", h).status_code == 200
          and restore_to_anchor(with_api["label"])["status"] == "succeeded" and rows_of(PRIMARY, "select 1 from pg_roles where rolname = 'lbapi_authenticator'")
          and not rows_of(PRIMARY, "select 1 from pg_roles where rolname = 'lbapi_authenticator' and rolcanlogin") and call("GET", DA, h).json()["state"] == "disabled")

    # ---- a time target from before the platform role's password was replaced (the restored role holds an earlier password while the server still replays
    # WAL and refuses writes), after earlier restores moved the instance to newer timelines (the newest backup before the time is then on a timeline the server
    # no longer follows: pgBackRest refuses it and an older backup of the followed history is used)
    lbsql.execute(primary, "insert into pitr_rows (note) values ('before rotation')")
    t_pre = rows_of(PRIMARY, "select clock_timestamp() as t")[0]["t"]
    time.sleep(2)
    archived_before = backrest.archiver(primary, fresh=True)
    rotated = call("POST", f"/api/lakebase/{PRIMARY}/security/rotate", h, json={"force": True, "confirm": PRIMARY})
    check("rotate: the secrets are replaced (forced, confirmed)", rotated.status_code == 200 and rotated.json()["rotated"] is True and rotated.json()["admin_password"] == "rotated", rotated.text[:300])
    lbsql.execute(primary, "insert into pitr_rows (note) values ('after rotation')")
    time.sleep(1)
    t_post = rows_of(PRIMARY, "select clock_timestamp() as t")[0]["t"]  # a moment after that row committed
    lbsql.execute(primary, "insert into pitr_rows (note) values ('after the target')")  # recovery stops at the first commit past the target: without one, the WAL ends before it
    marked = rows_of(PRIMARY, "select pg_walfile_name(pg_current_wal_lsn()) as wal")[0]["wal"]  # the segment holding both rows
    lbsql.execute(primary, "select pg_switch_wal()")
    # The proof is the segment, not a clock: the rotation can finish within a second of the pause above, and `last_archived_at` has whole-second precision, so "newer than
    # t_pre plus a few seconds" is a moment no archive after the switch needs to reach.
    archived = until(lambda: (a := backrest.archiver(primary, fresh=True)) and archived_through(a, marked) and a, 90, "the WAL after the rotation to be archived")
    check("rotate: WAL archiving continues (the segment holding the row written after it is archived, none failing)",
          archived["archived_count"] > (archived_before or {}).get("archived_count", archived["archived_count"]) and not archived["failing"], f"{archived_before} -> {archived}")
    time.sleep(2)  # the newest time a restore may target has whole-second precision: the segment `check` archives next moves it past t_post
    verified = call("POST", f"{BASE}/check", h)
    check("rotate: pgbackrest check succeeds with the new password (it switches a segment and waits for it)", verified.status_code == 200 and verified.json()["status"] == "ok", verified.text[:300])
    old_password = lbsql.admin_config(primary)["password"]
    after = restore_req(mode="in_place", target_type="time", target=utc(t_post), confirm=PRIMARY)
    check("rotate then restore: a time after the rotation is accepted (202)", after.status_code == 202, after.text[:200])
    after_job = wait_job(h, after.json()["job"]["id"], 420) if after.status_code == 202 else {"status": "refused", "steps": [], "error": after.text}
    check("rotate then restore: the job to a time after the rotation succeeds", after_job["status"] == "succeeded" and all(s["status"] == "done" for s in after_job["steps"]),
          after_job.get("error") or str(after_job["steps"]))
    notes_post = {r["note"] for r in rows_of(PRIMARY, "select note from pitr_rows")}
    check("rotate then restore: the data runs up to the time and not past it", {"before rotation", "after rotation"} <= notes_post and "after the target" not in notes_post, str(sorted(notes_post))[:200])
    check("rotate then restore: the rotated password is the one the role holds", lbsql.admin_config(primary)["password"] == old_password and bool(rows_of(PRIMARY, "select 1 as ok")))
    timed = restore_req(mode="in_place", target_type="time", target=utc(t_pre), confirm=PRIMARY)
    check("rotate then restore: a time before the rotation is accepted (202)", timed.status_code == 202, timed.text[:200])
    timed_job = wait_job(h, timed.json()["job"]["id"], 420)
    check("rotate then restore: the job succeeds although the restored role has an earlier password", timed_job["status"] == "succeeded", timed_job.get("error") or "")
    check("rotate then restore: no step is left running or failed", all(s["status"] == "done" for s in timed_job["steps"]), str(timed_job["steps"]))
    notes_now = {r["note"] for r in rows_of(PRIMARY, "select note from pitr_rows")}
    check("rotate then restore: the data is as it was at that time", "before rotation" in notes_now and "after rotation" not in notes_now, str(sorted(notes_now))[:200])
    check("rotate then restore: the application's own password works again (it was set back)", lbsql.admin_config(primary)["password"] == old_password and bool(rows_of(PRIMARY, "select 1 as ok")))
    check("rotate then restore: archiving still works", call("POST", f"{BASE}/check", h).status_code == 200)
    second = call("POST", f"{BASE}/restore", h, json={"mode": "in_place", "target_type": "time", "target": utc(t_pre), "confirm": PRIMARY, "request_key": uuid.uuid4().hex})
    again_job = wait_job(h, second.json()["job"]["id"], 420) if second.status_code == 202 else {"status": "refused", "error": second.text}
    check("restore twice to the same time: succeeds again", again_job["status"] == "succeeded", again_job.get("error") or "")

    # ---- expire reduces the sets
    for _ in range(2):
        run_backup(h, "full")
    sets_before = len(call("GET", f"{BASE}/list", h).json()["backups"])
    strict = call("POST", f"{BASE}/expire", h, json={"full": 1})
    check("expire: keeping fewer than the policy needs confirm", strict.status_code == 400 and strict.json()["code"] == "confirmation_required")
    call("PUT", f"{BASE}/settings", h, json={"retention": {"full": 1, "diff": 1, "archive": 1}})
    ex = call("POST", f"{BASE}/expire", h, json={})
    sets_after = call("GET", f"{BASE}/list", h).json()["backups"]
    check("expire: the retention policy reduces the sets", ex.status_code == 200 and ex.json()["status"] == "ok" and len([b for b in sets_after if b["type"] == "full"]) == 1 and len(sets_after) < sets_before,
          f"{sets_before} -> {len(sets_after)}")
    ex2 = call("POST", f"{BASE}/expire", h, json={})
    check("expire: running it again is harmless", ex2.status_code == 200 and len(call("GET", f"{BASE}/list", h).json()["backups"]) == len(sets_after))
    check("expire: a stricter limit with confirm is accepted", call("POST", f"{BASE}/expire", h, json={"full": 1, "confirm": True}).status_code == 200)

    # ---- clone deletion removes its files
    clone_root = clone.engine.root
    check("clone files exist before deletion", clone_root.exists())
    check("clone deletion needs the typed name", call("DELETE", "/api/lakebase/postgres-pitr1?confirm=nope", h).status_code == 400)
    deleted = call("DELETE", "/api/lakebase/postgres-pitr1?confirm=postgres-pitr1", h)
    check("clone deletion: removes its files, jobs, config and registration", deleted.status_code == 200 and not clone_root.exists() and "postgres-pitr1" not in [i.id for i in instances.list_all()]
          and compute.get_engine_config("postgres-pitr1") is None)
    call("DELETE", "/api/lakebase/postgres-atbackup?confirm=postgres-atbackup", h)

    # ---- no secret anywhere
    leaks = {}
    haystacks = {"pgbackrest.conf": paths["conf"].read_text(), "pgBackRest logs": tree_text(paths["log"]), "API answers": "\n".join(bodies), "server log": primary.engine.log_file.read_text(),
                "lakebase.conf": (primary.cluster_dir / "lakebase.conf").read_text(), "postgresql.auto.conf": (primary.cluster_dir / "postgresql.auto.conf").read_text()}
    with closing(store.connect()) as c:
        rows = [dict(r) for r in c.execute("select * from backup_runs")] + [dict(r) for r in c.execute("select * from backup_ops")] + [dict(r) for r in c.execute("select * from restore_jobs")]
        haystacks["history rows"] = json.dumps(rows, default=str)
        haystacks["vault rows are sealed"] = json.dumps([dict(r) for r in c.execute("select name, sealed from secrets")])
    haystacks["audit details"] = json.dumps(settings_store.query_audit(None, "lakebase.backup", None, 500, 0)["items"], default=str)
    for where, text in haystacks.items():
        leaks[where] = [s for s in (PASSPHRASE, WRONG_PASSPHRASE, "example-secret-value") if s in text]
        check(f"secrets: none in {where}", not leaks[where], str(leaks[where]))
    check("secrets: the vault holds the passphrase", store.secret_get(PRIMARY, "backrest.cipher") == PASSPHRASE)
    audit = settings_store.query_audit(None, "lakebase.backup", None, 500, 0)["items"]
    actions = {a["action"] for a in audit}
    check("audit: settings, archiving, run, restore, check, verify and expire are recorded", {"lakebase.backup.settings", "lakebase.backup.archiving", "lakebase.backup.run", "lakebase.backup.restore.request",
                                                                                              "lakebase.backup.check", "lakebase.backup.verify", "lakebase.backup.expire", "lakebase.backup.restore_in_place"} <= actions, str(sorted(actions)))
    check("audit: refused requests of the viewer are recorded as denied", any(a["outcome"] == "denied" for a in settings_store.query_audit(None, "permission.denied", None, 200, 0)["items"]))
    check("audit: failed requests are recorded as failed", any(a["outcome"] == "failed" for a in audit))

    print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
    return 1 if failures else 0


def cleanup() -> None:
    instances.run_shutdown()  # stops the PostgREST process the Data API checks started
    for inst in instances.list_all():
        try:
            inst.engine.stop()
        except Exception as e:  # noqa: BLE001
            print(f"cleanup: could not stop {inst.id}: {e}")


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:  # noqa: BLE001 - report and still clean up
        import traceback
        traceback.print_exc()
        print(f"FAIL  script error: {exc}")
        code = 1
    finally:
        cleanup()
    sys.stdout.flush()
    shutil.rmtree(HOME, ignore_errors=True)
    os._exit(code)
