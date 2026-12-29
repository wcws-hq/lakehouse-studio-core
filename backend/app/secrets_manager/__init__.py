# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Secrets manager: sealed, versioned secrets that runs reference as `{{secrets/<scope>/<key>}}` (see docs/secrets.md).

The store is `app.stores.secrets`, the HTTP API `app.routers.secrets`. Consumers (jobs, notebooks, apps, dbt, MCP servers, Git credentials,
cloud connections) import from here:

    resolve(obj, principal, context, redactor)   replace references in a string, dict or list; audited; raises ResolutionError
    resolve_for_owner(obj, owner, context)       the same for a stored connection, acting as the person who owns it (cached for a minute)
    check_usable(obj, principal)                 at save time: may this person use the secrets `obj` references? reads nothing, audits nothing
    contains(obj) / references(obj)              does a config hold a reference, and which
    use(scope, key, principal, context)          one value, for the kernel helper `secrets.get`
    Redactor                                     masks the values resolved in a run in its logs and output
"""
from app.secrets_manager.redaction import MASK, Redactor
from app.secrets_manager.resolver import REF, ResolutionError, check_usable, contains, parse, references, resolve, resolve_for_owner, use

__all__ = ["MASK", "REF", "Redactor", "ResolutionError", "check_usable", "contains", "parse", "references", "resolve", "resolve_for_owner", "use"]
