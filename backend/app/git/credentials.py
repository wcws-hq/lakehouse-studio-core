# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Git credentials: HTTPS personal access tokens and SSH keys for GitHub, GitLab, Azure DevOps, Bitbucket and generic hosts.

Secrets are Fernet-encrypted at rest (`vault`), masked in every response and never written to a repository's `.git/config`,
a command line or a log. A credential is bound to a host: it is only offered to remotes on that host, so a token for github.com cannot be sent to another server by pointing a repository at it. Tokens are never sent over
plain http except to loopback. For SSH the host key is checked against a pinned `known_host` line when one is stored, otherwise the first key a host presents is remembered in
data_dir('git')/known_hosts and a changed key is refused (accept-new).

Remote URLs are untrusted input. `check_url` accepts https, http, ssh (also `user@host:path`) and, for admins, file:// and absolute paths, and refuses a host the server may not
connect to (loopback, private, link-local, cloud metadata: see `judge`). `auth_env` judges the host again before every network operation and pins the connection to the address
that passed. `base_env` leaves git no hooks, helpers, redirects, submodule work or transports beyond those.
"""
import contextlib
import ipaddress
import os
import re
import shlex
import stat
import tempfile
from typing import Any, Iterator
from urllib.parse import urlparse

from app import netsafe, secrets_manager
from app.git import vault as vault_mod
from app.paths import data_dir
from app.stores import git as store

vault = vault_mod.Vault("git")

PROVIDERS: dict[str, dict[str, Any]] = {
    "github": {"label": "GitHub", "host": "github.com", "https_user": "x-access-token", "help": "A personal access token (classic or fine-grained) with repository contents access."},
    "gitlab": {"label": "GitLab", "host": "gitlab.com", "https_user": "oauth2", "help": "A personal or project access token with read_repository and write_repository."},
    "azure_devops": {"label": "Azure DevOps", "host": "dev.azure.com", "https_user": "pat", "help": "A personal access token with Code (Read and write)."},
    "bitbucket": {"label": "Bitbucket", "host": "bitbucket.org", "https_user": "x-token-auth", "help": "A repository or workspace access token, or an app password together with your username."},
    "generic": {"label": "Generic git server", "host": "", "https_user": "", "help": "Any server that accepts a username and token over HTTPS, or an SSH key."},
}
AUTH_TYPES = ("token", "ssh")
MAX_SECRET = 20_000
LOOPBACK = {"localhost", "127.0.0.1", "::1"}

_KNOWN_HOSTS = "known_hosts"


class CredentialError(ValueError):
    pass


def meta() -> dict[str, Any]:
    return {"providers": [{"id": k, **{a: b for a, b in v.items() if a != "https_user"}} for k, v in PROVIDERS.items()], "auth_types": list(AUTH_TYPES)}


def _normalize(provider: str, auth_type: str, username: str, host: str, known_host: str) -> tuple[str, str, str, str, str]:
    if provider not in PROVIDERS:
        raise CredentialError(f"provider must be one of {', '.join(PROVIDERS)}")
    if auth_type not in AUTH_TYPES:
        raise CredentialError("auth_type must be token or ssh")
    host = host.strip().lower() or PROVIDERS[provider]["host"]
    if not host or "/" in host or " " in host:
        raise CredentialError("A host such as git.example.com is required for this provider")
    username = username.strip() or ("git" if auth_type == "ssh" else PROVIDERS[provider]["https_user"])
    if auth_type == "token" and not username:
        raise CredentialError("A username is required for this provider")
    known_host = known_host.strip()
    if known_host and auth_type != "ssh":
        raise CredentialError("A pinned host key only applies to SSH credentials")
    if known_host and len(known_host.split()) < 3:
        raise CredentialError("The host key must be a known_hosts line: 'host key-type base64-key'")
    return provider, auth_type, username, host, known_host


def _check_secret(auth_type: str, secret: str) -> str:
    if secrets_manager.REF.fullmatch(secret.strip()):  # a reference to a secret of the secrets manager, resolved when git runs
        return secret.strip()
    secret = secret.strip("\r\n ") if auth_type == "token" else secret.strip() + "\n"
    if not secret.strip():
        raise CredentialError("A token or private key is required")
    if len(secret) > MAX_SECRET:
        raise CredentialError("The secret is too long")
    if auth_type == "ssh":
        if "PRIVATE KEY" not in secret:
            raise CredentialError("Paste the private key including its BEGIN and END lines")
        if "ENCRYPTED" in secret.splitlines()[0] or "Proc-Type: 4,ENCRYPTED" in secret:
            raise CredentialError("Keys protected by a passphrase are not supported; use a dedicated key without one")
    elif "\n" in secret:
        raise CredentialError("A token is a single line")
    return secret


def _view(row: dict[str, Any]) -> dict[str, Any]:
    secret = vault.decrypt(row["secret"]).get("secret", "")
    reference = secret if secrets_manager.REF.fullmatch(secret) else None  # a reference is a pointer, not a secret: the form shows it
    return {"id": row["id"], "name": row["name"], "provider": row["provider"], "auth_type": row["auth_type"], "username": row["username"],
            "host": row["host"], "known_host": row["known_host"], "owner": row["owner"], "shared": bool(row["shared"]), "created_at": row["created_at"],
            "secret": {"set": bool(secret), "hint": "" if reference else vault_mod.public_view({"secret": secret}).get("secret", {"hint": ""})["hint"], "reference": reference}}


def list_all() -> list[dict[str, Any]]:
    return [_view(r) for r in store.list_credentials()]


def get_view(cid: str) -> dict[str, Any]:
    return _view(store.get_credential(cid))


def create(name: str, provider: str, auth_type: str, username: str, host: str, known_host: str, secret: str, owner: str, shared: bool = False,
           by: dict[str, Any] | None = None) -> dict[str, Any]:
    _check_use(secret, by)
    name = name.strip()
    if not name or len(name) > 120:
        raise CredentialError("A name of up to 120 characters is required")
    provider, auth_type, username, host, known_host = _normalize(provider, auth_type, username, host, known_host)
    secret = _check_secret(auth_type, secret)
    return _view(store.create_credential(name, provider, auth_type, username, host, known_host, vault.encrypt({"secret": secret}), owner, shared))


def _check_use(secret: str | None, by: dict[str, Any] | None) -> None:
    """A credential may point at secrets only when the person saving it may use them."""
    if secret and by is not None:
        try:
            secrets_manager.check_usable(secret, by)
        except secrets_manager.ResolutionError as e:
            raise CredentialError(str(e)) from None


def update(cid: str, name: str | None, username: str | None, host: str | None, known_host: str | None, secret: str | None, shared: bool | None = None,
           by: dict[str, Any] | None = None) -> dict[str, Any]:
    _check_use(secret, by)
    row = store.get_credential(cid)
    fields: dict[str, Any] = {}
    if name is not None:
        if not name.strip() or len(name.strip()) > 120:
            raise CredentialError("A name of up to 120 characters is required")
        fields["name"] = name.strip()
    _, _, new_user, new_host, new_known = _normalize(row["provider"], row["auth_type"], row["username"] if username is None else username,
                                                      row["host"] if host is None else host, row["known_host"] if known_host is None else known_host)
    fields.update(username=new_user, host=new_host, known_host=new_known)
    if shared is not None:
        fields["shared"] = int(shared)
    if secret:
        fields["secret"] = vault.encrypt({"secret": _check_secret(row["auth_type"], secret)})
    return _view(store.update_credential(cid, **fields))


def host_of(url: str) -> str:
    """Host name of a remote URL: https://h/x, ssh://git@h:22/x or scp-like git@h:x. Empty for local paths and file URLs."""
    if "://" in url:
        return (urlparse(url).hostname or "").lower()
    if url.startswith("/") or url.startswith("."):
        return ""
    head = url.split(":", 1)[0]
    return head.rsplit("@", 1)[-1].lower() if ":" in url else ""


