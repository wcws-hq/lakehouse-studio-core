# Engines

An engine executes SQL and exposes its catalog. Every engine implements the `Engine` protocol in `base.py` and registers by name; routers only call `get_engine(name)`.

| Name | What it is | Where state lives |
| --- | --- | --- |
| `duckdb` | Embedded DuckDB, the default | `backend/warehouse.duckdb` |
| `postgres` | PostgreSQL through psycopg 3 | managed cluster in `backend/data/postgres/`, or any external server |
| `spark` | Apache Spark in local mode with Delta Lake | `backend/data/spark/` (warehouse, Derby metastore, jar cache) |
| `chdb` | chDB, ClickHouse running inside the API process | `backend/data/lake/chdb/` |
| `uc` | Unity Catalog (OSS) server managed as a sidecar, queried through DuckDB | `backend/data/lake/uc/` |

Connection settings for postgres and spark are stored in `backend/data/compute.sqlite` (mode 600). Edit them on the Engines page or with `PUT /api/engines/{name}/config`. The stored Postgres password is never returned by the API.

## API

- `GET /api/engines` lists engines with `status` (`ready`, `stopped`, `unreachable`, `unavailable`), `detail`, `version`, `latency_ms`, settings and a generated dbt profile.
- `GET /api/engines/{name}`, `POST /api/engines/{name}/test` (try unsaved settings), `PUT /api/engines/{name}/config`, `POST /api/engines/{name}/start`, `POST /api/engines/{name}/stop`.
- Run SQL with `POST /api/sql/execute` and `"engine": "postgres"` or `"engine": "spark"`. Postgres starts its managed cluster on demand; Spark starts its session on the first statement (a few seconds, and about a minute the very first time while Delta jars download from Maven Central).
- `POST /api/warehouses/{id}/execute` runs a statement through a SQL warehouse bound to an engine.

## PostgreSQL

Default is a managed local cluster: `initdb` creates `backend/data/postgres/cluster`, the server listens on `127.0.0.1:54329` only, authentication is scram with a generated password, and the database `lakehouse` is created on first start. It needs the server binaries (`initdb`, `pg_ctl`) from a PostgreSQL install, for example `brew install postgresql@17`; the engine reports `unavailable` with that hint when they are missing. Turn off "Managed local cluster" to point at an external server; the app then never starts or stops it. The server's host is judged by `app/netsafe.py` when saved and tested (link-local and cloud metadata addresses are refused; a server on your LAN or this machine is fine), and every connection goes to the address that passed.

Statements never run as that superuser. `execute` logs in as the sandbox role `lakehouse_sql` (`pg_sandbox.py`: `LOGIN` only, a member of no role, session limits in the startup options, a client-side deadline, the extension guard); platform code (`app/lakebase/sql.py`, backups, extensions, the metadata calls below) keeps the cluster role. The sandbox password is generated on first use and sealed next to the cluster role's in `compute.sqlite`; neither is returned by the API. An external server keeps running statements as the role you configure. `app/lakebase/rotation.py` replaces the passwords a person's statement could have read before this role existed. See `docs/managed-postgresql.md`, "Which role runs your SQL".

## PostgreSQL on worker hosts

`remote_postgres.py` registers one engine `postgres:<host name>` for every SSH host whose worker has the postgres component (bootstrap installs a user-owned cluster under `$HOME/.lakehouse/postgres` on the host, scram on 127.0.0.1 only). Queries go through an SSH port forward (`app.cloud.ssh.open_tunnel`, purpose `engine`) and psycopg with the password the bootstrap stored encrypted in the cloud store; the SSH session and tunnel reconnect on demand. Result shaping, row limits and the catalog calls are those of the local PostgreSQL engine. `GET /api/engines/postgres:<host>` reports `ready`, `stopped` (tunnel closed by Stop) or `unreachable` with the stage that failed: SSH unreachable, host key problem, SSH authentication, PostgreSQL not listening, or PostgreSQL password rejected. Settings are managed by the host: change them by re-running the postgres bootstrap on the host page. Deleting the host removes the engine.

## Spark with Delta Lake

Needs Java 17 or newer that includes the `jdk.incubator.vector` module (pyspark 4.x passes `--add-modules` for it). The engine searches `JAVA_HOME`, `java` on the PATH, `/Library/Java/JavaVirtualMachines` and `/usr/lib/jvm`, and reports `unavailable` if none qualifies. Some bundled JDKs, such as the one inside Android Studio, lack that module; install a full JDK, for example `brew install --cask temurin@17`.

Tables are Delta by default (`spark.sql.sources.default=delta`). Table metadata is in an embedded Derby metastore, which admits one JVM at a time: stop the engine before running dbt with the session method, and the other way round.

## dbt profiles

The dbt project in `backend/dbt_project` uses the profile `lakehouse`. Add one output per engine under `outputs:` in `profiles.yml` and select it with `--target`. The Engines page shows each snippet for your current settings; the defaults are below. Adapters `dbt-postgres` and `dbt-spark[session]` are installed in the backend environment.

