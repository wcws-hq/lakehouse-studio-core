# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Home realm discovery: which identity provider signs in an email address's domain, if any. The answer depends only on the domain, never on whether
the account exists, so it cannot be used to find out who has an account."""
from typing import Any

from app.auth import saml, store


def connection_for(email: str) -> dict[str, Any] | None:
    """{kind: "saml"|"oidc", id, name} for the enabled provider that lists the address's domain, else None. A SAML connection wins over OIDC."""
    email = email.strip().lower()
    if "@" not in email:
        return None
    conn = saml.connection_for_email(email)
    if conn:
        return {"kind": "saml", "id": conn["id"], "name": saml.public_name(conn)}
    sso = store.get_sso()
    domain = email.rsplit("@", 1)[1]
    if sso["enabled"] and sso["issuer"] and sso["client_id"] and domain in [d.lower().lstrip("@") for d in sso["allowed_domains"]]:
        return {"kind": "oidc", "id": "oidc", "name": sso["name"]}
    return None
