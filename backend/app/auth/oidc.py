# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""OpenID Connect login with Authlib's OAuth2 client and joserfc for ID token validation.

Works with any compliant provider (Keycloak, Google, Microsoft Entra, Okta, Auth0): configure the issuer URL, client id and
secret in Settings > Authentication. Uses the authorization code flow with PKCE, state and nonce.
"""
import json
import re
import secrets
import time
from typing import Any
from urllib.parse import urlparse

import httpx
from authlib.integrations.httpx_client import OAuth2Client
from itsdangerous import BadSignature, URLSafeTimedSerializer
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet
from joserfc.jwt import JWTClaimsRegistry

from app import netsafe
from app.auth import config, invites, rbac_admin, store
from app.auth import permissions as perms
from app.stores import settings as settings_store

def _get_json(url: str, headers: dict[str, str] | None = None) -> Any:
    """GET a provider document. Loopback and private hosts stay allowed (a Keycloak on localhost is the usual development setup), but
    link-local and cloud metadata addresses are refused, on every redirect hop too, and the connection goes to the address that passed."""
    r = netsafe.fetch(url, headers=headers, timeout=10, max_redirects=3, allow_private=True)
    if r.status != 200:
        raise ValueError(f"HTTP {r.status}")
    return json.loads(r.body)


ID_TOKEN_ALGS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"]  # never HS*: the secret is not a signing key
STATE_COOKIE = "lh_oidc"
STATE_MAX_AGE = 600
_discovery: dict[str, tuple[float, dict[str, Any]]] = {}
_DISCOVERY_TTL = 600


class SsoError(Exception):
    """A login or configuration problem whose message is safe to show the user."""


_UNSAFE_NEXT = re.compile(r"[\\\x00-\x1f\x7f]")


def safe_next(path: str | None) -> str:
    """The return path after single sign-on (OIDC `next`, SAML RelayState): a path on this site only, never another origin. One slash to start, no `//`, no backslash and no
    control character (the same rule as `safeNext` in the web app, which checks it again)."""
    return path if path and path.startswith("/") and not path.startswith("//") and not _UNSAFE_NEXT.search(path) else "/"


def state_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.secret(), salt="lakehouse-oidc-state")


def validate_issuer(issuer: str) -> str:
    u = urlparse(issuer.strip())
    if u.scheme not in ("http", "https") or not u.netloc or u.query or u.fragment:
        raise SsoError("Issuer must be an http(s) URL such as https://keycloak.example.com/realms/main")
    if u.scheme == "http" and u.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise SsoError("Issuer must use https (plain http is only accepted for localhost): tokens and keys would travel unprotected")
    return issuer.strip().rstrip("/")


def discover(issuer: str, force: bool = False) -> dict[str, Any]:
    issuer = validate_issuer(issuer)
    cached = _discovery.get(issuer)
    if cached and not force and time.monotonic() - cached[0] < _DISCOVERY_TTL:
        return cached[1]
    url = f"{issuer}/.well-known/openid-configuration"
    try:
        doc = _get_json(url)
    except (httpx.HTTPError, netsafe.UnsafeTarget, ValueError) as e:
        raise SsoError(f"Could not read the discovery document at {url}: {e}") from None
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri", "issuer"):
        if not doc.get(key):
            raise SsoError(f"The discovery document at {url} has no {key}")
    if doc["issuer"].rstrip("/") != issuer:
        raise SsoError(f"The provider reports issuer {doc['issuer']}, which does not match the configured {issuer}")
    _discovery[issuer] = (time.monotonic(), doc)
    return doc


def _configured() -> dict[str, Any]:
    cfg = store.get_sso()
    if not (cfg["enabled"] and cfg["issuer"] and cfg["client_id"] and cfg["client_secret"]):
        raise SsoError("Single sign-on is not configured")
    return cfg


def _client(cfg: dict[str, Any], redirect_uri: str) -> OAuth2Client:
    return OAuth2Client(cfg["client_id"], cfg["client_secret"], scope=cfg["scopes"], redirect_uri=redirect_uri,
                        code_challenge_method="S256", token_endpoint_auth_method="client_secret_post", timeout=15)


def start(redirect_uri: str, next_path: str, link_principal: str | None = None) -> tuple[str, str]:
    """Returns (provider authorization URL, signed state cookie value)."""
    cfg = _configured()
    doc = discover(cfg["issuer"])
    verifier, nonce = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    url, state = _client(cfg, redirect_uri).create_authorization_url(
        doc["authorization_endpoint"], nonce=nonce, code_verifier=verifier)
    return url, state_serializer().dumps({"state": state, "nonce": nonce, "verifier": verifier, "next": next_path, "link": link_principal})


def complete(redirect_uri: str, query_state: str, code: str, cookie_value: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate the callback and return (verified ID token claims, the saved sign-in state: `next` path and `link` principal id or None)."""
    cfg = _configured()
    try:
        saved = state_serializer().loads(cookie_value or "", max_age=STATE_MAX_AGE)
    except BadSignature:
        raise SsoError("The sign-in attempt expired or did not start here. Try again.") from None
    if not secrets.compare_digest(saved["state"], query_state):
        raise SsoError("Sign-in state mismatch. Try again.")
    doc = discover(cfg["issuer"])
    try:
        token = _client(cfg, redirect_uri).fetch_token(doc["token_endpoint"], code=code, code_verifier=saved["verifier"],
                                                       grant_type="authorization_code")
    except Exception as e:  # noqa: BLE001 - authlib raises OAuthError and httpx errors
        raise SsoError(f"The provider rejected the sign-in: {e}") from None
    id_token = token.get("id_token")
    if not id_token:
        raise SsoError("The provider returned no ID token. Make sure the openid scope is allowed.")
    try:
        jwks = _get_json(doc["jwks_uri"])
        decoded = jwt.decode(id_token, KeySet.import_key_set(jwks), algorithms=ID_TOKEN_ALGS)
        JWTClaimsRegistry(leeway=60, iss={"essential": True, "value": doc["issuer"]}, aud={"essential": True, "value": cfg["client_id"]},
                          exp={"essential": True}, sub={"essential": True}, nonce={"essential": True, "value": saved["nonce"]}).validate(decoded.claims)
    except (JoseError, httpx.HTTPError, netsafe.UnsafeTarget, ValueError) as e:
        raise SsoError(f"The ID token could not be verified: {e}") from None
    claims: dict[str, Any] = dict(decoded.claims)
    if not claims.get("email") and doc.get("userinfo_endpoint") and token.get("access_token"):
        try:
            info = _get_json(doc["userinfo_endpoint"], {"Authorization": f"Bearer {token['access_token']}"})
            if info.get("sub") == claims["sub"]:
                claims = {**info, **claims}
        except (httpx.HTTPError, netsafe.UnsafeTarget, ValueError):
            pass
    return claims, saved


