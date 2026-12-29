#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Installs Lakehouse Studio from this checkout: backend dependencies, frontend dependencies and build, and the `lakehouse` command line tool.
# Safe to run again: every step is idempotent (uv sync, pnpm install --frozen-lockfile, a fresh build, uv tool install --force).
#
#   ./install.sh                 check prerequisites, show the plan, ask, then install
#   ./install.sh --yes           no question (for scripts and CI)
#   ./install.sh --ubuntu-extras   also install Ubuntu 24.04 database, Java and sandbox prerequisites with sudo
#   ./install.sh --dry-run       print every step without running any of them; exits 0 when the prerequisites are met
#   ./install.sh --prefix DIR    install the `lakehouse` CLI under DIR (DIR/bin, DIR/tools) instead of uv's default (~/.local/bin).
#                                The application itself always runs from this checkout; its data lives in LAKEHOUSE_HOME (default backend/data).
#   ./install.sh --doctor        only report prerequisites and the state of an existing install (what `make doctor` runs)
#
# The web app is built for the API address in NEXT_PUBLIC_API_URL (default http://localhost:8000). For a server behind a reverse proxy set it
# first, for example: NEXT_PUBLIC_API_URL=https://studio.example.com ./install.sh --yes   (see docs/deploy.md).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY=0; YES=0; DOCTOR=0; PREFIX=""; EXTRAS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --yes|-y) YES=1 ;;
    --doctor) DOCTOR=1 ;;
    --ubuntu-extras) EXTRAS=1 ;;
    --prefix) [ $# -ge 2 ] || { echo "--prefix needs a directory" >&2; exit 2; }; PREFIX="$2"; shift ;;
    --prefix=*) PREFIX="${1#--prefix=}" ;;
    -h|--help) sed -n '/^# Installs/,/^set -/ { /^#/p; }' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
  shift
done

case "$(uname -s)" in
  Darwin) OS=mac ;;
  Linux) if command -v apt-get >/dev/null 2>&1; then OS=apt; else OS=linux; fi ;;
  *) OS=other ;;
esac

MISSING=0
ok()   { printf '  ok       %s\n' "$*"; }
warn() { printf '  optional %s\n' "$*"; }
bad()  { printf '  MISSING  %s\n' "$*"; MISSING=1; }
hint() { # hint "<macOS>" "<Debian/Ubuntu>" "<anything else>"
  case "$OS" in mac) printf '             install: %s\n' "$1" ;; apt) printf '             install: %s\n' "$2" ;; *) printf '             install: %s\n' "$3" ;; esac
}

# true when version $1 >= $2 (dotted numbers)
version_ge() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -t. -k1,1n -k2,2n -k3,3n | head -n1)" = "$2" ]; }

required_node() {
  local f="$ROOT/frontend/node_modules/next/package.json" v=""
  if [ -f "$f" ] && command -v node >/dev/null 2>&1; then v="$(node -p "((require('$f').engines||{}).node||'').replace(/[^0-9.]/g,'')" 2>/dev/null || true)"; fi
  echo "${v:-20.9.0}"
}

echo "Prerequisites"
if command -v uv >/dev/null 2>&1; then
  ok "uv $(uv --version | awk '{print $2}') (installs and manages Python 3.13 for the backend)"
else
  bad "uv (Python package and version manager)"
  hint "brew install uv" "curl -LsSf https://astral.sh/uv/install.sh | sh" "curl -LsSf https://astral.sh/uv/install.sh | sh"
fi

NEED_NODE="$(required_node)"
if command -v node >/dev/null 2>&1; then
  NODE_V="$(node -p 'process.versions.node')"
  if version_ge "$NODE_V" "$NEED_NODE"; then ok "node $NODE_V (needs >= $NEED_NODE)"; else
    bad "node $NODE_V is too old (needs >= $NEED_NODE)"
    hint "brew install node" "install Node $NEED_NODE or newer from https://nodejs.org (use a supported LTS release)" "https://nodejs.org"
  fi
