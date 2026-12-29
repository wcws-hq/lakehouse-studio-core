# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sign-in endpoints: local password login, first-run owner setup, sessions, OIDC and SAML single sign-on."""
import os
import secrets
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from app import licensing
from app.account import policies
from app.account.deps import account_admin
from app.auth import (api_email, api_invites, api_oauth, api_passkey, api_recovery, api_sessions, api_workspaces, branding, common, config, discovery, mailer, mfa, oidc, passwords,
                      rbac, rbac_admin, saml, saml_config, saml_store, store)
from app.auth import scopes as token_scopes
from app.auth.api_sessions import session_user
from app.auth.middleware import session_id_from
from app.pagination_routes import bounded, paged
from app.routers.settings import admin, audit, current_principal
from app.stores import settings as settings_store

SETUP_WIZARD_KEY = "setup_wizard"
router = APIRouter(prefix="/api/auth", tags=["auth"])
for _module in (api_recovery, api_invites, api_sessions, api_passkey, api_workspaces, api_email, api_oauth):
    router.include_router(_module.router)


def _find_user(username: str) -> dict[str, Any] | None:
    return settings_store.user_by_username(username)


def _owner() -> dict[str, Any]:
    try:
        return settings_store.owner()
    except settings_store.StoreError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e


def _client_key(request: Request, username: str) -> str:
    return f"{common.client_ip(request)}|{username.strip().lower()}"


# ---------------------------------------------------------------- status

@router.get("/status")
def status(request: Request):
    """Public. Tells the frontend whether to show the app, the login page or first-run setup, plus what the sign-in pages need to draw themselves:
    branding, the sign-in methods the account allows, the password rules and whether a reset email can be sent."""
    sso = store.get_sso()
    pw = policies.password_policy()
    base: dict[str, Any] = {"mode": config.mode(), "sso": {"enabled": bool(sso["enabled"] and sso["issuer"] and sso["client_id"]), "name": sso["name"]},
                            "saml": [{"id": c["id"], "name": saml.public_name(c), "provider": c["provider"]} for c in saml_store.list_connections() if c["enabled"]],
                            "branding": branding.public_view(), "version": licensing.version() or "", "public_site": config.public_site_enabled(), "methods": policies.login_methods(),
                            "password_reset": mailer.configured(), "password_policy": {"min_length": pw["min_length"], "require_complexity": pw["require_complexity"]}}
    if not config.enabled():
        return {**base, "setup_required": False, "setup_wizard_pending": False, "authenticated": True, "user": common.view(_owner())}
    sid = session_id_from(common.headers(request))
    pid = store.session_principal(sid) if sid else None
    user = None
    if pid:
        try:
            p = settings_store.get_principal(pid)
            user = common.view(p) if p["active"] else None
        except settings_store.StoreError:
            user = None
    setup_required = not store.has_any_credentials()
    wizard = user is not None and store.kv_get(SETUP_WIZARD_KEY) == "pending" and user["is_account_admin"] and user["id"] == _owner()["id"]
    suggested = _owner()["username"] if setup_required else None
    return {**base, "setup_required": setup_required, "setup_user": None if suggested and settings_store.is_placeholder(suggested) else suggested,  # the seeded `name@localhost` is never offered
            "setup_wizard_pending": bool(wizard), "setup_code_required": setup_required and _setup_code_required(request), "authenticated": user is not None, "user": user}


@router.get("/branding/logo")
def branding_logo():
    """Public, so the sign-in page can show it. The bytes are a PNG this server made itself (see app/auth/branding.py); the `v` query makes it cacheable for good."""
    data = branding.logo_bytes()
    if data is None:
        raise HTTPException(status_code=404, detail="No logo is set")
    return Response(data, media_type="image/png", headers={"Cache-Control": "public, max-age=31536000, immutable", "Cross-Origin-Resource-Policy": "cross-origin"})


@router.get("/discover")
def discover(email: str = Query("", max_length=320)):
    """Public. Home realm discovery for the login page: which identity provider signs this email address's domain in, if any. Depends only on the domain."""
    return {"connection": discovery.connection_for(email)}