def pending_link(cookie_value: str | None) -> bool:
    """True when the sign-in attempt in this state cookie was started to link an account rather than to sign in."""
    try:
        return bool(state_serializer().loads(cookie_value or "", max_age=STATE_MAX_AGE).get("link"))
    except BadSignature:
        return False


# ---------------------------------------------------------------- mapping to users, groups and roles

def _as_list(v: Any) -> list[str]:
    if isinstance(v, str):
        return [x for x in v.replace(",", " ").split() if x]
    return [str(x) for x in v] if isinstance(v, (list, tuple)) else []


def sign_in_principal(claims: dict[str, Any]) -> dict[str, Any]:
    """Find or create the Lakehouse user for verified claims, sync roles and groups, and return it."""
    cfg = store.get_sso()
    return provision(cfg, claims["iss"].rstrip("/"), str(claims["sub"]),
                     str(claims.get("email") or claims.get("preferred_username") or "").strip().lower(), str(claims.get("name") or ""),
                     bool(claims.get("email")) and claims.get("email_verified") is True,  # a verified flag vouches for the email claim, never for a username that stands in for it
                     {g.lower() for g in _as_list(claims.get(cfg["groups_claim"]))})


def provision(cfg: dict[str, Any], issuer: str, subject: str, email: str, name: str, email_trusted: bool, idp_groups: set[str]) -> dict[str, Any]:
    """Shared by OIDC and SAML sign-in: find or create the user for a verified provider identity and sync its roles and groups.
    `cfg` supplies allowed_domains, auto_create, default_role, role_mapping and group_mapping; `email_trusted` says whether the provider's
    email may be used to attach the identity to an existing account or to claim an invitation; `idp_groups` are lower-cased provider group names.
    The allowed domains apply at every sign-in, not only the first: narrowing the list takes effect for people who signed in before."""
    domains = [d.lower().lstrip("@") for d in cfg["allowed_domains"]]
    domain = email.rsplit("@", 1)[1] if "@" in email else ""
    if domains and domain and domain not in domains:
        raise SsoError(f"Accounts at {domain} are not allowed to sign in")
    pid = store.find_identity(issuer, subject)
    if pid is None:
        if "@" not in email:
            raise SsoError("The provider did not return an email address for this account")
        if domains and domain not in domains:
            raise SsoError(f"Accounts at {domain} are not allowed to sign in")
        existing = next((p for p in settings_store.list_principals("user") if p["username"].lower() == email), None)
        if existing:
            if not email_trusted:
                raise SsoError("An account with this email exists, but the provider has not verified the address, so it cannot be linked")
            pid = existing["id"]
        elif cfg["auto_create"] or (email_trusted and invites.has_pending(email)):
            pid = _create_user(email, name)
        else:
            raise SsoError("No account exists for this email and automatic account creation is off. Ask an admin to add you.")
        store.link_identity(issuer, subject, pid, email or None)
    principal = settings_store.get_principal(pid)
    if not principal["active"]:
        raise SsoError("This account is disabled")
    if email and email_trusted:
        invites.apply_pending(email, principal)  # an invitation sent to this address grants its roles, groups and workspaces, but only to someone the provider vouches for
        principal = settings_store.get_principal(pid)
    sync_mappings(principal, cfg, idp_groups)
    return settings_store.get_principal(pid)


