# Data ingestion

**Data Ingestion** (Add data) loads data into a table of the [catalog](/help/catalog). A saved **pipeline** reads one source, loads one target and can run on a schedule. A **run** is one execution of a pipeline.

## Sources and targets

| Source | What it reads |
| --- | --- |
| Upload | Tabular files that you upload once (CSV, TSV, JSON, JSON Lines, Parquet, Excel). |
| Folder | Files in a volume, or in a folder on this server. A path outside a volume needs the permission to run code on the server (`code.execute`), because it reads the server's own disk. |
| Cloud storage | Files in an S3 compatible bucket, Google Cloud Storage or Azure storage. |
| Database | Tables of PostgreSQL, MySQL or SQLite. |
| REST API | A JSON endpoint, with authentication and pagination. |

The target is a table on DuckDB, PostgreSQL or Spark. The load mode is *append*, *replace* or *merge* on key columns (and *create* for the first load of an upload).

**Uploads are one-time loads.** The file you upload is saved with its pipeline. *Create* and *Append* load it once: running the saved pipeline again loads nothing new (the run log says so), so a manual or scheduled run never duplicates rows. *Overwrite* and *Merge* reload the saved file every time and give the same table each time. Uploading a file with a name that a saved pipeline already uses is fine: the new pipeline is named `Upload a.csv (2)`. A CSV row may be as long as you need. The page accepts up to 10 files and 2 GB in total, as Databricks does; Avro and text-as-lines files are not supported yet, and a value that does not fit a column type fails the run (there is no rescued data column).

