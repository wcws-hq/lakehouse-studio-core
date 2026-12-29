# Catalog

The **Catalog** page is the explorer for everything the workspace can query: catalogs, schemas, tables, views, volumes and functions. It is also where permissions, data policies, history and lineage of a table live.

## Browsing the catalog

The left tree starts at *My organization* and goes catalog, schema, then the groups **Tables**, **Volumes** and **Functions**. Use the arrow keys, Home and End to move, Right and Left to expand and collapse, and Enter to open an object. Right-click a row to open it or copy its full name.

Things you can do from the tree header:

* **Engine picker.** The tree shows the catalog of one engine at a time (DuckDB by default; PostgreSQL, Spark, chDB and Unity Catalog (OSS) are the others). The badge shows whether the engine is ready.
* **Filter** by type, tag and owner.
* **Settings menu:** show or hide system schemas, manage engines, open the Unity Catalog server page and the Delta Sharing page.
* **Add menu:** Add data (opens Data Ingestion), upload to a volume, and create a catalog, schema, table, Delta table (DuckDB only) or volume. Creating a catalog needs the right to do so on the selected engine.

The landing page of the Catalog has **Suggested**, **Favorites** and **Recents**, plus **Shared by me** and **Shared with me** for Delta Sharing. Star any object to pin it under Favorites. Favorites and Recents are your own list, so every signed-in role, a Viewer included, can star objects and has the objects it opens recorded; they only ever name objects you may see.

With more than one API process (`LAKEHOUSE_WORKERS` above 1) only the primary process opens the warehouse. It keeps a snapshot of the inventory (catalogs, schemas, tables, views and functions, in `catalog.sqlite`) that the other processes use to serve the home page, the tree, Favorites and Recents. The primary saves the snapshot when a request makes it compute the full inventory (creating or dropping an object, opening a table, Favorites, Recents) and the inventory changed, at most once every 2 seconds. A background thread also checks the warehouse and Delta registry files every 10 seconds, and recomputes when they changed or the snapshot is older than 60 seconds, so a table or schema made outside the catalog pages shows in the tree within about 10 seconds. What each person sees is decided when the page is read, from the snapshot, with the same grants and policies as in a single process. A process that finds no snapshot, or one the primary has not verified for 120 seconds, answers `421` with `X-Lakehouse-Retry: primary` instead of a partial page.

## What a table page shows

Open a table to see these tabs:

| Tab | Content |
| --- | --- |
| Overview | Description, columns with comments (comments can be suggested by the assistant), owner, type, size, tags and a short quality and insights summary. |
| Sample Data | The first rows. Rows are read through the governed engine, so masks and filters apply. |
| Details | Format, location and properties. |
| Delta | Only for Delta tables: write (append or overwrite), merge, maintenance (optimize, vacuum, restore), columns and constraints, schema changes and table properties. Columns and constraints list each column with its type and whether it allows nulls (Required means NOT NULL), and the CHECK constraints with their conditions. With Can manage on the table you can rename a column, widen its type, drop it (dropping asks you to type the column name), require a value in it or allow empty values again, and add or drop a CHECK constraint. A type can only get wider (tinyint to smallint to int to bigint, float to double, tinyint, smallint or int to double, a decimal to one with more integer digits and the same scale, date to timestamp_ntz); the table is rewritten as one new version and older versions keep the old type. `ALTER TABLE ... ALTER COLUMN ... TYPE` does the same from SQL. A refusal, such as a constraint that existing rows violate or a column a policy or constraint uses, shows its reason in the dialog. Column comments are edited on the Overview tab. |
| Permissions | Who holds which privilege, with grant and revoke. |
| Policies | Row filters and column masks, tag based masks and a preview of what another person would see. See [Governance](/help/governance). |
| History | A timeline of changes made to the table through the workspace, filterable by user and operation. |
| Lineage | Upstream and downstream tables and columns, see [Knowledge graph and lineage](/help/knowledge-graph). |
| Insights | Row count, how often the table was opened, upstream and downstream table counts, and a column profile (null share, distinct values, min, max). |
| Profile | The data profile of the table: a snapshot or time series profile that measures every column (nulls, distinct values, range, mean, standard deviation, top values, a histogram) on demand or on a schedule, with charts, drift from the run before and the run history. MANAGE sets it up, runs it and deletes it; SELECT reads it; see [Data quality](/help/data-quality). |
| Quality | Results of dbt tests defined on the table, see [Data quality](/help/data-quality). |

The page actions are Rename (not on Unity Catalog tables), Refresh, Convert to Delta (plain DuckDB tables), Delete, and shortcuts to query the table in the SQL editor, build a dashboard or start a Vyx space.

Renaming or deleting an object through the catalog moves or removes its policies, permissions and tags with it. Renaming with SQL does not.

