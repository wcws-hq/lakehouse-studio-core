# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Auth mode, signing secret and origins. State lives in backend/data/ (mode 600 files), never in the frontend bundle."""
import logging
import os
import secrets
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from app.paths import data_root

DATA_DIR = Path(os.environ.get("LAKEHOUSE_AUTH_DIR") or data_root())  # the launcher points every environment at the shared control directory
SECRET_PATH = DATA_DIR / "auth_secret"

# Rollout switch: the default stays "disabled" until Main flips it (see backend/app/auth/README.md "Turning authentication on by default").
# Exporting LAKEHOUSE_AUTH=enabled turns enforcement on for one process tree without touching this file.
DEFAULT_MODE = "disabled"

SESSION_COOKIE = "lh_session"

log = logging.getLogger("uvicorn.error")


def mode() -> str:
    """'enabled' (the default) or 'disabled'. LAKEHOUSE_AUTH=disabled is the only local-dev escape hatch."""
    value = os.environ.get("LAKEHOUSE_AUTH", DEFAULT_MODE).strip().lower()
    if value not in ("enabled", "disabled"):
        raise RuntimeError(f"LAKEHOUSE_AUTH must be 'enabled' or 'disabled', got {value!r}")
    return value


def enabled() -> bool:
    return mode() == "enabled"


def public_site_enabled() -> bool:
    """Whether this server shows the public marketing site (the Forewarden landing page and its request-access form). LAKEHOUSE_PUBLIC_SITE=off (any case, padded
    or not) turns it off; anything else, including unset, leaves it on. Read at call time, like the web server reads it (frontend/src/proxy.ts)."""
    return os.environ.get("LAKEHOUSE_PUBLIC_SITE", "").strip().lower() != "off"


def allowed_origins() -> list[str]:
    """Browser origins allowed to call the API with cookies (CORS and the CSRF Origin check). Only exact http(s) origins count:
    "*" and "null" would let any page read credentialed responses, so they are ignored."""
    raw = os.environ.get("LAKEHOUSE_ORIGINS", "http://localhost:3000")
    origins = [o.strip().rstrip("/") for o in raw.split(",")]
    return [o for o in origins if o.startswith(("http://", "https://")) and "*" not in o] or ["http://localhost:3000"]


def frontend_url() -> str:
    return (os.environ.get("LAKEHOUSE_PUBLIC_URL") or allowed_origins()[0]).rstrip("/")


def api_public_url(request_base_url: str) -> str:
    """The API's own address for links handed to outsiders (OIDC redirect URI, webhook URLs): LAKEHOUSE_API_PUBLIC_URL, else the one the request used."""
    return (os.environ.get("LAKEHOUSE_API_PUBLIC_URL") or request_base_url).rstrip("/")


def cookie_secure(request_scheme: str) -> bool:
    """Secure flag for cookies: on over https, with LAKEHOUSE_COOKIE_SECURE=1, and whenever the web app's public URL is https (a TLS-terminating
    reverse proxy makes the API see plain http, but the browser must still never send the cookie over http)."""
    return request_scheme == "https" or os.environ.get("LAKEHOUSE_COOKIE_SECURE") == "1" or frontend_url().startswith("https://")


def allowed_hosts() -> set[str]:
    """Host names the API answers to, with sign-in on and off: loopback, the host names of the allowed origins and public URLs, and
    LAKEHOUSE_ALLOWED_HOSTS (comma separated). Any other Host header is refused with 400 (middleware.HostGuardMiddleware), and only a request
    with one of these names can match the API's own origin in the CSRF check. A page on another site that rebinds its DNS name to this machine
    sends its own Host name and is refused, and so is a client that forges a Host to match its own Origin."""
    urls = [*allowed_origins(), os.environ.get("LAKEHOUSE_PUBLIC_URL", ""), os.environ.get("LAKEHOUSE_API_PUBLIC_URL", "")]
    hosts = {"localhost", "127.0.0.1", "::1"} | {h.strip().lower() for h in os.environ.get("LAKEHOUSE_ALLOWED_HOSTS", "").split(",") if h.strip()}
    return hosts | {urlparse(u).hostname for u in urls if u and urlparse(u).hostname}


def announce_hosts() -> None:
    """Log once per start which Host names the platform answers to, so a 400 "host name is not set up" after a move to a new address is easy to explain."""
    names = ", ".join(sorted(allowed_hosts()))
    log.info("Host names this platform answers to: %s. Any other Host header gets 400; add a name with LAKEHOUSE_ALLOWED_HOSTS, or set LAKEHOUSE_ORIGINS or "
             "LAKEHOUSE_PUBLIC_URL to the address people sign in at.", names)


def _read_when_written(path: Path) -> str:
    """The text of a key file; a process that lost the creation race may see the file before its owner has written it."""
    for _ in range(50):
        text = path.read_text().strip()
        if text:
            break
        time.sleep(0.1)
    return text


@lru_cache(maxsize=1)
def secret() -> str:
    """Signing key for cookies and kernel credentials. Generated once, kept in a 0600 file."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not SECRET_PATH.exists():
        try:
            fd = os.open(SECRET_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:  # another process of this environment created the key first
            pass
        else:
            with os.fdopen(fd, "w") as f:
                f.write(secrets.token_urlsafe(48))
    return _read_when_written(SECRET_PATH)


SETUP_CODE_PATH = DATA_DIR / "setup_code"


def setup_code() -> str:
    """The code that proves the person finishing first-run setup from another machine controls the server: LAKEHOUSE_SETUP_CODE,
    else a random one kept in a 0600 file next to the signing key until setup completes."""
    fixed = os.environ.get("LAKEHOUSE_SETUP_CODE", "").strip()
    if fixed:
        return fixed
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not SETUP_CODE_PATH.exists():
        try:
            fd = os.open(SETUP_CODE_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return _read_when_written(SETUP_CODE_PATH)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(18))
    return _read_when_written(SETUP_CODE_PATH)


def forget_setup_code() -> None:
    SETUP_CODE_PATH.unlink(missing_ok=True)


def warn_if_disabled() -> None:
    if mode() == "disabled":
        bar = "!" * 78
        log.warning("\n%s\n!! AUTHENTICATION IS DISABLED (LAKEHOUSE_AUTH=disabled). Every request to the API runs as\n"
                    "!! the workspace owner with full admin rights. Use this for local development only and remove\n"
                    "!! LAKEHOUSE_AUTH=disabled before exposing the API to anyone else. The API listens on 127.0.0.1.\n%s", bar, bar)
