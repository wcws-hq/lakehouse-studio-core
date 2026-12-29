# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Shared helpers for the Lakehouse worker bootstrap scripts. Sourced by every component script, never run alone.
# Output protocol (parsed by app/cloud/bootstrap.py):
#   "==> text"                 step marker
#   "@@FACT key=value"         machine readable fact, not shown in the run log
#   "@@CHECK ok|fail <name> @@ <detail>"      verification result, not shown in the run log
#   "RESULT <component>=ok|failed"              last line of a component script
# Everything is user-owned below $HOME/.lakehouse. sudo -n is used only to install OS packages and only when it works.

LH_ROOT="$HOME/.lakehouse"
LH_COMPONENT="${LH_COMPONENT:-setup}"
LH_DONE=""
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

step() { echo "==> $*"; }
info() { echo "    $*"; }
warn() { echo "WARN $*"; }
fact() { echo "@@FACT $1=$2"; }

lh_exit() {
    local rc=$?
    if [ -z "$LH_DONE" ]; then
        echo "RESULT $LH_COMPONENT=failed"
    fi
    if [ -n "${LH_PWFILE:-}" ]; then rm -f "$LH_PWFILE"; fi
    return $rc
}
trap lh_exit EXIT

fail() {
    echo "ERROR $*"
    echo "RESULT $LH_COMPONENT=failed"
    LH_DONE=1
    exit 1
}

ok() {
    echo "RESULT $LH_COMPONENT=ok"
    LH_DONE=1
    exit 0
}

detect_env() {
    step "Detect host"
    LH_OS="$(uname -s)"
    LH_ARCH="$(uname -m)"
    LH_USER="$(id -un)"
    case "$LH_OS" in
        Linux | Darwin) ;;
        *) fail "Unsupported operating system $LH_OS. Lakehouse workers run on Linux and macOS." ;;
    esac
    if [ -z "${HOME:-}" ] || [ ! -d "$HOME" ]; then fail "HOME is not set or is not a directory"; fi
    LH_SUDO=no
    if [ "$(id -u)" = "0" ]; then
        LH_SUDO=root
    elif command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
        LH_SUDO=yes
    fi
    LH_PM=none
    if [ "$LH_OS" = "Linux" ]; then
        if command -v apt-get >/dev/null 2>&1; then LH_PM=apt
        elif command -v dnf >/dev/null 2>&1; then LH_PM=dnf
        elif command -v yum >/dev/null 2>&1; then LH_PM=yum
        fi
    fi
    info "os=$LH_OS arch=$LH_ARCH user=$LH_USER home=$HOME package_manager=$LH_PM passwordless_sudo=$LH_SUDO"
    mkdir -p "$LH_ROOT" && chmod 700 "$LH_ROOT" || fail "cannot create $LH_ROOT"
    fact home "$HOME"
    fact os "$LH_OS"
}

as_root() {
    if [ "$LH_SUDO" = "root" ]; then "$@"; else sudo -n "$@"; fi
}

# pkg_install <apt packages> -- <dnf packages>; returns non-zero when packages cannot be installed
pkg_install() {
    local apt_pkgs="${1%% -- *}" dnf_pkgs="${1##* -- }"
    case "$LH_PM" in
        apt)
            as_root env DEBIAN_FRONTEND=noninteractive apt-get update -y || return 1
            # shellcheck disable=SC2086
            as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y $apt_pkgs
            ;;
        dnf | yum)
            # shellcheck disable=SC2086
            as_root "$LH_PM" install -y $dnf_pkgs
            ;;
        *) return 1 ;;
    esac
}

can_install_packages() {
    [ "$LH_OS" = "Linux" ] && [ "$LH_SUDO" != "no" ] && [ "$LH_PM" != "none" ]
}

port_in_use() {
    (exec 3<>"/dev/tcp/127.0.0.1/$1") >/dev/null 2>&1
}

# ---------------------------------------------------------------- uv and the worker venv

UV=""
VENV="$LH_ROOT/worker/venv"
PY="$VENV/bin/python"

ensure_uv() {
    if command -v uv >/dev/null 2>&1; then
        UV="$(command -v uv)"
        info "uv: $UV ($("$UV" --version 2>&1))"
        return 0
    fi
    step "Install uv (user-local)"
    if command -v curl >/dev/null 2>&1; then
        curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 UV_INSTALL_DIR="$HOME/.local/bin" sh || warn "uv installer script failed"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO- https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 UV_INSTALL_DIR="$HOME/.local/bin" sh || warn "uv installer script failed"
    else
        warn "neither curl nor wget is available for the uv installer"
    fi
    if ! command -v uv >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
        info "falling back to pip for uv"
        python3 -m pip install --user uv >/dev/null 2>&1 || python3 -m pip install --user --break-system-packages uv || warn "pip could not install uv"
        local ub
        ub="$(python3 -m site --user-base 2>/dev/null)"
        if [ -n "$ub" ]; then export PATH="$ub/bin:$PATH"; fi
    fi
    if ! command -v uv >/dev/null 2>&1; then
        fail "uv could not be installed (tried https://astral.sh/uv/install.sh and pip). Check that the host can reach astral.sh and pypi.org, or install uv manually: https://docs.astral.sh/uv/"
    fi
    UV="$(command -v uv)"
    info "uv installed: $UV ($("$UV" --version 2>&1))"
}