else
  bad "node (needs >= $NEED_NODE)"
  hint "brew install node" "install Node $NEED_NODE or newer from https://nodejs.org (use a supported LTS release)" "https://nodejs.org"
fi

PNPM_VIA_COREPACK=0
if command -v pnpm >/dev/null 2>&1; then
  ok "pnpm $(pnpm --version)"
elif command -v corepack >/dev/null 2>&1; then
  PNPM_VIA_COREPACK=1; ok "pnpm will be enabled through corepack (the version pinned in frontend/package.json)"
else
  bad "pnpm (or corepack, which ships with Node)"
  hint "brew install pnpm" "npm install -g pnpm   (or: corepack enable)" "npm install -g pnpm"
fi

if command -v java >/dev/null 2>&1 && command -v javac >/dev/null 2>&1 && command -v jar >/dev/null 2>&1 &&
   JAVA_MAJOR="$(java -version 2>&1 | sed -n 's/.*version "\([0-9]*\).*/\1/p' | head -n1)" &&
   [ "${JAVA_MAJOR:-0}" -ge 17 ] && javac -version >/dev/null 2>&1 && jar --version >/dev/null 2>&1; then
  ok "JDK $JAVA_MAJOR (Spark and Unity Catalog)"
else
  warn "Spark needs Java 17 or newer. Unity Catalog also needs javac and jar."
  hint "brew install openjdk@17" "sudo apt install openjdk-17-jdk-headless" "install JDK 17 or newer"
fi
if command -v xmlsec1 >/dev/null 2>&1; then ok "xmlsec1 (SAML single sign-on)"; else
  warn "xmlsec1 not found: only needed for SAML single sign-on"
  hint "brew install xmlsec1" "sudo apt install xmlsec1" "install the xmlsec1 package"
fi

if [ "$MISSING" -ne 0 ]; then echo; echo "Install the missing items above and run this script again." >&2; exit 1; fi

if [ "$DOCTOR" -eq 1 ]; then
  echo; echo "Install state"
  if [ -x "$ROOT/backend/.venv/bin/python" ]; then ok "backend/.venv ($("$ROOT/backend/.venv/bin/python" -V))"; else bad "backend/.venv is missing: run ./install.sh or make install"; fi
  if [ -d "$ROOT/frontend/node_modules" ]; then ok "frontend/node_modules"; else bad "frontend/node_modules is missing: run ./install.sh or make install"; fi
  if [ -f "$ROOT/frontend/.next/BUILD_ID" ]; then ok "web app is built (frontend/.next)"; else warn "web app is not built yet: make build (only needed for make start)"; fi
  if command -v lakehouse >/dev/null 2>&1; then ok "lakehouse CLI on PATH"; else warn "lakehouse CLI not on PATH (installed by this script when sdk/ exists)"; fi
  for port in "${LAKEHOUSE_API_PORT:-8000}" "${LAKEHOUSE_WEB_PORT:-3000}"; do
    if command -v lsof >/dev/null 2>&1 && lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then ok "port $port is in use (something is running, or it is Lakehouse Studio itself)"; else warn "nothing listens on port $port"; fi
  done
  [ "$MISSING" -eq 0 ] && exit 0 || exit 1
fi