def _setup_code_required(request: Request) -> bool:
    """A browser on the server itself (loopback, no proxy headers) may finish setup without the code. Anyone else needs it:
    LAKEHOUSE_SETUP_CODE, or the file `setup_code` in the control directory (its path is logged at start)."""
    if os.environ.get("LAKEHOUSE_SETUP_CODE", "").strip():
        return True
    forwarded = any(h in request.headers for h in ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded"))
    client = common.client_ip(request)
    return forwarded or client not in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


class SetupBody(BaseModel):
    email: str | None = Field(None, max_length=320)
    display_name: str | None = Field(None, max_length=100)
    password: str
    setup_code: str | None = Field(None, max_length=200)


@router.post("/setup")
def setup(body: SetupBody, request: Request, response: Response):
    """First run only: the owner enters their own name, email and password. The workspace owner account every new install starts with (named after the operating
    system user, `name@localhost`) takes that email and name, so it is the owner's real identity everywhere it is recorded, and the owner is signed in.
    Refused once an owner has a password."""
    common.same_site_ok(request)
    if not config.enabled():
        raise HTTPException(status_code=400, detail="Authentication is disabled (LAKEHOUSE_AUTH=disabled)")
    if store.has_any_credentials():
        raise HTTPException(status_code=409, detail="Setup is already complete. Sign in instead.")
    if _setup_code_required(request):
        key = f"setup|{common.client_ip(request)}"
        wait = store.throttled(key)
        if wait:
            raise HTTPException(status_code=429, detail=f"Too many failed attempts. Try again in {wait} seconds.", headers={"Retry-After": str(wait)})
        if not secrets.compare_digest((body.setup_code or "").strip().encode(), config.setup_code().encode()):
            store.record_failure(key)
            raise HTTPException(status_code=403, detail="Enter the setup code from the server (see the server log for where it is stored)")
    name = (body.display_name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Enter your full name")
    try:
        email = settings_store.normalize_email(body.email)
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    owner = _owner()
    if settings_store.username_in_use(email, except_id=owner["id"]):
        raise HTTPException(status_code=409, detail=f"{email} is already used by another account")
    problem = passwords.check_policy(body.password, email, display_name=name)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    if not store.claim_first_credential(owner["id"], passwords.hash_password(body.password)):
        raise HTTPException(status_code=409, detail="Setup is already complete. Sign in instead.")
    try:
        owner, old, unrewritten = common.rename_user(owner["id"], email, name)
    except Exception as e:
        store.release_first_credential(owner["id"])  # the password is only kept together with the identity it belongs to
        if isinstance(e, settings_store.StoreError):
            raise HTTPException(status_code=e.status, detail=str(e)) from e
        raise
    config.forget_setup_code()
    store.kv_set(SETUP_WIZARD_KEY, "pending")  # the owner's first-run wizard (organization, sign-in methods, second factor, email) continues until finished or skipped
    common.start_session(request, response, owner, "password")
    audit(owner, "auth.setup", "user", owner["id"], owner["username"], {"replaced": old, **({"unrewritten": unrewritten} if unrewritten else {})})
    return common.view(owner)


@router.post("/setup/complete")
def setup_complete(p: dict[str, Any] = Depends(session_user)):
    """The owner finished or skipped the rest of the first-run wizard."""
    if p["id"] != _owner()["id"]:
        raise HTTPException(status_code=403, detail="Only the workspace owner can finish setup")
    store.kv_set(SETUP_WIZARD_KEY, "done")
    audit(p, "auth.setup.complete", "user", p["id"], p["username"])
    return {"ok": True}


# ---------------------------------------------------------------- password login

class LoginBody(BaseModel):
    username: str = Field(max_length=320)
    password: str = Field(max_length=1000)


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response):
    common.same_site_ok(request)
    if not config.enabled():
        raise HTTPException(status_code=400, detail="Authentication is disabled (LAKEHOUSE_AUTH=disabled)")
    key = _client_key(request, body.username)
    # Three counters: this address against this user (8), anyone against this user (40, so addresses cannot be rotated to keep guessing),
    # and this address against anyone (60, so usernames cannot be rotated to keep guessing or to burn scrypt time).
    limits = ((key, store.THROTTLE_MAX), (f"user|{body.username.strip().lower()}", 40), (f"ip|{common.client_ip(request)}", 60))
    waits = [store.throttled(k, n) for k, n in limits]
    wait = max(waits)
    user = None
    if wait and waits[1] and not (waits[0] or waits[2]):
        # Only the all-addresses counter tripped. Strangers on many addresses could use it to lock the real person out, so an address this person has signed in from
        # within the last 30 days still gets its (8 per address) tries; the guessers' addresses are not on that list.
        user = _find_user(body.username)
        if user and store.familiar_address(user["id"], common.client_ip(request)):
            wait = 0
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many failed sign-in attempts. Try again in {wait} seconds.", headers={"Retry-After": str(wait)})
    user = user or _find_user(body.username)
    stored = store.get_hash(user["id"]) if user else None
    ok = passwords.verify_password(body.password, stored)
    if not (ok and user and user["active"]):
        for k, _ in limits:
            store.record_failure(k)
        settings_store.record_audit(body.username.strip()[:200] or "unknown", "auth.login", "user", outcome="failed",
                                    details={"reason": "disabled account" if ok and user else "bad credentials"})
        if user and user["active"]:
            common.record_failed_login(user, request, "password")
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    store.clear_failures(key)
    if not policies.login_methods()["password"] and user["id"] != _owner()["id"]:  # the owner keeps a password as the break-glass way in
        raise HTTPException(status_code=403, detail="Password sign-in is turned off for this account. Use single sign-on or a passkey.")
    if passwords.needs_rehash(stored):
        store.set_hash(user["id"], passwords.hash_password(body.password))
    if store.mfa_enabled(user["id"]):
        if common.trusted_device_id(request, user["id"]):  # a device this person chose to trust after a second factor skips it until it expires or is revoked
            common.start_session(request, response, user, "password")
            audit(user, "auth.login", "user", user["id"], user["username"], {"method": "password", "second_factor": "trusted_device"})
            return common.view(user)
        return {"mfa_required": True, "mfa_token": mfa.issue_mfa_token(user["id"]), "methods": mfa.methods_for(user["id"]),
                "can_trust_device": policies.trusted_device_seconds() > 0}
    common.start_session(request, response, user, "password")
    audit(user, "auth.login", "user", user["id"], user["username"], {"method": "password"})
    return common.view(user)


@router.post("/logout")
def logout(request: Request, response: Response):
    common.same_site_ok(request)
    sid = session_id_from(common.headers(request))
    idp_logout: dict[str, Any] | None = None
    if sid:
        pid = store.session_principal(sid)
        saml_session = saml_store.get_session(sid)
        store.revoke_session(sid)
        if saml_session:
            idp_logout = _saml_logout_message(request, saml_session)
        if pid:
            try:
                p = settings_store.get_principal(pid)
                audit(p, "auth.logout", "user", p["id"], p["username"])
            except settings_store.StoreError:
                pass
    response.delete_cookie(config.SESSION_COOKIE, path="/", httponly=True, samesite="lax", secure=common.secure(request))
    return {"ok": True, "idp_logout": idp_logout} if idp_logout else {"ok": True}


@router.get("/me")
def me(request: Request, p: dict[str, Any] = Depends(current_principal)):
    return common.view(p)


@router.get("/scopes", **bounded("fixed registry of API token scopes, areas and presets defined in code (app.auth.scopes)"))
def token_scope_registry(request: Request):
    """The registry of API token scopes (areas, scopes, presets, limits). Public, because it is documentation. A signed-in caller who is not using a token also
    gets `grantable` (the scopes they may put on a token), the token `policy` and whether they are an administrator."""
    body = token_scopes.registry_view()
    p = getattr(request.state, "principal", None)
    if p is None and not config.enabled():
        try:
            p = settings_store.owner()
        except settings_store.StoreError:
            p = None
    if p is not None and getattr(request.state, "auth_via", None) not in ("token", "kernel"):
        policy = settings_store.token_policy()
        perms = rbac.own_permissions(p["id"])
        admin_ok = "admin.manage" in perms
        body.update(grantable=token_scopes.grantable(perms, admin_ok=policy["allow_admin_scopes"] and admin_ok), policy=policy, caller={"admin": admin_ok})
    return body


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=1000)
    new_password: str


