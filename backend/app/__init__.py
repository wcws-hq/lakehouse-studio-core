# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import os

# Everything this app writes (databases, logs, keys, uploads) is private to the OS user by default; code that must share a file widens it
# explicitly. Set at import so the launcher, every instance, workers and scripts all get it before they create anything.
os.umask(0o077)

# MLflow prints an agent-skill hint on import; every process of this app imports it, so silence it once here.
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
