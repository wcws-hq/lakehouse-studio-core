# SQL editor

The **SQL Editor** (navigation, SQL group) is a tabbed editor with a results grid, charts, saved queries, parameters, scheduling and an AI assistant. Every statement you run goes through the governed engine, so row filters and column masks that apply to you are enforced (see [Governance](/help/governance)).

## Running queries

1. Choose the **compute** in the toolbar. The picker lists your SQL warehouses and, under *Engines (direct)*, each engine. If you pick a stopped warehouse, it starts when the statement runs.
2. Choose a **catalog and schema** with the catalog picker, so you can write `select * from orders` instead of the full name.
3. Write SQL and press **Run**, or Cmd+Enter (Ctrl+Enter on Windows and Linux).

What runs depends on the state of the editor:

* With text selected, the button reads **Run selected** and runs only the selection.
* Without a selection it runs the statement at the cursor, or every statement when **Run all statements** is ticked in the Run options menu.

The Run options menu also sets the **row limit** (100, 1,000, 10,000 or 100,000) and has *Run and download all rows* as CSV, TSV or JSON. The server caps one result at 100,000 rows, and DuckDB statements stop after 30 minutes (`LAKEHOUSE_SQL_TIMEOUT_SECONDS`, see [Operations](/help/operations)). While a statement runs, the Run button turns into **Cancel**.

If the table is a Delta table you can read earlier versions with `VERSION AS OF 3`, `TIMESTAMP AS OF '2026-10-14 10:00:00'` or `table@v3` (see [Catalog](/help/catalog)).

## Tabs and files

* Each tab is a query. New tabs open from the file panel, the **Queries** page or a link from the catalog.
* Close a tab with the x, reopen the last closed one with Cmd+Shift+T, and split the active tab to the right with Cmd+K followed by Cmd and the backslash key. Dragging tabs between groups works too.
* The left side has a **Workspace files** panel and a **Catalog** panel (View menu). Open or hide them there.
* Tabs and editor text are stored in your browser, per user, and are cleared when you sign out.

Press `?` anywhere, or choose Help, Keyboard shortcuts in the editor menu, for the list of shortcuts.

## Parameters

Write `:name` in a statement to make a parameter. A parameter bar appears with one widget per name. Choose the widget type in its settings:

| Type | Behaviour |
| --- | --- |
| Text, Number | Free input, checked as text or number. |
| Dropdown list | A fixed list of choices, single or multiple. |
| Query based dropdown list | Choices come from another saved query: one column is the value, with two columns the first is the label and the second the value. |
| Date, Date and time | A date picker. |
| Date range | Use `:name.min` and `:name.max` in the statement. |

Values are put into the statement by the server in the dialect of the engine that runs it. Strings, comments and quoted identifiers are not scanned for parameters. Use **Edit, Add parameter** to create one without typing it first.

## Results, charts and export

* The grid is virtualized, so large results scroll smoothly. Click a column header for sort, filter and copy actions, select cells and copy them with Cmd+C, and press Enter on a long or structured value to read all of it.
* Add a **visualization** with the plus beside the results. Types are Line, Bar, Area, Combo, Pie, Histogram, Heatmap, Scatter, Bubble, Box, Cohort, Funnel, Map, Pivot table, Sankey, Sunburst, Word cloud and Counter, chosen from the **Visualization type** list. Each saved query keeps its visualizations, which you can edit, rename, duplicate and delete. A chart that is saved with a column the result no longer has says which column is missing instead of failing.
* What each of the newer types reads:
  * **Box**: a numeric value column and an optional category column. Each box is the quartiles of one category, whiskers reach the furthest points within 1.5 times the interquartile range and **Show outliers** draws the points beyond them.
  * **Cohort**: the date that identifies a cohort, the stage (how many periods since that date), the bucket population size and the stage value. Each cell is the stage value as a percent of the population, or the plain value when you turn off **Normalize values to percentage**. The time interval (daily, weekly, monthly) groups dates into cohorts. **Fill gaps with zeros** fills stages a cohort has been seen at but has no row for; stages after a cohort's last row stay empty because they have not happened yet.
  * **Combo**: an X column and several Y columns drawn as bars, lines or areas. On the **Series** tab each series gets a label, a type and the left or right axis. Automatic puts the first series in bars and the rest in lines, and a line whose scale is ten times away from the bars on the right axis.
  * **Funnel**: a step column and a value column. Rows with the same step add up.
  * **Map**: markers at a latitude and longitude (optionally sized and colored by a value column), or regions colored by value. Regions match country names and 2 or 3 letter codes on the world map, and state names and codes on the US map. Rows that name a place the built-in map does not know are listed under the map. The geometry ships with the app, so no map service is contacted.
  * **Pivot table**: one to three row columns, up to two column columns and one aggregated cell value (sum, average, count, minimum, maximum or first value), with optional totals. It is a real table that screen readers can navigate.
  * **Sankey**: a source, a target and a value column. Flows between the same pair add up and a flow that would loop back to an earlier step is left out, because a sankey cannot draw a cycle.
  * **Sunburst**: one to three hierarchy columns from the center ring out, sized by a value column. Rows with the same path add up.
  * **Word cloud**: a words column and an optional frequency column. With a frequency column every row is one word or phrase. Without it every cell is split into words and each word is counted. **Shortest word** and **Least frequency** leave out short or rare words.
