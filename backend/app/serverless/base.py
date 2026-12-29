# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The contract every serverless backend implements, shared helpers, and the pool config model.

A backend turns a pool template into running compute and runs one task bundle on it:

  local       a detached worker process on this machine (venv image with dbt-duckdb, real idle scale-to-zero)
  skypilot    a SkyPilot cluster on AWS, Google Cloud, Azure or DigitalOcean from a stored cloud connection
  host        an SSH host registered under Cloud connections, driven through the existing SSH layer

`pool` and `cluster` are the dicts from app.stores.serverless.
"""
import threading
from typing import Any, Callable

LogFn = Callable[[str], None]

# Pool kinds and the backend that serves them.
BACKEND_OF = {"local": "local", "aws": "skypilot", "gcp": "skypilot", "azure": "skypilot", "digitalocean": "skypilot", "host": "host"}
# SkyPilot's name for each of our provider ids.
SKY_CLOUD = {"aws": "aws", "gcp": "gcp", "azure": "azure", "digitalocean": "do"}
CLOUD_KINDS = tuple(SKY_CLOUD)
# Providers that exist in Cloud connections but have no SkyPilot cloud.
NO_SKY_CLOUD = {"hetzner": "Hetzner", "linode": "Akamai Linode", "vultr": "Vultr"}

DEFAULT_PACKAGES = ["dbt-duckdb", "duckdb"]

DEFAULTS: dict[str, Any] = {
    "region": None, "cpus": "4+", "memory": "16+", "accelerators": None, "instance_type": None, "disk_gb": 100, "image": None,
    "spot": False, "idle_minutes": 10, "idle_action": "stop", "max_workers": 1, "setup": "", "packages": [],
    "max_daily_spend": None, "hourly_cost": None, "python": None,
}


class BackendError(Exception):
    """A failure the user should read: provisioning refused, the worker died, SkyPilot reported an error."""


class Cancelled(Exception):
    """The run was cancelled while it waited for or used the cluster."""


class Backend:
    kind: str = ""

    def estimate(self, pool: dict[str, Any]) -> dict[str, Any]:
        """{"hourly_cost": float, "instance": str, "note": str|None} for one cluster of this pool. No cloud credentials needed."""
        raise NotImplementedError

    def provision(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn, cancel: threading.Event) -> dict[str, Any]:
        """Cold start a new cluster or restart a stopped one, block until it can run tasks. Returns cluster field updates."""
        raise NotImplementedError

    def refresh(self, pool: dict[str, Any], cluster: dict[str, Any]) -> tuple[str, str | None]:
        """The cluster's real state: (INIT | UP | STOPPED | DOWN, detail)."""
        raise NotImplementedError

    def execute(self, pool: dict[str, Any], cluster: dict[str, Any], run_id: int, bundle: Any, on_line: LogFn, cancel: threading.Event) -> int:
        """Run the bundle (a directory) on the cluster, stream its output lines to on_line, return the exit code (130 cancelled)."""
        raise NotImplementedError

    def stop(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn) -> None:
        raise NotImplementedError

    def down(self, pool: dict[str, Any], cluster: dict[str, Any], on_line: LogFn) -> None:
        raise NotImplementedError


def cfg(pool: dict[str, Any]) -> dict[str, Any]:
    """The pool's config with defaults applied."""
    return {**DEFAULTS, **pool["config"]}
