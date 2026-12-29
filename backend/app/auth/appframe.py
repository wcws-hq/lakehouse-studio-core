# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Keeps pages served by this API origin (hosted apps) from riding the visitor's session cookie.

Hosted apps are served by `/api/apps/<id>/proxy/...`, so their pages run in the API's own origin and their scripts could call
`/api/...` with the visitor's cookie (an Editor's app, opened by an admin, could create tokens). Origin isolation is not an option
without a second origin: an opaque-origin sandbox (`CSP: sandbox` without allow-same-origin) breaks Streamlit (it needs localStorage) and
withholds the SameSite=Lax session cookie from the app's own scripts and sub-requests. What works with the shipped layout, where the web
app and the API are different origins, is that the browser labels every request:

    Sec-Fetch-Site: same-origin    the request was made by a page served from the API origin: a hosted app (or the API's own docs page)
    Sec-Fetch-Dest                 what the request is for. fetch()/XHR is `empty`; frames, popups and workers cannot be read cross-origin
                                   but can be read same-origin, so they are refused as well. Images, styles, fonts and scripts are not readable
                                   by the page and stay allowed.

These headers are set by the browser and cannot be forged by page scripts. A cookie-authenticated request with that label is refused
unless it is for an app proxy path (an app talking to itself or to another app the visitor may use). Bearer tokens are not affected: they
are not carried by the browser on its own. Not covered: browsers that send no Sec-Fetch headers (the check passes), and deployments that
serve the web app and the API from one origin (the origin is then in LAKEHOUSE_ORIGINS and the label no longer says who made the request);
see backend/SECURITY.md.
"""
import re

from app.auth import config

# Behind the control-plane proxy the same route is also reachable as /__env/<slug>/api/apps/...
_APP_PROXY = re.compile(r"^(?:/__env/[^/]+)?/api/apps/[^/]+/proxy(?:/|$)")
_READABLE_DESTINATIONS = {"empty", "document", "iframe", "frame", "embed", "object", "worker", "sharedworker", "websocket"}


def refusal(headers: dict[str, str], scheme: str, path: str) -> str | None:
    """The reason a cookie-authenticated request must be refused, else None. `headers` has lower-case names; `scheme` is http or https."""
    if headers.get("sec-fetch-site") != "same-origin":
        return None
    if headers.get("sec-fetch-dest", "empty") not in _READABLE_DESTINATIONS or _APP_PROXY.match(path):
        return None
    own = f"{scheme.replace('ws', 'http')}://{headers.get('host', '')}"
    if own in config.allowed_origins():
        return None  # the web app itself is served from this origin, so same-origin requests are its own
    return "This request came from a page served by the API itself (a hosted app), which may not use your session. Sign in with the web app."
