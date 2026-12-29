# Managed PostgreSQL

Managed PostgreSQL provides a local database server that the application starts and looks after, with the tools around it that a team needs. Open Compute, then Managed PostgreSQL. The page has eight tabs: Overview, Databases and schemas, Extensions, Data API, Backups and recovery, Replication, Connect and Activity.

Everything on the page works on one instance at a time. The instance switcher above the tabs appears as soon as there is more than one. Reading needs only sign-in; every button that changes an instance (start, stop, restart, delete a clone, new or dropped databases and schemas, extension install, update and drop) needs the `engines.manage` permission and is shown disabled, with a hint, to people without it. Serverless pools (Compute, Serverless) follow the same rule.

| Instance | Name | What it is |
| --- | --- | --- |
| Primary | `postgres` | The managed cluster of this environment, stored under `data/postgres`. |
| Clone | `postgres-<name>` | A second managed cluster made by restoring a backup of another instance. Up to 15 per environment. It has its own port, password, backups, Data API and connection endpoint. |
| Remote | `postgres:<host>` | A PostgreSQL server on a worker host, reached over SSH. Only the SQL-level features work on it: databases, schemas, extensions, activity. The application does not run services or read files on that host, so backups, the Data API and the connection endpoint say so instead of offering a button. |

Every instance also shows up in the catalog explorer as an engine, and grants and the table access mode apply to its tables the same way as for every other engine (see "Access to tables" below).

## Which role runs your SQL

Statements typed in the SQL editor, run by notebooks, jobs, dashboards, alerts, apps and dbt against a managed instance never run as the cluster's superuser. They run as a database role of their own, `lakehouse_sql`, which has `LOGIN` and nothing else: no superuser, no `CREATEROLE`, `CREATEDB`, `REPLICATION` or `BYPASSRLS`, and it is a member of no role, so it holds no server-file or program privilege. The application logs in as that role directly, so `SET ROLE`, `RESET ROLE` and `SET SESSION AUTHORIZATION` reach nothing more. What this means in practice:

