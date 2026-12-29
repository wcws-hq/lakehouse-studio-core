#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Production start path: the control-plane launcher (API) and `next start` (web), supervised in the foreground.
#
#   scripts/start-prod.sh            # run in the foreground; Ctrl-C or SIGTERM stops both
#   make start                       # same script in the background (logs in .run/start.log); `make stop` ends it
#
# Run `make build` first: it builds the web app with the API address the browser must use (NEXT_PUBLIC_API_URL is fixed at build time).
# If either process exits, the other is stopped and this script exits non-zero, so systemd (Restart=on-failure) or launchd (KeepAlive) restart both.
#
# Variables read by this script (all optional; docs/deploy.md has the full list of LAKEHOUSE_* variables the application itself reads):
#   LAKEHOUSE_BIND                  address both servers listen on (default 127.0.0.1, loopback only; put a TLS reverse proxy in front)
#   LAKEHOUSE_API_PORT              launcher (control-plane proxy) port, what the browser calls (default 8000)
#   LAKEHOUSE_WEB_PORT              Next.js port (default 3000)
#   LAKEHOUSE_INSTANCE_BASE_PORT    environment instances listen on base+1, base+2, ... on loopback (default 18000)
#   LAKEHOUSE_AUTH                  defaults to "enabled" here (the application's own default is "disabled", for local development)
#   LAKEHOUSE_RUN_DIR               where the pid file goes (default <repo>/.run)
#   LAKEHOUSE_ENV_FILE              settings file read before the defaults below (default ~/.config/lakehouse-studio/env)
# Everything else (LAKEHOUSE_HOME, LAKEHOUSE_ORIGINS, LAKEHOUSE_ALLOWED_HOSTS, LAKEHOUSE_PUBLIC_URL, ...) is passed through to the processes unchanged.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Settings file (KEY=VALUE lines, optional quotes, # comments): the same file for a terminal, systemd and launchd. A variable that is already
# set in the environment wins over the file.
ENV_FILE="${LAKEHOUSE_ENV_FILE:-$HOME/.config/lakehouse-studio/env}"
if [ -f "$ENV_FILE" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*) continue ;; esac
    line="${line#export }"
    key="${line%%=*}"; value="${line#*=}"
    key="${key//[[:space:]]/}"
    case "$value" in \"*\") value="${value#\"}"; value="${value%\"}" ;; \'*\') value="${value#\'}"; value="${value%\'}" ;; esac
    [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    if [ -z "${!key+x}" ]; then export "$key=$value"; fi
  done < "$ENV_FILE"
fi
BIND="${LAKEHOUSE_BIND:-127.0.0.1}"
API_PORT="${LAKEHOUSE_API_PORT:-8000}"
WEB_PORT="${LAKEHOUSE_WEB_PORT:-3000}"
BASE_PORT="${LAKEHOUSE_INSTANCE_BASE_PORT:-18000}"
RUN_DIR="${LAKEHOUSE_RUN_DIR:-$REPO/.run}"
export LAKEHOUSE_AUTH="${LAKEHOUSE_AUTH:-enabled}"

die() { echo "start-prod: $*" >&2; exit 1; }

PY="$REPO/backend/.venv/bin/python"
[ -x "$PY" ] || die "backend/.venv is missing. Run: make install"
[ -f "$REPO/frontend/.next/BUILD_ID" ] || die "the web app is not built. Run: make build"
command -v node >/dev/null 2>&1 || die "node is not on PATH (the service manager may use a minimal PATH: add node's directory to it)"

mkdir -p "$RUN_DIR"
echo $$ > "$RUN_DIR/lakehouse.pid"

pids=()
cleanup() {
  trap - EXIT INT TERM
  for pid in "${pids[@]:-}"; do [ -n "$pid" ] && kill "$pid" 2>/dev/null || true; done
  for pid in "${pids[@]:-}"; do [ -n "$pid" ] && wait "$pid" 2>/dev/null || true; done
  rm -f "$RUN_DIR/lakehouse.pid"
}
trap cleanup EXIT
trap 'exit 143' INT TERM

echo "Lakehouse Studio: API on http://$BIND:$API_PORT, web on http://$BIND:$WEB_PORT (LAKEHOUSE_AUTH=$LAKEHOUSE_AUTH)"
if [ "$LAKEHOUSE_AUTH" = "enabled" ]; then
  home="${LAKEHOUSE_HOME:-$REPO/backend/data}"
  echo "First run: open the web app and create the owner password. From another machine the setup code is in $home/control/setup_code (or LAKEHOUSE_SETUP_CODE)."
fi

(cd "$REPO/backend" && exec "$PY" -m app.env.launcher --host "$BIND" --port "$API_PORT" --instance-base-port "$BASE_PORT") &
pids+=("$!")
(cd "$REPO/frontend" && NODE_ENV=production exec ./node_modules/.bin/next start -H "$BIND" -p "$WEB_PORT") &
pids+=("$!")

# macOS ships bash 3.2 without `wait -n`: poll instead. The first process to die takes the other down with it.
while :; do
  for pid in "${pids[@]}"; do
    if ! kill -0 "$pid" 2>/dev/null; then
      wait "$pid" 2>/dev/null && code=0 || code=$?
      echo "start-prod: process $pid exited (status $code); stopping" >&2
      exit $(( code == 0 ? 1 : code ))
    fi
  done
  sleep 1
done
