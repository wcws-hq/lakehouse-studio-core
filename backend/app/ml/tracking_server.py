# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`mlflow server` with the platform's token check in front: `python -m app.ml.tracking_server <mlflow server arguments>`.

`mlflow server` can run an application other than its own through `--app-name`, which it looks up among the `mlflow.app` entry points of installed packages. This module adds
one entry point to that list for this process (the platform's guard, `app.ml.guard:mlflow_tracking`) and then runs the unchanged command, so the store set-up, the schema
migration and the arguments are MLflow's own and only the application the server process loads is replaced. The server then answers a request only when it carries
`app.ml.SERVER_TOKEN`; the platform's own code sends it and everyone else goes through `app.ml.gateway`.
"""
import importlib.metadata
import sys

from mlflow.utils import plugins

APP_NAME = "lakehouse-guarded"
_GROUP = "mlflow.app"
_ENTRY = importlib.metadata.EntryPoint(APP_NAME, "app.ml.guard:mlflow_tracking", _GROUP)
_listed = plugins._get_entry_points  # noqa: SLF001 - the one function both `mlflow server` and its option parser read the entry points through


def _with_guard(group: str) -> list[importlib.metadata.EntryPoint]:
    found = list(_listed(group))
    return [*found, _ENTRY] if group == _GROUP else found


plugins._get_entry_points = _with_guard  # noqa: SLF001

from mlflow.cli import cli  # noqa: E402 - after the patch: the choices of --app-name are read when mlflow.cli is imported

if __name__ == "__main__":
    cli(["server", "--app-name", APP_NAME, *sys.argv[1:]])