def _create_user(email: str, name: str) -> str:
    """A new account for a provider identity. The seeded placeholder address is never an identity, and a name with control or direction characters is cleaned
    instead of failing the sign-in (a rejected address or name is a sign-in message, not a server error)."""
    try:
        if settings_store.is_placeholder(email):
            raise settings_store.Invalid("this address is reserved")
        shown = "".join(ch for ch in name if not settings_store.unseen(ch)).strip() or email.split("@")[0]
        return settings_store.create_principal("user", email, shown[:settings_store.TEXT_MAX], [], [])["id"]
    except settings_store.StoreError as e:
        raise SsoError(f"This account cannot be created: {e}") from None


_DOMAIN = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
MAX_ALLOWED_DOMAINS = 50


def clean_domains(values: list[str]) -> list[str]:
    """The allowed email domains of a connection: trimmed, lower case, without a leading @, each a real domain name, at most 50, no repeats."""
    out: list[str] = []
    for raw in values:
        domain = raw.strip().lower().lstrip("@")
        if not domain:
            continue
        if not _DOMAIN.match(domain):
            raise SsoError(f"'{raw.strip()[:60]}' is not a domain name such as example.com")
        if domain not in out:
            out.append(domain)
    if len(out) > MAX_ALLOWED_DOMAINS:
        raise SsoError(f"At most {MAX_ALLOWED_DOMAINS} allowed domains")
    return out


def check_default_role(name: str) -> None:
    """The role every new person gets from a connection is never an administrative one: it would make everyone the provider lets in an administrator."""
    role = next((r for r in settings_store.list_roles() if r["name"] == name), None)
    if role is not None and (role["name"] == perms.OWNER_ROLE or set(role["permissions"]) & (perms.GRANTS_ADMIN | perms.ACCOUNT_PERMISSIONS)):
        raise SsoError(f"{name} is administrative, so it cannot be the default role of a sign-in connection. Choose a role without administration or account permissions "
                       "and map administrators through a provider group instead")


# Providers that sign in anyone with an account of theirs: the issuer alone does not bound who can reach the workspace.
PUBLIC_ISSUER_HOSTS = frozenset({"accounts.google.com", "appleid.apple.com", "gitlab.com", "github.com"})
PUBLIC_ENTRA_TENANTS = frozenset({"common", "consumers", "organizations"})


def check_open_signup(issuer: str, allowed_domains: list[str], auto_create: bool, enabled: bool) -> None:
    """An enabled connection to a provider that accepts anyone (Google, Apple, GitLab.com, Microsoft's common endpoints) that creates users on first sign-in and lists no
    allowed email domain would let every account of that provider into the workspace as the default role. Databricks bounds this with the identity provider's own tenant."""
    if not (enabled and auto_create) or allowed_domains:
        return
    parsed = urlparse(issuer)
    host = (parsed.hostname or "").lower()
    parts = [s for s in parsed.path.split("/") if s]
    public = host in PUBLIC_ISSUER_HOSTS or (host == "login.microsoftonline.com" and bool(parts) and parts[0].lower() in PUBLIC_ENTRA_TENANTS)
    if public:
        raise SsoError(f"{host} signs in anyone with an account there. List the allowed email domains of your organisation, or turn off creating users on first sign-in, "
                       "before enabling this connection")


def link_account(principal_id: str, claims: dict[str, Any]) -> None:
    """Attach the verified provider account to an already signed-in user (the profile page's linked accounts)."""
    issuer, subject = claims["iss"].rstrip("/"), str(claims["sub"])
    owner = store.find_identity(issuer, subject)
    if owner is not None and owner != principal_id:
        raise SsoError("This provider account is already linked to another user")
    email = str(claims.get("email") or claims.get("preferred_username") or "").strip().lower()
    store.link_identity(issuer, subject, principal_id, email or None)


def sync_mappings(principal: dict[str, Any], cfg: dict[str, Any], idp_groups: set[str]) -> None:
    """Roles and groups named in the SSO mappings follow the provider; everything else is left to administrators. What the provider manages is stored with
    `source='sso'` (shown as managed, never removed by hand), what an administrator set stays manual, and the last administrator is never demoted."""
    by_name = {r["name"]: r["id"] for r in settings_store.list_roles()}
    role_map = {k.lower(): v for k, v in cfg["role_mapping"].items()}
    managed_roles = {by_name[n] for n in [*role_map.values(), cfg["default_role"]] if n in by_name}
    wanted = {by_name[role_map[g]] for g in idp_groups if g in role_map and role_map[g] in by_name}
    held = {r["id"] for r in principal["roles"]}
    if not wanted and not (held - managed_roles) and cfg["default_role"] in by_name:
        wanted = {by_name[cfg["default_role"]]}
    by_group = {g["name"]: g["id"] for g in settings_store.list_groups()}
    group_map = {k.lower(): v for k, v in cfg["group_mapping"].items()}
    managed_groups = {by_group[n] for n in group_map.values() if n in by_group}
    want_groups = {by_group[group_map[g]] for g in idp_groups if g in group_map and group_map[g] in by_group}
    rbac_admin.sync_claims(principal["id"], sorted(wanted), sorted(want_groups), managed_roles, managed_groups)
