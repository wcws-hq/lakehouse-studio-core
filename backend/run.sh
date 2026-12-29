#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Starts the Lakehouse Studio control-plane proxy (default :8000) and every configured environment instance.
# Usage: ./run.sh [--port 8000] [--instance-base-port 18000] [--reload] [--log-level info]
# Ctrl-C or SIGTERM stops the proxy and all instances. Logs: data/logs/<environment>.log. See app/env/README.md.
set -euo pipefail
cd "$(dirname "$0")"
if [ -x .venv/bin/python ]; then
  exec .venv/bin/python -m app.env.launcher "$@"
fi
exec uv run python -m app.env.launcher "$@"