@router.put("/password")
def change_password(body: PasswordChange, request: Request, p: dict[str, Any] = Depends(session_user)):
    """Change your own password (also how a required change is satisfied). Other sessions and every trusted device are signed out."""
    key = f"pw|{p['id']}"  # shared with the other password confirmations: a stolen session cannot be used to guess the password
    common.throttle(key, store.THROTTLE_MAX, "Too many failed attempts. Try again in {wait} seconds.")
    if not passwords.verify_password(body.current_password, store.get_hash(p["id"])):
        store.record_failure(key)
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    store.clear_failures(key)
    problem = passwords.check_policy(body.new_password, p["username"], display_name=p["display_name"], principal_id=p["id"])
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    store.set_password(p["id"], passwords.hash_password(body.new_password), history=policies.password_policy()["history"])
    store.revoke_principal_sessions(p["id"], keep=session_id_from(common.headers(request)))
    store.revoke_trusted_devices(p["id"])
    audit(p, "auth.password.change", "user", p["id"], p["username"])
    address = mailer.audience(p)
    if address:
        mailer.send_later(address, *mailer.password_changed_message(common.when()))
    return {"ok": True}


class PasswordSet(BaseModel):
    password: str


@router.post("/users/{pid}/password")
def set_user_password(pid: str, body: PasswordSet, p: dict[str, Any] = Depends(admin)):
    """Admin: set or reset a local password for a user. Their sessions and trusted devices are signed out and they must choose their own password at the next sign-in.
    The owner and account admins are reset only by the owner, and anyone who administers a workspace only by someone who manages identity there."""
    try:
        target = settings_store.get_principal(pid, "user")
        if pid == p["id"]:
            raise settings_store.Conflict("Change your own password under Settings > User > Profile.")
        rbac_admin.guard_target(p, pid, "reset the password of")
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    problem = passwords.check_policy(body.password, target["username"], display_name=target["display_name"], principal_id=pid)
    if problem:
        raise HTTPException(status_code=400, detail=problem)
    store.set_password(pid, passwords.hash_password(body.password), must_change=True, history=policies.password_policy()["history"])  # the administrator knows it, so the person must replace it
    store.revoke_principal_sessions(pid)
    store.revoke_trusted_devices(pid)
    audit(p, "auth.password.reset", "user", pid, target["username"])
    return {"ok": True}


@router.get("/users", **paged(None))
def users_with_passwords(p: dict[str, Any] = Depends(admin)):
    """Admin: which users can sign in with a password, and which have a second factor."""
    have = store.credentialed_ids()
    mfa, must_change, last_signin = store.account_status()
    return [{"id": u["id"], "username": u["username"], "display_name": u["display_name"], "active": u["active"],
             "has_password": u["id"] in have, "mfa_enabled": u["id"] in mfa, "password_change_required": u["id"] in must_change,
             "last_signin_at": last_signin.get(u["id"])} for u in settings_store.list_principals("user")]


@router.post("/users/{pid}/mfa/reset")
def reset_user_mfa(pid: str, p: dict[str, Any] = Depends(admin)):
    """Admin: remove every second factor of a user who lost their device and recovery codes. Their sessions and trusted devices are signed out. The same
    standing as for a password reset is needed."""
    try:
        target = settings_store.get_principal(pid, "user")
        if pid == p["id"]:
            raise settings_store.Conflict("Ask another administrator to reset your second factor.")
        rbac_admin.guard_target(p, pid, "reset the second factor of")
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e
    store.clear_mfa(pid)
    store.revoke_principal_sessions(pid)
    store.revoke_trusted_devices(pid)
    audit(p, "auth.mfa.reset", "user", pid, target["username"])
    return {"ok": True}


# ---------------------------------------------------------------- second factor at sign-in

def _mfa_candidate(token: str) -> tuple[dict[str, Any], str]:
    """The user whose password was accepted, and the throttle key for their second-factor attempts."""
    try:
        pid = mfa.read_mfa_token(token)
        user = settings_store.get_principal(pid, "user")
    except (mfa.MfaError, settings_store.StoreError) as e:
        raise HTTPException(status_code=401, detail=str(e)) from e
    if not user["active"] or not store.mfa_enabled(pid):
        raise HTTPException(status_code=401, detail="This sign-in step is no longer valid. Enter your password again.")
    key = f"mfa|{pid}"
    wait = store.throttled(key)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many failed attempts. Try again in {wait} seconds.", headers={"Retry-After": str(wait)})
    return user, key


def _mfa_failed(user: dict[str, Any], key: str, how: str) -> HTTPException:
    store.record_failure(key)
    settings_store.record_audit(user["username"], "auth.login", "user", user["id"], outcome="failed", details={"reason": f"bad {how}"}, actor_id=user["id"])
    return HTTPException(status_code=401, detail="That code is not valid")


class MfaLogin(BaseModel):
    mfa_token: str = Field(max_length=600)
    code: str = Field(max_length=40)
    trust_device: bool = False


@router.post("/login/mfa")
def login_mfa(body: MfaLogin, request: Request, response: Response):
    """Second step of a password sign-in: an authenticator code or an unused recovery code."""
    common.same_site_ok(request)
    common.enabled_or_400()
    user, key = _mfa_candidate(body.mfa_token)
    how = mfa.verify_code(user["id"], body.code)
    if how is None:
        raise _mfa_failed(user, key, "second factor code")
    store.clear_failures(key)
    common.start_session(request, response, user, "password")
    if body.trust_device and how == "totp":  # a recovery code is for a lost device, which is exactly when a device must not become trusted
        common.trust_this_device(request, response, user)
    audit(user, "auth.login", "user", user["id"], user["username"], {"method": "password", "second_factor": how, "trusted": body.trust_device and how == "totp"})
    return {**common.view(user), "recovery_remaining": store.recovery_remaining(user["id"])}


class PasskeyLoginOptions(BaseModel):
    mfa_token: str = Field(max_length=600)