### Postgres

```yaml
lakehouse:
  outputs:
    postgres:
      type: postgres
      host: 127.0.0.1
      port: 54329
      user: lakehouse_sql
      password: "{{ env_var('POSTGRES_PASSWORD') }}"
      dbname: lakehouse
      schema: analytics
      threads: 4
```

Start the engine first, then run with the stored password:

```sh
export POSTGRES_PASSWORD=$(sqlite3 backend/data/compute.sqlite "select json_extract(config,'$.password') from engine_config where name='postgres'")
dbt run --target postgres --project-dir backend/dbt_project --profiles-dir backend/dbt_project
```

### Spark with Delta

```yaml
lakehouse:
  outputs:
    spark:
      type: spark
      method: session
      schema: analytics
      host: NA
      threads: 1
      server_side_parameters:
        "spark.jars.packages": "io.delta:delta-spark_4.2_2.13:4.4.1"
        "spark.jars.ivySettings": "<repo>/backend/data/spark/ivysettings.xml"
        "spark.jars.ivy": "<repo>/backend/data/spark/ivy"
        "spark.sql.extensions": "io.delta.sql.DeltaSparkSessionExtension"
        "spark.sql.catalog.spark_catalog": "org.apache.spark.sql.delta.catalog.DeltaCatalog"
        "spark.sql.sources.default": "delta"
        "spark.sql.warehouse.dir": "<repo>/backend/data/spark/warehouse"
        "spark.hadoop.javax.jdo.option.ConnectionURL": "jdbc:derby:;databaseName=<repo>/backend/data/spark/metastore;create=true"
        "spark.sql.shuffle.partitions": "8"
```

Set `+file_format: delta` on models, stop the Spark engine, set `JAVA_HOME` to a JDK that has `jdk.incubator.vector`, then `dbt run --target spark`. Tables created this way appear in the engine's catalog, for example `select * from analytics.my_model`.

## Delta tables on DuckDB

Delta tables are written by delta-rs (`deltalake`) under `backend/data/lake/delta/<catalog>/<schema>/<table>` and published in DuckDB as `create view ... as select * from delta_scan('<path>')`. The registry in `backend/data/lake/lake.sqlite` makes the catalog show them as tables. DuckDB only reads them (its `delta` extension is installed on first use); every write goes through delta-rs inside `duckdb_lock()`.

- Create from the catalog (Create, Delta table: from a query or an uploaded CSV, JSON or Parquet file), with `POST /api/delta/tables`, or in the SQL editor with `CREATE TABLE schema.t USING DELTA AS SELECT ...`. `Convert to Delta` (table actions menu, `POST /api/delta/convert`) writes an existing table, for example one built by dbt, as Delta in place or as a copy. dbt rebuilds an in-place conversion as a plain table on its next run.
- Read history with `GET /api/delta/table/<c>/<s>/<t>/history`; read earlier versions with `FROM t VERSION AS OF 3`, `FROM t TIMESTAMP AS OF '2026-10-14 10:00:00'` (UTC when no zone is given) or `FROM t@v3`. The rewrite to `delta_scan(path, version = n)` is done with sqlglot in `app/lake/sqlrewrite.py`.
- `INSERT INTO`, `UPDATE` and `DELETE` on a Delta table in the SQL editor run as Delta commits. The API adds `write` (append or overwrite, optional schema evolution), `merge`, `optimize` (compact or z-order), `vacuum` (dry run by default), `restore`, `columns` (add a column), `properties` (for example `delta.enableChangeDataFeed`) and `changes` (change data feed).

## chDB

`chdb` is ClickHouse in process. ClickHouse databases appear as schemas of one catalog named `chdb`; statements are rewritten so the explorer's three-part names and plain `CREATE TABLE` work (tables get `MergeTree`). Start and Stop open and close the session.

## Unity Catalog (OSS)

`uc` runs the open source Unity Catalog server (`io.unitycatalog:unitycatalog-server` 0.7.0) as a detached subprocess on `127.0.0.1:8085`, with Java 17 or newer (Temurin 17 is preferred). The project ships no server tarball, so Start installs it: the Coursier launcher is downloaded from its GitHub release and verified against a pinned SHA-256, then resolves the server and its dependencies from Maven Central (about a minute the first time). State lives in `backend/data/lake/uc/`.

