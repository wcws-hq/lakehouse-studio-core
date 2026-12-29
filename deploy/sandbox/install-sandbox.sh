#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Installs (or removes) the sandbox helper that confines notebook kernels, job Python tasks, hosted apps and pip. Run it on the Linux server as root.
#
#   sudo deploy/sandbox/install-sandbox.sh --dry-run            # print everything it would change, change nothing (no root needed)
#   sudo deploy/sandbox/install-sandbox.sh                      # print the plan, ask, then apply
#   sudo deploy/sandbox/install-sandbox.sh --yes                # no question (scripts, configuration management)
#   sudo deploy/sandbox/install-sandbox.sh --uninstall [--yes]  # remove what this script installed
#
# Options (defaults match docs/deploy.md):
#   --service-user NAME        the account the platform runs as (default lakehouse); it owns the helper's socket and joins the sandbox group
#   --data-home DIR            the platform's LAKEHOUSE_HOME, where every environment keeps its state (default /srv/lakehouse/data)
#   --app-dir DIR              the checkout the platform runs from (default /srv/lakehouse/app)
#   --group NAME               the sandbox group (default lakehouse-sandbox); sandbox workspaces are owned by <service user>:<group>, mode 2770
#   --env-file FILE            the platform's settings file with secrets (default <service user's home>/.config/lakehouse-studio/env); sandboxes cannot read it
#   --ro-root DIR              another directory sandboxes may be given read-only (repeatable); the checkout's backend/app and .venv and the Python the venv uses
#                              are added by themselves
#   --api-port N               the launcher's port (default 8000), allowed to hosted apps through the optional nftables rules
#   --instance-base-port N     environment instances listen on N+1 and up (default 18000)
#   --app-port-base N          the first hosted-app port (default 8600, 100 ports, plus 1000 for each further environment)
#   --nft auto|yes|no          the optional loopback rules for hosted apps (default auto: install them when the `nft` command exists)
#   --dry-run                  show the plan, change nothing
#   --yes                      do not ask
#   --uninstall                remove the helper, its units, its config and the nft table (the group and its membership are kept, see the end of the output)
#
# What it changes (the plan printed first lists exactly these, and what is already in place is marked unchanged):
#   /usr/local/lib/lakehouse-sandbox/        the helper (root-owned, mode 0755) and the nft rules
#   /etc/systemd/system/                     lakehouse-sandbox.socket, lakehouse-sandbox@.service, and with nft: lakehouse-sandbox-anchor.service, lakehouse-sandbox-nft.service
#   /etc/lakehouse/sandbox.json              the helper's policy, generated from the options above (root-owned, 0644); the diff against an existing file is printed
#   group <group>                            created when missing; the service user is added to it (usermod -aG)
#   systemd                                  daemon-reload; the socket is enabled and started; with nft the anchor and the rules are enabled and started
#
# It never restarts the platform's own service. Group membership only reaches a running process when it starts, so at the end it tells you to run
# `sudo systemctl restart lakehouse-studio` (or your unit's name) at a moment that suits you. Until then the platform keeps working as before and sandboxed runs
# that need the new group are refused with a sentence that says so. Running it again changes nothing that is already right. It does not restart
# lakehouse-sandbox.socket when that is active (a restart would end the connections of running notebook kernels); the helper itself is read fresh by every connection.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB=/usr/local/lib/lakehouse-sandbox
UNITS=/etc/systemd/system
CONF_DIR=/etc/lakehouse
CONF="$CONF_DIR/sandbox.json"
SOCKET_UNIT=lakehouse-sandbox.socket

SERVICE_USER=lakehouse
DATA_HOME=/srv/lakehouse/data
APP_DIR=/srv/lakehouse/app
GROUP=lakehouse-sandbox
ENV_FILE=
EXTRA_RO=()
API_PORT=8000
INSTANCE_BASE=18000
APP_PORT_BASE=8600
NFT=auto
DRY=0
YES=0
UNINSTALL=0

