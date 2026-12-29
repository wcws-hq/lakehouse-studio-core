# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Keeps words typed into the AI history searches, invitation links, activation links and sign-in codes out of the access log.

uvicorn writes the request target of every call to its access log, query string included. The words a person types into the Vyx chat search or the query
history search are part of what they asked the AI, which is sealed at rest, so their values are replaced before the line is written. The same goes for the
secret in an invitation link (`/api/auth/invites/<token>`, a single-use credential that creates an account), for the secret in a Delta Sharing activation
link (`/api/sharing/delta/activation/<secret>`, a single-use download of a recipient's credential) and for the authorization code and state of
the OpenID Connect callback. Nothing else in the target changes. This module imports nothing heavy: the control plane (launcher) and every environment
instance install it.
"""
import logging
import re

ACCESS_LOGGER = "uvicorn.access"
REDACTED = "redacted"
# path -> the query parameters that hold a search typed by the person
SEARCH_PARAMETERS: dict[str, tuple[str, ...]] = {"/api/vyx/editor/chats": ("q",), "/api/history": ("search",), "/api/auth/oidc/callback": ("code", "state")}
INVITE_PREFIX = "/api/auth/invites/"
ACTIVATION_SEGMENT = "/api/sharing/delta/activation/"  # the secret of a Delta Sharing activation link, a single-use credential file download
TARGET_ARGUMENT = 2  # uvicorn's access record arguments: client address, method, request target, http version, status code


def redact_target(target: str) -> str:
    """`target` (path and query as written to the log) with the value of every search parameter of its route, the token of an invitation link and the secret of a
    Delta Sharing activation link (behind the proxy the path carries an `/__env/<slug>` prefix) replaced."""
    path, separator, query = target.partition("?")
    if path.startswith(INVITE_PREFIX):
        token, slash, rest = path[len(INVITE_PREFIX):].partition("/")
        path = f"{INVITE_PREFIX}{REDACTED if token else ''}{slash}{rest}"
        target = path + separator + query
    head, found, tail = path.partition(ACTIVATION_SEGMENT)
    if found:
        secret, slash, rest = tail.partition("/")
        path = f"{head}{ACTIVATION_SEGMENT}{REDACTED if secret else ''}{slash}{rest}"
        target = path + separator + query
    names = SEARCH_PARAMETERS.get(path.rstrip("/"))
    if not separator or not names:
        return target
    pattern = re.compile(r"(?:^|(?<=&))(" + "|".join(re.escape(n) for n in names) + r")=[^&#]*")
    return path + "?" + pattern.sub(lambda m: f"{m.group(1)}={REDACTED}", query)


class SearchTermFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) > TARGET_ARGUMENT and isinstance(args[TARGET_ARGUMENT], str):
            record.args = (*args[:TARGET_ARGUMENT], redact_target(args[TARGET_ARGUMENT]), *args[TARGET_ARGUMENT + 1:])
        return True


def install() -> None:
    """Idempotent: adds the filter to uvicorn's access logger once."""
    logger = logging.getLogger(ACCESS_LOGGER)
    if not any(isinstance(f, SearchTermFilter) for f in logger.filters):
        logger.addFilter(SearchTermFilter())
