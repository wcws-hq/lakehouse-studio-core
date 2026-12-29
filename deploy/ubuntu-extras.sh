#!/usr/bin/env bash
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

# Called by install.sh after confirmation. Only system package changes need sudo.
set -euo pipefail
. /etc/os-release
[ "$ID:$VERSION_ID" = ubuntu:24.04 ] || { echo 'Ubuntu 24.04 required' >&2; exit 2; }
case "$(dpkg --print-architecture)" in
  amd64) arch=x86-64; digest=b47ecc82fce1dcebbbc4183d839e52f07f7630c9d7ad0f54db753d1939299354 ;;
  arm64) arch=aarch64; digest=bf544f94f305a1ff37d82f5ef1298d584f1f98b51dfd8182d1437a02073d8731 ;;
  *) echo 'PostgREST requires amd64 or arm64' >&2; exit 2 ;;
esac
installed() { [ "$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null || true)" = 'install ok installed' ]; }
packages() { sudo env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=180 install --no-upgrade -y "$@"; }
sudo apt-get update
packages build-essential linux-libc-dev nftables curl ca-certificates xz-utils openjdk-17-jdk-headless postgresql-common

# Studio supervises its own processes. Do not stop or reconfigure an existing service.
if ! installed pgbouncer; then
  # Inspect unit files rather than the running manager, including during image builds.
  units=$(systemctl --root=/ list-unit-files --no-legend | awk '$1 == "pgbouncer.service" {print $1}')
  if [ -z "$units" ]; then
    sudo systemctl --root=/ mask pgbouncer.service
  fi
fi
# Override cluster creation only during this package transaction.
conf=
work=$(mktemp -d)
cleanup() {
  rm -rf "$work"
  if [ -n "$conf" ]; then sudo rm -f "$conf"; fi
}
trap cleanup EXIT
if ! installed postgresql-16; then
  sudo install -d /etc/postgresql-common/createcluster.d
  conf=$(sudo mktemp /etc/postgresql-common/createcluster.d/zz-studio-XXXXXXXX.conf)
  echo 'create_main_cluster = false' | sudo tee "$conf" >/dev/null
fi
packages postgresql-16 postgresql-contrib postgresql-16-pgvector postgresql-16-postgis-3 postgresql-16-cron pgbackrest pgbouncer
if [ -n "$conf" ]; then sudo rm -f "$conf"; conf=; fi

if ! command -v postgrest >/dev/null; then
  asset=postgrest-v16.4-linux-static-$arch.tar.xz
  curl --fail --silent --show-error --location --proto '=https' "https://github.com/PostgREST/postgrest/releases/download/v16.4/$asset" -o "$work/$asset"
  (cd "$work"; echo "$digest  $asset" | sha256sum --check -; tar -xJf "$asset" postgrest)
  sudo install -o root -g root -m 0755 "$work/postgrest" /usr/local/bin/postgrest
fi
postgrest --version
pgbouncer --version | sed -n '1p'
/usr/lib/postgresql/16/bin/pg_ctl --version
javac -version
jar --version