say() { printf '%s\n' "$*"; }
die() { printf 'install-sandbox: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '5,/^set -euo/p' "${BASH_SOURCE[0]}" | sed -e '$d' -e 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --service-user) SERVICE_USER="${2:?--service-user needs a value}"; shift 2 ;;
    --data-home) DATA_HOME="${2:?--data-home needs a value}"; shift 2 ;;
    --app-dir) APP_DIR="${2:?--app-dir needs a value}"; shift 2 ;;
    --group) GROUP="${2:?--group needs a value}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?--env-file needs a value}"; shift 2 ;;
    --ro-root) EXTRA_RO+=("${2:?--ro-root needs a value}"); shift 2 ;;
    --api-port) API_PORT="${2:?--api-port needs a value}"; shift 2 ;;
    --instance-base-port) INSTANCE_BASE="${2:?--instance-base-port needs a value}"; shift 2 ;;
    --app-port-base) APP_PORT_BASE="${2:?--app-port-base needs a value}"; shift 2 ;;
    --nft) NFT="${2:?--nft needs auto, yes or no}"; shift 2 ;;
    --dry-run) DRY=1; shift ;;
    --yes|-y) YES=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
done

case "$NFT" in auto|yes|no) ;; *) die "--nft must be auto, yes or no" ;; esac
for n in "$API_PORT" "$INSTANCE_BASE" "$APP_PORT_BASE"; do
  [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -ge 1 ] && [ "$n" -le 65000 ] || die "ports must be whole numbers between 1 and 65000 (got: $n)"