_SCHEMES = ("https", "http", "ssh", "file")  # git:// is plain text and unauthenticated; ext:: and fd:: run programs
_HOST = re.compile(r"^(?:[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?\.?|[0-9a-f:.]+)$")  # a name, a dotted or numeric address, or an IPv6 address: never a leading '-' or a shell character
_REFUSED = ("Repository URL: the server cannot connect to this host. Check the spelling. A host on a private network or on this machine must be listed by a server "
            "administrator (LAKEHOUSE_FETCH_ALLOW_HOSTS), and cloud metadata and link-local addresses are never allowed.")


def check_url(url: str) -> str:
    """Validate and normalise a remote URL. Raises CredentialError for anything git must not be handed (git://, ext::, fd:: and every `transport::address` form,
    an argument that starts with '-', control characters, spaces, backslashes), for URLs that embed a password and for a host the server may not connect to
    (see `judge`)."""
    url = url.strip()
    if not url:
        raise CredentialError("A repository URL is required")
    if url.startswith("-") or not url.isascii() or any(c in url for c in "\r\n\0 \t\\"):
        raise CredentialError("This is not a valid repository URL")
    if "::" in url.split("/", 1)[0] or url.lower().startswith(("ext:", "fd:")):
        raise CredentialError("This URL scheme is not allowed")
    if "://" in url:
        try:
            parsed = urlparse(url)
            parsed.port  # noqa: B018 - raises ValueError for a port that is not a number
        except ValueError:
            raise CredentialError("This is not a valid repository URL") from None
        if parsed.scheme not in _SCHEMES:
            raise CredentialError("Use an https://, ssh://, git@host:path, file:// or absolute path URL")
        if parsed.password or (parsed.username and parsed.scheme in ("http", "https")):
            raise CredentialError("Do not put credentials in the URL; save them as a credential instead")
        if (parsed.username or "").startswith("-"):
            raise CredentialError("This is not a valid repository URL")
        if parsed.scheme != "file" and not parsed.hostname:
            raise CredentialError("The URL has no host")
    elif not (url.startswith("/") or ("@" in url.split(":", 1)[0] and ":" in url)):
        raise CredentialError("Use an https://, ssh://, git@host:path, file:// or absolute path URL")
    judge(url)
    return url


