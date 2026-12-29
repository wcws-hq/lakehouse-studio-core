# Managed PostgreSQL on the Ubuntu 24.04 server: packages and steps

What to install on the server before the Managed PostgreSQL features work. The application runs its own PostgreSQL cluster under its data directory; the `postgresql`
and `postgresql-contrib` packages (PostgreSQL 16) are already installed and the `postgresql` service stays disabled. Nothing here is installed by the
application, and a missing package only turns off the feature that needs it (the Managed PostgreSQL tab says which package it is missing).

Package names below were checked against Ubuntu 24.04 (noble) on packages.ubuntu.com. Run `apt-cache policy <package>` first if the server uses PGDG or a mirror.

## 1. Packages

| Feature | Package | Notes |
| --- | --- | --- |
| Contrib extensions (pg_trgm, btree_gin, btree_gist, hstore, citext, uuid-ossp, pgcrypto, pg_stat_statements) | `postgresql-contrib` | already installed |
| Extension pgvector (vector search, HNSW and IVFFlat indexes) | `postgresql-16-pgvector` | version 0.6.0 in noble |
| Extension PostGIS (also postgis_topology, postgis_raster) | `postgresql-16-postgis-3` | pulls in `postgresql-16-postgis-3-scripts` and GIS libraries |
| Extension pg_cron | `postgresql-16-cron` | needs `shared_preload_libraries`; the Extensions tab sets it and restarts after you confirm |
| Backups, WAL archiving, point-in-time recovery | `pgbackrest` | |
| Connection endpoint (pooling and TLS) | `pgbouncer` | the package starts a service of its own: disable it, see step 2 |
| Data API | PostgREST binary | no Ubuntu package, see step 3 |

```
sudo apt update
sudo apt install postgresql-16-pgvector postgresql-16-postgis-3 postgresql-16-cron pgbackrest pgbouncer
```

Install only the rows you will use. Each can be added later without touching the others.

## 2. PgBouncer: keep the packaged service off

The application starts one PgBouncer per Managed PostgreSQL instance on its own port, with its own configuration under the data directory. The service the package
installs is not used and would only listen on 6432 with the package's default file.

```
sudo systemctl disable --now pgbouncer
```

## 3. PostgREST (Data API)

One static binary, no service. The version tested with this release is 16.4.

```
cd /tmp
curl -fLO https://github.com/PostgREST/postgrest/releases/download/v16.4/postgrest-v16.4-linux-static-x86-64.tar.xz   # aarch64 server: ...-linux-static-aarch64.tar.xz
sha256sum postgrest-v16.4-linux-static-x86-64.tar.xz     # compare with the digest shown for that file on the release page
tar -xJf postgrest-v16.4-linux-static-x86-64.tar.xz
sudo install -m 0755 postgrest /usr/local/bin/postgrest
postgrest --version                                      # PostgREST 16.4
```

## 4. Check

Run these as the user that runs the application. Each must print a version:

```
pgbackrest version
pgbouncer --version
postgrest --version
/usr/lib/postgresql/16/bin/postgres --version
```

Restart nothing: the application finds the programs on `PATH` (`/usr/bin`, `/usr/local/bin`) when the page is next loaded. Open Compute > Managed PostgreSQL: the
Overview tab lists each program as Found or Not installed, with the version.

## 5. Network

By default every Managed PostgreSQL service listens on 127.0.0.1 only (PostgreSQL 54329, PgBouncer 54360, PostgREST 54390, each plus the environment's port offset
and the instance's slot). Nothing else is opened. To let other machines connect through PgBouncer (never to PostgreSQL itself), set
`LAKEHOUSE_PG_PUBLIC_BIND` to the interface address in the service environment, require TLS and add an IP allow-list in the Connect tab, then allow only
the clients' network in the firewall:

```
sudo ufw allow from 203.0.113.0/24 to any port 54360 proto tcp
```

Use the PgBouncer port of the instance as shown on the Connect tab. Do not open the PostgreSQL port (54329) or the PostgREST port (54390).

## 6. Data and backups

The backup repository of an instance is under its data directory (`data/lakebase/<instance>/backrest/repo`) by default, on the same disk as the data.
That protects against mistakes, not against losing the disk: use an S3, Azure, Google Cloud Storage or SFTP repository in the Backups tab for that, and
copy the repository passphrase somewhere safe (without it an encrypted repository cannot be read).