## Delta tables

Delta tables are written with delta-rs and read by DuckDB. You can create one from a query or an uploaded CSV, JSON or Parquet file, or with `CREATE TABLE schema.t USING DELTA AS SELECT ...`. `INSERT`, `UPDATE` and `DELETE` on a Delta table run as Delta commits.

Read an earlier version:

```sql
select * from sales.orders version as of 3;
select * from sales.orders timestamp as of '2026-10-14 10:00:00';
select * from sales.orders@v3;
```

A timestamp without a zone is read as UTC. For tables that have a row filter or column mask that applies to you, history, change feed and merge are refused, because they read the table files directly.

### NOT NULL on an existing column

`ALTER TABLE t ALTER COLUMN c SET NOT NULL` and `DROP NOT NULL` (and the shield button in the Columns panel) change the column's real flag in the Delta schema, the one every Delta writer enforces. Setting it first counts the rows that have no value in the column. If there are any, the change is refused with `DELTA_NEW_NOT_NULL_VIOLATION` and the number of rows (never the rows themselves), and nothing changes. Otherwise one new table version marks the column not nullable. No data file is read for writing or rewritten, so a large table takes about as long as a scan of that one column. Time travel, the change feed, partitions, properties, CHECK constraints and column mapping are kept, and older versions keep the old flag. If another writer commits while the rows are being checked, the change fails with 409 and changes nothing; run it again. Both statements can be repeated: a column already in the state asked for is left alone.

Tables that carry a `<column>_not_null` CHECK made by the old Columns panel (before the flag could be set) are converted when the app starts: the flag is set and the CHECK is dropped in one commit per column. A column that holds a null in some version of its data keeps its CHECK. Setting or dropping NOT NULL on such a column converts it at once, and a table on a Unity Catalog server is converted the first time you change that column. `information_schema.columns` still reports every Delta column as nullable, because DuckDB builds it from a view. The Columns panel and `SHOW CREATE TABLE` show the real flag.

## Volumes

A **volume** is managed file storage inside a schema. The volume page lists files and folders, lets you upload files, create folders and download files. Use volumes for files that are not tables, such as documents and images. Data policies are not applied to files in a volume.

Code in a notebook or job reaches a volume by its path, `/Volumes/<catalog>/<schema>/<volume>/<path>`, with `dbutils.fs`, `open_volume()` and `read_volume()`. They check the same privileges as this page (READ VOLUME to read, WRITE VOLUME to change) as the person who ran the code, and a write or delete shows in the volume's history. Plain `open()` and `pd.read_csv()` cannot read a `/Volumes` path. See [Notebooks and Python code](/help/notebooks#what-changed-for-python-users). SQL that names a volume's files (`read_csv('<path>')`, `COPY (SELECT ...) TO '<path>'`) asks for the same privileges, see [Governance](/help/governance).

## Permissions and owners

Each object has an owner (the person who created it, or whoever runs the dbt build that made it) and a set of grants. The Permissions tab lists the privileges available for the object kind (for example SELECT, MODIFY, CREATE TABLE, ALL PRIVILEGES, MANAGE) and lets you grant them to users, groups and `account users` (everyone signed in). Workspace admins and holders of `catalog.admin` can do everything. A person who is not the owner, a holder of MANAGE or READ METADATA, or an administrator sees only their own grants. In `grants` mode reading a table needs SELECT plus USE SCHEMA on its schema and USE CATALOG on its catalog; `GRANT`, `REVOKE`, `SHOW GRANTS` and `ALTER ... OWNER TO` work in the SQL editor (see [Governance](/help/governance)). What an ungranted table means depends on the workspace's **table access mode** (Settings, Identity and access, Data access): in `grants` mode, the default of a new workspace, a table can be read only with a grant on it, its schema or its catalog, or by its owner; in `open` mode every member who can read the catalog reads tables nobody restricted, and a grant closes a table to everyone not named. The same decision applies in the SQL editor, notebooks, dashboards, exports and the Delta tools, so a table you cannot select from is also missing from the explorer. A refusal names the missing privilege and who can grant it. See [Governance](/help/governance) and the [security guide](/help/security-guide). On a Unity Catalog (OSS) metastore shared through the [account console](/help/account-console), the privileges are enforced by the workspaces from the metastore's own grant store, always in `grants` mode.

READ METADATA lets a person see an object's grants, a view's SQL and a function's definition without being able to read its data. Only owners, MANAGE holders and administrators can change permissions, and the Permissions tab disables Grant and Revoke for everyone else.

## Information schema views

