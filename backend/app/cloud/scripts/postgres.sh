#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Worker component: a user-owned PostgreSQL cluster at $HOME/.lakehouse/postgres/data.
# Environment: LH_PG_PORT (default 5432), LH_PG_PWFILE (path of a mode 600 file holding the role password; read once
# and deleted when this script ends). The password is never passed on a command line and never printed.
# Idempotent: an existing cluster is kept and its configuration is re-applied; the role password is converged to the
# one in LH_PG_PWFILE over the unix socket (peer authentication for the cluster owner).
LH_COMPONENT=postgres
. "$(dirname "$0")/prelude.sh"
umask 077
# The cluster uses the C locale; without any locale in the environment (non-login ssh, cron) the macOS postmaster refuses to start.
export LC_ALL=C

detect_env
PORT="${LH_PG_PORT:-5432}"
case "$PORT" in '' | *[!0-9]*) fail "invalid postgres port: $PORT" ;; esac
[ "$PORT" -ge 1024 ] && [ "$PORT" -le 65535 ] || fail "postgres port must be between 1024 and 65535 (got $PORT)"
[ -n "${LH_PG_PWFILE:-}" ] && [ -r "$LH_PG_PWFILE" ] || fail "internal error: password file was not provided"
LH_PWFILE="$LH_PG_PWFILE"
IFS= read -r PGPW < "$LH_PWFILE"
[ -n "$PGPW" ] || fail "internal error: password file is empty"

PGROOT="$LH_ROOT/postgres"
DATA="$PGROOT/data"
LOG="$PGROOT/server.log"
DBNAME=lakehouse
DBUSER=lakehouse
mkdir -p "$PGROOT" && chmod 700 "$PGROOT" || fail "cannot create $PGROOT"

EXISTING_MAJOR=""
if [ -f "$DATA/PG_VERSION" ]; then EXISTING_MAJOR="$(cut -d. -f1 < "$DATA/PG_VERSION")"; fi

step "Locate PostgreSQL binaries"
INSTALLED_NOW=no
PG_MISMATCH=""
if ! find_pg_bin "$EXISTING_MAJOR"; then
    if [ -n "$PG_MISMATCH" ]; then
        fail "the existing cluster in $DATA is PostgreSQL $EXISTING_MAJOR but the installed binaries in $PG_MISMATCH are a different major version. Install PostgreSQL $EXISTING_MAJOR server binaries or remove $DATA to create a new cluster."
    fi
    if [ "$LH_OS" = "Darwin" ]; then
        fail "PostgreSQL server binaries (initdb, pg_ctl, psql) were not found. Lakehouse never installs system packages on macOS. Install them with: brew install postgresql@17"
    fi
    if can_install_packages; then
        step "Install PostgreSQL packages with sudo -n"
        pkg_install "postgresql postgresql-client -- postgresql-server postgresql" || fail "installing PostgreSQL packages failed (see output above)"
        INSTALLED_NOW=yes
        find_pg_bin "$EXISTING_MAJOR" || fail "PostgreSQL packages were installed but initdb, pg_ctl and psql were still not found"
    else
        case "$LH_PM" in
            apt) HOWTO="sudo apt-get install -y postgresql postgresql-client" ;;
            dnf | yum) HOWTO="sudo $LH_PM install -y postgresql-server postgresql" ;;
            *) HOWTO="install the PostgreSQL server and client packages with your package manager" ;;
        esac
        if [ "$LH_SUDO" = "no" ]; then WHY="passwordless sudo is not available for user $LH_USER"; else WHY="no supported package manager was found"; fi
        fail "PostgreSQL server binaries were not found and cannot be installed automatically ($WHY). Run on the host as an administrator: $HOWTO  then retry."
    fi
fi
PGVER="$(pg_version_of "$PGBIN/postgres")"
info "binaries: $PGBIN (PostgreSQL $PGVER), psql: $PSQL"
PG_CTL="$PGBIN/pg_ctl"

step "Inspect cluster and port"
RUNNING=no
CUR_PORT=""
if [ -f "$DATA/postmaster.pid" ] && "$PG_CTL" -D "$DATA" status >/dev/null 2>&1; then
    RUNNING=yes
    CUR_PORT="$(sed -n 4p "$DATA/postmaster.pid")"
fi
if [ -f "$DATA/PG_VERSION" ]; then info "cluster exists in $DATA (running=$RUNNING${CUR_PORT:+ on port $CUR_PORT}); it will be kept"; else info "no cluster yet in $DATA"; fi
if [ "$RUNNING" = "yes" ] && [ "$CUR_PORT" = "$PORT" ]; then
    info "port $PORT is held by the Lakehouse cluster itself"
elif port_in_use "$PORT"; then
    WHO=""
    if command -v lsof >/dev/null 2>&1; then WHO="$(lsof -nP -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | awk 'NR==2 {print $1 " (pid " $2 ")"}')"; fi
    HINT="Choose another port with the postgres_port option."
    if [ "$INSTALLED_NOW" = "yes" ]; then HINT="The PostgreSQL package started its own default cluster. $HINT"; fi
    fail "TCP port $PORT on 127.0.0.1 is already in use by another process${WHO:+: $WHO}. $HINT"
fi

if [ ! -f "$DATA/PG_VERSION" ]; then
    step "Initialise the cluster"
    "$PGBIN/initdb" -D "$DATA" --username="$DBUSER" --pwfile="$LH_PWFILE" --auth-host=scram-sha-256 --auth-local=scram-sha-256 --encoding=UTF8 --no-locale || fail "initdb failed (see output above)"