ensure_venv() {
    mkdir -p "$LH_ROOT/worker"
    if [ -x "$PY" ] && "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        info "worker environment exists: $("$PY" -V 2>&1) at $VENV"
        return 0
    fi
    step "Create the worker Python environment"
    rm -rf "$VENV"
    if "$UV" venv --python 3.12 "$VENV"; then
        info "created with uv: $("$PY" -V 2>&1)"
    else
        warn "uv could not provide Python 3.12; falling back to the system python3"
        command -v python3 >/dev/null 2>&1 || fail "no python3 on this host and uv could not download Python 3.12 (check access to github.com/astral-sh/python-build-standalone)"
        rm -rf "$VENV"
        python3 -m venv "$VENV" || fail "python3 -m venv failed. On Debian or Ubuntu install it with: sudo apt-get install -y python3-venv"
        "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || fail "system python3 is older than 3.10 and uv could not download Python 3.12"
        info "created with system python3: $("$PY" -V 2>&1)"
    fi
}

# ---------------------------------------------------------------- Java (spark)

java_major() {
    local v
    v="$("$1" -version 2>&1 | awk -F'"' '/version/ {print $2; exit}')"
    case "$v" in
        1.*) echo "${v#1.}" | cut -d. -f1 ;;
        "") echo 0 ;;
        *) echo "$v" | cut -d. -f1 | tr -cd '0-9' ;;
    esac
}

# Sets LH_JAVA_HOME and LH_JAVA_MAJOR when a JDK 17+ with the jdk.incubator.vector module (pyspark 4 needs it) is found.
find_java() {
    LH_JAVA_HOME=""
    LH_JAVA_MAJOR=0
    local cands="" j home major
    if [ -n "${JAVA_HOME:-}" ]; then cands="$JAVA_HOME/bin/java"; fi
    if [ "$LH_OS" = "Darwin" ] && [ -x /usr/libexec/java_home ]; then
        home="$(/usr/libexec/java_home -v 17+ 2>/dev/null)" && [ -n "$home" ] && cands="$cands
$home/bin/java"
    fi
    if command -v java >/dev/null 2>&1; then cands="$cands
$(command -v java)"; fi
    for j in /usr/lib/jvm/*/bin/java /opt/homebrew/opt/openjdk*/bin/java /usr/local/opt/openjdk*/bin/java; do
        [ -x "$j" ] && cands="$cands
$j"
    done
    while IFS= read -r j; do
        [ -n "$j" ] && [ -x "$j" ] || continue
        major="$(java_major "$j")"
        [ "${major:-0}" -ge 17 ] 2>/dev/null || continue
        "$j" --list-modules 2>/dev/null | grep -q '^jdk.incubator.vector' || { info "skipping $j: no jdk.incubator.vector module"; continue; }
        home="$(cd "$(dirname "$j")/.." && pwd -P)"
        LH_JAVA_HOME="$home"
        LH_JAVA_MAJOR="$major"
        return 0
    done <<EOF
$cands
EOF
    return 1
}

# ---------------------------------------------------------------- PostgreSQL binaries

pg_candidate_dirs() {
    if command -v initdb >/dev/null 2>&1; then dirname "$(command -v initdb)"; fi
    {
        ls -d /usr/lib/postgresql/*/bin /opt/homebrew/opt/postgresql@*/bin /usr/local/opt/postgresql@*/bin 2>/dev/null
    } | sort -rV
}

pg_version_of() {
    "$1" --version 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i ~ /^[0-9]+(\.[0-9]+)*$/) {print $i; exit}}'
}

# Sets PGBIN (directory with initdb, pg_ctl, postgres) and PSQL. $1 = existing cluster major version to match, optional.
find_pg_bin() {
    PGBIN=""
    PSQL=""
    local want="${1:-}" d major first=""
    while IFS= read -r d; do
        [ -n "$d" ] && [ -x "$d/initdb" ] && [ -x "$d/pg_ctl" ] && [ -x "$d/postgres" ] || continue
        major="$(pg_version_of "$d/postgres" | cut -d. -f1)"
        if [ -z "$want" ] || [ "$major" = "$want" ]; then PGBIN="$d"; break; fi
        if [ -z "$first" ]; then first="$d"; fi
    done <<EOF
$(pg_candidate_dirs)
EOF
    if [ -z "$PGBIN" ]; then
        if [ -n "$want" ] && [ -n "$first" ]; then
            PG_MISMATCH="$first"
        fi
        return 1
    fi
    if [ -x "$PGBIN/psql" ]; then PSQL="$PGBIN/psql"
    elif command -v psql >/dev/null 2>&1; then PSQL="$(command -v psql)"
    else return 1
    fi
    return 0
}