def _port(url: str) -> int:
    if "://" in url:
        return urlparse(url).port or {"https": 443, "http": 80, "ssh": 22}.get(_scheme(url), 0)
    return 22


def judge(url: str) -> list[str]:
    """The addresses the server may connect to for this remote (resolved now, in the resolver's order), or [] for a local path or file:// URL, which only an admin may
    use. Loopback, private, shared and unique-local addresses pass only when listed in LAKEHOUSE_FETCH_ALLOW_HOSTS (the setting every outbound feature shares,
    see app/netsafe.py); link-local, cloud metadata, unspecified, multicast and reserved addresses never pass, however the host is written (decimal, octal or hex
    IPv4, IPv4-mapped IPv6). A name that does not resolve and a name that resolves somewhere refused give the same answer, so the text tells nobody which internal
    names exist. Raises CredentialError."""
    if _scheme(url) == "file":
        return []
    host = host_of(url)
    if not _HOST.match(host):
        raise CredentialError("This is not a valid repository URL")
    try:
        return netsafe.resolve(host, _port(url))
    except (netsafe.UnsafeTarget, ValueError):
        raise CredentialError(_REFUSED) from None


def is_local(url: str) -> bool:
    """True for file:// URLs and absolute paths: the server reads them from its own disk."""
    return _scheme(url) == "file"


def _scheme(url: str) -> str:
    if "://" in url:
        return urlparse(url).scheme
    return "file" if url.startswith("/") else "ssh"


def secrets_of(cred: dict[str, Any] | None) -> dict[str, Any]:
    """The credential's decrypted secret. When it is a `{{secrets/...}}` reference the value is resolved now, as the credential's owner (see
    secrets_manager.resolve_for_owner), so the stored row keeps the reference and never the value."""
    if not cred:
        return {}
    stored = vault.decrypt(cred["secret"])
    try:
        return secrets_manager.resolve_for_owner(stored, cred["owner"], f"Git credential {cred['name']}")
    except secrets_manager.ResolutionError as e:
        raise CredentialError(str(e)) from None


_ASKPASS = """#!/bin/sh
case "$1" in
  *sername*) printf '%s\\n' "$LKS_GIT_USER" ;;
  *) printf '%s\\n' "$LKS_GIT_SECRET" ;;
esac
"""


def _askpass_path() -> str:
    path = data_dir("git") / "askpass.sh"
    if not path.exists() or path.read_text() != _ASKPASS:
        path.write_text(_ASKPASS)
        path.chmod(stat.S_IRWXU)
    return str(path)


# What every git command is configured with, as `git -c` entries passed through GIT_CONFIG_COUNT (they sit above the repository's own config, so a clone cannot undo
# them): no credential helper, no hooks, no fsmonitor, no ext:: or file transports, no redirects, no submodule work, and every received object is checked.
_CONFIG: tuple[tuple[str, str], ...] = (
    ("credential.helper", ""), ("core.hooksPath", "/dev/null"), ("core.fsmonitor", "false"), ("protocol.ext.allow", "never"), ("protocol.file.allow", "never"),
    ("http.followRedirects", "false"), ("submodule.recurse", "false"), ("fetch.recurseSubmodules", "false"), ("transfer.fsckObjects", "true"),
)
ALLOW_PROTOCOLS = "https:ssh:http"  # file is added for a local repository only (an admin's path or file:// URL), never git:, ext: or fd:


