# dbt

Lakehouse Studio runs [dbt Core](https://docs.getdbt.com/) for you. The **dbt Project** page (navigation, Data Engineering group) shows the project, runs dbt commands with live logs, keeps run history and generates documentation. Models, seeds, snapshots, sources, tests and macros all appear in the catalog and in lineage.

## Where the project lives

Each environment has its own dbt project directory and its own DuckDB warehouse file. The default environment uses `backend/dbt_project`, other environments use `backend/data/envs/<slug>/dbt_project`. The project is an ordinary dbt project (`dbt_project.yml`, `models/`, `seeds/`, `macros/`, `tests/`, `snapshots/`), so you can edit the files with any editor or keep them in a Git folder.

When the platform is started with the launcher, it generates a `profiles.yml` per environment. The target name, the schema and the warehouse file come from the environment's settings (Settings, Environments: *dbt target* and *Schema suffix*), so `dbt run` in the production environment builds into production's own warehouse. A project that comes from a Git folder and ships its own profile keeps using it. See [Environments](/help/environments).

The dbt adapters for DuckDB, PostgreSQL and Spark (session mode) are installed. The Engines page shows a profile snippet for each engine. When you run dbt against Spark, stop the Spark engine first (and the other way round), because the embedded Derby metastore admits one JVM at a time.

## The dbt Project page

The header shows the project name, dbt version, adapter and the number of models, seeds, snapshots, sources, tests and macros. The buttons are:

* **Dry run** compiles the whole project without running it.
* **Run selected** runs the resource you selected (Cmd+Enter or Ctrl+Enter): `run` for a model, `seed` for a seed, `snapshot`, `test` and so on.
* **Run** builds the whole project with `dbt build` (Cmd+Shift+Enter). The menu next to it offers *Run dbt...* (a dialog with every option), Run models, Run tests, Load seeds, Take snapshots, Check source freshness, Generate docs and Parse project.
* **Project settings** keeps full refresh, vars and threads for your next runs. They are stored in your browser.

The tabs are:

| Tab | What it shows |
| --- | --- |
| Project | A tree of resources on the left (filter by type), details on the right with Overview, Code, Lineage, Data (a preview of models, seeds and snapshots) and Run history. Without a selection it shows the project lineage graph. The bottom panel streams the log of the active run. |
| Runs | Every run with command, status, duration and a link to its log. You can cancel a running command. |
| Docs | The dbt documentation of the project resources, built from your descriptions. *Generate docs* refreshes them. |
| Source freshness | The result of `dbt source freshness`. |

## Creating and editing files

The **New** menu in the page header creates a model, a source, a seed or a macro. Open any resource and press **Edit** to change its file (a source opens the YAML file that declares it). The editor is the same Monaco editor as the rest of the workspace, with SQL and YAML highlighting.

* **Save** (Cmd+S or Ctrl+S) writes the file and re-parses the project, so the new model or source appears in the project tree, lineage, catalog and Docs at once and is selected for you. A file that makes the project stop parsing is still saved (you are in the middle of editing); the editor and the page show dbt's message until it is fixed.
* **Validate** checks the text without saving it: YAML syntax with its line, then `dbt parse` of a scratch copy of the project (Jinja errors, unknown refs and sources, duplicate names, unknown properties), then for a model or test the compiled SQL is shown and the warehouse is asked to plan it (`EXPLAIN`, as you, so table access applies), which finds SQL syntax errors and missing tables or columns without running the model. A table that an upstream model has not built yet is reported as missing: run that model first.
* **Save and run** saves a model and runs `dbt run --select <model>` (a seed: `dbt seed`). Output opens in the bottom panel.
* **Delete** asks first. When other resources read what the file defines, they are listed and the delete needs a second, explicit confirmation.
* **New source** is a guided form: pick a schema of the warehouse and its tables from the catalog (only what you may see), and the YAML is built with the real column names, optional description, loaded-at column and freshness limits. If the source already exists, the tables are appended to the file that declares it and its comments and layout are kept. The YAML tab shows the text and lets you change it before saving.
* Two people editing one file: a save made from an older copy is refused with a message and three choices (copy your text, load theirs, replace theirs with yours). Leaving the editor with unsaved changes asks first.

What can be edited: SQL, YAML and Markdown under `models/`, CSV under `seeds/`, SQL under `macros/`, SQL and YAML under `tests/` and `snapshots/`, up to 1 MiB, with names made of letters, digits, `_` and `-` (model, seed and macro file names are SQL identifiers). `dbt_project.yml`, the profile, `target/`, `logs/`, `dbt_packages/`, hidden names and links are not reachable: the project settings stay a file you change in Git or on disk. Model and seed names must be unique in the project; the editor refuses a name that is taken.

Reading files needs no extra permission (the explorer already shows every model's code). Creating, changing, validating and deleting needs `code.execute`, like starting dbt, because a model or macro is code that dbt runs on the server; the buttons are disabled with an explanation for other roles. Writes are refused in a read-only environment and every write is recorded in the audit log (`dbt.file.create`, `dbt.file.update`, `dbt.file.delete`). The API is `GET/POST/PUT/DELETE /api/dbt/files`, `GET /api/dbt/files/content`, `GET /api/dbt/files/impact`, `POST /api/dbt/files/validate` and `POST /api/dbt/sources/render`; a save needs the `etag` of the content you opened.

## Commands and options

Allowed commands are `seed`, `snapshot`, `run`, `test`, `build`, `compile`, `source freshness`, `docs generate` and `parse`. In the Run dbt dialog you can set:

* **Select** and **Exclude** with dbt node selection (`my_model`, `+my_model`, `tag:staging`, `source:raw.orders`). Empty means the whole project.
* **Full refresh** for `seed`, `run` and `build`.
* **Vars** as a YAML or JSON mapping, for example `{start_date: "2026-01-01"}`. The project's own variables and defaults are listed under the field.
* **Threads**, a whole number from 1 to 16.

Starting a run needs the `code.execute` permission, because dbt runs project macros and Python models on the server as the server's operating system user. Environment variables that you define in Settings, Environments, Variables are passed to dbt, so profiles and models can read them with `env_var()`. Secrets are passed too and are masked in the UI.

## The warehouse lock

DuckDB lets one process write to a file. While a dbt command runs, it holds the warehouse lock exclusively, new statements from the SQL editor wait behind it, and a statement that cannot get the lock within 120 seconds fails with a "Warehouse busy" message (`LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT`). Do not run `dbt` by hand against `warehouse.duckdb` while the platform is running; start runs from this page or from a job.

## Running dbt in a job

A [job](/help/jobs) can have a **dbt** task that runs dbt commands on the project, so you can schedule builds, chain them with Python or SQL tasks and get notifications on failure. Jobs that contain dbt, Python, notebook or shell tasks need the `code.execute` permission to create, edit or run.

## What dbt adds to the rest of the workspace

* Models, seeds and snapshots show their dbt resource type and materialization in the [catalog](/help/catalog).
* dbt tests appear on the table's Quality tab, with their last result. See [Data quality](/help/data-quality).
* Model dependencies appear in [lineage](/help/knowledge-graph).
* Visual Data Prep can export a flow as a dbt model: the dialog gives the model file, the SQL and the `dbt build` command, and links to this page. The Output name becomes the model name, so it must differ from the name of every table the flow reads (dbt would build the model over its own source); the same holds for saving the Output as a table in the same schema.
* The dbt project files can be promoted between environments, see [Environments](/help/environments).

## Table access

dbt opens the warehouse file itself, so before a command starts the platform asks dbt which relations it would build or read and checks them for the person who started it, as the SQL editor would: CREATE TABLE on the schema for a model, seed or snapshot that is new, MODIFY on one that exists, MANAGE when an incremental model may change its columns, SELECT on a source or table it reads. A person who lacks a privilege gets a 403 that names it, and nothing runs. Administrators and data stewards are not limited, and neither is a workspace with no grants.

What this check cannot see: SQL that a macro builds at run time, and Python models, pre and post hooks, custom materializations and a project that brings its own profile. A person who is limited by grants may not run a command that uses them (only administrators and data stewards may). dbt reads tables directly, so a row filter or column mask on a table the run reads makes the command refuse. Anyone who may start dbt (`code.execute`) runs project code on the server, and the project is code its author controls.

## Things to know

* The manifest is regenerated with `dbt parse` when it is missing or older than any project file or the generated profile.
* In an environment marked read-only, dbt seed, run and build are refused.
* The Docs tab and the lineage graph read dbt artifacts in the `target/` directory. If they look stale, run *Generate docs* or *Parse project*.
