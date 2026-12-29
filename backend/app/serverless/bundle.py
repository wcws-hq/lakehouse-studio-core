# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Task bundles and the output protocol between the API and a worker's runner.

prepare() builds the directory a worker runs: spec.json, optionally the dbt project. StreamParser consumes the
worker's output lines, passes log lines on and collects the structured results the runner prints.
"""
import base64
import binascii
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app.paths import data_dir
from app.serverless.base import LogFn

WORKER_DIR = Path(__file__).resolve().parent / "worker"
PROJECT_IGNORE = shutil.ignore_patterns("target", "logs", "dbt_packages", ".venv", "__pycache__", "profiles.yml", "*.duckdb", "*.duckdb.wal", ".user.yml")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def bundles_dir() -> Path:
    return data_dir("serverless", "bundles")


def bundle_root(run_id: int) -> Path:
    return bundles_dir() / str(run_id)


def artifact_dir(run_id: int) -> Path:
    return data_dir("serverless", "artifacts", str(run_id))


def prepare(run_id: int, kind: str, config: dict[str, Any], parameters: dict[str, str], row_limit: int = 1000, with_runner: bool = False) -> Path:
    """Write the bundle for one task. `config` is the task config (dbt options, SQL statement, shell command, Python code)."""
    from app.routers import dbt as dbt_router

    root = bundle_root(run_id)
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    spec: dict[str, Any] = {"type": kind, "run_id": run_id, "config": {k: v for k, v in config.items() if k != "run_on"},
                            "parameters": parameters, "row_limit": row_limit}
    if kind == "dbt":
        dbt_spec = dbt_router.DbtSpec.model_validate(config)
        argv = dbt_router.build_argv(dbt_spec)
        spec["dbt_args"] = argv[1:-4]  # without the binary and the trailing --project-dir/--profiles-dir pair
        shutil.copytree(dbt_router.DBT_DIR, root / "project", ignore=PROJECT_IGNORE)
        spec["profile"] = (yaml.safe_load((root / "project" / "dbt_project.yml").read_text()) or {}).get("profile", "lakehouse")
    (root / "spec.json").write_text(json.dumps(spec))
    if with_runner:
        shutil.copy(WORKER_DIR / "runner.py", root / "lh_runner")  # no .py suffix: the dev server watches *.py under data/
    return root


def discard(run_id: int) -> None:
    shutil.rmtree(bundle_root(run_id), ignore_errors=True)


@dataclass
class StreamParser:
    """Feed it raw worker output lines. Log lines go to `log`; results are kept for the caller."""
    run_id: int
    log: LogFn
    sql_result: dict[str, Any] | None = None
    artifacts: list[dict[str, Any]] = field(default_factory=list)

    def feed(self, raw: str) -> None:
        line = ANSI.sub("", raw).rstrip("\r\n")
        if line.startswith("@@RESULT "):
            try:
                self.sql_result = json.loads(line[len("@@RESULT "):])
            except json.JSONDecodeError:
                self.log("Error: the SQL result from the worker was cut off")
            return
        if line.startswith("@@artifact "):
            self._artifact(line[len("@@artifact "):])
            return
        self.log(line)

    def _artifact(self, payload: str) -> None:
        try:
            item = json.loads(payload)
            name = Path(str(item["name"])).name
            data = base64.b64decode(item["data"], validate=True)
        except (json.JSONDecodeError, KeyError, binascii.Error, ValueError):
            self.log("Warning: an output file from the worker was unreadable and was skipped")
            return
        dest = artifact_dir(self.run_id) / name
        dest.write_bytes(data)
        self.artifacts.append({"name": name, "size": len(data)})
        self.log(f"Collected output file {name} ({len(data)} bytes)")
