# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Validation of SAML connection settings from the admin API, and the view of a connection sent back to the admin UI."""
from typing import Any
from urllib.parse import urlsplit

from app.auth import oidc, saml, saml_store
from app.auth.oidc import SsoError
from app.stores import settings as settings_store

TEXT_LIMITS = {"name": 60, "idp_entity_id": 500, "sso_url": 1000, "slo_url": 1000, "metadata_url": 1000, "sp_entity_id": 500,
               "email_attr": 300, "name_attr": 300, "groups_attr": 300}


def _endpoint(label: str, url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise SsoError(f"{label} must be an http(s) URL")
    if parts.scheme == "http" and not saml.allow_private_hosts():
        raise SsoError(f"{label} must use https")
    return url


def normalize(body: dict[str, Any], existing: dict[str, Any] | None) -> dict[str, Any]:
    """The stored settings for an admin request: trims, validates and applies the rules a connection needs to be enabled."""
    data: dict[str, Any] = {k: body[k] for k in saml.DEFAULTS if k in body}
    data = {**saml.DEFAULTS, **{k: v for k, v in (existing or {}).items() if k in saml.DEFAULTS}, **data}
    for key, limit in TEXT_LIMITS.items():
        data[key] = str(data[key]).strip()
        if len(data[key]) > limit:
            raise SsoError(f"{key.replace('_', ' ').capitalize()} is too long")
    if not data["name"]:
        raise SsoError("A name is required, it is shown on the sign-in button")
    if data["provider"] not in saml.PROVIDERS:
        raise SsoError(f"Unknown provider type {data['provider']}")
    if data["name_id_format"] not in saml.NAMEID_FORMATS:
        raise SsoError("Unknown NameID format")
    for key in ("sso_binding", "slo_binding"):
        if data[key] not in saml.BINDINGS:
            raise SsoError("Binding must be redirect or post")
    data["sso_url"], data["slo_url"] = _endpoint("The single sign-on URL", data["sso_url"]), _endpoint("The single logout URL", data["slo_url"])
    data["metadata_url"] = data["metadata_url"] and _endpoint("The metadata URL", data["metadata_url"])
    if any(c.isspace() for c in data["sp_entity_id"]):
        raise SsoError("The service provider entity ID cannot contain spaces")
    data["certs"] = list(dict.fromkeys(saml.normalize_cert(c) for c in data["certs"] if str(c).strip()))
    data["allowed_domains"] = oidc.clean_domains(data["allowed_domains"])
    if existing is None or existing.get("default_role") != data["default_role"]:  # a stored administrative default stays editable (it can be turned off), a new one is refused
        oidc.check_default_role(data["default_role"])
    role_names = {r["name"] for r in settings_store.list_roles()}
    group_names = {g["name"] for g in settings_store.list_groups()}
    for label, names in (("default role", [data["default_role"]]), ("role mapping", data["role_mapping"].values())):
        unknown = [n for n in names if n not in role_names]
        if unknown:
            raise SsoError(f"Unknown role in {label}: {unknown[0]}")
    unknown_groups = [n for n in data["group_mapping"].values() if n not in group_names]
    if unknown_groups:
        raise SsoError(f"Unknown group in group mapping: {unknown_groups[0]}. Create it under Settings > Groups first.")
    data["role_mapping"] = {k.strip(): v for k, v in data["role_mapping"].items() if k.strip()}
    data["group_mapping"] = {k.strip(): v for k, v in data["group_mapping"].items() if k.strip()}
    if data["enabled"]:
        missing = [label for label, ok in (("the IdP entity ID", data["idp_entity_id"]), ("the single sign-on URL", data["sso_url"]),
                                           ("at least one signing certificate", data["certs"])) if not ok]
        if missing:
            raise SsoError(f"To enable this connection add {', '.join(missing)}")
        if not saml.xmlsec_binary():
            raise SsoError("The xmlsec1 program is not installed on the server, so SAML signatures cannot be verified (macOS: brew install xmlsec1)")
        for other in saml_store.list_connections():
            clash = next((d for d in data["allowed_domains"] if other["enabled"] and other["id"] != (existing or {}).get("id") and d in other["allowed_domains"]), None)
            if clash:
                raise SsoError(f"The domain {clash} is already routed to {other['name']}. A domain can belong to one enabled connection")
    return data


def view(conn: dict[str, Any], base: str) -> dict[str, Any]:
    """The admin's picture of a connection, including the values to give the identity provider."""
    certs = [saml.cert_info(c) for c in conn["certs"]]
    return {**{k: v for k, v in conn.items() if k != "certs"}, "id": conn["id"], "certs": certs,
            "sp": {"entity_id": saml.entity_id(conn, base), "acs_url": saml.acs_url(conn, base), "slo_url": saml.slo_url(conn, base),
                   "metadata_url": saml.metadata_url(conn, base), "login_url": f"{base}/api/auth/saml/{conn['id']}/login",
                   "name_id_format": saml.NAMEID_FORMATS[conn["name_id_format"]]}}


def listing(base: str) -> dict[str, Any]:
    creds = saml.sp_credentials()
    return {"items": [view(c, base) for c in saml_store.list_connections()], "providers": list(saml.PROVIDERS),
            "xmlsec_available": saml.xmlsec_binary() is not None, "allow_private_hosts": saml.allow_private_hosts(),
            "signing_certificate": saml.cert_info(creds["cert"]),
            "roles": [r["name"] for r in settings_store.list_roles()], "groups": [g["name"] for g in settings_store.list_groups()]}


def changed_fields(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    return [k for k in saml.DEFAULTS if before.get(k) != after.get(k)]