* Visualizations aggregate the result before drawing, so a large result stays fast. When a chart would be unreadable it keeps the largest part and says so under the chart: a box plot shows the first 40 groups, a funnel 30 steps, a sankey the 200 largest flows, a sunburst the largest 12, 8 and 6 groups per ring with the rest as **Other**, a word cloud the 150 most frequent words, a map 5,000 markers or 500 regions, a cohort grid the 60 most recent cohorts and 60 stages, a combo chart 500 values on the X axis and a pivot table 500 row groups and 40 column groups.
* The **export** menu downloads what you see, or the full result by running the statement again. Formats are CSV, TSV, Excel and JSON, plus Parquet when the server has Parquet support. A workspace administrator can turn **Results download** off in Settings, Workspace settings, Security. The download menus then disappear (Copy to clipboard stays) and the server refuses the file with the message "Results download is turned off for this workspace". See the [Security guide](/help/security-guide).
* A result that a row filter or column mask changed for you is marked as governed. Such results are not saved in your browser.

## Saving, sharing and versions

* **Save** writes the query to the workspace. The dot on the save button means unsaved changes.
* **Share** gives you a link to the saved query. Anyone who can sign in to the workspace can open it; per-query permissions are not available.
* The **Comments** panel holds a discussion on the query. Press Cmd+Enter to post.
* **Version history** (View menu) keeps earlier versions of the query and shows a diff.
* **File** menu actions: add to favorites, clone, rename, move to trash, revert changes, copy the query ID and create an alert from the query.

## Schedules and alerts

