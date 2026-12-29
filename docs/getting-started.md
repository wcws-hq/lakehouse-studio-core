# Getting started

Lakehouse Studio is a workspace for SQL, notebooks, dbt, jobs, dashboards and AI assistance on top of your own data. It runs on one machine, uses open source parts only, and keeps its data in a directory you control. This page takes you from a fresh checkout to your first query.

## What you need

* **[uv](https://docs.astral.sh/uv/)** to install Python 3.13 and the backend dependencies.
* **Node.js 20.9 or newer** (a supported LTS release is recommended), **pnpm 10** and **Make**.
* **Optional engines.** DuckDB is built in and is the default. PostgreSQL needs the server binaries (`initdb`, `pg_ctl`), Spark needs a full JDK 17 or newer, and the Unity Catalog engine needs a JDK with `javac`. The Engines page tells you what is missing for each engine.

## Install and start

From the repository root:

```sh
./install.sh --yes
make start
```

On Ubuntu 24.04, you can replace the install command with `./install.sh --ubuntu-extras --yes`. This uses sudo to add Java 17, PostgreSQL 16 and extensions, PgBouncer, PostgREST, pgBackRest, nftables and build tools. It does not activate the sandbox. Follow [Run user code in a sandbox](/help/deploy#run-user-code-in-a-sandbox) before sharing the server.

Open [http://localhost:3000](http://localhost:3000) and choose **Sign in**. The web app uses `http://localhost:8000` for the API. For a remote server, set `NEXT_PUBLIC_API_URL` before installing and follow the [deployment guide](/help/deploy) for TLS, proxy routes and allowed origins.

## Set up the owner account

`make start` enables sign-in by default. On the first visit, create the workspace owner. Local setup on the same machine needs no code. For remote setup, use the setup code from the control directory (`backend/data/control/setup_code` by default) or the configured `LAKEHOUSE_SETUP_CODE`. Keep this code private.

Run `make stop` to stop the web app and API.
The full checklist is in the [security guide](/help/security-guide) and [operations](/help/operations).

## Guided setup

The first time you sign in, the setup companion offers to walk you through everything the platform needs, in 14 short phases, and ends with a self-test of the whole system. You can leave at any time. Open it again from the Home page card, **Setup guide** in the account menu (your avatar at the top right) or the **Get started** page (`/get-started`), which shows every phase with a progress ring.

**What it does for each step.** Every step says why it matters and exactly what to do, offers a button that applies it through the same code the normal pages use (or a link to that page), and then checks the real state of the system. A step turns green only when the check passes right now, and it goes back to not done if you undo the change. Nothing is marked done because you clicked.

**Step states.**

| State | Meaning |
| --- | --- |
| Not started, in progress | Nothing or some of the checks pass. |
| Done | Every check passes right now. |
| Needs your input | The step cannot finish without something from outside, such as a cloud credential, a model provider key, a mail server, an identity provider or a key service. The companion guides you and offers a real **Test connection**, but it never fakes a tick. |
| Skipped | You skipped it, with an optional reason. You can resume it any time. |
| Not applicable | Your goals make it irrelevant, for example no machine learning goal. You can turn it back on. |
| Blocked | A step it depends on is not done yet. |

**Your profile.** The first step asks about your industry, company size, team size, goals, how sensitive your data is, the compliance rules you work under, your region and where the platform runs. Steps for goals you did not choose are hidden until you want them.

**Recommended settings.** For your profile the companion proposes a bundle of settings: the AI governance template, password and second factor rules, session length, token lifetime, audit retention, table access mode, masking of personal data, starter groups, glossary terms and domains, and the AI and Document Intelligence storage rules. You see a preview of each setting, what it is now and what is recommended. Nothing changes until you choose **Apply recommended**. Each change is written to the audit log with its previous value, only changes people who hold the right permission, and **Undo** puts the previous values back (a setting someone changed since is left alone). Applying twice changes nothing the second time.

The presets are starting points. They are not legal advice and they do not make you compliant on their own. Each bundle lists the rule a setting is meant to support, and says when a number is only guidance. For example, for healthcare data under HIPAA the audit retention of 6 years follows the HIPAA documentation retention period, the AI template is Regulated with no external models, and columns that hold health information are masked. Have your compliance or legal team review the final configuration.

**Sample data.** **Load sample data and starter content** creates a demo schema with a few small synthetic tables, a starter query, a dashboard with a chart, a notebook, glossary terms and a paused job, all tagged `sample`. It never touches objects you made, and loading twice does nothing the second time. **Remove sample content** deletes exactly what it created.

**Roles.** Owners and admins get the whole companion. Editors, analysts and viewers get a short product tour of what their role can do, plus any steps they are allowed to complete. A step that needs more access shows **Ask an admin**, which sends a notification to the people who manage the setup. An admin can turn the tour off for invited people and reset it for one person.

**Theme.** The theme is a personal choice, and a browser keeps a theme of its own. Choosing a theme in the **Choose a theme** step saves it on your account and applies it in that browser. Changing the theme later in Preferences changes that browser only. When you sign in on another browser, your saved theme is applied only if that browser has no theme of its own yet. A theme already set in a browser always wins over the one saved on the account.

**Go live.** The readiness score (0 to 100) is the share of applicable steps whose check passes right now. The **self-test** runs real probes: a SQL query, a catalog read, a job run, the AI gateway, an in-app notification and a backup check. Each probe says why it was skipped or failed. The summary page lists every phase and what is left, and you can print or save it.

## Find your way around

The left navigation is grouped like this:

| Group | Pages |
| --- | --- |
| (top) | Home, Learn, Workspace, Recents, Catalog, Jobs & Pipelines, Compute, Discover, Marketplace |
| SQL | SQL Editor, Queries, Dashboards, Vyx, Alerts, Query History, SQL Warehouses |
| Data Engineering | Runs, Data Ingestion, Visual Data Prep, dbt Project, Lineage, Data Quality |
| AI/ML | Playground, AI Gateway, Experiments, Features, Models, Serving |
| Platform | Cloud, Engines, Settings |

The top bar has the global search (press Cmd+P or Ctrl+P), the environment switcher, notifications, the assistant, the app switcher (Lakehouse Studio, Vyx, Managed PostgreSQL, Apps and the Account console) and your account menu with Settings, Access tokens, Help and the list of keyboard shortcuts.

Notebooks, saved queries and dashboards are private to the person who made them until you share them. Your own work lives in your home folder, `Users/<username>`, which only you and administrators can open. Use **Share** on an item to name people or groups, or file it in the **Shared** folder, where every signed-in person has full permission. Administrators can change this in Settings, Identity and access, Workspace items.

## Run your first query

1. Open **SQL Editor** from the navigation.
2. Pick the compute in the toolbar. The default is the DuckDB engine, so you can run SQL straight away.
3. Type a statement, for example `select 42 as answer`, and press Cmd+Enter or Ctrl+Enter.
4. Use **Save** to keep the query. It then shows up under **Queries**.

More in [SQL editor](/help/sql-editor).

## Load some data

Open **Data Ingestion** (Add data) to upload a tabular file as a new table, upload files to a volume, watch a folder on the machine, or load from Amazon S3 (or any S3 compatible store), PostgreSQL, MySQL, SQLite or a REST API. The result is a table in the [catalog](/help/catalog), ready to query. Pipelines retry on their own after temporary failures, see [Data ingestion](/help/ingestion). The **Learn** page has short courses, demos and product tours that you can follow with the same data.

## Where to go next

* [Concepts](/help/concepts) explains workspaces, environments, engines, catalogs and permissions in plain terms.
* [Catalog](/help/catalog), [dbt](/help/dbt) and [Jobs](/help/jobs) cover the data engineering side.
* [Vyx](/help/vyx) is the AI assistant that answers questions about your data.
* [Command line and SDK](/help/sdk-cli) covers working from a terminal.
* [FAQ](/help/faq) lists common problems and their fixes.