SQL can read `information_schema.catalogs`, `catalog_privileges`, `schema_privileges`, `table_privileges`, `volumes`, `volume_privileges` and `routines` (also as `system.information_schema.x` or `<catalog>.information_schema.x`) next to `tables`, `columns` and `schemata`, with Databricks' column names. You see the catalogs, schemas, tables, volumes and functions you may see. Privilege rows show every grant on an object you own or manage (or hold READ METADATA on) and only your own grants, and those made to `account users`, on any other. A grant on a catalog or schema also appears for each object below it, with `inherited_from` naming where it was made. Grantor, creator and last editor are empty because they are not recorded, and `is_grantable` is always `NO`. A statement returns at most 20,000 rows of these views.

## Unity Catalog (OSS)

**Catalog, Unity Catalog server** (`/catalog/uc`) manages the open source Unity Catalog server that the workspace can run as a sidecar: install and start it (it needs a JDK with `javac`), browse catalogs, schemas, tables, volumes, functions and registered models. It listens on 127.0.0.1 only. Authorization of the server itself is off, which is why the workspaces enforce privileges. Several workspaces can share one metastore, see [Account console](/help/account-console). Storage credentials and external locations are managed through the REST API of this workspace (`/api/uc/credentials` and `/api/uc/external-locations`, workspace administrators only); there is no screen for them yet, and with the server stopped they answer 503 and say so. Lakehouse Federation connections are not offered.

## Delta Sharing

**Catalog, Delta Sharing** (`/catalog/sharing`) turns your Delta tables into an open Delta Sharing server. Create **Shares** that contain tables, create **Recipients** with a bearer token (valid for up to one year, 365 days by default, like Databricks) and an optional IP allow-list, and read the **Activity** log of what recipients fetched. Creating a recipient gives you an **activation link**, not the token: the token stays sealed on the server until the recipient opens the link, which downloads the credential file (a `.share` profile that any Delta Sharing client reads) once. Send the link over a secure channel. It is shown only when you create, rotate or re-issue, because the server keeps only a hash of its secret. The link has its own lifetime (7 days by default, 1 to 30), and the recipient list shows **Pending activation**, **Activated** with the time, or **Link expired**; recipients made before activation links existed show as activated and keep working. If the link expires or goes to the wrong person before it is opened, **Re-issue activation link** replaces it. **Rotate** issues a new token behind a new link and ends the old token at once, or after the period you choose so the recipient can switch (a recipient holds two tokens at most); a token nobody downloaded, and its link, end at once. An expired or revoked token answers 401. Issuing, downloading, expiring and re-issuing a link are in the audit log, without the link or the token. You see the shares and recipients you made, and administrators see all of them. A shared table is the table you added: if it is dropped and created again it stops being served until you add it again, and it is served only while you still hold SELECT on it. Tables with a row filter, a column mask or a tagged column covered by a tag mask cannot be shared, because recipients receive the raw files. The activation route is public, so it limits opening to 20 tries per address in 10 minutes; rate limit the rest of the endpoint at your reverse proxy, see the [security guide](/help/security-guide). Providers connected in the Marketplace are known to the person who added them and to administrators only.

## Marketplace installs

**Marketplace, Get data** copies a table of a Delta Sharing provider (or an open dataset) into a table of the warehouse; Databricks mounts a share without copying it, this workspace copies. The copy never holds the table in memory: the provider's data files are downloaded one at a time, read in batches of a few thousand rows and written to a staging file, and DuckDB then loads that file into the table in one transaction. Peak memory is one batch plus one row group of the provider's files, however large the table is.

An install is limited to **2,048 MB of data files and 50,000,000 rows** by default. Operators change the limits with `LAKEHOUSE_MAX_INSTALL_MB` and `LAKEHOUSE_MAX_INSTALL_ROWS` (see [Operations](/help/operations)); the dialog shows the current numbers. The limits are checked twice. Before any file is requested, the file sizes and row counts the provider lists are added up, and a table over either limit is refused with 413 and a message that names the size, the limit and what to change. While the files stream in, the bytes received and rows read are counted against the same limits, so a provider that reports less than it sends is cut off and nothing is written. A **Row limit** still means a cap that truncates: only the first files that hold that many rows are downloaded and counted, so setting it is the way to copy part of a table that is over the limit (a single file that is itself over the byte limit needs the limit raised). A table served in the Delta response format (deletion vectors, column mapping) is read by the delta-kernel library, which downloads its files itself: the listed sizes and the rows read are limited, the bytes on the wire are not.

A failed install changes nothing: the previous table stays when you replace, no table is created when you create, and the staging folder is removed. A second install or refresh into a table that is still being installed answers 409 and downloads nothing. Refresh uses the same limits and the row limit the table was installed with.

## Tags, comments and governed tags

Tags and comments are edited on the Overview tab. Governed tags restrict a tag key to a list of allowed values, set in the Policies tab and in the tag editor. A tag can also drive a column mask for every column that carries it.