@router.post("/login/passkey/options")
def login_passkey_options(body: PasskeyLoginOptions, request: Request):
    common.same_site_ok(request)
    common.enabled_or_400()
    user, _ = _mfa_candidate(body.mfa_token)
    try:
        return mfa.passkey_login_options(user["id"], request.headers["origin"])
    except mfa.MfaError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


class PasskeyLogin(BaseModel):
    mfa_token: str = Field(max_length=600)
    token: str = Field(max_length=2000)
    credential: dict[str, Any]
    trust_device: bool = False


@router.post("/login/passkey")
def login_passkey(body: PasskeyLogin, request: Request, response: Response):
    common.same_site_ok(request)
    common.enabled_or_400()
    user, key = _mfa_candidate(body.mfa_token)
    try:
        mfa.verify_passkey_login(user["id"], body.token, body.credential, request.headers["origin"])
    except mfa.MfaError as e:
        store.record_failure(key)
        settings_store.record_audit(user["username"], "auth.login", "user", user["id"], outcome="failed", details={"reason": "bad passkey"}, actor_id=user["id"])
        raise HTTPException(status_code=401, detail=str(e)) from e
    store.clear_failures(key)
    common.start_session(request, response, user, "password")
    if body.trust_device:
        common.trust_this_device(request, response, user)
    audit(user, "auth.login", "user", user["id"], user["username"], {"method": "password", "second_factor": "passkey", "trusted": body.trust_device})
    return common.view(user)


# ---------------------------------------------------------------- managing your own second factors

def _confirm_password(p: dict[str, Any], password: str) -> None:
    key = f"pw|{p['id']}"
    wait = store.throttled(key)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many failed attempts. Try again in {wait} seconds.", headers={"Retry-After": str(wait)})
    if not passwords.verify_password(password, store.get_hash(p["id"])):
        store.record_failure(key)
        raise HTTPException(status_code=400, detail="Password is incorrect")
    store.clear_failures(key)


def _mfa_summary(pid: str) -> dict[str, Any]:
    totp = store.get_totp(pid)
    return {"enabled": store.mfa_enabled(pid), "totp": bool(totp and totp["confirmed"]), "totp_pending": bool(totp and not totp["confirmed"]),
            "passkeys": [{"id": k["id"], "name": k["name"], "created_at": k["created_at"], "last_used_at": k["last_used_at"]} for k in store.list_passkeys(pid)],
            "recovery_remaining": store.recovery_remaining(pid)}


def _first_factor_codes(pid: str, had_factor: bool) -> list[str] | None:
    """Recovery codes are issued together with the first factor, so a lost device never locks the owner out."""
    return None if had_factor else mfa.new_recovery_codes(pid)


