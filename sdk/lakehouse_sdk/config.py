# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Credential storage and settings resolution.

Profiles live in `~/.config/lakehouse/config.toml` (override the path with LAKEHOUSE_CONFIG), mode 600:

    default_profile = "default"

    [profiles.default]
    url = "http://localhost:8000"
    env = "dev"
    token = "lks_..."          # an API token, or
    client_id = "..."          # the application id of a service principal, with
    client_secret = "dose..."  # one of its OAuth secrets (exchanged at /oidc/v1/token for one-hour access tokens), or
    username = "ada"           # a browser-style session saved by `lakehouse login`
    session_cookie = "lh_session"
    session = "..."
    refresh_token = "lkr_..."  # the browser sign-in of `lakehouse login --browser`: a person's refresh token (it changes with every refresh, so the file is rewritten as you work)

Settings resolve in this order: explicit arguments (CLI flags), environment variables (LAKEHOUSE_URL, LAKEHOUSE_ENV, LAKEHOUSE_TOKEN, LAKEHOUSE_CLIENT_ID,
LAKEHOUSE_CLIENT_SECRET, LAKEHOUSE_PROFILE), the profile, then the defaults. The credential comes from the highest of those that has one; where a source has an API token
and client credentials, the token is used. Credentials saved in a profile are only sent to the URL they were saved for; if you point the same profile at another URL they
are not used.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, fields
from pathlib import Path
from urllib.parse import urlsplit

from .errors import LakehouseError

DEFAULT_URL = "http://localhost:8000"
DEFAULT_PROFILE = "default"
_PROFILE_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class ConfigError(LakehouseError):
    """The config file or a setting is unusable."""


@dataclass
class Profile:
    name: str
    url: str | None = None
    env: str | None = None
    token: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    username: str | None = None
    session_cookie: str | None = None
    session: str | None = None
    refresh_token: str | None = None

    def clear_credentials(self) -> None:
        self.token = self.client_id = self.client_secret = self.username = self.session_cookie = self.session = self.refresh_token = None


@dataclass
class ConfigFile:
    default_profile: str = DEFAULT_PROFILE
    profiles: dict[str, Profile] = field(default_factory=dict)


@dataclass
class Settings:
    """What a `Client` is built from, after every source has been applied. At most one of `token` and `client_id` is set."""
    profile: str
    url: str
    env: str | None
    token: str | None
    client_id: str | None
    client_secret: str | None
    session_cookie: str | None
    session: str | None
    refresh_token: str | None = None


def config_path() -> Path:
    override = os.environ.get("LAKEHOUSE_CONFIG")
    return Path(override).expanduser() if override else Path.home() / ".config" / "lakehouse" / "config.toml"


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ConfigError(f"'{url}' is not a valid URL: use the form http://host:port or https://host")
    return url


def check_profile_name(name: str) -> str:
    if not _PROFILE_NAME.fullmatch(name):
        raise ConfigError("profile names use letters, digits, '-' and '_' (at most 64 characters)")
    return name


def load() -> ConfigFile:
    path = config_path()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ConfigFile()
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    known = {f.name for f in fields(Profile)} - {"name"}
    profiles: dict[str, Profile] = {}
    for name, values in (raw.get("profiles") or {}).items():
        if isinstance(values, dict):
            profiles[name] = Profile(name=name, **{k: v for k, v in values.items() if k in known and isinstance(v, str)})
    default = raw.get("default_profile")
    return ConfigFile(default if isinstance(default, str) and default else DEFAULT_PROFILE, profiles)


def _quote(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)  # a JSON string is a valid TOML basic string


def _render(cfg: ConfigFile) -> str:
    out = [f"default_profile = {_quote(cfg.default_profile)}", ""]
    for name, profile in cfg.profiles.items():
        out.append(f"[profiles.{check_profile_name(name)}]")
        out.extend(f"{f.name} = {_quote(v)}" for f in fields(Profile) if f.name != "name" and (v := getattr(profile, f.name)))
        out.append("")
    return "\n".join(out)


def save(cfg: ConfigFile) -> Path:
    """Writes the file atomically with mode 600, in a directory only the owner can enter."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(_render(cfg))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """An exclusive lock on `path` across processes (and across the file handles of one process), held for the `with` block."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