* **Schedule** (toolbar) creates a job with one SQL task that runs the statement shown in the editor, on the engine of the tab, with the parameter values currently in the parameter bar. The statement is copied, so later edits of the query do not change the job unless you ask for it. You choose hourly, daily, weekly or a custom cron expression, and a time zone. See [Jobs](/help/jobs).
* **Create alert** (File menu) opens the Alerts page with the query preselected. An alert checks a column (optionally aggregated) against a threshold and runs on a cron schedule in a time zone you pick (or only when you press Run now). The threshold is either a **static value** or a **column of the query result** (choose Compare with, then Column of the result): the column is read again at every run, from the first row or, with a threshold aggregation, over every row, so the limit can live in the data. The column must be in the result and hold a value, and a number for greater than and less than; otherwise the run is an Error that says which. Run now and the history show the value that was used. Its states are OK, Triggered, Error and Unknown (the query returned no rows and the alert is set to treat that as unknown). Scheduled runs run as the alert's creator and notify; **Run now** runs as you, is recorded in the evaluation history and never notifies. Choose how often a triggered alert tells you again: just once when the state changes, each time it is evaluated, or at most every N minutes or hours; an alert can also tell you when it returns to OK. Notifications go to workspace destinations (Settings, Notifications), destination URLs of the alert itself and e-mail addresses (sent through the workspace mail server). Subject and body templates use the variables `{{ALERT_NAME}}`, `{{ALERT_STATUS}}`, `{{ALERT_CONDITION}}`, `{{ALERT_THRESHOLD}}`, `{{ALERT_COLUMN}}`, `{{ALERT_URL}}`, `{{QUERY_NAME}}`, `{{QUERY_URL}}`, `{{QUERY_RESULT_VALUE}}`, `{{QUERY_RESULT_TABLE}}`, `{{QUERY_RESULT_ROWS}}` and `{{QUERY_RESULT_COLS}}`. E-mail goes out as HTML and shows `{{QUERY_RESULT_TABLE}}` as a table (the first 100 rows); other destinations get the plain text table, and text you type in a template is never read as HTML. A notification that could not be delivered is retried twice, and one that was decided but not sent when the server stopped is sent at the next start.
* **Webhook destinations** (a destination URL that starts with `json://` or `jsons://`) receive the same JSON a Databricks webhook destination receives when an alert changes state: `event` (`alert_state_change`), `url_base`, and `alert` with the rendered `title` and `description` (only when the alert has its own subject and body) and `alert.alert`, a snapshot of the alert and its evaluation (`state` TRIGGERED, OK or ERROR, the condition, the threshold, when it last triggered, who is notified, the schedule, the SQL when the alert's owner may view the query). Fields without a value are left out, so a receiver must ignore fields it does not know. A user name and password in the URL are sent as HTTP Basic authentication, and `?+Header=value` adds a header. Every other kind of destination (Slack, e-mail, ntfy, `form://` and so on) still gets the plain message through Apprise. The test button sends the same payload with state `UNKNOWN`. Hosts on a private or loopback address need `LAKEHOUSE_FETCH_ALLOW_HOSTS`, as for every destination.
* **Share** (on the alert page and in the alerts list) gives a person or group one of the two Databricks alert levels. **Can run** sees the alert and its history, runs it now and subscribes to its notifications; running it also needs access to the query it checks, so share the query too. **Can manage** also edits, shares and deletes the alert, and restores it from the Trash. The creator and workspace administrators always manage it. Someone with no access does not see the alert in the list and gets a 403 when opening it. An alert is filed in a folder (your Home unless you choose another) and also gets the folder's access list: **Can run** on the folder is Can run on its alerts, **Can manage** on the folder is Can manage, and a folder's **Can edit** gives Can run only, because a Databricks alert has no edit level (it is edited with Can manage). A favorite is yours alone. A workspace administrator opens Share and uses **Assign new owner**, for example when the owner has left; the previous owner then has no access unless added, and scheduled runs use the new owner's data access.

## Generate and fix SQL with Vyx

Press Cmd+I (or **Generate**) to describe a query in words. A prompt appears under the cursor and the proposal comes back as an inline diff: accept it with Enter. The menu next to Generate can explain, optimize, comment or fix the current query. Right-click in the editor for the same actions. This needs a model in the AI Gateway, see [Vyx](/help/vyx).

## Document functions

`ai_query`, `ai_gen`, `ai_summarize`, `ai_translate`, `ai_analyze_sentiment`, `ai_fix_grammar`, `ai_mask` and `ai_similarity` call a chat or embedding model from a query, the way Databricks does (see [AI functions in SQL](/help/ai-functions)). `ai_parse_document`, `ai_extract`, `ai_classify`, `ai_decide` and `ai_generate` run Document Intelligence over the rows of a query, for example over every file of a volume folder. Autocomplete and signature help list them as you type, and the result footer shows what a statement spent (calls, cached results, pages, tokens, errors). **Cancel** stops a running statement on the compute, including calls that are waiting on a model. See [Document Intelligence in SQL](/help/docintel-sql).

## Secrets in SQL

`secret('<scope>', '<name>')` returns the value of a secret you may use (CAN_USE), the way the Databricks `secret` function does. The arguments are string literals, and the scope is `workspace`, `env` or `user`. The result grid, the footer, exports, Query History and the notebook or job that ran the statement show `[REDACTED]` wherever the value appears, so `SELECT secret('env', 'api_key')` is safe to run and share. A value that you transform (`upper()`, `reverse()`, `substr()`) is not recognised and shows as the result of the transformation. Use it for what the engine needs the value for, for example `sha2(secret('env', 'api_key'), 256)` to compare a fingerprint. In a statement that writes (INSERT, UPDATE, MERGE, CREATE TABLE AS, COPY), the call is allowed only inside `sha2()`, `sha1()`, `md5()` or `aes_encrypt()`, so a secret is not stored in a table by accident. A missing secret and a secret you may not use give the same error, `INVALID_SECRET_LOOKUP.SECRET_FUNCTION_LOOKUP_FAILED`. It works on the DuckDB engine only. Each use is audited and limited to 120 lookups a minute per person. See [Secrets](/help/secrets) for the rules in full.

## System tables: the audit log and lineage in SQL

`system.access.audit` is the audit log as a table, with the columns of the Databricks table of the same name. It is for people who hold `audit.read` (the Owner, Admin, Security Admin and Auditor roles, and any custom role given it): they see the `system` catalog in the catalog browser, in `SHOW CATALOGS` and in `information_schema`. Anyone else gets "you need the audit.read permission" and does not see it. It is read-only, runs on the DuckDB engine only (another engine says so), and always has to be named with three parts.

```sql
SELECT event_time, user_identity.email AS who, service_name, action_name, response.status_code AS status
FROM system.access.audit
WHERE event_date >= current_date() - INTERVAL 7 DAY AND response.status_code >= 400
ORDER BY event_time DESC;

SELECT request_params['target_name'] AS target, request_params['audit_action'] AS recorded_as
FROM system.access.audit
WHERE service_name = 'accounts' AND action_name = 'generateDbToken';
```

Rows are the Audit log page's rows inside the retention window, newest first. `request_params` is a `MAP<STRING, STRING>` (nested values are JSON text) and the action as recorded is `request_params['audit_action']`. Filter on `event_date` or `event_time` as above: it narrows what is read, and a workspace with more than 250,000 rows in its window needs it. Details and the column mapping: [Security guide](/help/security-guide#the-audit-log-as-a-sql-table).

`system.access.table_lineage` and `system.access.column_lineage` are the lineage of what statements wrote, with the columns of the Databricks tables of the same names. Anyone who can read the catalog (`catalog.read`) can select from them, and sees the rows about tables they may see: a row whose source or target table is yours to see is shown, with the table you cannot see masked (its names are NULL, its type stays). Administrators see every row. A row is recorded when a statement creates a table or view from a query (`CREATE TABLE ... AS`, `CREATE VIEW`), inserts from a query or values, or merges, from the SQL editor, a warehouse, a notebook, a job, an alert, ingestion or a dbt run, for a year. It has the person (`created_by`), the notebook, job run, pipeline or saved query it ran in (`entity_type`, `entity_id`, `entity_run_id`, `entity_metadata`) and the statement id of the Query History row (`statement_id`, empty for job and ingestion runs); the column table says which source columns feed which target columns. The SQL text is never kept, reads that write nothing are not recorded, and nothing before the feature was switched on is there. Both are read-only and run on the DuckDB engine only.

```sql
SELECT source_table_full_name, target_table_full_name, created_by, event_time, entity_type
FROM system.access.table_lineage
WHERE event_date >= current_date() - INTERVAL 7 DAY AND target_table_name = 'orders_daily'
ORDER BY event_time DESC;

SELECT source_table_name, source_column_name, target_column_name
FROM system.access.column_lineage
WHERE target_table_full_name = 'main.sales.orders_daily';
```

`system.lakeflow.jobs` and `system.lakeflow.job_tasks` are the history of your jobs, with the columns of the Databricks tables of the same names: one row per version of a job, one per version of a task, and a row with `delete_time` set when a job or task is deleted. Saving a job without changing it adds no row. Anyone who can read the catalog (`catalog.read`) can select from them and sees the jobs they may see: Can view on the job for `jobs`, Can manage for `job_tasks`; the rows of a deleted job are for administrators and its last owner. They are on the DuckDB engine only, read-only, kept 365 days (the newest row of each job and task longer). Arrays start at 0, as in Databricks SQL (`triggers[0]`). More in [Jobs](/help/jobs).

```sql
-- Every job that exists now, with its trigger
SELECT job_id, name, creator_user_name, trigger_type, change_time
FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY workspace_id, job_id ORDER BY change_time DESC) AS rn FROM system.lakeflow.jobs)
WHERE rn = 1 AND delete_time IS NULL;

-- The versions of one task
SELECT task_key, depends_on_keys, task_type, change_time, delete_time
FROM system.lakeflow.job_tasks
WHERE job_id = '12' AND task_key = 'load'
ORDER BY change_time;
```

SQL cannot open the platform's own files (`settings.sqlite`, `identity.sqlite`, the warehouse file, other environments): `read_blob`, `read_csv`, `sqlite_scan`, `ATTACH`, `COPY` and the like on a path inside the state directory, a path built at run time, or `SET file_search_path` are refused, for everyone. Files in volumes are read with `read_csv('<path>')` and the other readers (`read_parquet`, `read_json`, `read_csv_auto` ...) and written with `COPY (SELECT ...) TO '<path>'`, but where table access limits you the volume must allow it: READ VOLUME to read, WRITE VOLUME to write, the same privileges the Catalog page asks for, and a path that leads into another volume (through `..`, a link or a pattern) is refused. The refusal names the privilege. See [Governance](/help/governance).

## Query history

**Query History** lists every statement the workspace ran, from any source (editor, notebooks, jobs, dashboards, Vyx and so on), with time, duration, rows, compute and user. With sign-in on, you see only your own statements unless you hold the `admin.manage` or `audit.read` permission. The statement text of rows written by Vyx and Export is sealed when AI query history encryption is on, and then other people's rows show no text (`content_locked`). A statement stopped with Cancel is recorded as Canceled, one that raised an error as Failed. Filter by time range, status (finished, failed or canceled), user, compute and source.

## SQL warehouses

**SQL Warehouses** (navigation, SQL group) lists the named compute that the editor, dashboards, alerts and jobs use. Create one with a size (2X-Small to 4X-Large), a type, min and max clusters and an auto-stop time. Compute policies can restrict what users may create, see [Governance](/help/governance).

Who may do what on one warehouse follows the Databricks levels. **Can view** sees the warehouse, its monitoring and its details. **Can use** also runs statements and starts the warehouse. **Can monitor** also sees everyone's statements on the warehouse. **Can manage** also stops, edits, deletes and shares it. The creator and workspace administrators always manage it. A warehouse with nobody listed is open to everyone who may run SQL, up to Can use. Only a person with the `warehouses.manage` permission creates a warehouse. The pages show Start, Stop, Edit and Delete according to your level on that warehouse.

A statement on a stopped warehouse starts it first, whatever its type. Each cluster takes 10 concurrent statements; when every slot is taken a statement waits in the queue (up to 20 per warehouse, for up to 10 minutes) and starts as soon as one frees up. The warehouse page shows how many are queued.

## Databricks SQL on the default engine

Write the SQL you would write for a Databricks SQL warehouse. On the default engine (DuckDB) the server first translates it (`backend/app/engines/dbsql.py`), before table access is checked, so what is checked is what runs. This covers `SHOW CATALOGS`, `SHOW SCHEMAS`, `SHOW TABLES IN`, `SHOW VIEWS`, `SHOW COLUMNS`, `SHOW FUNCTIONS`, `USE CATALOG`, `USE SCHEMA`, `CREATE DATABASE`, `SET TIME ZONE`, `DESCRIBE [EXTENDED]`, `EXPLAIN [EXTENDED]`, `INSERT OVERWRITE`, backtick names, `<=>`, `div`, `LATERAL VIEW`, `:` JSON paths, `* EXCEPT` and about 250 built-in functions with the Databricks result (`date_add`, `datediff`, `date_format` with Java patterns, `collect_list`, `regexp_replace`, `current_user()`, `is_member()`, ...).

* Errors are ANSI: `1/0`, a bad cast and an integer overflow fail, with the Databricks class and SQLSTATE, for example `[DIVIDE_BY_ZERO] ... SQLSTATE: 22012`. Use `try_divide`, `try_cast` and `try_add` to get NULL.
* Timestamps use the UTC session time zone. A session lasts one statement: `USE` and `SET TIME ZONE` last for their script.
* Strings: `'it\'s'`, `'\\d+'` and `r'raw'` work as in Databricks. A double-quoted word that is no column is a string. A statement DuckDB reads differently from Databricks (a string that a backslash and a quote would end in two ways) runs as DuckDB reads it.
* Not available: `crc32`, `soundex`, `conv`, `stack`, `inline`, `schema_of_json`, `rand(seed)`, `split` with a positive limit, year-to-month intervals. They fail with `UNRESOLVED_ROUTINE` or `UNSUPPORTED_FEATURE`. `current_database()` is DuckDB's catalog; use `current_schema()` and `current_catalog()`.
* DuckDB-only syntax (lists, `{'a': 1}`, `FROM t SELECT`, `UNNEST`) keeps working.