- `COPY ... PROGRAM`, `COPY` to or from a file, `pg_read_file`, `pg_read_binary_file`, `pg_ls_dir`, `pg_stat_file`, `lo_import`, `lo_export`, `ALTER SYSTEM`, creating roles or databases and ending other people's sessions are refused by PostgreSQL itself. `pg_authid` and `pg_shadow` are refused too, so a statement cannot read a password verifier.
- `CREATE EXTENSION`, `ALTER EXTENSION`, `CREATE LANGUAGE`, foreign data wrappers, servers and user mappings, and `CREATE`, `ALTER` and `DROP` of publications and subscriptions, are refused to this role by a guard in the database (an event trigger). Install extensions on the Extensions tab and manage logical replication on the Replication tab, which use the platform role.
- Every statement opens its own session. A `SET`, a temporary table, an `ALTER ROLE ... SET` or a changed password of the role does not reach the next statement (a changed password is put back at once). The search path is pinned to `public`, and a statement time limit (the engine's setting, 600 seconds by default), a 30 second lock wait, a one minute idle-in-transaction limit and a ten minute idle-session limit are set on every session. A statement that switches its own `statement_timeout` off is still cancelled by a deadline kept by the application, so the time limit holds.
- Tables, views and schemas that the superuser made before this role existed pass to it the first time it is prepared, so people can still change and drop them. Objects that belong to an extension, `public` and the platform's own schemas (`lakebase_api`, `lakebase_guard`, `lakebase_tokenizer`) stay as they are.
- The platform role stays the superuser for platform work (backups, extensions, roles, the Data API and the connection endpoint). Its password never reaches a statement.
- All people share the one sandbox role. Who may read or change which table is still decided by the grants and data policies of the workspace, not by PostgreSQL. A person can end their own session but not another statement's.

An external server (Settings > Engines, "Managed local cluster" off) keeps running statements as the role you configured for it: give that connection a role that is not a superuser. A remote worker server gets the same sandbox role, with its own generated password kept in the host's sealed secrets.

**Replacing secrets that were exposed.** Before this role existed, anyone with `sql.execute` ran as the superuser and could read the password verifiers of every role. The first time a managed instance starts with this version, the application replaces them once and records that it did (the instance's security state shows when): the platform role's password, the Data API's database login and signing secret, and every issued Connect login (each becomes "Not finished", locked, until its owner presses Rotate). PgBouncer's user list is rewritten and its clients are disconnected. Any other role that still holds a password is listed by name and left alone unless you choose to lock it. Running it again does nothing, and a run that stopped half way finishes. The platform role's new password is saved as pending before the role changes, so a crash in between never locks the application out. An administrator can read the state, prepare the role again or rotate on demand: see the routes below.

## Overview

Status, version, size and connections of the instance, start, stop and restart (restart asks first, because it drops every connection), one card per feature with its state, the connection details the application itself uses, and a list of the programs the instance needs: PostgreSQL itself, pgBackRest, PgBouncer and PostgREST. Each one is shown as found (with its version) or not installed, with the exact command to install it on macOS and on Ubuntu. Nothing is installed by the application, and a feature whose program is missing says so in plain words instead of offering a button that cannot work.

**After a reboot or a crash.** An instance that was running comes back by itself when the application starts, and then the Data API, the connection endpoint and the backup schedule find their database again. An instance you stopped with Stop stays stopped, and one whose in place restore was interrupted is not started until you have looked at it. PostgreSQL itself recovers from an unclean stop by replaying its WAL.

A clone shows a Delete clone button. It asks you to type the instance name, stops the clone and removes its data, its backups and its settings. The instance it was restored from is not touched.

## Databases and schemas

Lists the databases of the instance with owner, size and connections, and the schemas of the selected database. Create a database or a schema, or drop one by typing its name. The system databases, the database the application itself uses and the `public` schema cannot be dropped. The platform's own schemas (`lakebase_guard`, which keeps the SQL role from installing extensions, `lakebase_tokenizer`, the Chinese, Japanese and Korean search functions, `extensions`, where extensions are installed, and the Data API schemas) are not listed, cannot be dropped and cannot be exposed through the Data API. A schema that still holds objects is not dropped. Creating something that already exists changes nothing and says so.

**Nothing of the platform lives in `public`, and `public` is not open to everyone.** PostgreSQL lets every role use the `public` schema of every database by default, so whatever sits there is visible to every login of the server, including a monitoring or reporting tool that connects with an unrelated role. Managed PostgreSQL follows the usual rule (the CIS PostgreSQL benchmark states it):

- Extensions are installed into the `extensions` schema, not into `public`. Its use is open to every role, because an extension's types and functions (`vector`, the PostGIS functions) must work for the roles that own tables, and creating in it is not. An extension whose own control file fixes its schema (`pg_cron`, `postgis_topology`) keeps it, and an install that names a schema is honoured for the extension asked for. A database that has no `search_path` of its own gets `"$user", public, extensions`, so the extension's names work without a prefix. A database that has its own `search_path` is not rewritten: the install answer carries a note saying to add `extensions` to it.
- `PUBLIC`'s access to `public` is withdrawn (`REVOKE ALL ON SCHEMA public FROM PUBLIC`) in `template1`, in `postgres` and in the application's database at every start, and in every database created from Managed PostgreSQL. A database made any other way starts closed too, because it is copied from `template1`. The owner of the database keeps its access, and so does every login the platform issues: credentials, the Data API roles and the SQL role are each granted the schemas they reach by name. Your own tables can still be in `public`; the rule is that nobody gets in by default.
- Databases that already exist keep what they have. To close one, connect as the administrator and run `REVOKE ALL ON SCHEMA public FROM PUBLIC;` in it, after granting `USAGE` on `public` to the roles that need it.
- Nothing assumes `public` any more: a credential must name the schemas it may reach, and the Data API step starts with no schema chosen.

## Extensions

The Extensions tab shows what the PostgreSQL server offers and what each database has installed. Pick the instance and the database at the top. Extensions are per database, so installing one in `sales` does not add it to `lakehouse`.

**What you can do**
- **Browse.** Search by name or description, filter by category or status. Well-known extensions (pgvector, PostGIS, pg_trgm, btree_gin, btree_gist, hstore, citext, uuid-ossp, pgcrypto, pg_stat_statements, pg_cron) have a plain description and a note on what to watch for. Everything else the server offers is listed as it is.
- **Install.** The dialog shows what will happen, including extensions that must be installed first, and installs them in one step. If any step fails, nothing is installed. Installing again changes nothing.
- **Update.** Offered when the server ships a newer version than the one installed.
- **Drop.** Type the extension name to confirm. The drop is refused while columns, indexes, views or other extensions use it, and the list of what uses it is shown. Nothing is deleted in that case.

**Extensions the server does not have.** Some extensions need an operating system package. When the server lacks one, the row says "Not on this server" and shows the exact package for your PostgreSQL version, for example `sudo apt install postgresql-16-pgvector`. Install the package on the machine that runs PostgreSQL, then reload the page. Homebrew builds pgvector, PostGIS and pg_cron for PostgreSQL 17 and 18 only.

**Server libraries and restarts.** `pg_stat_statements` and `pg_cron` only work when PostgreSQL loads their library at start. Turn the library on in the Server libraries panel, then restart the server from the same panel. The restart drops every open connection and asks you to confirm. Libraries already set in `postgresql.conf` are kept and shown as set there. If the server cannot start with the new libraries, the previous settings are put back and the server is started again. `pg_cron` works in one database only, the one selected when you turn it on. On a remote server these settings are read-only: ask the host administrator to edit `shared_preload_libraries` and restart PostgreSQL there.

**Top queries.** With `pg_stat_statements` installed and loaded, the tab lists the heaviest statements of the database by total time, average time, calls or rows. Statements are shown in normalised form with values replaced by `$1`, `$2`. Reset clears the statistics of the whole server and needs a confirmation.

**Vector index wizard.** With pgvector installed, the tab lists vector columns (type, dimensions, rows) and existing HNSW and IVFFlat indexes with their size and whether they are valid. The wizard has four steps: column, method and distance, settings, review. The review step shows the exact SQL, the row count and plain advice (for IVFFlat, lists suggested as rows divided by 1000 up to a million rows and the square root above that; a warning when the build will not fit in `maintenance_work_mem`). Creating the same index again changes nothing, and an invalid index left by a failed concurrent build is replaced.

**Chinese, Japanese and Korean search.** PostgreSQL's built-in full-text search splits text at spaces, so a Chinese sentence is a single word, and `pg_trgm` finds no trigrams in Chinese, Japanese or Korean text. The Search panel on the Extensions tab adds the `lakebase_tokenizer` functions to the selected database. They are plain SQL, so they run on stock PostgreSQL 13 or later with no operating system package (the usual add-ons zhparser, PGroonga and pg_bigm are not in Ubuntu 24.04). Press Enable to install them, Update when this application ships a newer version, and Disable (type `lakebase_tokenizer`) to remove them. Enabling twice changes nothing. Disable is refused while a generated column, an index or a view uses one of the functions, and the list of what uses them is shown. They live in the schema `lakebase_tokenizer`, owned by the platform role. The SQL role can call them but cannot create, replace, drop or alter anything in that schema. A database that is not UTF8 is refused, with the reason shown.

*How it works.* Text is normalised (Unicode NFKC, so full-width letters and digits and half-width katakana become their ordinary forms, then lower case) and cut into runs by script. A run of Han, kana or hangul characters becomes every single character plus every pair of neighbouring characters, each at the position of its first character. Any other run (Latin, digits, other scripts) becomes one lower-case word. A search is cut the same way. A run of two or more characters becomes the phrase of its pairs, so it matches exactly the values that contain that run as text. One character matches through the single-character entries. Words, punctuation and spaces end a run, so a phrase never crosses them. The three configurations decide which scripts share a run: `tokenizer_chinese` keeps Han, kana and hangul apart, `tokenizer_japanese` joins Han and kana (so 食べ物 and お問い合わせ stay whole) and keeps hangul apart, `tokenizer_korean` joins Han (hanja) and hangul and keeps kana apart.

*What it is not.* It is bigram segmentation, not dictionary-based morphological analysis. Databricks' `lakebase_tokenizer` extension (the `tokenizer_morph` template with Jieba, IPADIC and KoDic dictionaries) is not available outside Databricks, so this is an approximation with the same configuration names and a different method. The trade-off: recall is high, because every occurrence of what you typed is found, but precision is lower than with a dictionary, because the pairs cannot tell where words begin and end (a search for 京都 also finds 東京都). The index holds an entry for every character and every pair, so it is larger than a word index. Traditional and Simplified forms are different text (系統 is not found by 系统). Latin words match whole, with no prefixes, stemming or stop words. `ts_rank` works on the result. There is no highlighting function.

*Functions.* All in the schema `lakebase_tokenizer`, `IMMUTABLE` and `PARALLEL SAFE`, with the configuration name as the first argument: `to_tsvector_cjk(config, text)` returns a `tsvector`, `plainto_tsquery_cjk(config, text)` returns a `tsquery` in which every word must match, `to_tsquery_cjk(config, text)` also reads the operators `&`, `|`, `!` and parentheses, `tokenize(config, text)` returns the entries as `text[]` (what would be indexed, in order), `tokens(config, text)` returns them with their positions, and `version()`. An unknown configuration is refused with the names to use.

*Index it.* Because the functions are immutable, a generated column and a GIN index work, and so does an expression index. The panel shows these statements for the column you pick:

```sql
ALTER TABLE docs ADD COLUMN body_search tsvector
  GENERATED ALWAYS AS (lakebase_tokenizer.to_tsvector_cjk('tokenizer_chinese', body)) STORED;
CREATE INDEX docs_body_search_idx ON docs USING gin (body_search);
SELECT * FROM docs WHERE body_search @@ lakebase_tokenizer.plainto_tsquery_cjk('tokenizer_chinese', '分布式文件');
```

Adding a stored generated column rewrites the table once. The expression form, `CREATE INDEX ... USING gin (lakebase_tokenizer.to_tsvector_cjk('tokenizer_chinese', body))`, needs the query to repeat the same expression. A tsvector keeps positions up to 16383, so in a value longer than 16,000 characters the positions wrap around: text near the end is still found, a phrase that straddles a wrap point is missed, and a false match across it is possible but rare. If a new version changes what the functions produce, update, then rebuild the indexes with `REINDEX`.

*Try it.* Choose a text column, a language and a search. The panel shows the best ten rows with their rank. The search runs as the SQL role in a read-only session with a 10 second limit, so a table that role may not read answers `permission_denied` (403). It reads table contents and does not apply the workspace's table grants or data policies, so it needs `engines.manage`. The audit log records the table and column, never the search text. The SQL role reaches tables of the database the application itself uses; in another database it holds no rights unless you grant them.

**Extensions: limits and risks**
- Only extensions the server itself lists can be installed. Names are checked before they reach SQL.
- A `CREATE EXTENSION` typed as SQL is refused for everyone, administrators included, because SQL runs as the sandbox role. Use this tab.
- A column needs a fixed size, such as `vector(1536)`, to be indexed. HNSW and IVFFlat take up to 2000 dimensions for `vector` and 4000 for `halfvec`. `sparsevec` supports HNSW only.
- Index builds stop after 15 minutes. For very large tables run the build from psql.
- Dropping an extension removes what it added. Take a backup before dropping or updating one that holds data.
- Remote servers support install, update, drop, the vector wizard and the Chinese, Japanese and Korean search functions when the database role is allowed to (search needs the right to create a schema). Server libraries are changed on the host.
- AI Search (the vector page under Compute) keeps using LanceDB. A pgvector backend for it would need a second index interface that the current code does not have, so it is not offered; use the wizard for vector search in your own tables.

**Extensions: routes.** All under `/api/lakebase/{instance}`. Reads need sign-in, changes need `engines.manage` (token scope `lakebase.manage`) and are audited. Top queries need `engines.manage` because they show what people query. `GET /extensions/summary`, `GET /extensions?database=&q=&category=&state=&limit=&offset=`, `GET /extensions/{name}`, `POST /extensions` with `{name, database, schema}`, `POST /extensions/{name}/update`, `DELETE /extensions/{name}?confirm={name}&database=` (409 with the dependents), `GET` and `POST /extensions/preload`, `POST /extensions/restart` with `{confirm: true}`, `GET /extensions/pg_stat_statements/top`, `POST /extensions/pg_stat_statements/reset`, `GET /extensions/vector/columns`, `GET` and `POST /extensions/vector/indexes` (`dry_run: true` previews), `DELETE /extensions/vector/indexes/{schema}/{name}?confirm={name}`.

**Search: routes.** Under `/api/lakebase/{instance}/search`. `GET` answers the status of one database (`?database=`): `state` (`not_enabled`, `enabled` or `upgrade_available`), `installed_version`, `available_version`, `blocked` (the reason the functions cannot be installed there, or null) and the configurations. `GET /search/columns?database=&limit=&offset=` lists the text columns for the preview. `POST /search/enable` with `{database}` installs or updates the functions and answers `action`: `installed`, `upgraded` or `already_current`. `POST /search/disable` with `{database, confirm: "lakebase_tokenizer"}` drops them (409 `has_dependents` with the list). `POST /search/preview` with `{database, schema, table, column, query, config, mode, limit}` returns the best rows. Reads need sign-in. Enable, disable and the preview need `engines.manage` (token scope `lakebase.manage`) and are audited as `lakebase.search.enable`, `lakebase.search.disable` and `lakebase.search.preview`. Check: `backend/scripts/check_lakebase_search.py`.

## Data API

The Data API gives you a REST interface to chosen tables of a managed PostgreSQL instance. It is served by PostgREST, a small open-source program the application starts for you, one per managed instance. Remote worker servers do not have it.

**Turn it on.** Open the Data API tab. The instance must be running and PostgREST must be installed (`brew install postgrest` on macOS; on Ubuntu download the static release and put `postgrest` in `/usr/local/bin`, see the deploy guide). Press Turn on. The application creates database roles, starts PostgREST on 127.0.0.1 and remembers that it is on, so it comes back after a restart. A crashed process is restarted with growing waits.

**What is reachable.** Nothing, until you choose it. Pick the schemas to expose in the settings, then switch on each table, view or function and tick which workspace roles may do what. PostgreSQL itself enforces every choice. A table with row-level security off shows a warning, because every role with access then sees every row. A function that PostgreSQL grants to everyone by default (PUBLIC) is flagged, and turning it off needs a second confirmation.

**Who runs as which database role.** Callers always come through the workspace at `/api/lakebase/<instance>/rest/<table>`, signed in with a session or an API token. The application signs a 60 second token for that one request and PostgREST switches to the caller's role.
- Mode role (default): each workspace role maps to a database role named `lbapi_<role>`. A person with several roles runs as the one holding the most permissions, ties broken by name.
- Mode user: each person gets their own role (`lbapi_u_<id>`) that holds all their workspace roles.
- Nobody maps to the instance's admin role. A person with no workspace role is refused.

**Row-level security.** Open the shield button of a table. Templates build the policy for you and show the exact SQL first: owner only (a column holds the person's id), same tenant (a column holds the person's tenant, which is their first group), by workspace role, and a custom expression (administrators only, no semicolons). You can turn row-level security on or off, force it for the table owner, and drop policies by typing their name. Policies can read the request through functions in the `lakebase_api` schema: `uid()`, `tenant()`, `workspace_role()`, `workspace_roles()` and `claim(name)`. Outside the Data API they return nothing, so a policy built on them matches no rows.

**Calling it.** Make a workspace API token with the scope "Read through the Data API" (and "Write through the Data API" to change rows). Then call, for example, `GET /api/lakebase/postgres/rest/orders?status=eq.paid&limit=5` with the header `Authorization: Bearer <token>`. Filters, ordering and paging work as in PostgREST. The API explorer (link on the tab) lists what a role can reach and lets you try calls as yourself.

**Data API: limits**
- One database per instance is served (default: the instance's own database).
- Requests are capped at 5 MiB, answers at 32 MiB, and rows per answer by the setting (default 1000).
- Requests count towards the daily Data API quota and the normal rate limits (a 429 says how long to wait).
- A read-only environment refuses writes. Writes also need a workspace role that can change data.
- After you change a table's columns outside this page, press Restart so PostgREST re-reads it.
- The Data API is governed by PostgreSQL roles and row-level security only, not by the data policies of the SQL editor.

**Data API: risk notes**
- PostgREST listens on 127.0.0.1 only and trusts only tokens signed with a secret kept in the vault. Replace secret makes a new secret and a new database password and restarts it; old tokens stop working at once.
- Turning the Data API off stops PostgREST and blocks its database login. Grants and policies stay in the database.
- Allow requests without a token is off by default; when on, such requests run as a role that can reach nothing until you grant it.

**Data API: routes.** Management routes are under `/api/lakebase/{instance}/data-api` and audited: `GET` (status), `POST enable`, `disable`, `restart`, `rotate-secret`, `PUT settings`, `GET logs`, `roles`, `objects`, `openapi`, `PUT objects`, `GET rls`, `POST rls/preview`, `rls/policies`, `DELETE rls/policies`, `PUT rls/table`. `GET summary` needs no special permission. The Data API itself is `/api/lakebase/{instance}/rest/{path}` (GET, HEAD, POST, PATCH, PUT, DELETE).

## Backups and recovery

Managed PostgreSQL backups use pgBackRest. Each managed instance, the primary and every clone, has its own repository, its own schedule and its own history. Instances on a worker host (remote) cannot be backed up from here.

**What you get**
- Full, differential and incremental backups, on demand or on a schedule (times are UTC).
- WAL archiving, so you can restore to a chosen second, not just to the moment of a backup.
- Retention: how many full and differential backups to keep, and how many full backups of WAL.
- Verify and check on demand, with the results kept.
- Restore to a new instance (the default) or in place.
- Failures are retried with the platform's retry policy and then raise the notification event "Managed PostgreSQL backup failed". The Operations page and the Managed PostgreSQL Overview show the last good backup, WAL lag and repository size.

**Setting up.** Open Backups and recovery, then Backup settings: where backups are kept, whether they are encrypted, retention and schedule. A folder inside the instance's data directory works with no further setup. Then choose Turn on archiving. This restarts the instance once. Repository types: local disk (tested here), Amazon S3 or compatible, Azure Blob Storage, Google Cloud Storage, and SFTP. The cloud types and SFTP are configured and run through pgBackRest, but Lakehouse Studio has only tested local disk. Use Check after turning archiving on.

**Encryption and secrets.** Encryption uses AES-256 with a passphrase of at least 12 characters. Keep your own copy: without it the backups cannot be read. Passphrases and cloud keys are stored in the encrypted vault, never in `pgbackrest.conf`, never shown again after saving, and passed to pgBackRest only through environment variables. Encryption can be switched on or off only before the first backup. A changed passphrase or key reaches the running server's archiving after its next restart.

**Restoring.** Restore to a point in time asks for a time (UTC), a backup, or "the latest archived data", and a name. It creates the instance `postgres-<name>`: it has its own port, admin password and SQL role password, never writes into the source repository, and is left running. The source is not touched. The valid time range is shown in the dialog: from when the oldest backup finished until just before the last change (commit) in the archived WAL. PostgreSQL stops recovery at the first change after the target, so a time past the last change would end with WAL that runs out first; such a time is refused with a 400 `target_too_late` naming the newest time, and "the latest archived data" restores everything including that change. The last change is read from the WAL itself (`pgbackrest archive-get` of the newest segments, then `pg_waldump`, from the PostgreSQL server package) and remembered per newest segment. On a quiet database the range can be empty; the dialog then offers "Restore to the latest". If a restore fails, the unfinished copy is removed, and sending the same request key twice never creates two clones. In place replaces the data of the instance itself. You type the instance name, a safety backup is taken first (listed as "Before a restore"), and nothing changes if that backup fails. Connections are dropped while it runs. PostgreSQL's roles go back with the data, so the last step re-applies what this application holds: the role SQL runs as is prepared again, the Data API roles, helpers, password and recorded grants are provisioned again and PostgREST restarts (or the authenticator is blocked again when the Data API is off), a revoked Connect credential is dropped again, and a credential whose role is missing or whose password was rotated after the backup shows as Not finished with its login locked. Rotate it to get a new password. Credentials from before the backup keep working with their own passwords. If the backup holds an older password of the platform role (from before a rotation), the application logs in with the earlier passwords it keeps sealed and sets the current one again. Running the restore again repeats this step safely.

**Restoring again.** Each in place restore moves the instance onto a new PostgreSQL timeline. A time you pick later may then fall after a backup that belongs to an older timeline. The restore skips such backups and starts from the newest older backup that the instance still follows. If none qualifies, the restore job ends failed with that explanation before anything is written: the instance is started again with its data as it was, and the safety backup is kept. A step that stopped a restore is shown as failed in the progress dialog.

**A failed in place restore never leaves the instance stopped.** When the files were replaced and recovery then fails (the target cannot be reached, the server will not start, the restored configuration cannot be applied), the restore stops the server, restores the safety backup, starts the instance and ends the job as failed with "Restore failed, instance restored to its previous state" and the reason. The progress dialog shows a "Putting the previous data back" step. The previous state is the data of the safety backup, taken immediately before the restore started. If putting it back fails too, the message says so, the instance may be stopped, and the safety backup is named so it can be restored by hand.

**Backups: limits and risks**
- WAL that cannot be archived piles up on the instance's disk. Archiving that fails for more than five minutes is shown on the tab, raised in operations health and notified once.
- Backups live on the same machine by default. For protection against losing the machine, use a cloud or SFTP repository.
- A restored instance copies the source's other server settings; check its Connect and extension settings.
- A clone that is still being restored shows the status "restoring". Start, stop, restart and Delete clone are refused with 409 `restore_running` until the restore ends, so a half-restored folder is never started or deleted underneath the restore.
- Removing expired backups is done only through the retention policy (Remove expired); backups are not deleted one by one.

**Backups: routes.** Under `/api/lakebase/{instance}/backups`: `GET` summary, status, settings, list, runs, runs/{id}, operations, restores, restores/{id}; `PUT settings` (repeating the same values answers `changed: false`); `POST` archiving (`restart: true` confirms the restart), run (`type` full, diff or incr, optional `request_key`; 409 while one runs), check, verify, expire (removing more than the policy needs `confirm: true`), restore (`mode` new_instance or in_place, `target_type` time, backup or latest, `name`, `confirm`, `request_key`). Reads need `lakebase.read`, changes need `lakebase.manage`. Notification events: `lakebase.backup.finished`, `lakebase.backup.failed` (also for a failing archive) and `lakebase.restore.finished`.

## Replication

The Replication tab uses PostgreSQL logical replication in both directions: publish the changes of a managed instance to another PostgreSQL, or copy an existing PostgreSQL into the instance and keep it in sync until you switch over. It needs the managed local cluster, so remote worker servers and external servers do not have it. Everything on the tab needs `engines.manage`, reads included, because it shows sources, slots and logins.

**Migrate in (keep an existing PostgreSQL in sync until cutover)**
- Create the tables in the instance first, with the same columns. Logical replication copies rows and then follows inserts, updates and deletes; it never copies table definitions, sequence values or foreign tables.
- On the source you need `wal_level = logical` (a restart there), a publication (`CREATE PUBLICATION name FOR TABLE ...`) and a role with the `REPLICATION` attribute that may read those tables. The application never creates or changes anything on the source: it only reads, in a read-only session.
- New subscription asks for the source host, port, database, user, password, the connection security and the publication names. Check the source runs read-only checks and says what is wrong (wal_level, the REPLICATION attribute, a free slot, a missing publication, tables that do not exist here yet, a table without a primary key). Creating a subscription runs the same checks first and creates nothing when one fails.
- The list shows each subscription with its source, state (Copying, Streaming, Disabled, Not running, Cut loose), how many tables are ready (PostgreSQL state `r`) and the table that is still copying. Disable and Enable pause and resume it. Refresh picks up tables added to the publication on the source (they must exist here first). Drop removes the subscription and its slot on the source; if the source is gone or unreachable, the drop dialog offers to drop only the subscription here, and the answer names the slot to drop on the source yourself.
- The Cutover check is informational. It reports whether the subscription is enabled, the apply worker runs, every table is ready and how far the source is ahead (asked from the source itself; up to 1 MiB counts as caught up). It lists the steps (stop writes on the source, check again, move the sequences, point the applications here, drop the subscription) and the `setval` statements that move every sequence owned by a column of a subscribed table to the largest copied value. It changes nothing and never stops the source.
- Sequences are not replicated. Run the statements of the cutover check before applications write here, or new rows reuse old ids.

**The source password is never in the subscription.** PostgreSQL stores a subscription's connection string in clear text in its catalog, and so in the write-ahead log, in pgBackRest backups and in every clone. The password is sealed in the Managed PostgreSQL vault and written to a password file under the instance's Managed PostgreSQL directory (mode 0600), and the connection string names that file with `passfile=` and carries the host name (for the password and for TLS) and the address that was checked (`hostaddr`), so the server connects to the address that passed. A password file that is lost is written again from the vault when the subscription is enabled. The list marks a subscription made by other means that holds a password in its connection string. The source host is judged like every other outbound address: loopback and private addresses are refused unless an administrator lists them in `LAKEHOUSE_FETCH_ALLOW_HOSTS`, and link-local and cloud metadata addresses never pass. Prefer `verify-full` for a source across a network; it checks the certificate against the system certificate store.

**Publish changes out**
- Publishing needs `wal_level = logical`, which PostgreSQL only applies after a restart. Turning publishing on writes the setting (in the `wal` block of `lakebase.conf`, the only owner of `wal_level`; WAL archiving on its own writes `replica` there) and the panel says a restart is waiting. The restart is a separate, confirmed step, never done for you. A restart that fails puts the settings of the running server back and starts it again. Publishing cannot be turned off while a logical slot exists, because a server below `logical` does not start with one.
- Limits: the most subscribers at once (`max_wal_senders`), the most slots (`max_replication_slots`), and the most WAL one slot may hold back (`max_slot_wal_keep_size`, default 10 GB, applied with a reload). Past that size PostgreSQL invalidates the slot instead of filling the disk.
- Publications are created by the administrator role, for chosen tables, every table of chosen schemas (PostgreSQL 15 or newer) or all tables, with the changes to send (insert, update, delete, truncate). A table without a primary key is flagged: its updates and deletes fail until you add a key or set a replica identity. Views, system tables and the platform's own schemas are refused. The SQL editor's role cannot create, alter or drop a publication or a subscription: an event trigger refuses it, so what is published is always a decision of an administrator here.
- A publication sends every row and column. The row filters and column masks of the SQL editor do not apply to it.
- Slots shows every replication slot with its reader's lag and the WAL it holds back, and drops a slot that nobody reads (typed name; a slot in use is refused).
- The subscriber login is `lakebase_replication`: `LOGIN REPLICATION`, a member of `pg_read_all_data`, nothing else. Its generated password is shown once and stored nowhere; New password ends the sessions of the old one. The tab shows a statement to run on the subscribing server that uses a password file.

**Who can subscribe.** PostgreSQL listens on 127.0.0.1 only and its port is never opened to the network. A subscriber on this machine connects to that address and port. A subscriber on another machine needs a tunnel you set up yourself, for example an SSH port forward. The connection endpoint (PgBouncer) does not carry replication connections (older PgBouncer versions cannot, and this application does not configure it), and no pg_hba rule is added: the rule initdb writes for 127.0.0.1 is what a local subscriber uses. The tab says this in the Publishing panel. Publishing to a server on another network is therefore not offered.

**Restores and clones.** Replication slots are not part of a backup, but a restored catalog lists every subscription as enabled with the original's slot name, and a copy must never consume it. A restore into a new instance, and a restore in place, therefore hold the apply workers before the restored server starts, disable every subscription and cut it loose from its slot (`slot_name = NONE`), restart once to lift the hold, and lock the replication login of a clone until a new password is issued. A cut-loose subscription shows "Cut loose" with the name of the slot that is still on the source. To reconnect, drop the slot on the source, drop the subscription and create it again. A clone starts with the server defaults for publishing.

**Replication: limits and risks**
- A slot nobody reads keeps WAL on the disk of its server until it is dropped or the cap above invalidates it. The source of a subscription is affected the same way when you disable a subscription for long: drop it instead.
- A restart drops every connection. It is asked for each time.
- Replication between two Managed PostgreSQL instances on one machine works, but nothing here orchestrates it; the subscriber login above is for that and for tunnels.
- The initial copy of a large table can take a long time and holds a snapshot on the source while it runs.
- Not included: copying the schema from the source, replicating schema changes, sequences or foreign tables, and publishing to servers that cannot reach this machine.

**Replication: routes.** Under `/api/lakebase/{instance}/replication`, all needing `engines.manage` (a token needs the `lakebase.manage` scope, even for reads; a `lakebase.read` token is refused): `GET` status (settings, restart waiting, reach, login), `PUT settings`, `POST restart` (`confirm: true`), `GET connection`, `POST role` and `DELETE role` (typed name), `GET publications`, `GET tables`, `POST publications` (`mode` tables, schemas or all_tables), `DELETE publications/{name}` (typed name), `GET slots`, `DELETE slots/{name}` (typed name), `POST source/test`, `GET` and `POST subscriptions`, `PATCH subscriptions/{name}` (`enabled`), `POST subscriptions/{name}/refresh`, `GET subscriptions/{name}/cutover`, `DELETE subscriptions/{name}` (typed name, `force_local`). Audit actions are `lakebase.replication.*`.

## Connect and activity

Each managed instance can run its own PgBouncer, the connection endpoint. It pools connections, requires TLS, and signs people in with credentials issued from the Connect tab. By default it listens on 127.0.0.1 only.

**Using it**
- Press Turn on. PgBouncer must be installed.
- Press New credential, choose a name, a database, the schemas, read only or read and write, and optional allowed addresses and expiry. A generated password (at least 24 random characters) is shown once; copy it then. To choose your own password, it must be at least 24 characters and pass the strength check.
- Pick the credential in "Connect a client" to get ready-made strings for psql, psycopg, SQLAlchemy, JDBC and the DBeaver, pgAdmin and DataGrip fields. The password in them is always a placeholder.
- To verify the server, download the CA certificate and use `sslmode=verify-full` with `sslrootcert` pointing at it. The certificate names are 127.0.0.1, localhost, ::1 and any public host names an administrator adds.
- Rotate gives a new password and ends open sessions. Revoke drops the database login and ends its sessions; the name can be reused.
- A password may have an expiry. A token lasts 15 minutes to 30 days. Either stops working when its time is up.

**Who can do what.** Administrators (`engines.manage`) see every credential and configure the endpoint. Anyone with `sql.execute` issues, rotates and revokes only their own, up to 10 active per person. Another person's credential answers 404. An API token can do these writes with the scope "Manage your database logins" (`lakebase.credentials`). A login reaches what its owner may reach. For an administrator that is the whole schema, tables made later included. For everyone else it is the tables the person holds the grants for (SELECT for read only; MODIFY as well for read and write; in open mode every table nobody restricted), applied when the login is issued or rotated and again every thirty seconds while the endpoint runs, so a revoked grant, a new restriction or a lost permission cuts the login back without waiting for a rotation. A table with a row filter or column mask that applies to the person is left out, because a native login would bypass the rewrite that enforces it. Only the instance's own database can be chosen by someone who is not an administrator, because the grants describe its tables. The platform's own schemas cannot be chosen by anyone.

**Pooling.** Transaction mode shares server connections between transactions, so `SET`, temporary tables and advisory locks do not last across transactions. Session mode keeps one server connection per client. Pool sizes, the client limit and idle and statement timeouts are set on the Connect tab and applied by a reload without dropping clients.

**Network access.** Open the endpoint to the network only when the server sets `LAKEHOUSE_PG_PUBLIC_BIND` to an interface address. It also needs required TLS, at least one active credential with an allow-list, and the instance name typed to confirm. Credentials without an allow-list still connect from this machine only. Opening and closing are both written to the audit log. You still need a firewall rule, for example `sudo ufw allow from <cidr> to any port <port> proto tcp`. If any condition stops holding, the endpoint returns to 127.0.0.1 by itself. Never open the PostgreSQL port itself: raw PostgreSQL exposure needs TLS and an allow-list, and only the endpoint provides them.

**Certificates.** Each instance has its own CA (ECDSA P-256, 10 years, key in the vault). The server certificate lasts one year and is renewed automatically 30 days before it ends. "Issue new certificate" replaces it at once. "Replace the CA" makes every client download the new CA file.

**Activity.** The Activity tab lists sessions (state, wait, duration, client address, application, statement), refreshed on an interval you pick. Administrators see all sessions with statement text and can cancel a statement or end a session. Everyone else sees only their own credentials' sessions. This connection, non-client backends and the administrator role's sessions cannot be ended. Ending a session that is already gone succeeds. Administrators also see pooler pools and counters and the connection log (connects, disconnects, refused logins with a reason).

**Connect: limits and risks**
- Direct connections to the PostgreSQL port bypass the endpoint's allow-list and TLS, but PostgreSQL listens on 127.0.0.1 only.
- A native credential bypasses the row filters and column masks of the SQL editor, which is why tables they apply to are left out of a person's login. For an administrator's login the whole schema is open: give administrators read-only logins on the schemas they need.
- A login whose owner does not administer Managed PostgreSQL has its table privileges re-applied by revoking everything first and granting the current tables, so it never keeps a grant that was taken away. A table created later is added at the next pass (within thirty seconds) if the owner may reach it.
- PgBouncer older than 1.24 (Ubuntu 24.04 has 1.22) cannot force-close clients, so an allow-list change only affects new connections. Revoked, expired and rotated credentials lose access at once either way.
- Clones get their own endpoint and credentials; remote and external instances do not support the endpoint.

**Connect: routes.** Under `/api/lakebase/{instance}`: `connect` (state), `connect/summary`, `connect/settings` (PUT), `connect/enable`, `connect/disable`, `connect/exposure`, `connect/tls/rotate`, `connect/ca.pem`, `connect/credentials` (GET, POST), `connect/credentials/{name}` (PATCH, DELETE), `connect/credentials/{name}/rotate`, `activity/sessions`, `activity/sessions/{pid}/terminate`, `activity/sessions/{pid}/cancel`, `activity/pooler`, `activity/connections`. Security, administrators only and audited: `security` (GET: the role SQL runs as and the rotation state), `security/sandbox` (POST: prepare the role again, repeatable), `security/rotate` (POST `{confirm, force, lock_unmanaged}`: `confirm` is the instance name; without `force` an instance that already had its rotation answers `rotated: false`).

## Access to tables

Managed PostgreSQL instances are engines like the others. In the catalog explorer the tables of every instance are listed under their database name, `lakehouse.public.orders` for example, and the grants of Catalog > Permissions and the table access mode of the workspace (open or grants) decide who may read, change or see them, through the same resolver as every other engine. In grants mode a person without a grant does not see the table in the explorer and gets the missing privilege named when they try to read it; an administrator is never limited. Grants and owners are keyed by the three-part name, so a clone restored from a backup shares them with the instance it came from: the same names hold the same data. The native credentials of the Connect tab are limited by PostgreSQL grants that follow the same resolver for people who do not administer Managed PostgreSQL (see Connect). The Data API does not go through that resolver: it is limited by PostgreSQL roles and grants alone, which is why it asks you to choose what it reaches.

## Permissions, tokens and limits

| What | Needs |
| --- | --- |
| See instances, databases, schemas, extension and backup summaries | signed in (token scope `lakebase.read`) |
| Start, stop, restart, create and drop databases, install extensions, configure backups, the Data API and the endpoint, end sessions | `engines.manage` (scope `lakebase.manage`) |
| Issue, rotate and revoke your own database credentials | `sql.execute` (scope `lakebase.credentials`) |
| See which role runs SQL, prepare it again, replace exposed secrets | `engines.manage` (scope `lakebase.manage`) |
| See or change replication settings, publications, slots, subscriptions, the subscriber login and the cutover check (reads too) | `engines.manage` (scope `lakebase.manage`; a `lakebase.read` token is refused) |
| Read through the Data API | a workspace role that PostgreSQL maps to a role with grants (scope `lakebase.data.read`) |
| Write through the Data API | the same, plus a role that may change data (scope `lakebase.data.write`) |

Every change is audited with who did what and to which instance, and never records a password, key or request body. The read-only environment setting refuses every write, the Data API's included. Requests through the Data API count in the quota "Managed PostgreSQL Data API requests per day" (Quotas page) and in the usual per-minute rate limits.

## From the command line and Python

```
lakehouse lakebase instances
lakehouse lakebase extensions list --database lakehouse
lakehouse lakebase extensions install vector --database lakehouse
lakehouse lakebase backup run --type full --wait
lakehouse lakebase restore --at 2026-10-16T09:30:00Z --name before-incident
lakehouse lakebase connect-info
lakehouse lakebase credentials create reporting --access read_only --schemas public --days 7
lakehouse lakebase replication subscription-create migrate --host db.example.com --source-database shop --user mig -p orders_pub
lakehouse lakebase replication cutover migrate
```

```python
from lakehouse_sdk import Client

with Client.from_config() as lh:
    lh.lakebase.extension_install("vector", database="lakehouse")
    job = lh.lakebase.restore(name="before-incident", at="2026-10-16T09:30:00Z")
    lh.lakebase.subscription_create("migrate", {"host": "db.example.com", "database": "shop", "user": "mig", "password": pw}, ["orders_pub"])
```

See the SDK and CLI guide for the full list.