def _mfa_error(e: mfa.MfaError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


@router.get("/mfa")
def get_mfa(p: dict[str, Any] = Depends(session_user)):
    return _mfa_summary(p["id"])


class PasswordOnly(BaseModel):
    password: str = Field(max_length=1000)


@router.post("/mfa/totp")
def start_totp(body: PasswordOnly, p: dict[str, Any] = Depends(session_user)):
    """Begin authenticator-app setup: returns the secret, its otpauth URI and a QR code. Nothing is enforced until /confirm."""
    _confirm_password(p, body.password)
    try:
        return mfa.start_totp(p["id"], p["username"])
    except mfa.MfaError as e:
        raise _mfa_error(e) from e


class CodeBody(BaseModel):
    code: str = Field(max_length=20)


@router.post("/mfa/totp/confirm")
def confirm_totp(body: CodeBody, p: dict[str, Any] = Depends(session_user)):
    key = f"mfa-setup|{p['id']}"
    wait = store.throttled(key)
    if wait:
        raise HTTPException(status_code=429, detail=f"Too many failed attempts. Try again in {wait} seconds.", headers={"Retry-After": str(wait)})
    had_factor = store.mfa_enabled(p["id"])
    try:
        mfa.confirm_totp(p["id"], body.code)
    except mfa.MfaError as e:
        store.record_failure(key)
        raise _mfa_error(e) from e
    store.clear_failures(key)
    audit(p, "auth.mfa.totp.enable", "user", p["id"], p["username"])
    codes = _first_factor_codes(p["id"], had_factor)
    return {**_mfa_summary(p["id"]), "recovery_codes": codes}


@router.delete("/mfa/totp")
def remove_totp(body: PasswordOnly, p: dict[str, Any] = Depends(session_user)):
    _confirm_password(p, body.password)
    store.delete_totp(p["id"])
    store.revoke_trusted_devices(p["id"])  # a device trusted after the removed factor must not skip the next one
    if not store.mfa_enabled(p["id"]):
        store.replace_recovery_codes(p["id"], [])
    audit(p, "auth.mfa.totp.disable", "user", p["id"], p["username"])
    return _mfa_summary(p["id"])


@router.post("/mfa/recovery-codes")
def regenerate_recovery_codes(body: PasswordOnly, p: dict[str, Any] = Depends(session_user)):
    """Replace the recovery codes. Only meaningful while a second factor exists; the old codes stop working."""
    _confirm_password(p, body.password)
    if not store.mfa_enabled(p["id"]):
        raise HTTPException(status_code=400, detail="Set up an authenticator app or a passkey first")
    codes = mfa.new_recovery_codes(p["id"])
    audit(p, "auth.mfa.recovery.regenerate", "user", p["id"], p["username"])
    return {"recovery_codes": codes}


@router.post("/mfa/passkeys/options")
def passkey_register_options(body: PasswordOnly, request: Request, p: dict[str, Any] = Depends(session_user)):
    common.same_site_ok(request)
    _confirm_password(p, body.password)
    try:
        return mfa.passkey_registration_options(p["id"], p["username"], p["display_name"], request.headers["origin"])
    except mfa.MfaError as e:
        raise _mfa_error(e) from e


class PasskeyRegister(BaseModel):
    token: str = Field(max_length=2000)
    credential: dict[str, Any]
    name: str = Field("", max_length=60)


@router.post("/mfa/passkeys", status_code=201)
def passkey_register(body: PasskeyRegister, request: Request, p: dict[str, Any] = Depends(session_user)):
    common.same_site_ok(request)
    had_factor = store.mfa_enabled(p["id"])
    try:
        created = mfa.register_passkey(p["id"], body.token, body.credential, body.name, request.headers["origin"])
    except mfa.MfaError as e:
        raise _mfa_error(e) from e
    audit(p, "auth.mfa.passkey.add", "user", p["id"], p["username"], {"name": created["name"]})
    codes = _first_factor_codes(p["id"], had_factor)
    return {**_mfa_summary(p["id"]), "recovery_codes": codes}


@router.delete("/mfa/passkeys/{key_id}")
def passkey_remove(key_id: str, body: PasswordOnly, p: dict[str, Any] = Depends(session_user)):
    _confirm_password(p, body.password)
    if not store.delete_passkey(p["id"], key_id):
        raise HTTPException(status_code=404, detail="Passkey not found")
    store.revoke_trusted_devices(p["id"])
    if not store.mfa_enabled(p["id"]):
        store.replace_recovery_codes(p["id"], [])
    audit(p, "auth.mfa.passkey.remove", "user", p["id"], p["username"])
    return _mfa_summary(p["id"])


# ---------------------------------------------------------------- linked accounts (identity provider)

def _link_back(**params: str) -> RedirectResponse:
    return RedirectResponse(f"{config.frontend_url()}/settings/user/profile?{urlencode(params)}", status_code=303)


@router.get("/linked", **paged("items", ident=("subject",)))
def linked_accounts(p: dict[str, Any] = Depends(current_principal)):
    """The identity-provider accounts that can sign in as you, and whether this workspace has a provider to link."""
    sso = store.get_sso()
    return {"available": bool(sso["enabled"] and sso["issuer"] and sso["client_id"]), "provider": sso["name"],
            "items": [{"issuer": i["issuer"], "subject": i["subject"], "email": i["email"], "linked_at": i["created_at"]} for i in store.list_identities(p["id"])]}


@router.get("/linked/start")
def linked_start(request: Request, p: dict[str, Any] = Depends(session_user)):
    """Browser navigation: sends the signed-in user to the identity provider, and the callback attaches that account to them."""
    try:
        url, state = oidc.start(_redirect_uri(request), "/settings/user/profile", link_principal=p["id"])
    except oidc.SsoError as e:
        return _link_back(link_error=str(e))
    resp = RedirectResponse(url, status_code=303)
    resp.set_cookie(oidc.STATE_COOKIE, state, max_age=oidc.STATE_MAX_AGE, httponly=True, samesite="lax", secure=common.secure(request), path="/api/auth/oidc")
    return resp


class Unlink(BaseModel):
    issuer: str = Field(max_length=500)
    subject: str = Field(max_length=500)
    password: str | None = Field(None, max_length=1000)


@router.delete("/linked")
def unlink_account(body: Unlink, p: dict[str, Any] = Depends(session_user)):
    """Detach a provider account. A user who has no password must keep at least one linked account, or they could not sign in."""
    has_password = store.get_hash(p["id"]) is not None
    if has_password:
        _confirm_password(p, body.password or "")
    elif len(store.list_identities(p["id"])) <= 1:
        raise HTTPException(status_code=400, detail="This is the only way you can sign in. Ask an administrator to set a password for you before unlinking it.")
    if not store.unlink_identity(p["id"], body.issuer, body.subject):
        raise HTTPException(status_code=404, detail="That account is not linked")
    audit(p, "auth.link.remove", "user", p["id"], p["username"], {"issuer": body.issuer})
    return {"ok": True}


# ---------------------------------------------------------------- single sign-on (OIDC)

def _redirect_uri(request: Request) -> str:
    return f"{config.api_public_url(str(request.base_url))}/api/auth/oidc/callback"


def _signed_in(next_path: str | None, headers: dict[str, str] | None = None) -> RedirectResponse:
    """Where the browser goes after single sign-on. The sign-in page (it recognises the new session) sends the person on exactly like a password sign-in:
    workspace picker, default workspace or the no-access page, and only then `next`."""
    return RedirectResponse(f"{config.frontend_url()}/login?{urlencode({'next': oidc.safe_next(next_path)})}", status_code=303, headers=headers)


def _login_error(message: str) -> RedirectResponse:
    return RedirectResponse(f"{config.frontend_url()}/login?{urlencode({'error': message})}", status_code=303)


@router.get("/oidc/login")
def oidc_login(request: Request, next: str | None = None):
    if not config.enabled():
        raise HTTPException(status_code=400, detail="Authentication is disabled (LAKEHOUSE_AUTH=disabled)")
    try:
        url, state = oidc.start(_redirect_uri(request), oidc.safe_next(next))
    except oidc.SsoError as e:
        return _login_error(str(e))
    resp = RedirectResponse(url, status_code=303)
    resp.set_cookie(oidc.STATE_COOKIE, state, max_age=oidc.STATE_MAX_AGE, httponly=True, samesite="lax", secure=common.secure(request), path="/api/auth/oidc")
    return resp


@router.get("/oidc/callback")
def oidc_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
                  error_description: str | None = None):
    if error or not code or not state:
        return _login_error(error_description or error or "The provider did not return a sign-in code")
    try:
        claims, saved = oidc.complete(_redirect_uri(request), state, code, request.cookies.get(oidc.STATE_COOKIE))
        if saved.get("link"):
            return _finish_link(request, saved["link"], claims)
        principal = oidc.sign_in_principal(claims)
    except oidc.SsoError as e:
        settings_store.record_audit("sso", "auth.login", "user", outcome="failed", details={"reason": str(e)})
        return _link_back(link_error=str(e)) if oidc.pending_link(request.cookies.get(oidc.STATE_COOKIE)) else _login_error(str(e))
    resp = _signed_in(saved.get('next'))
    common.start_session(request, resp, principal, "oidc")
    resp.delete_cookie(oidc.STATE_COOKIE, path="/api/auth/oidc")
    audit(principal, "auth.login", "user", principal["id"], principal["username"], {"method": "oidc", "issuer": claims["iss"]})
    return resp


