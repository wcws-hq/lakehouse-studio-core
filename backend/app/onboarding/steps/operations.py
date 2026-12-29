# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Setup companion steps of phase 12, Operations and safety: backups and a restore test, diagnostics, platform health alerts, rate limits, telemetry,
Delta maintenance, the installed version, automation access and the account console.

Every step applies to every workspace (these are core platform duties). Checks only read stores and files: they never run a backup, a verify, a
maintenance run or a notification. Actions call the same functions as the routers (`routers/backups.py`, `diagnostics.py`, `ops.py`, `maintenance.py`) and
need the permission those routers need.
"""
from __future__ import annotations

from typing import Any

from app import licensing
from app.auth import rbac
from app.diagnostics import alerts as diag_alerts
from app.diagnostics import forward as diag_forward
from app.diagnostics import store as diag_store
from app.helpdocs import anchor
from app.onboarding.model import Action, ActionResult, Check, Ctx, Doc, Field, Step, StepError, Where, check, item, plural
from app.ops import backups, health, limits, tracing
from app.paths import env_slug
from app.quality import maintenance
from app.quality.common import QualityError
from app.stores import lake as lake_registry
from app.stores import maintenance as maintenance_store
from app.stores import settings as settings_store

BACKUP_MAX_AGE_HOURS = 30 * 24
RECENT_BACKUP_HOURS = 24
EXAMPLE_NOTE = "Setup companion example"
MAINTENANCE_BATCH = 25
OPTIMIZE_CRON = "0 3 * * 0"  # Sundays 03:00 UTC
VACUUM_CRON = "0 4 * * 0"  # Sundays 04:00 UTC
VACUUM_DRY_RUN_DAYS = 14  # a weekly VACUUM needs a dry run that stays valid for more than 7 days, see quality/maintenance.py


# ------------------------------------------------------------------------------------------------------------------------------------ helpers

def _link(action_id: str, label: str, href: str, description: str) -> Action:
    return Action(action_id, label, kind="link", href=href, description=description)


def _slug() -> str:
    return backups.current().slug


def _days_text(hours: float | None) -> str:
    if hours is None:
        return "No successful backup yet."
    return "The last good backup is from today." if hours < 24 else f"The last good backup is {int(hours // 24)} days old."


def _newest_ok() -> dict[str, Any] | None:
    return next((m for m in backups.list_manifests(_slug()) if m.get("status") == "ok"), None)


def _backup_error(e: backups.BackupError) -> StepError:
    return StepError(e.status, str(e))


# ------------------------------------------------------------------------------------------------------------------------------------ backups

def _check_backup() -> Check:
    h = backups.health()
    age = h["age_hours"]
    fresh = age is not None and age <= BACKUP_MAX_AGE_HOURS
    return check(item("recent", "A backup succeeded in the last 30 days", fresh, _days_text(age)),
                 item("count", "Backups are kept", h["count"] > 0, plural(h["count"], "good backup")))


def _run_backup(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    note = params.get("note", "")
    if not isinstance(note, str) or len(note) > 200:
        raise StepError(422, "note must be text of at most 200 characters.")
    slug = _slug()
    if backups.running(slug):
        return ActionResult(ok=True, changed=False, message="Already running: a backup is in progress.")
    age = backups.health()["age_hours"]
    if age is not None and age <= RECENT_BACKUP_HOURS:
        return ActionResult(ok=True, changed=False, message="Already done: a backup succeeded in the last day.")
    try:
        manifest = backups.run(backups.current(), kind="manual", actor=ctx.username, include_delta=False, include_secrets=False, passphrase=None, note=note.strip(),
                               hooks=backups.instance_hooks())
    except backups.BackupError as e:
        raise _backup_error(e) from e
    ctx.audit("backup.create", "backup", manifest["id"], None, {"kind": "manual", "include_delta": False, "include_secrets": False, "encrypted": False})
    return ActionResult(ok=True, changed=True, message="A backup is stored. Big Delta tables are left out of this one; turn them on in the schedule.", data={"id": manifest["id"]})


def _undo_backup(ctx: Ctx, params: dict[str, Any]) -> None:
    note = (params.get("note") or "").strip()
    if not note:
        return
    for m in backups.list_manifests(_slug()):
        if m.get("note") == note and m.get("status") != "running":
            backups.delete(_slug(), m["id"])
            ctx.audit("backup.delete", "backup", m["id"], None, {"reason": "onboarding undo"})


# ------------------------------------------------------------------------------------------------------------------------------------ schedule

def _check_schedule() -> Check:
    s = backups.schedule_view()
    return check(item("enabled", "Backups run on a schedule", bool(s["enabled"]), f"Every {s['interval_hours']} hours." if s["enabled"] and s["mode"] == "interval"
                      else f"Daily at {s['daily_time']} UTC." if s["enabled"] else "Off."),
                 item("retention", "Old backups are removed by a keep count", s["retention_count"] >= 1, f"Keeps {s['retention_count']}."))


def _schedule_body(current: dict[str, Any], **over: Any) -> dict[str, Any]:
    body = {"enabled": current["enabled"], "mode": current["mode"], "interval_hours": current["interval_hours"], "daily_time": current["daily_time"],
            "retention_count": current["retention_count"], "include_delta": current["include_delta"], "encrypt": current["encrypt"]}
    body.update(over)
    return body


def _whole(params: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise StepError(422, f"{key} must be a whole number from {low} to {high}.")
    return value


def _save_schedule(ctx: Ctx, body: dict[str, Any]) -> dict[str, Any]:
    try:
        view = backups.save_schedule(body, ctx.username)
    except backups.BackupError as e:
        raise _backup_error(e) from e
    ctx.audit("backup.schedule.update", "backup", None, None, {"enabled": view["enabled"], "mode": view["mode"], "interval_hours": view["interval_hours"],
                                                              "daily_time": view["daily_time"], "retention_count": view["retention_count"],
                                                              "include_delta": view["include_delta"], "encrypted": view["encrypt"]})
    return view


def _enable_schedule(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    hours = _whole(params, "interval_hours", 24, 1, 720)
    keep = _whole(params, "retention_count", 10, 1, 365)
    current = backups.schedule_view()
    body = _schedule_body(current, enabled=True, mode="interval", interval_hours=hours, retention_count=keep)
    if current["enabled"] and current["mode"] == "interval" and current["interval_hours"] == hours and current["retention_count"] == keep:
        return ActionResult(ok=True, changed=False, message="Already scheduled.")
    _save_schedule(ctx, body)
    return ActionResult(ok=True, changed=True, message=f"Backups now run every {hours} hours and the newest {keep} are kept.")


def _disable_schedule(ctx: Ctx, params: dict[str, Any]) -> None:
    _save_schedule(ctx, _schedule_body(backups.schedule_view(), enabled=False))


# ------------------------------------------------------------------------------------------------------------------------------------ restore test

def _check_restore_test() -> Check:
    m = _newest_ok()
    if m is None:
        return check(item("backup", "A finished backup exists", False, "Make a backup first."))
    v = m.get("last_verified")
    verified = bool(v) and bool(v.get("checksum_ok")) and v.get("readable") is not False and not v.get("error")
    detail = ("Not verified yet." if not v else "The newest backup is intact and readable." if verified and v.get("readable") else
              "The checksum matches. It is encrypted, so its contents were not read." if verified else "The last verification failed.")
    return check(item("backup", "A finished backup exists", True, "Yes."), item("verified", "The newest backup was verified", verified, detail))


def _verify_backup(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    passphrase = params.get("passphrase")
    if passphrase is not None and (not isinstance(passphrase, str) or len(passphrase) > 256):
        raise StepError(422, "passphrase must be text of at most 256 characters.")
    m = _newest_ok()
    if m is None:
        raise StepError(409, "There is no finished backup to verify. Run a backup first.")
    from app.ops import restore  # local: the restore module pulls in the environment manager
    try:
        result = backups.verify(_slug(), m["id"], passphrase or None, ctx.username)
        if result["ok"]:
            restore.preflight(_slug(), m["id"], passphrase or None)
    except backups.BackupError as e:
        ctx.audit("backup.verify", "backup", m["id"], None, {"ok": False}, outcome="failed")
        return ActionResult(ok=False, changed=False, message=str(e)[:300])
    ctx.audit("backup.verify", "backup", m["id"], None, {"ok": result["ok"], "checksum_ok": result["checksum_ok"], "readable": result["readable"]},
              outcome="success" if result["ok"] else "failed")
    if not result["ok"]:
        return ActionResult(ok=False, changed=False, message=result["error"] or "The backup did not pass verification.")
    return ActionResult(ok=True, changed=False, message="The newest backup is intact and can be restored here.", data={"members": result["members"]})


# ------------------------------------------------------------------------------------------------------------------------------------ diagnostics

def _doc() -> dict[str, Any]:
    return diag_store.settings_document(extra=False)


def _check_capture() -> Check:
    d = _doc()
    parts = [name for name, on in (("browser errors", d["client"]["enabled"]), ("request activity", d["activity"]["enabled"])) if on]
    return check(item("enabled", "Diagnostics capture is on", bool(d["enabled"]), "On." if d["enabled"] else "Off."),
                 item("sources", "Something is being captured", bool(parts) and bool(d["enabled"]), ", ".join(parts).capitalize() + "." if parts else "Nothing selected."))


def _patch_diagnostics(ctx: Ctx, patch: dict[str, Any]) -> list[str]:
    from pydantic import ValidationError
    try:
        _doc_after, changed = diag_store.update_settings(patch)
    except ValidationError as e:
        raise StepError(422, "The diagnostics settings were refused: " + str(e.errors()[0]["msg"])) from e
    if changed:
        ctx.audit("diagnostics.settings.update", "diagnostics", None, None, {"changed": changed})
    return changed


def _enable_capture(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("diagnostics.manage")
    d = _doc()
    if d["enabled"] and d["client"]["enabled"] and d["activity"]["enabled"]:
        return ActionResult(ok=True, changed=False, message="Already on.")
    _patch_diagnostics(ctx, {"enabled": True, "client": {"enabled": True}, "activity": {"enabled": True}})
    return ActionResult(ok=True, changed=True, message="Diagnostics capture is on.")


def _undo_capture(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("diagnostics.manage")
    _patch_diagnostics(ctx, {"enabled": False})


def _alert_rules(d: dict[str, Any]) -> int:
    a = d["alerts"]
    return sum(1 for on in (a["new_issue"], a["regression"], a["error_spike"]["enabled"], a["background_streak"]["enabled"], a["sidecar_crash"]) if on)


def _check_alerts() -> Check:
    d = _doc()
    rules = _alert_rules(d)
    people = len(diag_alerts.recipients())
    forwarding = bool(d["forwarder"]["enabled"] and d["forwarder"]["dsn_set"])
    return check(item("rules", "At least one alert rule is on", rules > 0, f"{rules} of 5 alert rules on."),
                 item("reach", "Someone or something receives the alerts", people > 0 or forwarding,
                      plural(people, "person", "people") + (" and an error tracker." if forwarding else ".")))


_ALL_ALERTS_ON = {"alerts": {"new_issue": True, "regression": True, "error_spike": {"enabled": True}, "background_streak": {"enabled": True}, "sidecar_crash": True}}
_ALL_ALERTS_OFF = {"alerts": {"new_issue": False, "regression": False, "error_spike": {"enabled": False}, "background_streak": {"enabled": False}, "sidecar_crash": False}}


def _enable_alerts(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("diagnostics.manage")
    if _alert_rules(_doc()) == 5:
        return ActionResult(ok=True, changed=False, message="Already on.")
    changed = _patch_diagnostics(ctx, _ALL_ALERTS_ON)
    return ActionResult(ok=True, changed=bool(changed), message="Every diagnostics alert is on." if changed else "Already on.")


def _undo_alerts(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("diagnostics.manage")
    _patch_diagnostics(ctx, _ALL_ALERTS_OFF)


def _test_alert(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("diagnostics.manage")
    sent = diag_alerts.send_test(ctx.principal)
    return ActionResult(ok=sent, changed=False, message="A test alert was sent to you." if sent else "No channel took the test alert. Check your notification settings.")


def _check_forwarding() -> Check:
    f = _doc()["forwarder"]
    return check(item("dsn", "An error tracker address is saved", bool(f["dsn_set"]), f["dsn_hint"] or "None saved."),
                 item("enabled", "Forwarding is on", bool(f["enabled"]), "On." if f["enabled"] else "Off."),
                 needs_input=not f["dsn_set"], note="" if f["dsn_set"] else "Needs the project address (DSN) from Sentry or GlitchTip.")


def _test_forwarder(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("diagnostics.manage")
    dsn = diag_store.forwarder_dsn()
    if not dsn:
        return ActionResult(ok=False, changed=False, message="No address is saved. Add one on the Diagnostics settings page first.")
    ok, detail = diag_forward.test(dsn)
    return ActionResult(ok=ok, changed=False, message=detail[:300])


# ------------------------------------------------------------------------------------------------------------------------------------ health rules and limits

def _check_health_rules() -> Check:
    rules = health.list_rules()
    enabled = [r for r in rules if r["enabled"]]
    names = {r["id"] for r in enabled}
    core = ("disk-low", "service-down", "backup-stale")
    missing = [c for c in core if c not in names]
    return check(item("any", "At least one health alert rule is on", bool(enabled), f"{len(enabled)} of {len(rules)} rules on."),
                 item("core", "Disk, services and backups are watched", not missing, "Yes." if not missing else f"{len(missing)} of 3 not watched."))


def _save_rule_flags(ctx: Ctx, enabled: bool) -> list[str]:
    ids = {r["id"] for r in health.DEFAULT_RULES}
    before = health.list_rules()
    after = [{**r, "enabled": enabled} if r["id"] in ids else r for r in before]
    if after == before:
        return []
    try:
        saved = health.save_rules(after)
    except ValueError as e:
        raise StepError(422, str(e)) from e
    old = {r["id"]: r for r in before}
    changed = [r["id"] for r in saved if old.get(r["id"]) != r]
    ctx.audit("ops.health_rules.update", "health_rules", None, None, {"changed": changed, "enabled": [r["id"] for r in saved if r["enabled"]]})
    return changed


def _enable_rules(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    changed = _save_rule_flags(ctx, True)
    return ActionResult(ok=True, changed=bool(changed), message=f"{plural(len(changed), 'health rule')} turned on." if changed else "Already on.")


def _undo_rules(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("admin.manage")
    _save_rule_flags(ctx, False)


def _check_limits() -> Check:
    c = limits.config()
    return check(item("enabled", "Rate limits are on", bool(c["enabled"]), "On." if c["enabled"] else "Off."))


def _set_limits(ctx: Ctx, enabled: bool) -> bool:
    before = dict(limits.config())
    if before["enabled"] == enabled:
        return False
    try:
        config = limits.save({"enabled": enabled})
    except ValueError as e:
        raise StepError(422, str(e)) from e
    ctx.audit("ratelimit.update", "rate_limits", None, None, {"enabled": {"from": before["enabled"], "to": config["enabled"]}})
    return True


def _enable_limits(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    changed = _set_limits(ctx, True)
    return ActionResult(ok=True, changed=changed, message="Rate limits are on." if changed else "Already on.")


def _undo_limits(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("admin.manage")
    _set_limits(ctx, False)


def _check_telemetry() -> Check:
    t = tracing.configured()
    return check(item("endpoint", "Traces are exported to a collector", bool(t["enabled"]), "Collector set." if t["enabled"] else "No collector set."),
                 needs_input=not t["enabled"], note="" if t["enabled"] else "Needs the address of an OpenTelemetry collector.")


def _check_scrape() -> Check:
    sps = rbac.holders("metrics.read", kinds=("service_principal",))
    tokens = [t for t in settings_store.list_tokens() if t["principal_id"] in set(sps) and not t["expired"]]
    return check(item("principal", "A service principal can read metrics", bool(sps), plural(len(sps), "service principal")),
                 item("token", "It has a token that works", bool(tokens), plural(len(tokens), "active token")))


# ------------------------------------------------------------------------------------------------------------------------------------ maintenance

def _tables() -> list[str]:
    return [f"{r['catalog']}.{r['schema']}.{r['name']}" for r in lake_registry.all_tables()]


def _scheduled(policy: dict[str, Any]) -> bool:
    return any(policy[op]["enabled"] for op in ("optimize", "vacuum", "checkpoint"))


def _check_maintenance() -> Check:
    tables = _tables()
    if not tables:
        return check(item("tables", "Delta tables are kept in shape", True, "No Delta tables yet, nothing to schedule."))
    names = set(tables)
    scheduled = sum(1 for p in maintenance_store.all_policies() if p["fqn"] in names and _scheduled(p))
    return check(item("scheduled", "At least one Delta table has a maintenance schedule", scheduled > 0,
                      f"{plural(scheduled, 'table')} scheduled of {len(tables)}."))


def _policy_body() -> dict[str, Any]:
    return {"optimize": {"enabled": True, "cron": OPTIMIZE_CRON, "timezone": "UTC", "z_order": []},
            "vacuum": {"enabled": True, "cron": VACUUM_CRON, "timezone": "UTC", "retention_hours": maintenance.MIN_RETENTION_HOURS, "dry_run_first": True,
                       "dry_run_days": VACUUM_DRY_RUN_DAYS},
            "checkpoint": {"enabled": False, "cron": "", "timezone": "UTC"}, "notify_on_failure": True, "notify_on_success": False}


def _schedule_tables(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("catalog.write")
    existing = {p["fqn"] for p in maintenance_store.all_policies()}
    todo = [f for f in _tables() if f not in existing and rbac.can_object(ctx.pid, "table", f, "CAN_MANAGE")]  # a schedule runs unattended on the table, as the route that saves one asks
    done: list[str] = []
    skipped = 0
    for fqn in todo[:MAINTENANCE_BATCH]:
        try:
            saved = maintenance.save_policy(fqn, _policy_body(), username=ctx.username)
        except (QualityError, LookupError):
            skipped += 1
            continue
        ctx.audit("maintenance.policy", "table", fqn, fqn, {"optimize": saved["optimize"]["enabled"], "vacuum": saved["vacuum"]["enabled"],
                                                            "checkpoint": saved["checkpoint"]["enabled"], "retention_hours": saved["vacuum"]["retention_hours"],
                                                            "dry_run_first": saved["vacuum"]["dry_run_first"]})
        done.append(fqn)
    if not done:
        return ActionResult(ok=True, changed=False, message="Already scheduled: no table without a schedule that you may edit." if not skipped
                            else f"Nothing could be scheduled: {plural(skipped, 'table')} could not be opened as a Delta table.")
    more = len(todo) - len(done) - skipped
    tail = f" {plural(more, 'table')} left: run this again." if more > 0 else ""
    return ActionResult(ok=True, changed=True, message=f"Weekly OPTIMIZE and a safe VACUUM are scheduled for {plural(len(done), 'table')}.{tail}", data={"scheduled": len(done)})


def _undo_schedule_tables(ctx: Ctx, params: dict[str, Any]) -> None:
    ctx.require("catalog.write")
    for p in maintenance_store.all_policies():
        if p["optimize"]["cron"] == OPTIMIZE_CRON and p["vacuum"]["cron"] == VACUUM_CRON and p["updated_by"] == ctx.username:
            maintenance_store.delete_policy(p["fqn"])
            ctx.audit("maintenance.policy.delete", "table", p["fqn"], p["fqn"], {"reason": "onboarding undo"})


# ------------------------------------------------------------------------------------------------------------------------------------ release, automation, account

def _check_release() -> Check:
    v = licensing.version()
    return check(item("version", "The installed version is known", bool(v), f"Version {v}." if v else "The version could not be read."))


def _check_automation() -> Check:
    sps = {p["id"] for p in settings_store.list_principals("service_principal") if p["active"]}
    tokens = [t for t in settings_store.list_tokens() if t["principal_id"] in sps and not t["expired"]]
    policy = settings_store.token_policy()
    return check(item("policy", "API tokens are allowed", bool(policy["enabled"]), "Allowed." if policy["enabled"] else "Turned off in the token policy."),
                 item("principal", "A service principal exists", bool(sps), plural(len(sps), "service principal")),
                 item("token", "A service principal has an active token", bool(tokens), plural(len(tokens), "active token")))


def _check_sdk() -> Check:
    used = [t for t in settings_store.list_tokens() if t["last_used_at"] and not t["expired"]]
    return check(item("used", "An API token has been used from outside the browser", bool(used), plural(len(used), "token") + " used."))


def _check_account() -> Check:
    admins = rbac.holders("account.admin", kinds=("user",))
    return check(item("admins", "Someone can open the account console", bool(admins), plural(len(admins), "account admin")),
                 item("workspace", "This workspace is listed in the account", True, "Workspace " + (env_slug() or "default") + "."))


# ------------------------------------------------------------------------------------------------------------------------------------ steps

OPS_DOC = "operations"
DIAG_DOC = "diagnostics"

STEPS: tuple[Step, ...] = (
    Step(
        id="operations.backup", phase="operations", title="Take a first backup",
        why="A backup is your way back after a mistake, a bad upgrade or a lost disk. Without one, everything depends on the machine staying healthy.",
        how=("Open Settings, then Backups.", "Press Back up now.", "Wait until the backup shows as ok.", "Keep a copy somewhere other than this machine."),
        check=_check_backup, where=Where("/settings/backups"),
        actions=(Action("run", "Back up now", kind="apply", run=_run_backup, permissions=("admin.manage",), example={"note": EXAMPLE_NOTE}, undo=_undo_backup,
                        description="Takes a backup of this workspace now. It leaves out big Delta tables and secrets, and is not encrypted."),
                 _link("open", "Open backups", "/settings/backups", "Choose encryption, include Delta tables and download a copy.")),
        permissions=("admin.manage",), depends_on=("welcome.profile",),
        docs=(Doc(OPS_DOC, "Backups and restore", anchor("Backups and restore")),), minutes=3),
    Step(
        id="operations.backup_schedule", phase="operations", title="Schedule backups",
        why="Backups that depend on someone remembering are skipped. A schedule keeps a fresh copy and removes the oldest ones.",
        how=("Open Settings, then Backups.", "Open the schedule.", "Choose how often and how many to keep.", "Turn the schedule on and save."),
        check=_check_schedule, where=Where("/settings/backups"),
        actions=(Action("enable", "Back up every day", kind="form", run=_enable_schedule, permissions=("admin.manage",),
                        fields=(Field("interval_hours", "Every how many hours", "number", default=24, help="1 to 720."),
                                Field("retention_count", "How many backups to keep", "number", default=10, help="1 to 365.")),
                        example={"interval_hours": 24, "retention_count": 10}, undo=_disable_schedule,
                        description="Turns on scheduled backups. An existing passphrase setting is kept."),
                 _link("open", "Open backups", "/settings/backups", "Set a daily time, encryption and Delta tables.")),
        permissions=("admin.manage",), depends_on=("operations.backup",),
        docs=(Doc(OPS_DOC, "Backups and restore", anchor("Backups and restore")),)),
    Step(
        id="operations.restore_test", phase="operations", title="Test that a backup can be restored",
        why="A backup you never tested is a hope. Verifying proves the file is whole, readable and made by a compatible version.",
        how=("Open Settings, then Backups.", "Press Verify on the newest backup.", "Read the answer: it must say intact.", "To rehearse a full restore, restore into a new workspace from Settings, Environments."),
        check=_check_restore_test, where=Where("/settings/backups"),
        actions=(Action("verify", "Verify the newest backup", kind="test", run=_verify_backup, permissions=("admin.manage",), writes=False,
                        fields=(Field("passphrase", "Passphrase", "text", help="Only for an encrypted backup. It is used once and never stored."),),
                        description="Checks the checksum, reads the whole archive and confirms this version can restore it. Nothing is restored."),
                 _link("restore", "Open workspaces", "/settings/environments", "Restore a backup into a new workspace to rehearse recovery.")),
        permissions=("admin.manage",), depends_on=("operations.backup",),
        docs=(Doc(OPS_DOC, "Backups and restore", anchor("Backups and restore")),), minutes=4),
    Step(
        id="operations.diagnostics", phase="operations", title="Capture errors and activity",
        why="When something breaks, a reference ID lets you trace it from the screen to the request, the error and the log. That only works if capture is on.",
        how=("Open Operations, then Diagnostics, then Settings.", "Turn capture on.", "Check what is recorded and how long it is kept.", "Read the privacy notes."),
        check=_check_capture, where=Where("/ops/diagnostics"),
        actions=(Action("enable", "Turn capture on", kind="apply", run=_enable_capture, permissions=("diagnostics.manage",), example={}, undo=_undo_capture,
                        description="Turns on diagnostics for browser errors and request activity. No passwords or data contents are recorded."),
                 _link("open", "Open Diagnostics", "/ops/diagnostics", "Change what is captured and how long it is kept.")),
        permissions=("diagnostics.manage",), depends_on=("welcome.profile",),
        docs=(Doc(DIAG_DOC, "What is recorded", anchor("What is recorded")), Doc(DIAG_DOC, "Retention and storage", anchor("Retention and storage")))),
    Step(
        id="operations.diagnostic_alerts", phase="operations", title="Get alerted about errors",
        why="New errors, returning errors and error spikes are only useful if a person hears about them.",
        how=("Open Operations, then Diagnostics, then Settings.", "Turn on the alert rules you want.", "Check who receives them.", "Send a test alert to yourself."),
        check=_check_alerts, where=Where("/ops/diagnostics"),
        actions=(Action("enable", "Turn on every alert", kind="apply", run=_enable_alerts, permissions=("diagnostics.manage",), example={}, undo=_undo_alerts,
                        description="Turns on alerts for new issues, regressions, error spikes, failing background tasks and service crashes."),
                 Action("test", "Send a test alert", kind="test", run=_test_alert, permissions=("diagnostics.manage",), writes=False, external=True,
                        description="Sends a test alert to you through your notification channels. A channel may reach outside this machine."),
                 _link("open", "Open Diagnostics", "/ops/diagnostics", "Add people, a digest and a cooldown.")),
        permissions=("diagnostics.manage",), depends_on=("operations.diagnostics",),
        docs=(Doc(DIAG_DOC, "Alerts", anchor("Alerts")),)),
    Step(
        id="operations.forwarding", phase="operations", title="Forward errors to Sentry or GlitchTip",
        why="An outside error tracker keeps working even when this platform is down.",
        how=("Create a project in Sentry or GlitchTip and copy its address (DSN).", "Open Operations, then Diagnostics, then Settings.", "Paste the address and turn forwarding on.", "Press Test."),
        check=_check_forwarding, where=Where("/ops/diagnostics"),
        actions=(_link("open", "Open Diagnostics settings", "/ops/diagnostics", "Paste the project address. It is stored sealed and never shown again."),
                 Action("test", "Test forwarding", kind="test", run=_test_forwarder, permissions=("diagnostics.manage",), writes=False, external=True,
                        description="Sends one test event to the saved address.")),
        permissions=("diagnostics.manage",), depends_on=("operations.diagnostics",), optional=True, external=True,
        docs=(Doc(DIAG_DOC, "Forwarding to Sentry or GlitchTip", anchor("Forwarding to Sentry or GlitchTip")),)),
    Step(
        id="operations.health_rules", phase="operations", title="Alert on platform health",
        why="Health rules tell you when disks fill up, services stop, schedulers die or backups go stale, before people notice.",
        how=("Open Operations.", "Open the health rules.", "Turn on the rules you want and set the limits.", "Check that notifications reach the right people."),
        check=_check_health_rules, where=Where("/ops"),
        actions=(Action("enable", "Turn on the standard rules", kind="apply", run=_enable_rules, permissions=("admin.manage",), example={}, undo=_undo_rules,
                        description="Turns on the ten standard health rules. Rules you added yourself are not touched."),
                 _link("open", "Open Operations", "/ops", "See health, metrics and the rules.")),
        permissions=("admin.manage",), depends_on=("welcome.profile",),
        docs=(Doc(OPS_DOC, "Health and monitoring", anchor("Health and monitoring")),)),
    Step(
        id="operations.limits", phase="operations", title="Keep rate limits on",
        why="Rate limits stop one runaway script or a guessing attack from slowing everyone down.",
        how=("Open Settings, then Quotas.", "Check that rate limits are on.", "Adjust the limits for reads, changes and downloads if needed."),
        check=_check_limits, where=Where("/settings/quotas"),
        actions=(Action("enable", "Turn rate limits on", kind="apply", run=_enable_limits, permissions=("admin.manage",), example={}, undo=_undo_limits,
                        description="Turns on request limits per person. The numbers stay as they are."),
                 _link("open", "Open quotas", "/settings/quotas", "Change the limits.")),
        permissions=("admin.manage",), depends_on=("welcome.profile",),
        docs=(Doc(OPS_DOC, "Health and monitoring", anchor("Health and monitoring")),)),
    Step(
        id="operations.metrics", phase="operations", title="Let a monitoring tool read metrics",
        why="Prometheus style metrics let your own dashboards and pagers watch this platform. A service principal with a token does the scraping.",
        how=("Create a service principal and give it a role with the metrics permission.", "Create a token for it.", "Point your scraper at /api/metrics with that token.", "Check that it returns data."),
        check=_check_scrape, where=Where("/settings/workspace/identity-and-access/service-principals"),
        actions=(_link("principals", "Open service principals", "/settings/workspace/identity-and-access/service-principals", "Create the service principal and its token. A token is shown once, so it is made on that page."),),
        permissions=("admin.manage", "identity.manage"), depends_on=("welcome.profile",), optional=True,
        docs=(Doc(OPS_DOC, "Health and monitoring", anchor("Health and monitoring")),)),
    Step(
        id="operations.telemetry", phase="operations", title="Export traces to a collector",
        why="Traces show where time goes in a slow request. Exporting them to your OpenTelemetry collector keeps them with your other tools.",
        how=("Open Operations.", "Open Telemetry.", "Enter the collector address.", "Choose a sample ratio and save."),
        check=_check_telemetry, where=Where("/ops"),
        actions=(_link("open", "Open Operations", "/ops", "Enter the collector address. It is outside this machine, so it is set on that page."),),
        permissions=("admin.manage",), depends_on=("welcome.profile",), optional=True, external=True,
        docs=(Doc(OPS_DOC, "Health and monitoring", anchor("Health and monitoring")),)),
    Step(
        id="operations.maintenance", phase="operations", title="Schedule Delta table maintenance",
        why="Many small files slow queries and old files waste disk. Scheduled OPTIMIZE and VACUUM keep tables fast and tidy.",
        how=("Open Data Quality, then Delta maintenance.", "Pick a table.", "Turn on an OPTIMIZE schedule and a VACUUM schedule.", "Read the dry run before the first real VACUUM."),
        check=_check_maintenance, where=Where("/quality/maintenance"),
        actions=(Action("schedule", "Schedule every table", kind="apply", run=_schedule_tables, permissions=("catalog.write",), example={}, undo=_undo_schedule_tables,
                        confirm="This adds a weekly OPTIMIZE and a weekly VACUUM to up to 25 Delta tables that have no schedule. A VACUUM only deletes files after a dry run.",
                        description="Adds a weekly schedule to Delta tables that have none and that you may edit. VACUUM stays in dry run first mode."),
                 _link("open", "Open Delta maintenance", "/quality/maintenance", "Set schedules per table.")),
        permissions=("catalog.write",), depends_on=("welcome.profile",),
        docs=(Doc("data-quality", "Delta maintenance", anchor("Delta maintenance")),)),
    Step(
        id="operations.release", phase="operations", title="Prepare for upgrades",
        why="Knowing the installed version helps you choose the right upgrade instructions.",
        how=("Open About from the account menu.", "Note the version.", "Take a backup before every upgrade."),
        check=_check_release, where=Where("/ops"),
        actions=(_link("ops", "Open Operations", "/ops", "See what runs and its health."),),
        permissions=(), depends_on=("welcome.profile",),
        docs=(Doc(OPS_DOC, "Upgrades", anchor("Upgrades")),)),
    Step(
        id="operations.automation", phase="operations", title="Give automation its own identity",
        why="Scripts and CI should use a service principal with a short lived token, not a person's password.",
        how=("Create a service principal.", "Give it only the roles it needs.", "Create a token for it with an expiry.", "Store the token in your CI secret store."),
        check=_check_automation, where=Where("/settings/workspace/identity-and-access/service-principals"),
        actions=(_link("principals", "Open service principals", "/settings/workspace/identity-and-access/service-principals", "Create the service principal. A token is shown only once, so it is created on that page."),
                 _link("tokens", "Open access tokens", "/settings/user/developer/access-tokens", "See and manage tokens.")),
        permissions=("admin.manage", "identity.manage"), depends_on=("welcome.profile",),
        docs=(Doc("sdk-cli", "Command line and SDK", ""),), minutes=4),
    Step(
        id="operations.sdk", phase="operations", title="Try the command line and Python SDK",
        why="The command line and the Python SDK automate queries, jobs, exports and administration against this workspace.",
        how=("Install the SDK from the sdk folder.", "Run lakehouse login.", "Run lakehouse whoami.", "Create a token for your script and use it."),
        check=_check_sdk, where=Where("/settings/user/developer"),
        actions=(_link("developer", "Open developer settings", "/settings/user/developer", "See how to install and sign in."),),
        permissions=(), depends_on=("welcome.profile",), optional=True,
        docs=(Doc("sdk-cli", "Install", anchor("Install")),)),
    Step(
        id="operations.account", phase="operations", title="Find your way around the account console",
        why="The account console manages every workspace, metastore, user and the usage across them, above any single workspace.",
        how=("Open the account console.", "Look at the workspaces and their members.", "Check the usage and the account audit log.", "Make sure at least two people are account admins."),
        check=_check_account, where=Where("/account"),
        actions=(_link("open", "Open the account console", "/account", "Open the console."),),
        permissions=("account.admin",), depends_on=("welcome.profile",), optional=True,
        docs=(Doc("account-console", "Workspaces", anchor("Workspaces")),)),
)