fi
chmod 700 "$DATA"

SOCKDIR="$DATA"
if [ "${#DATA}" -gt 80 ]; then
    SOCKDIR="/tmp/lh-pg-$(id -u)"
    mkdir -p "$SOCKDIR" && chmod 700 "$SOCKDIR" || fail "cannot create socket directory $SOCKDIR"
    info "data directory path is long; unix socket directory is $SOCKDIR"
fi

step "Apply configuration"
grep -q "^include_if_exists = 'lakehouse.conf'" "$DATA/postgresql.conf" || printf "\ninclude_if_exists = 'lakehouse.conf'\n" >> "$DATA/postgresql.conf"
cat > "$DATA/lakehouse.conf" <<CONF
# Managed by Lakehouse bootstrap; rewritten on every run.
listen_addresses = '127.0.0.1'
port = $PORT
unix_socket_directories = '$SOCKDIR'
password_encryption = 'scram-sha-256'
CONF
cat > "$DATA/pg_hba.conf" <<HBA
# Managed by Lakehouse bootstrap; rewritten on every run.
# The cluster owner (this OS user) administers over the unix socket; every TCP login needs the scram-sha-256 password.
local   all   all                    peer map=lakehouse_owner
host    all   all   127.0.0.1/32     scram-sha-256
host    all   all   ::1/128          scram-sha-256
HBA
cat > "$DATA/pg_ident.conf" <<IDENT
# Managed by Lakehouse bootstrap; rewritten on every run.
lakehouse_owner   $LH_USER   $DBUSER
IDENT
info "listen_addresses=127.0.0.1 port=$PORT auth=scram-sha-256 (TCP), peer (unix socket for $LH_USER)"

step "Start PostgreSQL"
if [ "$RUNNING" = "yes" ]; then
    if [ "$CUR_PORT" = "$PORT" ]; then
        "$PG_CTL" -D "$DATA" reload || fail "pg_ctl reload failed"
        info "already running; configuration reloaded"
    else
        info "running on port $CUR_PORT; restarting on port $PORT"
        "$PG_CTL" -D "$DATA" -l "$LOG" -w -t 60 restart || { tail -n 20 "$LOG" 2>/dev/null; fail "pg_ctl restart failed (log tail above)"; }
    fi
else
    "$PG_CTL" -D "$DATA" -l "$LOG" -w -t 60 start || { tail -n 20 "$LOG" 2>/dev/null; fail "pg_ctl start failed (log tail above)"; }
fi

psql_sock() { "$PSQL" -X -q -h "$SOCKDIR" -p "$PORT" -U "$DBUSER" -d postgres -v ON_ERROR_STOP=1 "$@"; }

step "Ensure role and database"
psql_sock -tAc "select 1" >/dev/null || fail "cannot connect over the unix socket in $SOCKDIR as $LH_USER (peer authentication); see $LOG"
if [ "$(psql_sock -tAc "select 1 from pg_database where datname = '$DBNAME'")" != "1" ]; then
    psql_sock -c "create database $DBNAME owner $DBUSER" || fail "could not create database $DBNAME"
    info "created database $DBNAME"
else
    info "database $DBNAME exists"
fi
if PGPASSWORD="$PGPW" "$PSQL" -X -q -h 127.0.0.1 -p "$PORT" -U "$DBUSER" -d "$DBNAME" -tAc "select 1" >/dev/null 2>&1; then
    info "role $DBUSER accepts the Lakehouse password"
else
    info "role $DBUSER does not accept the Lakehouse password; resetting it over the unix socket"
    printf "alter role %s with password '%s';\n" "$DBUSER" "$PGPW" | psql_sock -f - >/dev/null || fail "could not reset the password of role $DBUSER"
    PGPASSWORD="$PGPW" "$PSQL" -X -q -h 127.0.0.1 -p "$PORT" -U "$DBUSER" -d "$DBNAME" -tAc "select 1" >/dev/null 2>&1 || fail "role $DBUSER still rejects the password over TCP after the reset; see $LOG"
fi

step "Restart persistence (crontab @reboot)"
BEGIN="# BEGIN lakehouse-postgres"
END="# END lakehouse-postgres"
if command -v crontab >/dev/null 2>&1; then
    TMP="$(mktemp)"
    crontab -l 2>/dev/null | awk -v b="$BEGIN" -v e="$END" '$0 == b {skip = 1; next} $0 == e {skip = 0; next} !skip' > "$TMP"
    {
        echo "$BEGIN"
        echo "@reboot LC_ALL=C '$PG_CTL' -D '$DATA' -l '$LOG' start >/dev/null 2>&1"
        echo "$END"
    } >> "$TMP"
    if crontab "$TMP" 2>/dev/null; then info "crontab block installed"; else warn "could not write the crontab; PostgreSQL will not restart after a reboot until it is started with: $PG_CTL -D $DATA -l $LOG start"; fi
    rm -f "$TMP"
else
    warn "crontab is not installed on this host; PostgreSQL will not restart after a reboot. Start it with: $PG_CTL -D $DATA -l $LOG start"
fi

SERVER_VERSION="$(psql_sock -tAc "show server_version")"
fact postgres.version "$SERVER_VERSION"
fact postgres.path "$PGBIN"
fact postgres.psql "$PSQL"
fact postgres.port "$PORT"
fact postgres.data "$DATA"
fact postgres.socket "$SOCKDIR"
fact postgres.database "$DBNAME"
fact postgres.user "$DBUSER"
ok