guidance() {
CLI_NOTE=""
if [ -f "$ROOT/sdk/pyproject.toml" ]; then
  local bindir="the directory printed by 'uv tool dir --bin'"
  [ -z "$PREFIX" ] || bindir="$PREFIX/bin"
  CLI_NOTE="
  Command line:   lakehouse --help
                  If the command is not found, add $bindir to your PATH.
  Run as a service (starts at login, restarts on failure):
                  lakehouse service install      (also: status, uninstall; see docs/deploy.md)"
fi
cat <<EOT

  Develop:        make dev            API on :8000 and web on :3000 with reload
  Production:     make start          built web app and API in the background (make stop to end it, logs in .run/start.log)
                  scripts/start-prod.sh runs it in the foreground; it turns sign-in on (LAKEHOUSE_AUTH=enabled) unless you set otherwise.
  First sign-in:  open http://localhost:3000 and create the owner password. With sign-in on, the launcher logs "First-run setup is pending".
                  From the same machine no code is needed. From another machine (or behind a proxy) enter the setup code in
                  \${LAKEHOUSE_HOME:-$ROOT/backend/data}/control/setup_code, or set LAKEHOUSE_SETUP_CODE.$CLI_NOTE
  Check:          make doctor
  Docs:           docs/deploy.md (reverse proxy, TLS, upgrades, backups) and backend/SECURITY.md
EOT
}
# ---------------------------------------------------------------------------------------------------------------- plan
STEPS=()
step() { STEPS+=("$1|$2"); }  # description|command

if [ "$EXTRAS" -eq 1 ]; then
  [ "$OS" = apt ] && ( . /etc/os-release; [ "$ID:$VERSION_ID" = ubuntu:24.04 ] ) || {
    echo "--ubuntu-extras requires Ubuntu 24.04" >&2; exit 2;
  }
  step "Ubuntu: PostgreSQL 16, extensions, PgBouncer, PostgREST, Java 17, build tools and nftables" "bash '$ROOT/deploy/ubuntu-extras.sh'"
fi
step "Python 3.13 for the backend (downloaded by uv if it is not installed)" "uv python install 3.13"
step "Backend dependencies (backend/.venv)" "cd '$ROOT/backend' && uv sync --locked --python 3.13"
if [ "$PNPM_VIA_COREPACK" -eq 1 ]; then step "Enable pnpm through corepack" "corepack enable"; fi
step "Frontend dependencies (frontend/node_modules)" "cd '$ROOT/frontend' && pnpm install --frozen-lockfile"
step "Build the web app for NEXT_PUBLIC_API_URL=${NEXT_PUBLIC_API_URL:-http://localhost:8000}" "cd '$ROOT/frontend' && NEXT_PUBLIC_API_URL='${NEXT_PUBLIC_API_URL:-http://localhost:8000}' pnpm build"
if [ -f "$ROOT/sdk/pyproject.toml" ]; then
  if [ -n "$PREFIX" ]; then
    step "Install the lakehouse CLI under $PREFIX" "UV_TOOL_BIN_DIR='$PREFIX/bin' UV_TOOL_DIR='$PREFIX/tools' uv tool install --force '$ROOT/sdk'"
  else
    step "Install the lakehouse CLI (uv tool, usually ~/.local/bin)" "uv tool install --force '$ROOT/sdk'"
  fi
else
  step "lakehouse CLI: skipped, sdk/ is not in this checkout" "true"
fi

echo; echo "Plan"
i=1; for s in "${STEPS[@]}"; do printf '  %d. %s\n       $ %s\n' "$i" "${s%%|*}" "${s#*|}"; i=$((i + 1)); done

if [ "$DRY" -eq 1 ]; then echo; echo "Dry run: nothing was changed."; echo; echo "After installing:"; guidance; exit 0; fi

if [ "$YES" -ne 1 ]; then
  [ -t 0 ] || { echo "Not a terminal: pass --yes to proceed, or --dry-run to only look." >&2; exit 1; }
  printf '\nProceed? [y/N] '; read -r answer
  case "$answer" in y|Y|yes|YES) ;; *) echo "Cancelled."; exit 1 ;; esac
fi

i=1; for s in "${STEPS[@]}"; do
  printf '\n== %d/%d %s\n' "$i" "${#STEPS[@]}" "${s%%|*}"
  bash -c "set -euo pipefail; ${s#*|}"
  i=$((i + 1))
done

echo; echo "Installed."
guidance