- UC 0.7 has no bind address option and its URL transcoder listens on every interface, so the server is started with a small Java agent (`app/lake/uc_agent/LoopbackAgent.java`, compiled once with the JDK's `javac`; a JRE alone is not enough) that rebinds it to `127.0.0.1`. Start checks the port from this machine's LAN addresses and stops the server if it answers there; a server started by an older build is restarted on the next Start. Authorization stays off, so any local process can call it directly.
- Manage it from Catalog, Unity Catalog (OSS) (`/catalog/uc`) or the Engines page. The REST API is proxied server-side at `/api/uc/<catalogs|schemas|tables|volumes|functions|models|permissions>`; `POST /api/uc/create-table` creates an external Delta table under `data/lake/uc/tables`.
- Choose "Unity Catalog (OSS)" in the catalog explorer's engine picker to browse it. Tables created there are external Delta tables; queries run in an in-memory DuckDB that reads them with `delta_scan`, so `VERSION AS OF`, `INSERT INTO` and the Delta tab (history, merge, optimize, vacuum, restore) work on them too. Volumes are UC managed volumes on local storage. Renaming tables is not supported by UC OSS.

## Document functions

`ai_extract`, `ai_classify`, `ai_parse_document`, `ai_parse_document_text`, `ai_decide`, `ai_generate` and the Databricks text functions (`ai_query`, `ai_gen`, `ai_summarize`, `ai_translate`, `ai_analyze_sentiment`, `ai_fix_grammar`, `ai_mask`, `ai_similarity`) are Python UDFs registered once on the DuckDB instance (the anchor connection) with a TEMP macro per statement that carries the statement's id (`app/docintel/sqlfuncs/duckdb_udfs.py`). Only DuckDB hosts them; the other engines (including Unity Catalog OSS) get constant-argument calls computed before the statement is sent and a clear error for calls over columns (`app/docintel/sqlfuncs/prepare.py`, called by `GovernedEngine`). Every statement has a cancel token (`app/engines/statement.py`): a client's Cancel (`POST /api/sql/cancel` with the `run_id` it sent), the statement time limit and a closed dbt connection stop DuckDB and the calls waiting on models. `docs/docintel-sql.md` is the user documentation.

The table functions `vector_search` and `ai_forecast` cannot be UDFs (DuckDB cannot be given a Python table function or a relation). `duckdb_engine.run_statement` hands every statement to `app/docintel/sqlfuncs/tablefns.py`, which rewrites a call in `FROM` after governance planned the text (so row filters and masks already apply): `vector_search` becomes a subquery over the UDF `__vector_search` (typed by the columns of the AI Search index), `ai_forecast((SELECT ...), ...)` reads its subquery on the statement's own connection, forecasts it in Python and reads the result as a registered relation. Databricks' `TABLE(x)` is turned into that subquery by `dbsql.translate` before governance. Other engines refuse both (`prepare.py`).

`secret(scope, key)` rides the same mechanism with its own rules. `GovernedEngine` runs `secretgate.inspect` on the final text before the engine sees it: both arguments must be string literals, a statement that writes may call it only inside `sha`, `sha1`, `sha2`, `sha256`, `sha512`, `md5` or `aes_encrypt` (those calls are renamed `__secret_hashed`; any other call in a statement that writes refuses at run time, which also catches a secret reached through a view), and an engine that is not DuckDB refuses the call, because the only way to give it the value would be to put it into the statement text. The UDF asks the statement's caller (`_LocalCaller`, or the dbt callback with the credential of the run) for the value: `secretfn.Lookup` checks CAN_USE for the person the statement acts as, limits lookups per person, writes the `secret.use` audit row and adds the value to the statement's `Redactor` (`app/engines/statement.py`). `GovernedEngine` masks the result (cells, column names, nested values, map keys, bytes), the batches of an export and the error that leaves the engine with that redactor, so the history, the notebook output, a job run and a dashboard dataset see only `[REDACTED]`. `docs/secrets.md` ("In SQL") is the user documentation.

## Warehouse lock

DuckDB lets only one process hold `warehouse.duckdb` open for writing, and dbt runs as a separate process. `duckdb_lock()` in `duckdb_engine.py` is a cross-process advisory lock (`flock` on `backend/data/duckdb.lock`) that both sides use:

- Every DuckDB statement from the API takes it shared. Threads in the API process hold it together and share one DuckDB instance.
- Every dbt run, and job SQL tasks that target DuckDB, take or queue behind it: dbt takes it exclusive for its whole duration, waits for in-flight statements to finish, and new statements queue behind it.
- The lock is re-entrant per thread. A statement that cannot get the lock within `LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT` seconds (default 120) fails with "Warehouse busy: dbt build is in progress and holds the warehouse" instead of a DuckDB IO error. Jobs and dbt runs wait without a limit and honor cancellation.
- The warehouse is not closed when the last statement ends: it stays open (and the shared OS lock with it) for `LAKEHOUSE_WAREHOUSE_LINGER_SECONDS` (default 20), because opening it again registers the Document Intelligence SQL functions on the instance, which cost 42.7 ms of CPU per statement when statements came one at a time (3.0 ms when it stays open). A dbt run closes it the moment it asks for the lock, and it is closed at process exit; another process that needs the file exclusively (an environment clone) waits at most the linger. `0` brings the old behaviour back.

Anything outside the API that opens `warehouse.duckdb` directly (the DuckDB CLI, a notebook calling `duckdb.connect` on the file, a manual `dbt run`) does not know about the lock. Use `sql()` in notebooks and start dbt runs from the dbt page or a job.