def _finish_link(request: Request, link_to: str, claims: dict[str, Any]) -> RedirectResponse:
    sid = session_id_from(common.headers(request))
    if (store.session_principal(sid) if sid else None) != link_to:
        return _link_back(link_error="Your session changed while linking. Sign in again and retry.")
    try:
        oidc.link_account(link_to, claims)
        p = settings_store.get_principal(link_to)
    except (oidc.SsoError, settings_store.StoreError) as e:
        return _link_back(link_error=str(e))
    audit(p, "auth.link.add", "user", p["id"], p["username"], {"issuer": claims["iss"]})
    resp = _link_back(linked="1")
    resp.delete_cookie(oidc.STATE_COOKIE, path="/api/auth/oidc")
    return resp


class SsoBody(BaseModel):
    enabled: bool = False
    name: str = Field("Single sign-on", min_length=1, max_length=60)
    issuer: str = Field("", max_length=500)
    client_id: str = Field("", max_length=500)
    client_secret: str | None = Field(None, max_length=2000, description="Omit or leave empty to keep the stored secret")
    scopes: str = Field("openid email profile", max_length=300)
    groups_claim: str = Field("groups", min_length=1, max_length=100)
    default_role: str = "Viewer"
    role_mapping: dict[str, str] = Field(default={}, max_length=200)
    group_mapping: dict[str, str] = Field(default={}, max_length=200)
    allowed_domains: list[str] = []
    auto_create: bool = True


def _sso_view(cfg: dict[str, Any], request: Request) -> dict[str, Any]:
    return {**{k: v for k, v in cfg.items() if k != "client_secret"}, "client_secret_set": bool(cfg["client_secret"]),
            "redirect_uri": _redirect_uri(request), "roles": [r["name"] for r in settings_store.list_roles()],
            "groups": [g["name"] for g in settings_store.list_groups()]}


def _guard_sso_mapping(p: dict[str, Any], new: dict[str, Any], old: dict[str, Any]) -> None:
    """The default role, role mapping and group mapping a person saves hand out roles to whoever signs in: only what the saver could assign themselves, and only what
    this save adds (a connection that already had a mapping can be edited by someone who could not have created it)."""
    roles = {new["default_role"], *new["role_mapping"].values()} - {old["default_role"], *old["role_mapping"].values()}
    groups = set(new["group_mapping"].values()) - set(old["group_mapping"].values())
    try:
        rbac_admin.guard_sso_mapping(p, roles, groups)
    except settings_store.StoreError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


@router.get("/sso")
def get_sso(request: Request, p: dict[str, Any] = Depends(admin)):
    return _sso_view(store.get_sso(), request)


@router.put("/sso")
def put_sso(body: SsoBody, request: Request, p: dict[str, Any] = Depends(account_admin)):
    current = store.get_sso()
    values = body.model_dump(exclude={"client_secret"})
    values["client_secret"] = body.client_secret if body.client_secret else current["client_secret"]
    if values["issuer"]:
        try:
            values["issuer"] = oidc.validate_issuer(values["issuer"])
        except oidc.SsoError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    if not body.client_secret and current["client_secret"] and current["issuer"] and values["issuer"] != current["issuer"]:
        raise HTTPException(status_code=400, detail="Enter the client secret again when the issuer changes: the stored one belongs to the old provider and is never sent to a new one")
    if values["enabled"] and not (values["issuer"] and values["client_id"] and values["client_secret"]):
        raise HTTPException(status_code=400, detail="Issuer, client ID and client secret are required to enable single sign-on")
    role_names = {r["name"] for r in settings_store.list_roles()}
    group_names = {g["name"] for g in settings_store.list_groups()}
    for label, names in (("default role", [values["default_role"]]), ("role mapping", values["role_mapping"].values())):
        unknown = [n for n in names if n not in role_names]
        if unknown:
            raise HTTPException(status_code=400, detail=f"Unknown role in {label}: {unknown[0]}")
    unknown_groups = [n for n in values["group_mapping"].values() if n not in group_names]
    if unknown_groups:
        raise HTTPException(status_code=400, detail=f"Unknown group in group mapping: {unknown_groups[0]}. Create it under Settings > Groups first.")
    try:
        values["allowed_domains"] = oidc.clean_domains(values["allowed_domains"])
        if values["default_role"] != current["default_role"]:  # a stored administrative default stays editable (it can be turned off), a new one is refused
            oidc.check_default_role(values["default_role"])
        if "openid" not in values["scopes"].split():
            raise oidc.SsoError("The scopes must include openid, or the provider returns no ID token")
        oidc.check_open_signup(values["issuer"], values["allowed_domains"], values["auto_create"], values["enabled"])
    except oidc.SsoError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    _guard_sso_mapping(p, values, current)
    store.set_sso(values)
    audit(p, "auth.sso.update", "settings", details={"enabled": values["enabled"], "issuer": values["issuer"], "client_id": values["client_id"], "client_secret_changed": bool(body.client_secret),
                                                      "default_role": values["default_role"], "role_mapping": values["role_mapping"], "group_mapping": values["group_mapping"],
                                                      "allowed_domains": values["allowed_domains"], "auto_create": values["auto_create"]})
    return _sso_view(store.get_sso(), request)


@router.post("/sso/test")
def test_sso(p: dict[str, Any] = Depends(admin), issuer: str | None = None):
    """Admin: fetch the provider's discovery document for `issuer` (or the saved one) and report its endpoints."""
    try:
        doc = oidc.discover(issuer or store.get_sso()["issuer"], force=True)
    except oidc.SsoError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"ok": True, "issuer": doc["issuer"], "authorization_endpoint": doc["authorization_endpoint"],
            "token_endpoint": doc["token_endpoint"], "jwks_uri": doc["jwks_uri"],
            "supports_pkce": "S256" in doc.get("code_challenge_methods_supported", ["S256"])}


# ---------------------------------------------------------------- single sign-on (SAML 2.0)

SAML_BINDING_COOKIE = "lh_saml"
NO_STORE = {"Cache-Control": "no-store"}


def _api_base(request: Request) -> str:
    return config.api_public_url(str(request.base_url))


def _saml_connection(cid: str) -> dict[str, Any]:
    conn = saml_store.get_connection(cid)
    if conn is None or not conn["enabled"]:
        raise saml.SsoError("This single sign-on connection does not exist or is turned off")
    return conn