def _add_config(env: dict[str, str], key: str, value: str) -> None:
    n = int(env["GIT_CONFIG_COUNT"])
    env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"], env["GIT_CONFIG_COUNT"] = key, value, str(n + 1)


def base_env() -> dict[str, str]:
    """Environment every git invocation runs with: no prompts, no system or global config, no credential helpers, no hooks, only the transports we allow."""
    env = {
        "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "LC_ALL": "C", "GIT_ALLOW_PROTOCOL": ALLOW_PROTOCOLS,
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_COUNT": "0",
        "GIT_ASKPASS": "", "SSH_ASKPASS": "", "GIT_PAGER": "cat",
        "GIT_OPTIONAL_LOCKS": "0",  # status polls must not take index.lock away from a concurrent add or commit
    }
    for key, value in _CONFIG:
        _add_config(env, key, value)
    return env


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


@contextlib.contextmanager
def auth_env(url: str, credential_id: str | None) -> Iterator[dict[str, str]]:
    """Environment for a git command that talks to `url`, carrying the credential (if any) for this call only. The host is resolved and judged again here, immediately
    before every network operation, and git is told to connect to the address that passed (curl's resolve list for http(s), `HostName` for ssh), so a name that
    answers differently later (DNS rebinding) cannot send the connection elsewhere. A local repository (admin only) gets the file transport and no address."""
    env = base_env()
    scheme = _scheme(url)
    addresses = judge(url)
    cred = store.get_credential(credential_id) if credential_id else None
    host = host_of(url)
    if cred is not None and host != cred["host"]:
        raise CredentialError(f"Credential {cred['name']!r} is for {cred['host']}, not {host or 'this remote'}")
    if cred is not None and cred["auth_type"] == "token" and scheme not in ("https", "http"):
        raise CredentialError("A token credential needs an https:// URL")
    if cred is not None and cred["auth_type"] == "ssh" and scheme != "ssh":
        raise CredentialError("An SSH credential needs an ssh:// or git@host:path URL")
    if scheme == "http" and cred is not None and host not in LOOPBACK:
        raise CredentialError("Refusing to send a token over plain http; use an https:// URL")
    if scheme == "file":
        env["GIT_ALLOW_PROTOCOL"] = ALLOW_PROTOCOLS + ":file"
    pinned = bool(addresses) and not _is_ip(host)
    if pinned and scheme in ("https", "http"):
        entries = ",".join(f"[{a}]" if ":" in a else a for a in addresses)
        _add_config(env, "http.curloptResolve", f"{host}:{_port(url)}:{entries}")
    known = data_dir("git") / _KNOWN_HOSTS
    with tempfile.TemporaryDirectory(prefix="lks-git-") as tmp:
        if scheme == "ssh":
            parts = ["ssh", "-o", "BatchMode=yes", "-o", "IdentityAgent=none" if cred else "IdentityAgent=default", "-o", "ConnectTimeout=20"]
            if pinned:  # connect to the address that passed; the host key is still looked up under the name (and port) the person wrote
                port = _port(url)
                parts += ["-o", f"HostName={addresses[0]}", "-o", f"HostKeyAlias={host if port == 22 else f'[{host}]:{port}'}"]
            if cred is not None:
                keyfile = os.path.join(tmp, "key")
                fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as f:
                    key_text = secrets_of(cred)["secret"]
                    f.write(key_text if key_text.endswith("\n") else key_text + "\n")  # a key resolved from a secret may have lost its final newline, which ssh needs
                parts += ["-i", keyfile, "-o", "IdentitiesOnly=yes"]
            if cred is not None and cred["known_host"]:
                pinned_hosts = os.path.join(tmp, "known_hosts")
                with open(pinned_hosts, "w") as f:
                    f.write(cred["known_host"].strip() + "\n")
                parts += ["-o", f"UserKnownHostsFile={pinned_hosts}", "-o", "StrictHostKeyChecking=yes"]
            else:
                parts += ["-o", f"UserKnownHostsFile={known}", "-o", "StrictHostKeyChecking=accept-new"]
            env["GIT_SSH_COMMAND"] = " ".join(shlex.quote(p) for p in parts)
        elif cred is not None:
            env.update(GIT_ASKPASS=_askpass_path(), LKS_GIT_USER=cred["username"], LKS_GIT_SECRET=secrets_of(cred)["secret"])
        yield env