class ProfileStore:
    """Where a profile keeps the refresh token of its browser sign-in (`oauth.TokenStore`): the config file, rewritten atomically with mode 600 under a lock file next to it,
    so two processes that refresh at once never use one token twice. A profile that was removed, or pointed at another URL, takes no token."""

    def __init__(self, name: str, url: str) -> None:
        self.name, self.url = name, normalize_url(url)

    def lock(self) -> AbstractContextManager[None]:
        path = config_path()
        return _file_lock(path.with_name(path.name + ".lock"))

    def _profile(self, cfg: ConfigFile) -> Profile | None:
        p = cfg.profiles.get(self.name)
        return p if p is not None and (normalize_url(p.url) if p.url else DEFAULT_URL) == self.url else None

    def load(self) -> str | None:
        p = self._profile(load())
        return p.refresh_token if p else None

    def save(self, refresh_token: str) -> None:
        cfg = load()
        p = self._profile(cfg)
        if p is None:
            raise ConfigError(f"profile '{self.name}' was removed or changed while signed in: run `lakehouse login --browser --profile {self.name}` again")
        p.refresh_token = refresh_token
        save(cfg)


def permissions_ok() -> bool | None:
    """True when only the owner can read the file, False when others can, None when there is no file."""
    try:
        return (config_path().stat().st_mode & 0o077) == 0
    except FileNotFoundError:
        return None


def selected_profile_name(cfg: ConfigFile, profile: str | None = None) -> str:
    return check_profile_name(profile or os.environ.get("LAKEHOUSE_PROFILE") or cfg.default_profile)


def _credential_layers(token: str | None, client_id: str | None, client_secret: str | None, stored: Profile) -> tuple[str | None, str | None, str | None]:
    """(API token, client id, client secret) from the highest source that has any credential: arguments, then environment variables, then the profile. Within a source the
    token wins over client credentials. A client id without a secret (or the reverse) in the chosen source is an error, not a silent skip."""
    layers = ((token, client_id, client_secret),
              (os.environ.get("LAKEHOUSE_TOKEN"), os.environ.get("LAKEHOUSE_CLIENT_ID"), os.environ.get("LAKEHOUSE_CLIENT_SECRET")),
              (stored.token, stored.client_id, stored.client_secret))
    for t, cid, secret in ((a or None, b or None, c or None) for a, b, c in layers):
        if t:
            return t, None, None
        if bool(cid) != bool(secret):
            raise ConfigError("OAuth client credentials need both a client id and a client secret (LAKEHOUSE_CLIENT_ID and LAKEHOUSE_CLIENT_SECRET)")
        if cid:
            return None, cid, secret
    return None, None, None


def resolve(profile: str | None = None, url: str | None = None, env: str | None = None, token: str | None = None, client_id: str | None = None,
            client_secret: str | None = None) -> Settings:
    cfg = load()
    name = selected_profile_name(cfg, profile)
    saved = cfg.profiles.get(name)
    if profile and saved is None:
        known = ", ".join(sorted(cfg.profiles)) or "none yet"
        raise ConfigError(f"no profile named '{name}' (profiles: {known}). Create it with `lakehouse login --profile {name}`.")
    saved_url = normalize_url(saved.url) if saved and saved.url else DEFAULT_URL
    chosen_url = normalize_url(url or os.environ.get("LAKEHOUSE_URL") or saved_url)
    stored = saved if saved is not None and saved_url == chosen_url else Profile(name=name)  # saved credentials stay with their URL
    chosen_token, chosen_id, chosen_secret = _credential_layers(token, client_id, client_secret, stored)
    return Settings(
        profile=name,
        url=chosen_url,
        env=env or os.environ.get("LAKEHOUSE_ENV") or stored.env or None,
        token=chosen_token,
        client_id=chosen_id,
        client_secret=chosen_secret,
        session_cookie=stored.session_cookie,
        session=stored.session,
        refresh_token=stored.refresh_token if not (chosen_token or chosen_id) else None,  # a browser sign-in is only the fallback: any credential given by hand or the environment wins
    )
