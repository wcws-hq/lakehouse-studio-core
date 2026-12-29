# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cloud credentials for SkyPilot, generated from stored connections at call time and removed afterwards.

SkyPilot reads credentials from well-known files under HOME. Every cloud connection gets its own isolated HOME
(`data_dir("serverless","sky",<connection id>)/home`), so two AWS accounts never mix and the real ~/.aws, ~/.sky
and ~/.ssh are never touched. `credentials()` writes the files (mode 600, directories 700) from the encrypted
connection, keeps them while any SkyPilot call for that connection is in flight, and deletes them when the last
call ends. Nothing here logs or returns a secret value.
"""
import json
import os
import shutil
import subprocess
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import yaml

from app.cloud import vault
from app.stores import cloud as cloud_store
from app.subprocess_env import scrubbed

_locks: dict[str, threading.Lock] = {}  # one per connection: signing in to Azure can take a while and must not block other clouds
_guard = threading.Lock()
_active: dict[str, int] = {}
_written: dict[str, list[Path]] = {}


def _lock_for(connection_id: str) -> threading.Lock:
    with _guard:
        return _locks.setdefault(connection_id, threading.Lock())


class CredentialError(Exception):
    """The connection cannot be turned into SkyPilot credentials. The message says what to change."""


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    return path


def _aws(conn: dict[str, Any], values: dict[str, Any], home: Path) -> tuple[list[Path], dict[str, Any]]:
    if values.get("auth_method", "keys") != "keys":
        raise CredentialError(f"AWS connection '{conn['name']}' uses a named profile. Serverless pools need access keys because the profile "
                              "lives outside this app; edit the connection to use an access key and secret.")
    region = values.get("region") or "us-east-1"
    creds = f"[default]\naws_access_key_id = {values['access_key_id']}\naws_secret_access_key = {values['secret_access_key']}\n"
    if values.get("session_token"):
        creds += f"aws_session_token = {values['session_token']}\n"
    endpoint = str(values.get("endpoint_url") or os.environ.get("LAKEHOUSE_AWS_ENDPOINT_URL") or "").strip()
    config = f"[default]\nregion = {region}\noutput = json\n" + (f"endpoint_url = {endpoint}\n" if endpoint else "")
    files = [_write(home / ".aws" / "credentials", creds), _write(home / ".aws" / "config", config)]
    return files, {}


def _gcp(conn: dict[str, Any], values: dict[str, Any], home: Path) -> tuple[list[Path], dict[str, Any]]:
    try:
        key = json.loads(values["service_account_json"])
    except (KeyError, json.JSONDecodeError) as e:
        raise CredentialError(f"Google connection '{conn['name']}' has no readable service account key") from e
    project = values.get("project") or key.get("project_id")
    if not project:
        raise CredentialError(f"Google connection '{conn['name']}' names no project and the key has no project_id")
    adc = _write(home / ".config" / "gcloud" / "application_default_credentials.json", values["service_account_json"])
    files = [adc]
    gcloud = shutil.which("gcloud")
    if gcloud:
        env = scrubbed({"HOME": str(home), "CLOUDSDK_CONFIG": str(home / ".config" / "gcloud")})
        r = subprocess.run([gcloud, "auth", "activate-service-account", "--key-file", str(adc), "--project", project, "--quiet"],
                           env=env, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            raise CredentialError(vault.redact(f"gcloud could not activate the service account: {r.stderr.strip()[:300]}", values))
    return files, {"project_id": project}


def _azure(conn: dict[str, Any], values: dict[str, Any], home: Path) -> tuple[list[Path], dict[str, Any]]:
    from app.serverless import skypilot

    az = skypilot.tool_bin() / "az"
    if not az.exists():
        raise CredentialError("The Azure CLI is not installed next to SkyPilot (install it with `uv tool install \"skypilot[azure]\"`)")
    env = scrubbed({"HOME": str(home), "AZURE_CONFIG_DIR": str(home / ".azure")})
    login = subprocess.run([str(az), "login", "--service-principal", "-u", values["client_id"], "-p", values["client_secret"], "--tenant", values["tenant_id"], "--output", "none"],
                           env=env, capture_output=True, text=True, timeout=120)
    if login.returncode != 0:
        raise CredentialError(vault.redact(f"Azure sign-in failed: {login.stderr.strip()[-400:]}", values))
    subprocess.run([str(az), "account", "set", "--subscription", values["subscription_id"]], env=env, capture_output=True, text=True, timeout=60)
    return [home / ".azure"], {}


def _digitalocean(conn: dict[str, Any], values: dict[str, Any], home: Path) -> tuple[list[Path], dict[str, Any]]:
    return [_write(home / ".config" / "doctl" / "config.yaml", f"access-token: {values['token']}\n")], {}


WRITERS = {"aws": _aws, "gcp": _gcp, "azure": _azure, "digitalocean": _digitalocean}


def sky_config(provider: str, extra: dict[str, Any]) -> dict[str, Any]:
    """The non-secret ~/.sky/config.yaml for a connection's environment: only its own cloud is allowed."""
    from app.serverless.base import SKY_CLOUD

    cfg: dict[str, Any] = {"allowed_clouds": [SKY_CLOUD[provider]]}
    if provider == "gcp" and extra.get("project_id"):
        cfg["workspaces"] = {"default": {"gcp": {"project_id": extra["project_id"]}}}  # the only place SkyPilot 0.14 reads a project id from
    return cfg


@contextmanager
def credentials(connection_id: str, home: Path) -> Iterator[None]:
    """Credentials for one connection exist on disk inside this block (and any overlapping blocks) and nowhere else."""
    conn = cloud_store.get_connection(connection_id)
    writer = WRITERS.get(conn["provider"])
    if writer is None:
        raise CredentialError(f"'{conn['name']}' ({conn['provider']}) cannot be used by SkyPilot")
    lock = _lock_for(connection_id)
    with lock:
        if _active.get(connection_id, 0) == 0:
            from app.cloud.providers import with_defaults

            values = with_defaults(conn["provider"], {**conn["config"], **cloud_store.secret_values(connection_id)})
            try:
                files, extra = writer(conn, values, home)
            except KeyError as e:
                raise CredentialError(f"connection '{conn['name']}' is missing {e.args[0]}") from e
            _written[connection_id] = files
            config_path = home / ".sky" / "config.yaml"
            config_path.parent.mkdir(parents=True, exist_ok=True)
            config_path.write_text(yaml.safe_dump(sky_config(conn["provider"], extra)))
        _active[connection_id] = _active.get(connection_id, 0) + 1
    try:
        yield
    finally:
        with lock:
            _active[connection_id] -= 1
            if _active[connection_id] == 0:
                for path in _written.pop(connection_id, []):
                    if path.is_dir():
                        shutil.rmtree(path, ignore_errors=True)
                    else:
                        path.unlink(missing_ok=True)


def present(home: Path) -> list[str]:
    """Credential files currently on disk in an environment (for verification and the README's claims)."""
    return sorted(str(p.relative_to(home)) for p in home.rglob("*") if p.is_file() and any(s in str(p) for s in (".aws", "gcloud", ".azure", "doctl")))