Folder, cloud storage and REST pipelines keep an incremental state between runs: files that were already read and API cursors that were already passed are not read again. The state only moves forward when the target was loaded. If loading fails, the state is put back, so the next attempt or run reads the same files and rows again and nothing is skipped or loaded twice. Database pipelines keep a state of their own, per table, and resume instead of starting over: see [Database pipelines](#database-pipelines-any-size-one-design).

Secrets of a source (passwords, tokens, keys) are stored sealed and are never shown again; a blank field on edit keeps the stored value.

## Database pipelines: any size, one design

One design covers 10 rows and billions of rows, 1 table and 10,000 tables. You do not choose a strategy: each run picks the safest way to read each table and shows what it picked.

**Tasks.** Every table of the pipeline is a *task* with its own state: status (*pending*, *running*, *done*, *failed*, *nothing new*), attempts, rows read, last cursor, the first line of its error, and when it started and finished. A table that is read in key ranges also has a task per range. Open the **Tables** tab of the pipeline to see them, filter them by status, and see the totals, rows per second and how many reads run at once.

**Resume.** A pass over the pipeline is complete when every table is done. A run that fails, is canceled or is lost to a restart leaves the rest pending or failed, and the next run **continues that same pass**: tables and ranges that are done are not read again. When a pass is complete, the next run starts a new one. A run that you start yourself also finishes the tables that failed in the last pass without reading the rest again; a scheduled run does not: after a pass in which every table ran, it starts a new pass, so one table that keeps failing never keeps the others from being refreshed (a pass that was cut short is continued by either). After a restart, the tables a lost run was reading are marked failed and are picked up by the next run. **Retry failed tables** (on the Tables tab) runs only the tables that failed. The pipeline's retry policy repeats the same way: each attempt resumes the pass.

**One failing table does not stop the others.** The table is named in the run's error and in the tables view, the rest are loaded and kept, and the run is recorded as failed so that you notice. Fix the cause and press Retry failed tables.

**Modes, chosen per table.**

| Mode | When | What a run reads |
| --- | --- | --- |
| Incremental | The table has a cursor column (a number, a date or a timestamp) and the pipeline is *append* or *merge*. | The first run reads the whole table and records the cursor's highest value seen when the table was planned. Later runs read only rows past it. |
| Full | No cursor, a cursor of a type that cannot be ordered, or *replace* mode. | The whole table, every run. Merge upserts it by key, append adds it again, replace rebuilds it. |

With **merge**, a small overlap is re-read and merged by primary key so that rows committed late are not missed: 5 minutes for a timestamp or date cursor, none for a number (the last value itself is read again). With **append**, the next run starts strictly after the last value, because reading it again would repeat rows. A row that appears later with exactly that value is not seen; use merge with a primary key if rows can arrive late. A row whose cursor is empty is read by the first load only.

**A table without a primary key** can only be read in full or, with a cursor, appended by cursor. Nothing is ever deduplicated without a key: the run log and the Tables tab say so for the table ("No primary key: ..."), and merge refuses such a table by name. In append mode, a table with no cursor is appended in full on every run and so repeats rows already loaded; the note on the table says that too.

**A table that was dropped and recreated** is noticed: its cursor goes backwards. The run logs it and reloads the table in full, rebuilding the target table, instead of adding to it. **Full reload** (the pipeline's menu) does the same for every table: a new pass rebuilds every target table from the source, and tables that no longer have rows in the source lose them.

**Big tables are read in parallel key ranges.** A table that is estimated above 5,000,000 rows (from the source's catalog: PostgreSQL `pg_class`, MySQL `information_schema`, a SQLite count) and is read from the start is cut by its primary key (or its cursor) when that is a number, a date or a timestamp. A range is about 1,000,000 rows or 256 MB, whichever is fewer rows, so very wide rows get fewer rows per range and memory stays flat. All three numbers are settings of the pipeline. Ranges are read at the same time, within the connection limit below, and each is a unit of resume. The estimate is advice: a wrong estimate changes how a table is cut, never what is loaded, because the ranges always cover the whole key space. A table without a usable key is read as one stream in batches of 50,000 rows; it is staged whole before it is written, so it needs that much disk.

**How many reads at once.** A run starts with 2, adds one after 5 healthy chunks in a row, up to the pipeline's ceiling (default 5; an owner can set up to 16, an administrator can raise that to at most 32 with `LAKEHOUSE_INGEST_MAX_PARALLEL`), and halves on a timeout, a lost connection, or a chunk that takes more than 3 times the running median. The source database sees at most the current level plus one connection from a run, and every statement against it has a timeout. The log and the Tables tab show the current level, the peak and the ceiling.

**Many tables.** Tables are taken from the task list a few at a time and written as they finish, so nothing waits until every table is read. Staged data that is not yet written is capped at 4 GB. The log reports progress about 100 times at most, however many tables there are.

**Every write is all or nothing, and safe to repeat.** A table, or one key range of it, is written to the target in one step with an id that the target records in the same step (in a table `_ingest_commits` in the target schema). A retried or resumed write is recognised by that id and is not applied twice, so append never duplicates and merge by key is idempotent. A table rebuilt from key ranges is written to a hidden table (`_ingest_build_<table>`) and swapped in when its last range is done, so readers never see it half finished. What each engine gives:

| Target | Replace | Append and merge |
| --- | --- | --- |
| DuckDB | One transaction (`BEGIN` to `COMMIT`) with its marker. | One transaction with its marker. |
| PostgreSQL | One request, which the server runs as one transaction: the table is built aside and swapped by rename, with its marker. | One transaction with its marker. |
| Spark | One atomic `CREATE OR REPLACE TABLE` (readers keep the old table until it lands). | Merge is one `MERGE`, which repeats safely. An append writes its rows and then its marker: a crash in the instant between the two can repeat that one chunk once. |

The hidden tables and the commit markers are removed when a pipeline is deleted (if the target can be reached), and the markers of older passes are removed when a new pass starts.

**Limits that still apply.** The workspace storage quota is checked when a run starts, and the table access and data policy checks of the person the run acts as are made before a table is written. A table that a row filter or column mask applies to cannot be merged into or replaced, as with SQL.

**Pipelines from before tasks existed** continue from the cursor their previous runs had reached, so the first run with tasks does not read them again.

**Not covered yet.** Log-based change data capture (reading inserts, updates and deletes from the database's own log, which also sees deletes and needs no cursor column) is the next step for very large, busy sources. Today a cursor finds new and changed rows but not deleted ones; a full reload or a replace pipeline is how deletes arrive.

## Who can see and change a pipeline

A pipeline belongs to the person who created it, and an administrator sees and manages every pipeline. Nobody else sees a pipeline until it is shared with them (in a workspace set to *open*, everyone sees it read only). Press **Share** on the pipeline's page or in its row menu to give a person or a group one of three levels, the same as Databricks pipeline permissions:

| Level | What it allows |
| --- | --- |
| Can view | See the pipeline, its settings (secrets stay hidden) and its runs. |
| Can run | Also start a run, cancel one that is waiting for a retry, and retry the failed tables of a database pipeline. |
| Can manage | Also edit the pipeline, pause or resume its schedule, delete it and share it. |

Changing or running a pipeline still needs the permission to change the catalog (`catalog.write`); the access list never gives a person a permission they lack. The log and the error text of a run are shown only to people who hold `catalog.write`, because a failed load can quote rows. A run you start loads with your own privileges on the target table. A scheduled run keeps acting as the person who last saved the pipeline, whatever the list says, so saving a pipeline changes who its schedule runs as. Pipelines that existed before access lists were added belong to the person who created them (from the audit log, else the person they run as); a pipeline whose creator cannot be found is for administrators until one of them shares it.

## Schedule

A pipeline can run on an interval (at least 15 seconds) or on a cron expression in a time zone you choose, and the schedule can be paused. Schedules only fire while the environment is running, see [Environments](/help/environments).

## Retries

A run can fail for a reason that goes away by itself: a source that is briefly down, a rate limit, a busy warehouse. Every pipeline has a **retry policy** (the *Retries* section of the create and edit pages). New pipelines, and pipelines that existed before retry policies, start with the default: 3 attempts, 30 seconds before the first retry, doubling, with jitter.

| Setting | Meaning |
| --- | --- |
| Maximum attempts | Attempts per run including the first, 1 to 10. 1 turns retries off. |
| Initial delay | Seconds to wait before the first retry, 0 to 3600. |
| Backoff | The delay is multiplied by this factor for each further retry: 1 keeps it fixed, 2 doubles it. |
| Maximum delay | No wait is longer than this, up to 3600 seconds (1 hour). |
| Jitter | On by default. Each wait is randomly 25% shorter or longer than its nominal value (never above the maximum delay), so pipelines that failed together do not retry together. |
| Retry on | *Temporary errors only* (default) or *Every error*. |

The page sums the policy up in words, for example *Retries up to 2 times, waiting 30s, 60s with jitter.*

The whole run is repeated, not just the step that failed. Before each attempt the incremental state is restored to what it was when the run began, so an attempt never skips a file or row and never loads one twice. A database pipeline is not undone: each attempt resumes the pass and works on the tables that did not finish. The source and the policy are read again for every attempt, so an edit made while a run waits applies to its next attempt.

**What is retried.** With *Temporary errors only*, a run is retried after network failures and timeouts, HTTP 5xx and 429 answers, a busy warehouse lock and similar. Validation, permission, data policy (governance), syntax and schema errors, and a source answering 401, 403 or 404, are never retried, because trying again cannot change the answer. An error that is not recognised is not retried either; choose *Every error* if your source fails in ways that carry no such hint. Two cases are never retried whatever you choose: a run that someone cancelled, and a load that may already have put part of its data into a Spark target (the run fails with a message that asks you to check the target).

**Notifications.** The *Ingestion run finished* notification for a failure is sent once, after the last attempt has failed. A run that fails and then succeeds sends the success notification only. Turn on *Notify me on each retry* to also get an *Ingestion run will retry* notification each time a failed attempt is about to be retried. Which channels deliver them is set under Settings, Notifications.

**Attempts in the run history.** Open a pipeline and expand a run to see its attempts: start and end time, the wait before the attempt, and the error of each failed one. While a run waits for its next attempt the pipeline page shows when it will start. **Cancel run** ends the wait at once and the run is recorded as cancelled; an attempt that is already loading finishes first and is not followed by another.

A run that the API process lost because it restarted is marked failed and is not continued; the next scheduled or manual run starts again from the restored state. For a database pipeline that run starts where the lost one stopped: the tables that were done stay done.

## Other scheduled work

Retry policies are also available for the tasks of [jobs](/help/jobs#retries). Scheduled dashboard refreshes are jobs, so they follow the policy of their task or of the job. Data quality suites, Delta maintenance and SQL alerts run on shared schedulers and are not retried: their next scheduled run is the second chance.