def _saml_failed(cid: str, reason: str, method: str = "saml") -> None:
    settings_store.record_audit("sso", "auth.login", "user", outcome="failed", details={"method": method, "connection": cid, "reason": reason})


@router.get("/saml/{cid}/login")
def saml_login(cid: str, request: Request, next: str | None = None):
    """Browser navigation: SP-initiated sign-in. Sends the user to the identity provider with a (optionally signed) AuthnRequest."""
    if not config.enabled():
        raise HTTPException(status_code=400, detail="Authentication is disabled (LAKEHOUSE_AUTH=disabled)")
    try:
        out, nonce = saml.start_login(_saml_connection(cid), _api_base(request), oidc.safe_next(next), common.secure(request))
    except saml.SsoError as e:
        _saml_failed(cid, str(e))
        return _login_error(str(e))
    resp: Response = HTMLResponse(out["html"], headers=NO_STORE) if "html" in out else RedirectResponse(out["location"], status_code=303, headers=NO_STORE)
    if nonce:  # https only: the ACS is reached by a cross-site POST, so the cookie must be SameSite=None
        resp.set_cookie(SAML_BINDING_COOKIE, nonce, max_age=saml_store.REQUEST_SECONDS, httponly=True, samesite="none", secure=True, path="/api/auth/saml")
    return resp


@router.post("/saml/{cid}/acs")
def saml_acs(cid: str, request: Request, SAMLResponse: str = Form(""), RelayState: str | None = Form(None)):
    """Assertion consumer service: the identity provider posts the signed response here. Everything is verified before a session exists."""
    try:
        if not config.enabled():
            raise saml.SsoError("Authentication is disabled (LAKEHOUSE_AUTH=disabled)")
        conn = _saml_connection(cid)
        ident = saml.process_response(conn, _api_base(request), SAMLResponse, RelayState, request.cookies.get(SAML_BINDING_COOKIE))
        principal = oidc.provision(conn, f"saml:{conn['idp_entity_id']}", ident.subject, ident.email, ident.name, bool(conn["link_existing"]), ident.groups)
    except (saml.SsoError, settings_store.StoreError) as e:
        _saml_failed(cid, str(e))
        return _login_error(str(e))
    resp = _signed_in(ident.next_path, NO_STORE)
    sid = common.start_session(request, resp, principal, "saml")
    saml_store.add_session(sid, cid, ident.name_id, ident.name_id_format, ident.session_index)
    resp.delete_cookie(SAML_BINDING_COOKIE, path="/api/auth/saml")
    audit(principal, "auth.login", "user", principal["id"], principal["username"], {"method": "saml", "connection": cid, "issuer": conn["idp_entity_id"]})
    return resp


def _saml_logout_message(request: Request, saml_session: dict[str, Any]) -> dict[str, Any] | None:
    """The logout request for the identity provider after a local sign-out (best effort: any problem just skips it)."""
    conn = saml_store.get_connection(saml_session["connection_id"])
    if conn is None or not conn["enabled"]:
        return None
    try:
        return saml.start_logout(conn, _api_base(request), saml_session)
    except Exception as e:  # noqa: BLE001 - the user is already signed out here; never turn that into an error
        settings_store.record_audit("sso", "auth.logout", "user", outcome="failed", details={"method": "saml", "connection": conn["id"], "reason": str(e)[:200]})
        return None


def _saml_slo(request: Request, cid: str, message: str | None, is_request: bool, binding: str, relay_state: str | None) -> Response:
    """Single Logout endpoint. A LogoutResponse to a request of ours just ends the round trip; a LogoutRequest must be signed by the IdP and
    ends the named user's sessions, then is answered with a LogoutResponse."""
    login = RedirectResponse(f"{config.frontend_url()}/login", status_code=303, headers=NO_STORE)
    if not config.enabled() or not message or not is_request:
        return login
    try:
        conn = _saml_connection(cid)
        sessions, reply = saml.handle_idp_logout(conn, _api_base(request), binding, message, relay_state or "",
                                                 request.scope["query_string"].decode("latin-1"))
    except saml.SsoError as e:
        _saml_failed(cid, str(e), "saml-slo")
        return RedirectResponse(f"{config.frontend_url()}/login?{urlencode({'error': str(e)})}", status_code=303, headers=NO_STORE)
    for sid in sessions:
        pid = store.session_principal(sid)
        store.revoke_session(sid)
        if pid:
            try:
                p = settings_store.get_principal(pid)
                audit(p, "auth.logout", "user", p["id"], p["username"], {"method": "saml-slo", "connection": cid})
            except settings_store.StoreError:
                pass
    own = session_id_from(common.headers(request))
    if reply is None:
        resp: Response = login
    elif reply["method"] == "GET":
        resp = RedirectResponse(reply["url"], status_code=303, headers=NO_STORE)
    else:
        resp = HTMLResponse(saml.post_form(reply["url"], reply["fields"]), headers=NO_STORE)
    if own and own in sessions:
        resp.delete_cookie(config.SESSION_COOKIE, path="/", httponly=True, samesite="lax", secure=common.secure(request))
    return resp


@router.get("/saml/{cid}/slo")
def saml_slo_redirect(cid: str, request: Request, SAMLRequest: str | None = None, SAMLResponse: str | None = None, RelayState: str | None = None):
    return _saml_slo(request, cid, SAMLRequest or SAMLResponse, SAMLRequest is not None, saml.BINDING_HTTP_REDIRECT, RelayState)


@router.post("/saml/{cid}/slo")
def saml_slo_post(cid: str, request: Request, SAMLRequest: str | None = Form(None), SAMLResponse: str | None = Form(None), RelayState: str | None = Form(None)):
    return _saml_slo(request, cid, SAMLRequest or SAMLResponse, SAMLRequest is not None, saml.BINDING_HTTP_POST, RelayState)


@router.get("/saml/{cid}/metadata")
def saml_sp_metadata(cid: str, request: Request, download: bool = False):
    """Public: this service provider's SAML metadata for the connection (entity ID, ACS and SLO URLs, signing certificate). Contains nothing secret."""
    conn = saml_store.get_connection(cid)
    if conn is None:
        raise HTTPException(status_code=404, detail="Unknown SAML connection")
    headers = {"Content-Disposition": f'attachment; filename="lakehouse-studio-{cid}-metadata.xml"'} if download else {}
    return Response(saml.sp_metadata_xml(conn, _api_base(request)), media_type="application/xml", headers=headers)