done
[[ "$SERVICE_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "--service-user must be an account name"
[[ "$GROUP" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "--group must be a group name"
for p in "$DATA_HOME" "$APP_DIR"; do
  [[ "$p" =~ ^/[A-Za-z0-9_.+@/-]+$ ]] && [ "$p" != "/" ] || die "paths may use only letters, digits and _ . + @ - (got: $p)"
done

IS_ROOT=0; [ "$(id -u)" = 0 ] && IS_ROOT=1
if [ "$DRY" = 0 ] && [ "$IS_ROOT" = 0 ]; then die "run as root (sudo), or add --dry-run to see the plan without changing anything"; fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

WARNINGS=()
warn() { WARNINGS+=("$*"); }
CHANGES=()     # human lines of what will change
APPLY=()       # shell function names to run, in order

have() { command -v "$1" >/dev/null 2>&1; }

# ----------------------------------------------------------------------------------------------------------------- uninstall

if [ "$UNINSTALL" = 1 ]; then
  say "Lakehouse Studio sandbox helper: uninstall plan"
  say
  for f in "$UNITS/lakehouse-sandbox.socket" "$UNITS/lakehouse-sandbox@.service" "$UNITS/lakehouse-sandbox-anchor.service" "$UNITS/lakehouse-sandbox-nft.service" \
           "$LIB/lakehouse-sandbox-helper" "$LIB/bind-port" "$LIB/lakehouse-sandbox.nft" "$CONF"; do
    if [ -e "$f" ]; then say "  remove   $f"; else say "  absent   $f"; fi
  done
  [ -d "$LIB" ] && say "  remove   $LIB (if empty afterwards)"
  have systemctl && running="$(systemctl list-units --plain --no-legend --no-pager 'lakehouse-sbx-*.service' 2>/dev/null | wc -l | tr -d ' ')" || running=0
  if [ "${running:-0}" -gt 0 ]; then say "  note     $running sandboxed run(s) are going; they keep running until they end (stop them from the platform first for a clean cut)"; fi
  say "  stop     $SOCKET_UNIT and the nft/anchor units, delete the nft table inet lakehouse_sandbox"
  say "  keep     group $GROUP and the membership of $SERVICE_USER (files in workspaces are group-owned; remove with: sudo gpasswd -d $SERVICE_USER $GROUP; sudo groupdel $GROUP)"
  say "  keep     the platform and its data, untouched. Set execution_sandbox to best_effort in Settings first if the platform should keep running user code unsandboxed."
  [ "$DRY" = 1 ] && { say; say "Dry run: nothing was changed."; exit 0; }
  if [ "$YES" = 0 ]; then
    printf '\nRemove these? [y/N] '; read -r answer; [ "$answer" = y ] || [ "$answer" = Y ] || die "cancelled"
  fi
  if have systemctl; then
    systemctl disable --now lakehouse-sandbox-nft.service lakehouse-sandbox-anchor.service "$SOCKET_UNIT" 2>/dev/null || true
  fi
  have nft && nft delete table inet lakehouse_sandbox 2>/dev/null || true
  rm -f "$UNITS/lakehouse-sandbox.socket" "$UNITS/lakehouse-sandbox@.service" "$UNITS/lakehouse-sandbox-anchor.service" "$UNITS/lakehouse-sandbox-nft.service"
  rm -f "$LIB/lakehouse-sandbox-helper" "$LIB/bind-port" "$LIB/lakehouse-sandbox.nft" "$CONF" /run/lakehouse-sandbox/caps.json
  rmdir "$LIB" 2>/dev/null || true
  rmdir "$CONF_DIR" 2>/dev/null || true
  have systemctl && systemctl daemon-reload
  say "Removed. Group $GROUP was kept."
  exit 0
fi

# ----------------------------------------------------------------------------------------------------------------- checks

[ "$(uname -s)" = Linux ] || die "this runs on the Linux server, not on $(uname -s)"
have systemctl || die "systemd is required (systemctl was not found)"
have python3 || die "python3 is required for the helper (the standard library is enough; Ubuntu has it)"
[ "$(stat -fc %T /sys/fs/cgroup 2>/dev/null)" = cgroup2fs ] || die "cgroup v2 is required (the memory, process and CPU limits need it); /sys/fs/cgroup is not cgroup2"
SYSTEMD_VERSION="$(systemctl --version | awk 'NR==1{print $2}')"
[[ "$SYSTEMD_VERSION" =~ ^[0-9]+$ ]] || die "could not read the systemd version"
[ "$SYSTEMD_VERSION" -ge 247 ] || die "systemd $SYSTEMD_VERSION is too old (247 or newer is needed for ProtectProc and IPAddressDeny on units)"
id -u "$SERVICE_USER" >/dev/null 2>&1 || die "the service user '$SERVICE_USER' does not exist. Create it first, or pass --service-user (see docs/deploy.md, Run as a service)"
[ "$(id -u "$SERVICE_USER")" != 0 ] || die "the service user must not be root"
[ -d "$UNITS" ] || die "$UNITS does not exist"
SERVICE_HOME="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
[ -n "$ENV_FILE" ] || ENV_FILE="$SERVICE_HOME/.config/lakehouse-studio/env"
[ -d "$DATA_HOME" ] || warn "$DATA_HOME does not exist yet (the platform creates it on first start); the helper config is written for that path anyway"
[ -d "$APP_DIR/backend" ] || warn "$APP_DIR/backend does not exist; check --app-dir. The Python environment cannot be inspected, so its folders are not added to the config"
LANDLOCK=0
if [ "$SYSTEMD_VERSION" -lt 249 ] || ! systemctl --version | grep -Fq '+BPF_FRAMEWORK'; then
  LANDLOCK=1
  have cc || die "Hosted app TCP isolation needs a C compiler and Linux 6.7+ headers. Run ./install.sh --ubuntu-extras first."
fi

NFT_ON=0
case "$NFT" in
  yes) have nft || die "--nft yes needs the nft command (apt install nftables)"; NFT_ON=1 ;;
  auto) have nft && NFT_ON=1 || true ;;
esac

# ----------------------------------------------------------------------------------------------------------------- render

mkdir -p "$STAGE/lib" "$STAGE/units"
if [ "$LANDLOCK" = 1 ]; then
  say "Hosted app TCP ports: Linux Landlock (systemd lacks native bind filtering)"
  cc -O2 -static -Wall -Wextra -Werror "$SRC/bind-port.c" -o "$STAGE/lib/bind-port" || die "Install build-essential and Linux 6.7+ headers for Landlock TCP support."
  "$STAGE/lib/bind-port" 0 /usr/bin/true || die "This host requires Landlock ABI 4 or newer. Enable Landlock on Linux 6.7+."
  sed 's/^LANDLOCK_BIND = False$/LANDLOCK_BIND = True/' "$SRC/lakehouse-sandbox-helper" > "$STAGE/lib/lakehouse-sandbox-helper"
else
  cp "$SRC/lakehouse-sandbox-helper" "$STAGE/lib/lakehouse-sandbox-helper"
fi
sed "s/@SERVICE_USER@/$SERVICE_USER/g" "$SRC/lakehouse-sandbox.socket" > "$STAGE/units/lakehouse-sandbox.socket"
cp "$SRC/lakehouse-sandbox@.service" "$STAGE/units/lakehouse-sandbox@.service"
if [ "$NFT_ON" = 1 ]; then
  cp "$SRC/lakehouse-sandbox-anchor.service" "$SRC/lakehouse-sandbox-nft.service" "$STAGE/units/"
  app_ports=""
  for k in 0 1 2 3 4 5 6 7 8 9; do
    low=$((APP_PORT_BASE + k * 1000)); high=$((low + 99))
    [ "$high" -le 65535 ] || break
    app_ports="${app_ports:+$app_ports, }$low-$high"
  done
  sed -e "s/^define api_ports = .*/define api_ports = { $API_PORT }/" \
      -e "s/^define instance_ports = .*/define instance_ports = { $((INSTANCE_BASE + 1))-$((INSTANCE_BASE + 999)) }/" \
      -e "s/^define app_ports = .*/define app_ports = { $app_ports }/" \
      "$SRC/lakehouse-sandbox.nft" > "$STAGE/lib/lakehouse-sandbox.nft"
fi

PY_INFO=""
VENV_PY="$APP_DIR/backend/.venv/bin/python"
if [ -x "$VENV_PY" ]; then
  # The interpreter's real folders, and the folders that hold links on the way to it: a venv's python points at a versioned alias directory of a uv-managed
  # Python, and a sandbox that has only the real folder cannot follow the alias (same walk as backend/app/sandbox/policy.py symlink_dirs).
  PY_INFO="$("$VENV_PY" - 2>/dev/null <<'PY'
import os, sys
print(sys.base_prefix)
print(os.path.dirname(os.path.realpath(sys.executable)))
todo = [p for p in os.path.abspath(sys.executable).split(os.sep) if p]
resolved = os.sep
for _ in range(64):
    if not todo:
        break
    part = todo.pop(0)
    if part == "..":
        resolved = os.path.dirname(resolved)
        continue
    candidate = os.path.join(resolved, part)
    if os.path.islink(candidate):
        print(resolved)
        target = os.readlink(candidate)
        todo = [p for p in target.split(os.sep) if p] + todo
        resolved = os.sep if os.path.isabs(target) else resolved
    else:
        resolved = candidate
PY
)" \
    || warn "could not run $VENV_PY; the Python it uses is not added to the config (add it with --ro-root)"
else
  warn "$VENV_PY is missing (run make install first); kernels cannot start until the config knows the Python environment, run this script again then"
fi

export SERVICE_USER GROUP DATA_HOME APP_DIR ENV_FILE SERVICE_HOME PY_INFO
EXTRA_RO_JOINED="$(printf '%s\n' "${EXTRA_RO[@]:-}")"
export EXTRA_RO_JOINED
python3 - > "$STAGE/sandbox.json" <<'PY'
import json
import os

E = os.environ
data, app, home = E["DATA_HOME"].rstrip("/"), E["APP_DIR"].rstrip("/"), E["SERVICE_HOME"].rstrip("/")
venv = f"{app}/backend/.venv"
# /usr/local/lib is NOT a system folder: a uv-managed Python lives in /usr/local/lib/uv-python on a provisioned server and must be allowed explicitly (a bare "/usr" prefix hid it)
outside_system = lambda p: p and p not in ("/usr", "/usr/local", "/usr/local/lib") and not any(p == r or p.startswith(r + "/") for r in ("/usr/bin", "/usr/sbin", "/usr/lib", "/usr/libexec", "/usr/share", "/bin", "/lib", "/lib64", "/sbin"))
python_dirs = [p for p in dict.fromkeys(E["PY_INFO"].split("\n")) if outside_system(p) and not (p == venv or p.startswith(venv + "/"))]
python_dirs = [p for p in python_dirs if not any(p != q and p.startswith(q + "/") for q in python_dirs)]  # a folder inside another one listed adds nothing
extra = [p.rstrip("/") for p in E["EXTRA_RO_JOINED"].split("\n") if p.strip()]
rw = [f"{data}/sandbox", f"{data}/apps", f"{data}/envs/*/sandbox", f"{data}/envs/*/apps"]
ro = [venv, f"{app}/backend/app", *python_dirs, *extra, f"{data}/sandbox", f"{data}/envs/*/sandbox"]
deny = [data, f"{app}/backend/data", f"{app}/backend/warehouse.duckdb"]
if home not in ("", "/") and os.path.isdir(home):
    deny.append(home)
env_file = E["ENV_FILE"]
if env_file and not any(env_file == d or env_file.startswith(d + "/") for d in deny):
    deny.append(env_file)
builtin = ("/srv", "/opt", "/mnt", "/media", "/var/lib", "/var/backups", "/var/mail", "/var/spool", "/var/tmp", "/var/log", "/run", "/home", "/root")
never = {"/", "/usr", "/etc", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/proc", "/sys", "/dev", "/tmp", "/var"}
hide = []
for path in (data, app, home):
    if not path or path == "/" or any(path == b or path.startswith(b + "/") for b in builtin):
        continue
    parts = [p for p in path.split("/") if p]
    top = "/" + parts[0]
    if top in never and len(parts) > 1:
        top = "/" + "/".join(parts[:2])
    if top not in never and top not in hide:
        hide.append(top)
config = {
    "service_user": E["SERVICE_USER"], "sandbox_group": E["GROUP"], "data_roots": [data], "rw_roots": rw,
    "exec_roots": ["/usr/bin", "/bin", "/usr/local/bin", venv, *python_dirs, *extra],
    "ro_roots": ro, "deny_roots": deny, "hide": hide,
    "max": {"memory_mb": 16384, "tasks": 4096, "cpu_percent": 800, "runtime_seconds": 0, "open_files": 65536, "file_mb": 16384, "scratch_mb": 262144},
    "max_units": 96, "slice": "lakehouse-sandbox.slice",
}
print(json.dumps(config, indent=2))
PY

# ----------------------------------------------------------------------------------------------------------------- plan

say "Lakehouse Studio sandbox helper: install plan"
say "  service user  $SERVICE_USER      sandbox group  $GROUP      data home  $DATA_HOME      app dir  $APP_DIR"
say "  systemd       $SYSTEMD_VERSION      nft rules  $([ "$NFT_ON" = 1 ] && echo yes || echo no)"
say

plan_file() { # src dst mode
  local src="$1" dst="$2" mode="$3"
  if [ -f "$dst" ] && cmp -s "$src" "$dst" && [ "$(stat -c %a "$dst")" = "$(printf '%o' "$((8#$mode))")" ] && [ "$(stat -c %U "$dst")" = root ]; then
    say "  unchanged  $dst"
  elif [ -f "$dst" ]; then
    say "  update     $dst"; CHANGES+=("$dst")
  else
    say "  create     $dst"; CHANGES+=("$dst")
  fi
}
if [ "$LANDLOCK" = 1 ]; then plan_file "$STAGE/lib/bind-port" "$LIB/bind-port" 0755; fi
plan_file "$STAGE/lib/lakehouse-sandbox-helper" "$LIB/lakehouse-sandbox-helper" 0755
[ "$NFT_ON" = 1 ] && plan_file "$STAGE/lib/lakehouse-sandbox.nft" "$LIB/lakehouse-sandbox.nft" 0644
for u in lakehouse-sandbox.socket lakehouse-sandbox@.service; do plan_file "$STAGE/units/$u" "$UNITS/$u" 0644; done
if [ "$NFT_ON" = 1 ]; then for u in lakehouse-sandbox-anchor.service lakehouse-sandbox-nft.service; do plan_file "$STAGE/units/$u" "$UNITS/$u" 0644; done; fi
plan_file "$STAGE/sandbox.json" "$CONF" 0644
if [ -f "$CONF" ] && ! cmp -s "$STAGE/sandbox.json" "$CONF"; then
  say; say "  changes to $CONF:"
  diff -u "$CONF" "$STAGE/sandbox.json" | sed 's/^/    /' || true
  say
fi

GROUP_EXISTS=0; getent group "$GROUP" >/dev/null 2>&1 && GROUP_EXISTS=1
if [ "$GROUP_EXISTS" = 1 ]; then say "  unchanged  group $GROUP exists"; else say "  create     group $GROUP (system group)"; CHANGES+=("group"); fi
MEMBER=0; id -nG "$SERVICE_USER" | tr ' ' '\n' | grep -qx "$GROUP" && MEMBER=1
if [ "$MEMBER" = 1 ]; then say "  unchanged  $SERVICE_USER is a member of $GROUP"; else say "  add        $SERVICE_USER to group $GROUP (takes effect when the platform service restarts)"; CHANGES+=("member"); fi
SOCKET_ACTIVE=0; systemctl is-active --quiet "$SOCKET_UNIT" 2>/dev/null && SOCKET_ACTIVE=1
if [ "$SOCKET_ACTIVE" = 1 ]; then say "  unchanged  $SOCKET_UNIT is running"; else say "  start      $SOCKET_UNIT (enabled at boot)"; CHANGES+=("socket"); fi
if [ "$NFT_ON" = 1 ]; then
  systemctl is-active --quiet lakehouse-sandbox-nft.service 2>/dev/null && say "  unchanged  lakehouse-sandbox-nft.service is loaded" || { say "  start      lakehouse-sandbox-anchor.service and lakehouse-sandbox-nft.service (enabled at boot)"; CHANGES+=("nft"); }
fi
say "  never      restart the platform's own service"
for w in "${WARNINGS[@]:-}"; do [ -n "$w" ] && say "  warning    $w"; done
say

if [ "$DRY" = 1 ]; then say "Dry run: nothing was changed."; exit 0; fi
if [ "${#CHANGES[@]}" = 0 ]; then say "Everything is already in place."; fi
if [ "$YES" = 0 ] && [ "${#CHANGES[@]}" -gt 0 ]; then
  printf 'Apply these changes? [y/N] '; read -r answer; [ "$answer" = y ] || [ "$answer" = Y ] || die "cancelled"
fi

# ----------------------------------------------------------------------------------------------------------------- apply

install -d -m 0755 -o root -g root "$LIB" "$CONF_DIR"
if [ "$LANDLOCK" = 1 ]; then install -m 0755 -o root -g root "$STAGE/lib/bind-port" "$LIB/bind-port"; fi
install -m 0755 -o root -g root "$STAGE/lib/lakehouse-sandbox-helper" "$LIB/lakehouse-sandbox-helper"
[ "$NFT_ON" = 1 ] && install -m 0644 -o root -g root "$STAGE/lib/lakehouse-sandbox.nft" "$LIB/lakehouse-sandbox.nft"
install -m 0644 -o root -g root "$STAGE/sandbox.json" "$CONF"
[ "$GROUP_EXISTS" = 1 ] || groupadd --system "$GROUP"
[ "$MEMBER" = 1 ] || usermod -aG "$GROUP" "$SERVICE_USER"
UNIT_CHANGED=0
for u in lakehouse-sandbox.socket lakehouse-sandbox@.service; do
  cmp -s "$STAGE/units/$u" "$UNITS/$u" 2>/dev/null || UNIT_CHANGED=1
  install -m 0644 -o root -g root "$STAGE/units/$u" "$UNITS/$u"
done
if [ "$NFT_ON" = 1 ]; then
  for u in lakehouse-sandbox-anchor.service lakehouse-sandbox-nft.service; do install -m 0644 -o root -g root "$STAGE/units/$u" "$UNITS/$u"; done
fi
systemctl daemon-reload
if [ "$SOCKET_ACTIVE" = 1 ]; then
  [ "$UNIT_CHANGED" = 0 ] || say "note: the socket unit file changed; it is not restarted so running kernels keep their connections. Restart it when nothing is running: sudo systemctl restart $SOCKET_UNIT"
else
  systemctl enable --now "$SOCKET_UNIT"
fi
if [ "$NFT_ON" = 1 ]; then
  systemctl enable lakehouse-sandbox-anchor.service lakehouse-sandbox-nft.service >/dev/null 2>&1
  systemctl start lakehouse-sandbox-anchor.service
  systemctl restart lakehouse-sandbox-nft.service || die "Could not load sandbox nftables rules. Check lakehouse-sandbox-nft.service."
  nft list chain inet lakehouse_sandbox input >/dev/null || die "Sandbox inbound rules are missing."
fi

# ----------------------------------------------------------------------------------------------------------------- verify

say
say "Checking the helper"
if [ "$LANDLOCK" = 1 ]; then
  # Test the installed launcher under the same syscall allowlist as hosted apps.
  systemd-run --quiet --pipe --wait -p DynamicUser=yes -p NoNewPrivileges=yes \
    -p 'SystemCallFilter=@system-service landlock_create_ruleset landlock_add_rule landlock_restrict_self' \
    /usr/bin/python3 -I - "$LIB/bind-port" <<'PY'
import socket, subprocess, sys
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 0))
    port = str(listener.getsockname()[1])
subprocess.run([sys.argv[1], port, sys.executable, "-I", "-c", """
import socket, sys
with socket.socket() as app:
    app.bind(('127.0.0.1', int(sys.argv[1])))
    app.listen()
    with socket.socket() as other:
        try:
            other.bind(('127.0.0.1', 0))
        except PermissionError:
            print('  TCP bind policy: assigned port allowed, additional port denied')
        else:
            raise SystemExit('Hosted app TCP port restriction was not enforced')
""", port], check=True)
PY
fi
"$LIB/lakehouse-sandbox-helper" check-config >/dev/null && say "  config       ok ($CONF)" || die "the helper rejects $CONF; run: $LIB/lakehouse-sandbox-helper check-config"
reply="$(runuser -u "$SERVICE_USER" -- python3 - 2>&1 <<'PY' || true
import json, socket
s = socket.socket(socket.AF_UNIX)
s.settimeout(40)
try:
    s.connect("/run/lakehouse-sandbox/helper.sock")
    s.sendall(b'{"v":1,"op":"ping"}\n')
    data = b""
    while not data.endswith(b"\n"):
        chunk = s.recv(65536)
        if not chunk:
            break
        data += chunk
    reply = json.loads(data)
    if not reply.get("ok"):
        print("refused: " + str(reply.get("error")))
    else:
        caps = reply["capabilities"]
        print("ok helper " + str(reply.get("helper")) + " systemd " + str(reply.get("systemd")))
        for key in sorted(caps):
            print(f"  {key:20} {'yes' if caps[key] else 'NO'}")
        for w in reply.get("warnings", []):
            print("  note: " + w)
except Exception as e:
    print("failed: " + repr(e))
PY
)"
say "  ping as $SERVICE_USER: $reply"
case "$reply" in ok*) ;; *) warn "the helper did not answer a ping from $SERVICE_USER; check: systemctl status $SOCKET_UNIT, journalctl -t lakehouse-sandbox" ;; esac
for w in "${WARNINGS[@]:-}"; do [ -n "$w" ] && say "warning: $w"; done

say
say "Next steps"
if [ "$MEMBER" = 0 ]; then
  say "  1. Restart the platform so it picks up the new group (the installer did not touch it):  sudo systemctl restart lakehouse-studio"
else
  say "  1. $SERVICE_USER was already in $GROUP; no restart is needed unless the platform started before the group existed."
fi
say "  2. Settings, Compute, Sandbox shows the state; with execution_sandbox on auto the platform now runs kernels, job Python tasks and apps in sandboxes."
say "  3. To see what a sandbox can and cannot do on this machine:  sudo $SRC/../../scripts/vm_sandbox_selftest.sh"
