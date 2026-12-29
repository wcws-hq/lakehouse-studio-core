# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Phase 2, security hardening: passwords, second factors, sessions, single sign-on, tokens, client address, the request-access form, the audit trail,
cookies and HTTPS, and a safe way back in.

Account level policies (passwords, second factor, sessions, trusted devices, the request-access form) live in `app.stores.account` and are
changed by the routes under `/api/account` (`account.admin`). Workspace settings, the token policy and the audit trail have their own stores. Every action here
calls those same stores with the same guards the routes apply. Checks read counts and booleans only.
"""
from __future__ import annotations

import ipaddress
import os
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from app import clientip
from app.account import policies
from app.auth import config as auth_config
from app.auth import oidc, rbac, saml, saml_store
from app.auth import store as auth_store
from app.helpdocs import anchor
from app.onboarding.model import Action, ActionResult, Check, Ctx, Doc, Field, Step, StepError, Where, check, item, plural
from app.ops import auditchain
from app.stores import account as account_store
from app.stores import ip_access as ip_access_store
from app.stores import settings as settings_store

PHASE = "security"
ACCOUNT_SETTINGS = Where("/account/settings", "account")
WORKSPACE_SECURITY = Where("/settings/workspace/security", "nav:/settings")
SIGN_IN_SETTINGS = Where("/settings/workspace/security/authentication", "nav:/settings")
AUDIT_LOG = Where("/settings/workspace/security/audit-log", "nav:/settings")

SECURITY_GUIDE = "security-guide"
SIGN_IN_DOC = "sign-in-and-accounts"
SSO_DOC = "sso-setup"
DEPLOY_DOC = "deploy"


def _doc(slug: str, label: str, heading: str) -> Doc:
    return Doc(slug, label, anchor(heading))


# ------------------------------------------------------------------------------------------------------------------------------------------- shared helpers


def would_lock_out(pid: str) -> bool:
    """True when requiring a second factor now would stop this person: sign-in is on, they sign in with a local password and have no factor (the rule of `account.access.mfa_enrollment_required`,
    which the control plane applies to every browser request, this one included). Single sign-on users and service principals are exempt."""
    return auth_config.enabled() and auth_store.get_hash(pid) is not None and not auth_store.mfa_enabled(pid)


def account_patch(ctx: Ctx, patch: dict[str, Any], event: str | None) -> dict[str, Any]:
    """Change account settings the way `PUT /api/account/settings` does: the caller must be an account admin, values are validated by the account store, the idle
    session length may not exceed the maximum session length, and a real change is written to the account audit log. `event` (when given) also writes the
    workspace audit entry `onboarding.<event>`. Returns the changes, `{key: {"from", "to"}}`, empty when nothing changed."""
    ctx.require("account.admin")
    try:
        clean = account_store.validate_settings(patch)
        if clean.get("mfa_required") and not account_store.get_settings()["mfa_required"] and would_lock_out(ctx.pid):
            raise StepError(409, "Set up your own second factor first (an authenticator app or a passkey, in your profile under Security). Requiring one now would lock you out, and you "
                                 "could not undo it from here.", "would_lock_out")
        merged = {**account_store.get_settings(), **clean}
        if merged["session_idle_hours"] > merged["session_absolute_days"] * 24:
            raise account_store.Invalid("the idle session length cannot be longer than the maximum session length")
        _, changes = account_store.update_settings(clean)
    except account_store.StoreError as e:
        raise StepError(e.status, str(e)) from e
    if changes:
        account_store.audit(ctx.username, "account.settings.update", "account", None, changes)
        if event:
            ctx.audit(f"onboarding.{event}", "account", None, "Account settings", {"changes": changes})
    return changes


def _whole(params: dict[str, Any], key: str, low: int, high: int) -> int:
    value = params.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value or not low <= value <= high:
        raise StepError(422, f"{key} must be a whole number between {low} and {high}")
    return int(value)


def _flag(params: dict[str, Any], key: str) -> bool:
    value = params.get(key)
    if not isinstance(value, bool):
        raise StepError(422, f"{key} must be true or false")
    return value


def _owner_id() -> str:
    return settings_store.owner()["id"]


def _reset(ctx: Ctx, keys: tuple[str, ...]) -> None:
    """Undo for the example of an account action: the keys go back to the values of a fresh account."""
    account_patch(ctx, {k: account_store.SETTING_DEFAULTS[k] for k in keys}, None)


def _done(changes: dict[str, Any], message: str, already: str) -> ActionResult:
    return ActionResult(True, True, message) if changes else ActionResult(True, False, already)


# ------------------------------------------------------------------------------------------------------------------------------------------- sign-in is on


def _check_sign_in() -> Check:
    on = auth_config.enabled()
    has_password = auth_store.get_hash(_owner_id()) is not None
    return check(
        item("enforced", "Sign-in is required", on, "Everyone must sign in." if on else "Sign-in is off: every visitor acts as the owner."),
        item("owner_password", "The owner has a password", has_password, "The owner can always sign in with a password." if has_password else "No owner password yet."),
    )


# ------------------------------------------------------------------------------------------------------------------------------------------- password policy


def _check_passwords() -> Check:
    p = policies.password_policy()
    return check(
        item("length", "Passwords are at least 12 characters", p["min_length"] >= 12, plural(p["min_length"], "character")),
        item("complexity", "Passwords need mixed characters", p["require_complexity"], "Required" if p["require_complexity"] else "Not required yet"),
        item("history", "Old passwords cannot be reused", p["history"] >= 3, f"Remembers {p['history']}" if p["history"] else "Off"),
        item("breach", "New passwords are checked against known breaches", p["breach_check"], "On" if p["breach_check"] else "Off"),
    )


def _apply_password_rules(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    p = policies.password_policy()
    changes = account_patch(ctx, {"password_min_length": max(p["min_length"], 12), "password_require_complexity": True, "password_history": max(p["history"], 3)},
                            "security.password_rules")
    return _done(changes, "Password rules are stricter now: 12 characters or more, mixed characters and no reuse of the last 3 passwords.", "Already set.")


def _enable_breach_check(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    changes = account_patch(ctx, {"password_breach_check": True}, "security.password_breach_check")
    return _done(changes, "New passwords are now checked against known breaches.", "Already on.")


def _custom_password_rules(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    patch: dict[str, Any] = {}
    if "min_length" in params:
        patch["password_min_length"] = _whole(params, "min_length", 8, 64)
    if "require_complexity" in params:
        patch["password_require_complexity"] = _flag(params, "require_complexity")
    if "history" in params:
        patch["password_history"] = _whole(params, "history", 0, 24)
    if "breach_check" in params:
        patch["password_breach_check"] = _flag(params, "breach_check")
    if not patch:
        raise StepError(422, "Choose at least one password rule to change")
    return _done(account_patch(ctx, patch, "security.password_rules"), "Password rules saved.", "Already set.")


_PASSWORD_KEYS = ("password_min_length", "password_require_complexity", "password_history", "password_breach_check")


# ------------------------------------------------------------------------------------------------------------------------------------------- second factor


def _factors(pid: str) -> tuple[bool, int]:
    totp = auth_store.get_totp(pid)
    return bool(totp and totp["confirmed"]), len(auth_store.list_passkeys(pid))


def _check_mfa() -> Check:
    required = policies.mfa_required()
    app, keys = _factors(_owner_id())
    enrolled = app or keys > 0
    parts = (["authenticator app"] if app else []) + ([plural(keys, "passkey")] if keys else [])
    days = int(account_store.get_settings()["trusted_device_days"])
    return check(
        item("required", "A second factor is required at sign-in", required, "Required for people with a password." if required else "Not required yet"),
        item("owner", "The owner has a second factor", enrolled, ", ".join(parts) if parts else "None enrolled yet"),
        item("trusted", "Trusted devices expire within 30 days", days <= 30, "Trusting a device is off" if days == 0 else plural(days, "day")),
    )


def _require_mfa(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    changes = account_patch(ctx, {"mfa_required": True}, "security.mfa_required")
    return _done(changes, "A second factor is now required. People with a password who have none are asked to set one up at their next sign-in.", "Already required.")


def _limit_trusted_devices(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    days = int(account_store.get_settings()["trusted_device_days"])
    changes = account_patch(ctx, {"trusted_device_days": min(days, 14)}, "security.trusted_devices")
    return _done(changes, "Trusted devices now skip the second factor for at most 14 days.", "Already at 14 days or less.")


def _check_passkeys() -> Check:
    allowed = policies.login_methods()["passkey"]
    _, keys = _factors(_owner_id())
    return check(
        item("allowed", "Passkey sign-in is allowed", allowed, "On" if allowed else "Off"),
        item("owner", "The owner has a passkey", keys > 0, plural(keys, "passkey") if keys else "None registered yet"),
    )


def _allow_passkeys(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    return _done(account_patch(ctx, {"passkey_login": True}, "security.passkeys"), "Passkeys can now be used to sign in.", "Already allowed.")


# ------------------------------------------------------------------------------------------------------------------------------------------- sessions


def _check_sessions() -> Check:
    s = account_store.get_settings()
    idle, absolute = int(s["session_idle_hours"]), int(s["session_absolute_days"])
    return check(
        item("idle", "Idle sessions end within 12 hours", idle <= 12, plural(idle, "hour")),
        item("absolute", "Sessions end within 14 days whatever happens", absolute <= 14, plural(absolute, "day")),
    )


def _set_sessions(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    patch: dict[str, Any] = {}
    if "idle_hours" in params:
        patch["session_idle_hours"] = _whole(params, "idle_hours", 1, 720)
    if "absolute_days" in params:
        patch["session_absolute_days"] = _whole(params, "absolute_days", 1, 90)
    if not patch:
        raise StepError(422, "Choose how long an idle session lasts, how long any session lasts, or both")
    return _done(account_patch(ctx, patch, "security.sessions"), "Session limits saved.", "Already set.")


# ------------------------------------------------------------------------------------------------------------------------------------------- single sign-on


def _check_oidc() -> Check:
    cfg = auth_store.get_sso()
    configured = bool(cfg["issuer"] and cfg["client_id"] and cfg["client_secret"])
    return check(
        item("configured", "An OpenID Connect provider is set up", configured, "Issuer, client ID and secret are saved." if configured else "Nothing saved yet"),
        item("enabled", "Sign in with the provider is on", bool(cfg["enabled"] and configured), "On" if cfg["enabled"] else "Off"),
        needs_input=not configured,
        note="" if configured else "This needs an identity provider outside this machine: an issuer address, a client ID and a client secret from the provider.",
    )


def _test_oidc(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    issuer = auth_store.get_sso()["issuer"]
    if not issuer:
        return ActionResult(False, False, "Save the provider's issuer address first, then test it.")
    try:
        doc = oidc.discover(issuer, force=True)
    except oidc.SsoError as e:
        return ActionResult(False, False, str(e))
    pkce = "S256" in doc.get("code_challenge_methods_supported", ["S256"])
    return ActionResult(True, False, "The provider answered. Its sign-in, token and key addresses were found." + ("" if pkce else " It does not list PKCE support."), {"supports_pkce": pkce})


def _saml_state() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    connections = saml_store.list_connections()
    return connections, [c for c in connections if c["enabled"]]


def _expired_certs(conn: dict[str, Any]) -> int:
    return sum(1 for pem in conn["certs"] if saml.cert_info(pem)["expired"])


def _check_saml() -> Check:
    connections, enabled = _saml_state()
    if not connections:
        return check(item("connections", "A SAML connection is set up", False, "Nothing saved yet"), needs_input=True,
                     note="This needs an identity provider outside this machine: its metadata (or sign-in address and certificate) from the provider.")
    stale = sum(1 for c in enabled if _expired_certs(c) == len(c["certs"]))
    certs_detail = "No connection is on" if not enabled else (plural(stale, "connection") + " with only expired certificates" if stale else "Valid")
    return check(
        item("connections", "A SAML connection is set up", True, plural(len(connections), "connection")),
        item("enabled", "Sign in with SAML is on", bool(enabled), f"{len(enabled)} on" if enabled else "All turned off"),
        item("certs", "Signing certificates have not expired", bool(enabled) and stale == 0, certs_detail),
        item("xmlsec", "The xmlsec1 program is installed", saml.xmlsec_binary() is not None, "Found" if saml.xmlsec_binary() else "Missing: SAML signatures cannot be verified"),
    )


def _test_saml(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    connections = saml_store.list_connections()
    if not connections:
        return ActionResult(False, False, "There is no SAML connection to test yet.")
    problems: list[str] = []
    if saml.xmlsec_binary() is None:
        problems.append("the xmlsec1 program is not installed")
    for conn in connections:
        label = saml.public_name(conn)
        if conn["enabled"] and _expired_certs(conn) == len(conn["certs"]):
            problems.append(f"{label}: every signing certificate has expired")
        if conn["metadata_url"]:
            try:
                saml.parse_idp_metadata(saml.fetch_metadata(conn["metadata_url"]))
            except saml.SsoError as e:
                problems.append(f"{label}: {e}")
        elif conn["enabled"] and not (conn["sso_url"] and conn["certs"]):
            problems.append(f"{label}: the sign-in address or certificate is missing")
    if problems:
        return ActionResult(False, False, "Found: " + "; ".join(problems) + ".")
    return ActionResult(True, False, f"{plural(len(connections), 'connection')} checked. Metadata and certificates look fine.")


# ------------------------------------------------------------------------------------------------------------------------------------------- tokens


def _check_tokens() -> Check:
    p = settings_store.token_policy()
    return check(
        item("lifetime", "Tokens expire within a year", p["max_lifetime_days"] <= 365, plural(p["max_lifetime_days"], "day") + " at most"),
        item("expiry", "Tokens that never expire are not allowed", not p["allow_no_expiry"], "Off" if not p["allow_no_expiry"] else "Allowed"),
        item("admin", "Tokens cannot carry administrator scopes", not p["allow_admin_scopes"], "Off" if not p["allow_admin_scopes"] else "Allowed"),
    )


def _token_policy_patch(ctx: Ctx, patch: dict[str, Any]) -> dict[str, Any]:
    """`PUT /api/settings/token-policy`: one policy for every workspace, so the caller must be an account admin."""
    ctx.require("account.admin")
    try:
        _, changes = settings_store.update_token_policy(patch)
    except settings_store.StoreError as e:
        raise StepError(e.status, str(e)) from e
    if changes:
        ctx.audit("onboarding.security.token_policy", "token_policy", None, "Token policy", changes)
    return changes


def _set_token_rules(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    patch: dict[str, Any] = {}
    if "max_lifetime_days" in params:
        patch["max_lifetime_days"] = _whole(params, "max_lifetime_days", 1, 3650)
    if "allow_no_expiry" in params:
        patch["allow_no_expiry"] = _flag(params, "allow_no_expiry")
    if "allow_admin_scopes" in params:
        patch["allow_admin_scopes"] = _flag(params, "allow_admin_scopes")
    if not patch:
        raise StepError(422, "Choose at least one token rule to change")
    return _done(_token_policy_patch(ctx, patch), "Token rules saved.", "Already set.")


def _undo_token_rules(ctx: Ctx, params: dict[str, Any]) -> None:
    _token_policy_patch(ctx, {k: settings_store.TOKEN_POLICY_DEFAULTS[k] for k in ("max_lifetime_days", "allow_no_expiry", "allow_admin_scopes")})


def _legacy_tokens() -> int:
    return sum(1 for t in settings_store.list_tokens() if t["legacy"] and not t["expired"])


def _check_legacy() -> Check:
    off = bool(settings_store.token_policy()["disable_legacy"])
    legacy = _legacy_tokens()
    ok = off or legacy == 0
    detail = "Legacy tokens are switched off" if off else (f"{plural(legacy, 'legacy token')} still full access" if legacy else "No legacy tokens")
    return check(item("legacy", "No token acts with full, unscoped access", ok, detail))


def _disable_legacy(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    return _done(_token_policy_patch(ctx, {"disable_legacy": True}), "Tokens created before scopes existed no longer work.", "Already off.")


# ------------------------------------------------------------------------------------------------------------------------------------------- client address


def _check_proxies() -> Check:
    try:
        cfg = clientip.config()
    except ValueError as e:
        return check(item("valid", "The proxy settings can be read", False, str(e)))
    default = not os.environ.get(clientip.PROXIES_ENV, "").strip()
    open_to_all = any(n.prefixlen == 0 for n in cfg.proxies)
    tls_proxy = auth_config.frontend_url().startswith("https://")
    header = "CF-Connecting-IP" if cfg.header == "cf-connecting-ip" else "X-Forwarded-For"
    scope = "Every address" if open_to_all else ("This machine only (the default)" if default else plural(len(cfg.proxies), "trusted network"))
    if tls_proxy and default and not open_to_all:
        scope += ", which fits a proxy on this machine"
    return check(
        item("valid", "The proxy settings can be read", True, "Valid"),
        item("scope", "Only the real proxy may name a client address", not open_to_all, scope),
        item("header", "The proxy header is a known one", True, header + (": use it only when nothing but Cloudflare reaches the proxy" if cfg.header == "cf-connecting-ip" else "")),
    )


# ------------------------------------------------------------------------------------------------------------------------------------------- IP access lists


def _check_ip_access_lists() -> Check:
    snap = ip_access_store.snapshot()
    on = snap.rules.active
    count = sum(1 for x in snap.state.lists if x["enabled"])
    return check(item("list", "Only listed addresses can sign in", on, plural(count, "list") + " in force" if on else "Anyone with the address can reach sign-in"))


# ------------------------------------------------------------------------------------------------------------------------------------------- request-access form


def _check_access_requests() -> Check:
    a = policies.access_requests()
    return check(
        item("enabled", "The request-access form is open", a["enabled"], "Open" if a["enabled"] else "Closed"),
        item("domains", "Requests are limited to your email domains", bool(a["allowed_domains"]), plural(len(a["allowed_domains"]), "domain") if a["allowed_domains"] else "Any domain"),
    )


def _domain_list(params: dict[str, Any]) -> list[str]:
    raw = params["allowed_domains"]
    if isinstance(raw, str):
        raw = [p for p in re.split(r"[,;\s]+", raw.strip()) if p]
    if not isinstance(raw, list) or not all(isinstance(d, str) for d in raw):
        raise StepError(422, "allowed_domains must be a list of domain names such as example.org")
    return raw


def _configure_access_requests(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("account.admin")
    patch: dict[str, Any] = {}
    if "enabled" in params:
        patch["access_requests_enabled"] = _flag(params, "enabled")
    if "allowed_domains" in params:
        patch["access_requests_allowed_domains"] = _domain_list(params)
    if "daily_cap" in params:
        patch["access_requests_daily_cap"] = _whole(params, "daily_cap", 1, 10000)
    if "retention_days" in params:
        patch["access_requests_retention_days"] = _whole(params, "retention_days", 7, 3650)
    if not patch:
        raise StepError(422, "Choose at least one request-access setting to change")
    return _done(account_patch(ctx, patch, "security.access_requests"), "Request-access settings saved.", "Already set.")


_ACCESS_KEYS = ("access_requests_enabled", "access_requests_allowed_domains", "access_requests_daily_cap", "access_requests_retention_days")


# ------------------------------------------------------------------------------------------------------------------------------------------- audit trail


def _check_audit_retention() -> Check:
    r = auditchain.retention()
    return check(item("purge", "Old audit rows are removed automatically", r["auto_purge"],
                      f"Keeps {plural(r['days'], 'day')}, automatic purge " + ("on" if r["auto_purge"] else "off")),
                 note="Pick a period that matches your rules for keeping records. Audit rows are never removed unless you purge them or turn automatic purge on.")


def _set_audit_retention(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    before = auditchain.retention()
    days = _whole(params, "days", 1, 3650) if "days" in params else before["days"]
    auto = _flag(params, "auto_purge") if "auto_purge" in params else True
    if days == before["days"] and auto == before["auto_purge"]:
        return ActionResult(True, False, "Already set.")
    try:
        auditchain.set_retention(days, auto, ctx.principal)  # audits itself (audit.retention.update)
    except settings_store.StoreError as e:
        raise StepError(e.status, str(e)) from e
    return ActionResult(True, True, f"Audit rows are kept for {plural(days, 'day')}" + (" and purged automatically." if auto else "; purge is manual."))


def _undo_audit_retention(ctx: Ctx, params: dict[str, Any]) -> None:
    auditchain.set_retention(365, False, ctx.principal)


_VERIFIED_MAX_AGE = 3 * auditchain.VERIFY_INTERVAL


def _check_audit_chain() -> Check:
    s = auditchain.status()
    if s.get("ok") is None:
        return check(item("verified", "The audit trail was verified", False, "Not verified yet"))
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(s["checked_at"])).total_seconds()
    fresh = age <= _VERIFIED_MAX_AGE
    if not s["ok"]:
        return check(item("verified", "The audit trail is intact", False, f"The last check found {plural(int(s.get('bad_count') or 0), 'problem')}"))
    return check(item("verified", "The audit trail was verified recently and is intact", fresh,
                      f"{plural(int(s['rows'] or 0), 'row')} intact" + ("" if fresh else ", but the check is older than 3 days")))


def _verify_audit(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("audit.read")
    result = auditchain.verify()
    ctx.audit("audit.verify", "audit", None, None, {"ok": result["ok"], "rows": result["rows"], "bad_count": result["bad_count"]}, "success" if result["ok"] else "failed")
    message = (f"The audit trail is intact: {plural(result['rows'], 'row')} checked." if result["ok"]
               else f"The audit trail has {plural(result['bad_count'], 'problem')}. Open the audit log page for the rows.")
    return ActionResult(bool(result["ok"]), False, message, {"rows": result["rows"], "problems": result["bad_count"]})


def _check_audit_forward() -> Check:
    cfg = auditchain.forward_config()
    healthy = bool(cfg["enabled"]) and not cfg["last_error"]
    return check(
        item("enabled", "Audit rows are copied somewhere else", bool(cfg["enabled"]), f"To a {cfg['kind']}" if cfg["enabled"] else "Off"),
        item("healthy", "The last copy worked", healthy, "Working" if healthy else ("The last attempt failed" if cfg["enabled"] else "Not running")),
    )


def _forward_to_file(ctx: Ctx, params: dict[str, Any]) -> ActionResult:
    ctx.require("admin.manage")
    cfg = auditchain.forward_config()
    if cfg["enabled"]:
        return ActionResult(True, False, "Already copying audit rows.")
    try:
        auditchain.set_forward({"enabled": True, "kind": "file", "format": "ndjson"}, ctx.principal)  # audits itself (audit.forward.update)
    except ValueError as e:
        raise StepError(422, str(e)) from e
    return ActionResult(True, True, "New audit rows are now copied to a daily file in the data folder. Move that folder to storage that you cannot edit.")


def _undo_forward(ctx: Ctx, params: dict[str, Any]) -> None:
    auditchain.set_forward({"enabled": False}, ctx.principal)


# ------------------------------------------------------------------------------------------------------------------------------------------- cookies and HTTPS


def _loopback(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check_https() -> Check:
    origins = [urlparse(o) for o in auth_config.allowed_origins()]
    public = urlparse(auth_config.frontend_url())
    local_only = all(_loopback(o.hostname) for o in origins) and _loopback(public.hostname)
    encrypted = lambda u: u.scheme == "https" or _loopback(u.hostname)  # noqa: E731 - a loopback address never leaves the machine
    listed = (public.scheme, public.netloc) in {(o.scheme, o.netloc) for o in origins}
    cookie = auth_config.cookie_secure("http")
    return check(
        item("public_url", "The public address uses HTTPS", encrypted(public), "Local only" if local_only else public.scheme.upper()),
        item("origins", "Every allowed origin uses HTTPS", all(encrypted(o) for o in origins), plural(len(origins), "origin") + (", all local" if local_only else "")),
        item("listed", "The public address is one of the allowed origins", listed, "Listed" if listed else "Sign-in requests from the public address would be refused"),
        item("cookie", "Session cookies are marked Secure", cookie or local_only, "Secure" if cookie else ("Not needed on this machine" if local_only else "They can travel over plain http")),
    )


# ------------------------------------------------------------------------------------------------------------------------------------------- break-glass


def _check_break_glass() -> Check:
    owner = _owner_id()
    admins = len(rbac.account_admin_ids())
    has_password = auth_store.get_hash(owner) is not None
    app, keys = _factors(owner)
    codes = auth_store.recovery_remaining(owner) if app else 0
    if not (app or keys):
        factor_ok, factor_detail = True, "The owner has no second factor to lose"
    elif codes > 0 or keys >= 2:
        factor_ok, factor_detail = True, plural(codes, "recovery code") + " left" if codes else f"{keys} passkeys"
    else:
        factor_ok, factor_detail = False, "Only one passkey and no recovery codes"
    return check(
        item("admins", "At least two account admins exist", admins >= 2, plural(admins, "account admin")),
        item("owner_password", "The owner has a password", has_password, "The owner can always sign in with it" if has_password else "No owner password yet"),
        item("recovery", "The owner can recover a lost second factor", factor_ok, factor_detail),
        note="If everyone is locked out, run python -m app.auth.recover on the server. It needs shell access and the same LAKEHOUSE_HOME as the service. "
             "Add --reset-mfa to clear a lost second factor, or --grant-admin EMAIL to make someone the owner again.",
    )


# ------------------------------------------------------------------------------------------------------------------------------------------- the steps


def _link(id: str, label: str, href: str, description: str) -> Action:
    return Action(id, label, "link", href=href, description=description)


STEPS: tuple[Step, ...] = (
    Step(
        id="security.sign_in", phase=PHASE, title="Make sign-in required",
        why="Without sign-in every visitor acts as the workspace owner. Turn it on before anyone else uses the platform.",
        how=("Start the platform with LAKEHOUSE_AUTH=enabled (the start script does this).", "Open the platform and finish the first-run setup page.",
             "Choose the owner's email and a strong password.", "Sign in with it to see this step turn green."),
        check=_check_sign_in, where=WORKSPACE_SECURITY,
        actions=(_link("open_security", "Open security settings", "/settings/workspace/security", "Shows how people sign in and the audit trail."),),
        permissions=("admin.manage", "account.admin"),
        docs=(_doc(DEPLOY_DOC, "Sign-in checklist", "Sign-in checklist"), _doc(SIGN_IN_DOC, "First-run setup", "First-run setup")), minutes=3,
    ),
    Step(
        id="security.password_policy", phase=PHASE, title="Set the password rules",
        why="Strong rules stop guessable and reused passwords. They apply to every way a password is set.",
        how=("Use at least 12 characters.", "Require mixed characters.", "Remember the last 3 passwords so nobody reuses them.",
             "Turn on the breach check if the server may reach the internet."),
        check=_check_passwords, where=ACCOUNT_SETTINGS,
        actions=(
            Action("apply_rules", "Apply the recommended rules", "apply", _apply_password_rules, ("account.admin",), example={}, undo=lambda ctx, p: _reset(ctx, _PASSWORD_KEYS),
                   description="Sets 12 characters or more, mixed characters required and no reuse of the last 3 passwords. Stricter values you already have are kept."),
            Action("breach_check", "Check new passwords against known breaches", "apply", _enable_breach_check, ("account.admin",),
                   confirm="The server will send the first 5 characters of a hash of each new password to the Have I Been Pwned service. The password never leaves.",
                   description="Turns on the breached-password check. If the service cannot be reached the password is accepted.", example={},
                   undo=lambda ctx, p: _reset(ctx, ("password_breach_check",)), external=True),
            Action("custom", "Choose my own rules", "form", _custom_password_rules, ("account.admin",), fields=(
                Field("min_length", "Shortest password", "number", default=12, help="8 to 64 characters."),
                Field("require_complexity", "Require mixed characters", "toggle", default=True),
                Field("history", "Passwords remembered", "number", default=3, help="0 to 24. People cannot reuse these."),
                Field("breach_check", "Check against known breaches", "toggle", default=False, help="Needs internet access from the server."),
            ), description="Sets each rule yourself.", example={"min_length": 14, "require_complexity": True, "history": 5, "breach_check": True},
                   undo=lambda ctx, p: _reset(ctx, _PASSWORD_KEYS)),
        ),
        permissions=("account.admin",), docs=(_doc(SIGN_IN_DOC, "Passwords", "Passwords"), _doc(SECURITY_GUIDE, "Authentication", "Authentication")),
    ),
    Step(
        id="security.mfa", phase=PHASE, title="Require a second factor",
        why="A stolen password alone should not open the platform. A second factor, such as an authenticator app or a passkey, stops that.",
        how=("Click Require for everyone.", "Open your profile security page and add an authenticator app or a passkey.", "Save the recovery codes somewhere safe.",
             "Keep trusted devices to 14 days or less."),
        check=_check_mfa, where=Where("/settings/user/profile", "account"),
        actions=(
            Action("require_mfa", "Require for everyone", "apply", _require_mfa, ("account.admin",),
                   confirm="People who sign in with a password and have no second factor will be asked to set one up at their next sign-in. Single sign-on users are not affected.",
                   description="Makes a second factor mandatory for password sign-in.", example={}, undo=lambda ctx, p: _reset(ctx, ("mfa_required",))),
            Action("limit_trusted", "Limit trusted devices to 14 days", "apply", _limit_trusted_devices, ("account.admin",),
                   description="A trusted device skips the second factor for at most 14 days.", example={}, undo=lambda ctx, p: _reset(ctx, ("trusted_device_days",))),
            _link("enroll", "Set up my second factor", "/settings/user/profile#security", "Add an authenticator app or a passkey to your own account."),
        ),
        permissions=("account.admin",), docs=(_doc(SIGN_IN_DOC, "The sign-in page", "The sign-in page"), _doc(SECURITY_GUIDE, "Authentication", "Authentication")),
    ),
    Step(
        id="security.passkeys", phase=PHASE, title="Allow passkeys",
        why="A passkey is the strongest sign-in: it cannot be phished and replaces both the password and the second factor.",
        how=("Make sure passkey sign-in is allowed.", "Open your profile security page.", "Register a passkey on this device.", "Register a second one as a spare."),
        check=_check_passkeys, where=Where("/settings/user/profile", "account"),
        actions=(
            Action("allow_passkeys", "Allow passkey sign-in", "apply", _allow_passkeys, ("account.admin",),
                   description="Lets people sign in with a passkey. It is on by default, so this only matters after someone turned it off."),
            _link("register", "Register a passkey", "/settings/user/profile#security", "Add a passkey to your own account."),
        ),
        permissions=("account.admin",), docs=(_doc(SIGN_IN_DOC, "The sign-in page", "The sign-in page"),), optional=True,
    ),
    Step(
        id="security.sessions", phase=PHASE, title="Set the session timeout",
        why="A forgotten browser should not stay signed in for ever. Short idle and total limits cap the damage of a stolen session.",
        how=("Choose how many hours an idle session lasts (8 is common).", "Choose the most days any session lasts (7 is common).", "Save. The next request uses the new limits."),
        check=_check_sessions, where=ACCOUNT_SETTINGS,
        actions=(Action("set_limits", "Set session limits", "form", _set_sessions, ("account.admin",), fields=(
            Field("idle_hours", "Idle session (hours)", "number", default=8, help="1 to 720. Ends when nobody works for this long."),
            Field("absolute_days", "Longest session (days)", "number", default=7, help="1 to 90. Ends whatever the person is doing."),
        ), description="Saves how long a session can stay idle and how long it can last.", example={"idle_hours": 8, "absolute_days": 7},
            undo=lambda ctx, p: _reset(ctx, ("session_idle_hours", "session_absolute_days"))),),
        permissions=("account.admin",), docs=(_doc(SIGN_IN_DOC, "Sessions", "Sessions"),), minutes=1,
    ),
    Step(
        id="security.sso_oidc", phase=PHASE, title="Connect single sign-on (OpenID Connect)",
        why="Single sign-on lets people use your company login, so leavers lose access in one place.",
        how=("Create an application for Lakehouse Studio at your identity provider.", "Copy the redirect address shown on the sign-in settings page into it.",
             "Paste the issuer, client ID and client secret into the sign-in settings and turn it on.", "Click Test the provider here."),
        check=_check_oidc, where=SIGN_IN_SETTINGS,
        actions=(
            _link("open_sso", "Open single sign-on settings", "/settings/workspace/security/authentication", "Enter the issuer, client ID and client secret there."),
            Action("test", "Test the provider", "test", _test_oidc, ("admin.manage",), description="Reads the provider's discovery document. Nothing is changed.",
                   external=True, writes=False),
        ),
        permissions=("account.admin",), docs=(_doc(SSO_DOC, "OpenID Connect", "OpenID Connect"),), optional=True, external=True, minutes=10,
    ),
    Step(
        id="security.sso_saml", phase=PHASE, title="Connect single sign-on (SAML)",
        why="Many companies sign in through SAML. A connection routes people with your email domains to your identity provider.",
        how=("Open the sign-in settings and add a SAML connection.", "Import the provider's metadata by address or paste it.",
             "Give the provider this platform's service provider details.", "Turn the connection on, then click Test the connection here."),
        check=_check_saml, where=SIGN_IN_SETTINGS,
        actions=(
            _link("open_saml", "Open SAML settings", "/settings/workspace/security/authentication", "Add and edit SAML connections."),
            Action("test", "Test the connections", "test", _test_saml, ("admin.manage",),
                   description="Reads each connection's metadata address and checks certificates. Nothing is changed.", external=True, writes=False),
        ),
        permissions=("account.admin",), docs=(_doc(SSO_DOC, "SAML 2.0", "SAML 2.0"),), optional=True, external=True, minutes=15,
    ),
    Step(
        id="security.tokens", phase=PHASE, title="Set the access token rules",
        why="API tokens are passwords for programs. Short lifetimes, no tokens that never expire and no administrator scopes limit what a leaked token can do.",
        how=("Choose the longest lifetime a token may have (90 days is the default).", "Keep tokens that never expire turned off.", "Keep administrator scopes turned off.", "Save."),
        check=_check_tokens, where=Where("/settings/workspace/advanced", "nav:/settings"),
        actions=(Action("set_rules", "Set the token rules", "form", _set_token_rules, ("account.admin",), fields=(
            Field("max_lifetime_days", "Longest token lifetime (days)", "number", default=90, help="1 to 3650."),
            Field("allow_no_expiry", "Allow tokens that never expire", "toggle", default=False),
            Field("allow_admin_scopes", "Allow administrator scopes", "toggle", default=False),
        ), description="Saves the account-wide token policy.", example={"max_lifetime_days": 60}, undo=_undo_token_rules),),
        permissions=("account.admin",), docs=(_doc(SECURITY_GUIDE, "Token policy", "Token policy"), _doc(SECURITY_GUIDE, "API token scopes", "API token scopes")), minutes=1,
    ),
    Step(
        id="security.token_scopes", phase=PHASE, title="Retire full-access tokens",
        why="Tokens made before scopes existed act with every permission of their owner. Replace them with scoped tokens, then switch the old kind off.",
        how=("Open the access tokens page.", "Rotate each legacy token and pick a scope preset.", "Update the place that used the old secret.", "Turn legacy tokens off."),
        check=_check_legacy, where=Where("/settings/user/developer/access-tokens", "nav:/settings"),
        actions=(
            _link("open_tokens", "Open access tokens", "/settings/user/developer/access-tokens", "Rotate or narrow each legacy token."),
            Action("disable_legacy", "Turn legacy tokens off", "apply", _disable_legacy, ("account.admin",),
                   confirm="Tokens created before scopes existed stop working at once. Rotate the ones you still need first.",
                   description="Rejects every token that has no scopes.", example={},
                   undo=lambda ctx, p: _token_policy_patch(ctx, {"disable_legacy": False})),
        ),
        permissions=("account.admin",), docs=(_doc(SECURITY_GUIDE, "Legacy tokens", "Legacy tokens"),), minutes=3,
    ),
    Step(
        id="security.trusted_proxies", phase=PHASE, title="Trust only your own reverse proxy",
        why="Sign-in limits and allow lists work on the client address. Behind a proxy the platform must believe the proxy's header, and only the proxy's.",
        how=("Leave LAKEHOUSE_TRUSTED_PROXIES at its default when the proxy runs on this machine.", "Otherwise set it to the proxy's address or network.",
             "Keep LAKEHOUSE_TRUSTED_PROXY_HEADER at X-Forwarded-For unless only Cloudflare can reach the proxy.", "Restart the platform after a change."),
        check=_check_proxies, where=WORKSPACE_SECURITY,
        actions=(_link("read_guide", "Read the client address guide", "/help/deploy#client-address", "Explains both settings and the Cloudflare setup."),),
        permissions=("admin.manage",),
        docs=(_doc(DEPLOY_DOC, "Client address", "Client address"), _doc(DEPLOY_DOC, "Behind Cloudflare", "Behind Cloudflare")), minutes=3,
    ),
    Step(
        id="security.ip_access_lists", phase=PHASE, title="Limit sign-in to known networks",
        why="An allow list lets only your office or VPN addresses reach sign-in, and a block list shuts out an address you know is hostile. Together they stop most attacks from elsewhere.",
        how=("Open the account settings.", "Find IP access lists.", "Add an ALLOW list with your own address first (Add my IP) so you cannot lock yourself out.",
             "Add your office or VPN ranges, then turn the lists on."),
        check=_check_ip_access_lists, where=ACCOUNT_SETTINGS,
        actions=(_link("open_ip_access_lists", "Open IP access lists", "/account/settings", "The page shows your address and warns before a change would lock you out."),),
        permissions=("account.admin",), docs=(_doc("account-console", "Account settings", "Settings"),), optional=True, minutes=2,
    ),
    Step(
        id="security.access_requests", phase=PHASE, title="Open the request-access form",
        why="People without an account can ask for access from the public page. Admins approve or decline. It is closed until you open it.",
        how=("Decide whether strangers should be able to ask.", "Open the form and list your email domains.", "Keep the daily limit low.",
             "Review requests in the account console."),
        check=_check_access_requests, where=ACCOUNT_SETTINGS,
        actions=(Action("configure", "Configure the form", "form", _configure_access_requests, ("account.admin",), fields=(
            Field("enabled", "Accept access requests", "toggle", default=True),
            Field("allowed_domains", "Allowed email domains", "text", help="Separate several with commas, for example example.org, example.net."),
            Field("daily_cap", "New requests per day", "number", default=100, help="1 to 10000."),
            Field("retention_days", "Keep requests for (days)", "number", default=180, help="7 to 3650."),
        ), description="Opens or closes the public request form and sets its limits.",
            example={"enabled": True, "allowed_domains": "acme.test"}, undo=lambda ctx, p: _reset(ctx, _ACCESS_KEYS)),),
        permissions=("account.admin",), docs=(_doc("access-requests", "Access requests", "Settings"), _doc(SIGN_IN_DOC, "Asking for access", "Asking for access")),
        optional=True, minutes=2,
    ),
    Step(
        id="security.audit_retention", phase=PHASE, title="Choose how long to keep the audit log",
        why="The audit log answers who changed what. Keep it as long as your rules require, and let old rows go after that.",
        how=("Choose the number of days to keep audit rows.", "Turn on automatic purge so the rule is applied.", "Save."),
        check=_check_audit_retention, where=AUDIT_LOG,
        actions=(Action("set_retention", "Set audit retention", "form", _set_audit_retention, ("admin.manage",), fields=(
            Field("days", "Keep audit rows for (days)", "number", default=365, help="1 to 3650."),
            Field("auto_purge", "Remove older rows automatically", "toggle", default=True),
        ), confirm="With automatic purge on, audit rows older than the period are deleted once a day.",
            description="Saves the audit retention period and the automatic purge.", example={"days": 400, "auto_purge": True}, undo=_undo_audit_retention),),
        permissions=("admin.manage",), docs=(_doc(SECURITY_GUIDE, "Auditing", "Auditing"),), minutes=1,
    ),
    Step(
        id="security.audit_chain", phase=PHASE, title="Verify the audit trail",
        why="Each audit row is linked to the one before it, so an edited or removed row is detected. A recent clean check shows nobody tampered with the log.",
        how=("Click Verify the audit trail.", "Read the result.", "If it reports problems, open the audit log page and look at the listed rows.", "The platform also re-checks once a day."),
        check=_check_audit_chain, where=AUDIT_LOG,
        actions=(Action("verify", "Verify the audit trail", "test", _verify_audit, ("audit.read",),
                        description="Walks every audit row and checks its link. It can take a moment on a large log. Nothing is changed.", writes=False),),
        permissions=("audit.read", "admin.manage"), docs=(_doc(SECURITY_GUIDE, "Auditing", "Auditing"),), minutes=1,
    ),
    Step(
        id="security.audit_forward", phase=PHASE, title="Copy audit rows somewhere safe",
        why="Someone who can edit the database file can rebuild the whole chain. A copy in storage you cannot edit makes tampering visible.",
        how=("Click Copy to a daily file.", "Move or mount that folder on storage that admins cannot edit.", "Or open the audit log page to send rows to a web address.", "Check that the last copy worked."),
        check=_check_audit_forward, where=AUDIT_LOG,
        actions=(
            Action("to_file", "Copy to a daily file", "apply", _forward_to_file, ("admin.manage",),
                   description="Writes new audit rows to one file per day in the data folder.", example={}, undo=_undo_forward),
            _link("open_forward", "Open audit forwarding", "/settings/workspace/security/audit-log", "Send rows to a web address or change the format."),
        ),
        permissions=("admin.manage",), docs=(_doc(SECURITY_GUIDE, "Auditing", "Auditing"),),
        applies=lambda profile: profile.get("sensitivity") != "public", optional=True, minutes=2,
    ),
    Step(
        id="security.https", phase=PHASE, title="Check HTTPS, cookies and origins",
        why="Sessions travel in cookies. They must only go over HTTPS, and the platform must know the exact address people use.",
        how=("Put a TLS proxy in front of the platform.", "Set LAKEHOUSE_ORIGINS to the exact https address of the web app.", "Set LAKEHOUSE_PUBLIC_URL to the same address.",
             "Restart and sign in again to see this step turn green."),
        check=_check_https, where=WORKSPACE_SECURITY,
        actions=(_link("read_guide", "Read the origins and cookies guide", "/help/deploy#origins-hosts-and-cookies", "Explains each setting and why it exists."),),
        permissions=("admin.manage",), docs=(_doc(DEPLOY_DOC, "Origins, hosts and cookies", "Origins, hosts and cookies"), _doc(DEPLOY_DOC, "Reverse proxy and TLS", "Reverse proxy and TLS")),
        minutes=5,
    ),
    Step(
        id="security.break_glass", phase=PHASE, title="Prepare a safe way back in",
        why="If the only admin loses a password or a phone, nobody can sign in. A second admin, an owner password and recovery codes prevent a lockout.",
        how=("Make a second person an account admin.", "Save the owner's recovery codes, or register a second passkey.", "Keep the owner's password in a safe place.",
             "Note the recovery command: python -m app.auth.recover, run on the server."),
        check=_check_break_glass, where=Where("/settings/user/profile", "account"),
        actions=(
            _link("add_admin", "Open account users", "/account/users", "Invite a second person and give them the Account Admin role."),
            _link("owner_security", "Open my security page", "/settings/user/profile#security", "Create recovery codes or add a spare passkey."),
            _link("read_recovery", "Read the recovery guide", "/help/security-guide#recovery", "How to get back in from the server shell."),
        ),
        permissions=("account.admin",), docs=(_doc(SECURITY_GUIDE, "Recovery", "Recovery"), _doc(DEPLOY_DOC, "Sign-in checklist", "Sign-in checklist")), minutes=3,
    ),
)