class SamlBody(BaseModel):
    name: str | None = Field(None, max_length=60)
    provider: str | None = None
    enabled: bool | None = None
    idp_entity_id: str | None = None
    sso_url: str | None = None
    sso_binding: str | None = None
    slo_url: str | None = None
    slo_binding: str | None = None
    certs: list[str] | None = None
    metadata_url: str | None = None
    sp_entity_id: str | None = None
    name_id_format: str | None = None
    sign_requests: bool | None = None
    idp_initiated: bool | None = None
    allow_unsigned: bool | None = None
    email_attr: str | None = None
    name_attr: str | None = None
    groups_attr: str | None = None
    default_role: str | None = None
    role_mapping: dict[str, str] | None = Field(None, max_length=200)
    group_mapping: dict[str, str] | None = Field(None, max_length=200)
    allowed_domains: list[str] | None = None
    auto_create: bool | None = None
    link_existing: bool | None = None


def _saml_bad_request(e: saml.SsoError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


@router.get("/saml/connections", **paged("items"))
def saml_list(request: Request, p: dict[str, Any] = Depends(admin)):
    return saml_config.listing(_api_base(request))


@router.post("/saml/connections", status_code=201)
def saml_create(body: SamlBody, request: Request, p: dict[str, Any] = Depends(account_admin)):
    values = body.model_dump(exclude_none=True)
    if not values.get("name"):
        raise HTTPException(status_code=400, detail="A name is required, it is shown on the sign-in button")
    try:
        data = saml_config.normalize(values, None)
        _guard_sso_mapping(p, data, saml.DEFAULTS)
        conn = saml_store.create_connection(data["name"], data)
    except saml.SsoError as e:
        raise _saml_bad_request(e) from e
    audit(p, "auth.saml.create", "saml_connection", conn["id"], conn["name"],
          {"provider": conn["provider"], "enabled": conn["enabled"], "idp_entity_id": conn["idp_entity_id"], "certs": len(conn["certs"])})
    return saml_config.view(conn, _api_base(request))


@router.put("/saml/connections/{cid}")
def saml_update(cid: str, body: SamlBody, request: Request, p: dict[str, Any] = Depends(account_admin)):
    before = saml_store.get_connection(cid)
    if before is None:
        raise HTTPException(status_code=404, detail="Unknown SAML connection")
    try:
        data = saml_config.normalize(body.model_dump(exclude_none=True), before)
        _guard_sso_mapping(p, data, before)
    except saml.SsoError as e:
        raise _saml_bad_request(e) from e
    saml_store.save_connection(cid, data)
    changed = saml_config.changed_fields(before, data)
    audit(p, "auth.saml.update", "saml_connection", cid, data["name"], {"changed": changed, "enabled": data["enabled"], "allow_unsigned": data["allow_unsigned"]})
    return saml_config.view(saml_store.get_connection(cid) or data, _api_base(request))


@router.delete("/saml/connections/{cid}")
def saml_delete(cid: str, p: dict[str, Any] = Depends(account_admin)):
    conn = saml_store.get_connection(cid)
    if conn is None:
        raise HTTPException(status_code=404, detail="Unknown SAML connection")
    for sid in saml_store.session_ids(cid):
        store.revoke_session(sid)
    saml_store.delete_connection(cid)
    audit(p, "auth.saml.delete", "saml_connection", cid, conn["name"])
    return {"ok": True}


class MetadataSource(BaseModel):
    xml: str | None = Field(None, max_length=saml.MAX_METADATA_BYTES)
    url: str | None = Field(None, max_length=1000)


def _read_metadata(src: MetadataSource) -> dict[str, Any]:
    if bool(src.xml and src.xml.strip()) == bool(src.url and src.url.strip()):
        raise saml.SsoError("Paste the metadata XML or give a metadata URL, not both")
    data = saml.fetch_metadata(src.url) if src.url and src.url.strip() else (src.xml or "").encode()
    return {**saml.parse_idp_metadata(data), "metadata_url": (src.url or "").strip()}


@router.post("/saml/metadata/import")
def saml_import_metadata(body: MetadataSource, p: dict[str, Any] = Depends(admin)):
    """Admin: read identity provider metadata from pasted XML or a URL (fetched with an SSRF guard) and return the connection fields it contains."""
    try:
        fields = _read_metadata(body)
    except saml.SsoError as e:
        raise _saml_bad_request(e) from e
    return {**fields, "certs": [saml.cert_info(c) for c in fields["certs"]]}


@router.post("/saml/connections/{cid}/refresh")
def saml_refresh(cid: str, request: Request, p: dict[str, Any] = Depends(account_admin)):
    """Admin: download the connection's metadata URL again and update its endpoints and signing certificates (certificate rollover)."""
    conn = saml_store.get_connection(cid)
    if conn is None:
        raise HTTPException(status_code=404, detail="Unknown SAML connection")
    if not conn["metadata_url"]:
        raise HTTPException(status_code=400, detail="This connection has no metadata URL")
    try:
        fields = _read_metadata(MetadataSource(url=conn["metadata_url"]))
        data = saml_config.normalize(fields, conn)
    except saml.SsoError as e:
        raise _saml_bad_request(e) from e
    saml_store.save_connection(cid, data)
    audit(p, "auth.saml.refresh", "saml_connection", cid, data["name"], {"changed": saml_config.changed_fields(conn, data)})
    return saml_config.view(saml_store.get_connection(cid) or data, _api_base(request))


@router.post("/saml/sp/rotate")
def saml_rotate(request: Request, p: dict[str, Any] = Depends(account_admin)):
    """Admin: replace the service provider signing key pair. Every identity provider that has the old certificate must be given the new metadata."""
    creds = saml.rotate_sp_credentials()
    audit(p, "auth.saml.rotate", "settings", details={"fingerprint": saml.cert_info(creds["cert"])["fingerprint"]})
    return saml_config.listing(_api_base(request))
