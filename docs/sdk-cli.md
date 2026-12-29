# Command line and SDK

The `lakehouse` command and the `lakehouse-sdk` Python package talk to a running Lakehouse Studio over its HTTP API. Use them from a terminal, a script, a CI job or a notebook on another machine. Everything they can do is also in the web app; they never bypass its rules: SQL goes through the governed engine, and your roles, object permissions and data policies apply exactly as they do in the browser.

## Install

You need Python 3.11 or newer. The package lives in the `sdk/` folder of the checkout.

```bash
uv tool install ./sdk        # recommended: an isolated install with the `lakehouse` command on your PATH
pipx install ./sdk           # the same with pipx
pip install ./sdk            # into the current virtual environment, which also gives you `import lakehouse_sdk`
```

`./install.sh --yes` installs the CLI for you. Check the install:

```bash
lakehouse --version
lakehouse doctor
```

To use the Python client without the command line, `pip install ./sdk` into your project's environment and `import lakehouse_sdk`.

## Sign in

With authentication disabled for local development, the command talks to `http://localhost:8000` as the workspace owner.

`make start` enables authentication by default. Choose one of three ways to sign in.

**Password sign-in.** `lakehouse login` asks for your user name and password, signs in and saves the session in your config file. The password is never saved. If your account has an authenticator app, it also asks for the code.

```bash
lakehouse login --url https://studio.example.com
printf '%s\n' "$PASSWORD" | lakehouse login --username ada --password-stdin    # for scripts
```

Passkeys cannot be used from a terminal. If your only second factor is a passkey, sign in with the browser, create an API token and use the token form below.

**API token.** Tokens are for scripts and CI. Create one in the web app under your profile, or with `lakehouse tokens create` after a password sign-in. The server only lets a password session create tokens, never another token, so a leaked token cannot mint new ones. The secret is shown once.

```bash
lakehouse login --url https://studio.example.com --token lks_...      # save it in a profile
export LAKEHOUSE_TOKEN=lks_...                                         # or just set it for one shell or job
```

**OAuth client credentials (service principals).** For unattended jobs, give a service principal an OAuth secret (Settings, Identity and access, Service principals, *OAuth secrets*) and set its client ID and secret. The SDK exchanges them at `/oidc/v1/token` for an access token when the first request needs one, keeps it until 60 seconds before it expires (one hour), fetches a new one then, and repeats a request once with a fresh token when the server answers 401. It is safe to share one client between threads: they wait for a single token fetch. A wrong secret fails the first call with `AuthError` ("OAuth sign-in failed (invalid_client)"), a locked-out address with `ApiError` 429 and its `Retry-After`. Like an API token, the access token cannot create tokens or secrets.

```bash
export LAKEHOUSE_URL=https://studio.example.com
export LAKEHOUSE_CLIENT_ID=...            # the service principal's application ID
export LAKEHOUSE_CLIENT_SECRET=dose...    # shown once when the secret was created
lakehouse whoami                          # credential: OAuth client credentials
```

A token is sent as `Authorization: Bearer <token>`. It acts as the user who created it, limited to the scopes chosen when it was created: what it may do is the owner's permissions intersected with those scopes (see [API token scopes](/help/security-guide#api-token-scopes)). Revoke it with `lakehouse tokens revoke <id>` when you no longer need it.

## The config file

Profiles are stored in `~/.config/lakehouse/config.toml` (`LAKEHOUSE_CONFIG` moves it). The file and its folder are created with mode 600 and 700, and `lakehouse doctor` warns when the mode is wider.

```toml
default_profile = "default"

[profiles.default]
url = "http://localhost:8000"
env = "dev"
token = "lks_..."

[profiles.ci]
url = "https://studio.example.com"
client_id = "..."          # the service principal's application ID
client_secret = "dose..."  # one of its OAuth secrets

[profiles.work]
url = "https://studio.example.com"
env = "prod"
username = "ada"
session_cookie = "lh_session"
session = "..."
```

How settings are chosen, first match wins:

| Setting | Command line | Environment variable | Profile | Default |
| --- | --- | --- | --- | --- |
| Server URL | `--url` | `LAKEHOUSE_URL` | `url` | `http://localhost:8000` |
| Environment | `--env` | `LAKEHOUSE_ENV` | `env` | the server's default environment |
| API token | none | `LAKEHOUSE_TOKEN` | `token` or the saved session | none |
| OAuth client credentials | none (`lakehouse login --client-id --client-secret` saves them) | `LAKEHOUSE_CLIENT_ID` and `LAKEHOUSE_CLIENT_SECRET` | `client_id` and `client_secret` | none |
| Profile | `--profile` | `LAKEHOUSE_PROFILE` | `default_profile` | `default` |

Credentials saved in a profile are only sent to the URL they were saved for. If you point a profile at a different `--url`, its token, client credentials and session are left out, so a typo cannot send your token to the wrong server. Plain `http://` to another machine sends credentials unencrypted; `lakehouse doctor` warns about it.

**Which credential wins.** The highest source that has one: the command line or the arguments of `Client`, then environment variables, then the profile. In one source an API token beats client credentials (`LAKEHOUSE_TOKEN` set next to `LAKEHOUSE_CLIENT_ID` uses the token), and both beat a saved session. A client ID without a secret, or the reverse, is an error. Databricks warns that a stray `DATABRICKS_TOKEN` makes OAuth fail in the same way, so unset it when you move a job to client credentials.

## Options every command shares

These work before the command name (`lakehouse --env qa jobs list`) or after it (`lakehouse jobs list --env qa`). The one closest to the command wins.

| Option | Meaning |
| --- | --- |
| `--url URL` | Server to talk to |
| `--env SLUG` | Environment to run in. An unknown name is an error, never a quiet fall back to the default environment |
| `--profile NAME` | Saved profile to use |
| `--json` | Print JSON instead of a table, where the command prints data |
| `-h`, `--help` | Help for any command |

Tables are printed with box lines in a terminal. When the output is piped, columns are never cut, so `lakehouse jobs list | less` shows everything. Data goes to standard output and messages to standard error, so `lakehouse query ... --format csv > rows.csv` writes only the rows.

## Commands

### login, logout, whoami

```bash
lakehouse login                                   # asks for user name and password
lakehouse login --token lks_... --profile ci      # save an API token as profile "ci"
lakehouse login --client-id "$CLIENT_ID" --client-secret "$CLIENT_SECRET" --profile ci   # save OAuth client credentials (prefer the LAKEHOUSE_CLIENT_* variables)
lakehouse login --profile work --url https://studio.example.com --env prod --default
lakehouse whoami                                  # user, roles, environment, how you are signed in
lakehouse logout                                  # forget the saved credentials of the profile
```

`login` on a server with authentication off saves the profile without credentials and says so. `--mfa-code` supplies an authenticator or recovery code in scripts.

### query

Runs one statement and prints the rows.

```bash
lakehouse query 'select count(*) as orders from warehouse.main.orders'
lakehouse query 'select * from warehouse.main.orders' --limit 20 --format csv > orders.csv
lakehouse query --file report.sql --format json
echo 'select 1 as one' | lakehouse query --stdin
lakehouse query 'select 1' --engine duckdb --schema main --env qa
```

| Option | Meaning |
| --- | --- |
| `--format table\|csv\|json` | Table (default), CSV with a header row, or a JSON array of objects. NULL is shown as `NULL` in the table, empty in CSV and `null` in JSON |
| `--file`, `-f` / `--stdin` | Read the statement from a file or standard input instead of the argument |
| `--engine NAME` | Engine to run on. Default: the environment's default engine |
| `--schema NAME` | Schema to run in |
| `--limit`, `-n N` | Most rows returned, 1 to 100000 (default 1000). A cut result prints a notice on standard error |

The statement runs through the governed engine: row filters and column masks apply, the run is recorded in Query History with the source "CLI", and a read-only environment refuses statements that change data.

### export

Downloads the whole result of a statement that reads data, in the format you choose. Use it when `query --limit` is too small.

```bash
lakehouse export 'select * from warehouse.main.orders' -o orders.csv
lakehouse export --file big.sql -o big.parquet --format parquet
lakehouse export 'select * from warehouse.main.orders' -o orders.xlsx --format xlsx --max-rows 50000
```

Formats are `csv`, `tsv`, `json`, `xlsx` and `parquet` (as many as the server offers). The file is written to a temporary name and renamed when complete, so an interrupted download never leaves a half file. Statements that would change data are refused.

### catalog

```bash
lakehouse catalog ls                              # catalogs
lakehouse catalog ls warehouse                    # schemas of a catalog
lakehouse catalog ls warehouse.main               # tables, views, volumes and functions of a schema
lakehouse catalog describe warehouse.main.orders  # owner, comment, size and the columns with their types
lakehouse catalog describe warehouse.main --json
```

`--engine NAME` picks another catalog engine. `describe` works for a catalog, schema, table, view, volume or function.

### dbt

Starts a dbt command in the selected environment's dbt project and follows it. The exit code is 0 when the run succeeds and 1 otherwise.

```bash
lakehouse dbt build
lakehouse dbt run --select 'orders+' --exclude tag:slow --full-refresh
lakehouse dbt test --select orders --vars '{min_amount: 20}' --threads 4
lakehouse dbt run --poll              # poll once a second instead of streaming
lakehouse dbt build --detach          # start it, print the run id and return
```

The log is streamed as dbt writes it. Press Ctrl-C to cancel the run on the server. Starting dbt needs the `code.execute` permission, and a read-only or frozen environment refuses commands that change the warehouse. `--full-refresh` applies to `run` and `build`.

### jobs

```bash
lakehouse jobs list
lakehouse jobs run nightly-refresh --param day=2026-10-15 --wait    # id or name; --wait exits 1 unless the run succeeds
lakehouse jobs status 42                                            # the run and the state of each task
lakehouse jobs logs 42 --task load --follow                         # keep printing until the run ends
```

Without `--wait`, `jobs run` prints only the run id, so `RUN=$(lakehouse jobs run nightly-refresh)` works in a script. You may read the details and logs of your own jobs; administrators may read all of them. Jobs with Python, notebook, shell or dbt tasks need `code.execute`.

### vyx

Asks the AI assistant a question about the tables of a Vyx space.

```bash
lakehouse vyx ask "which month had the most orders?" --space "Sales"
lakehouse vyx ask "and the month before?" --space "Sales" --conversation <id from the last answer>
```

Progress lines go to standard error, the answer, the SQL it ran and the result rows to standard output. With one space you may leave out `--space`. The exit code is 1 when Vyx could not produce an answer.

### docintel

Document Intelligence from a terminal or a CI job: parse, extract, classify and decide, keep schemas, taxonomies and policies as files in git, work the review queue, gate a release on an evaluation and run batches. The [Document Intelligence guide](/help/docintel-guide) explains the concepts; this is the command reference.

```bash
lakehouse docintel project create Invoices -d "Supplier invoices"
lakehouse docintel schemas push schemas/invoice.yaml --project Invoices        # create, or add a version when the body changed
lakehouse docintel taxonomies push taxonomies/ --project Invoices
lakehouse docintel review create-queue Invoices manual-review --sla-hours 24
lakehouse docintel policies push policies/invoice-routing.yaml --project Invoices
lakehouse docintel project defaults Invoices --schema invoice --taxonomy document-types --policy invoice-routing --queue manual-review
lakehouse docintel process invoice.pdf --project Invoices                       # upload, parse, classify, extract, decide
lakehouse docintel review next Invoices --claim
lakehouse docintel review correct rev_0123456789ab --set total=1344.70
lakehouse docintel eval run golden --project Invoices --fail-under 0.9          # exit 4 when quality is below 0.9
lakehouse docintel batch start Invoices --volume main.docs.inbox/2026 --wait
lakehouse docintel export Invoices -o results.csv
```

| Command | What it does |
| --- | --- |
| `project list`, `show`, `create`, `defaults`, `delete` | Projects. `create --settings FILE` takes YAML or JSON project settings. `defaults` sets the default schema, taxonomy, policy and review queue and the schema for each label (`--route finance/invoice=invoice`). `delete` needs the project's name (`--confirm`, or typed in a terminal) |
| `documents PROJECT`, `upload PROJECT PATHS...` | List documents with their latest outcome; store files or the files of folders (`-r` for subfolders). The same content twice is stored once |
| `parse`, `extract`, `classify`, `decide` | One step on one document. `parse --markdown` prints the parsed document; `extract --schema invoice` and `classify --taxonomy document-types` take a name, `name@1.2.0` or an id; `decide --policy P --facts facts.yaml` explains which rules fire and executes nothing unless you add `--execute` |
| `process TARGETS... --project P` | Files (uploaded first) or document ids end to end. Queued runs are followed until they end; `--no-wait` prints the run id. `--dry-run` decides without carrying out actions. Exit 1 if a run did not succeed |
| `schemas`, `taxonomies`, `policies` | `list`, `pull NAME -o file.yaml`, `push PATHS...`, `versions`, `diff NAME A B`, `rollback NAME VERSION`, `validate FILES`, `delete`. See below |
| `review next`, `list`, `accept`, `correct`, `reject`, `queues`, `create-queue` | The review loop. `next --claim` assigns the item to you; `correct --set total=1344.70 --label finance/invoice` records corrections |
| `eval sets`, `run`, `gate`, `compare` | Evaluation and the quality gate. Exit 0 passed, 4 missed, 1 the run failed |
| `batch start`, `status`, `cancel`, `pause`, `resume`, `retry` | Batches over a volume folder (`--volume cat.schema.vol/folder`), a table of paths (`--table T --column C`) or document ids. `--wait` follows it and exits 1 if anything failed |
| `export PROJECT -o results.csv` | The project's results table as CSV (`-o -` for standard output), read as you, so masks and row filters apply |

**Files.** A configuration file is YAML (or JSON) with `kind` (`schema`, `taxonomy` or `policy`), `name`, an optional `project` and `description`, and the `body`. `pull` writes the latest version (or `--version 1.2.0`) and `push` reads it back; a pull followed by a push changes nothing. `push` validates the body on the server and compares it with the latest version: an unchanged body reports `unchanged`, a changed one becomes a new version, numbered by `--bump auto` (a removed or retyped field, label or rule is major, an addition is minor, wording is patch) or by `--bump major|minor|patch` or `--version 2.0.0`, with `--changelog` as its note. `--dry-run` reports `created`, `updated` or `unchanged` without writing. In a policy, review queues and jobs are written by name (`queue: manual-review`, `job: nightly-refresh`); pulling turns the ids back into names, so the same file works in every environment.

**Quality gate.** `eval run` starts an evaluation of the set, follows it and checks its thresholds. The thresholds come from the evaluation set; the options replace them for this run: `--fail-under 0.9` (the main metric: field F1 for a set with a schema, label accuracy for a taxonomy-only set), `--min-field-f1`, `--min-field-accuracy`, `--min-label-accuracy`, `--max-ece`, `--min-citation-precision` and `--max-p95-latency-ms`. The exit code is 0 when every check passes, 4 when one is missed (the failing checks are printed) and 1 when the run itself failed. `eval gate RUN_ID` checks a finished run again, for example with a stricter threshold.


### graph

Questions for the knowledge graph. The graph is built by the server (Knowledge graph page); refresh it there first if an asset was just created.

```bash
lakehouse graph path warehouse.main.orders warehouse.main.revenue_by_month          # shortest connections, data flow first
lakehouse graph impact warehouse.main.orders                                         # what depends on it
lakehouse graph impact warehouse.main.revenue_by_month --direction up                # what it depends on
lakehouse graph impact warehouse.main.orders --column amount --change rename         # what breaks if a column is renamed
```

`--change` is `drop`, `rename` or `type`. `path -k N` shows up to 5 connections.

### env

```bash
lakehouse env list                    # the environments you may enter; * marks the default
lakehouse env switch prod             # starts it if stopped and saves it as the profile's environment
```

Environments are separate workspaces (see [Environments](/help/environments)). Calls go to the environment through the `/__env/<slug>` address prefix, so switching never affects other terminals or the browser.

### tokens

```bash
lakehouse tokens list                                  # yours; --all lists everyone's (admin.manage)
lakehouse tokens scopes                                # every scope by area, with its risk level
lakehouse tokens scopes --preset automation            # what one preset contains
lakehouse tokens create --comment "nightly CI" --preset automation --expires 30d
lakehouse tokens create --scopes sql.read,jobs.run --expires 7d --ip 10.0.0.0/8
lakehouse tokens edit 01faf6aed479 --scopes sql.read --expires 7d
lakehouse tokens rotate 01faf6aed479 --expires 90d
lakehouse tokens revoke 01faf6aed479
```

`list` shows the id, prefix, owner, comment, scopes (a preset name, an abbreviated scope list, `all permissions` or `legacy full access`), expiry, last use and restrictions. `--json` prints the server's token objects unchanged. `--principal ID` lists the tokens of one service principal (admin.manage).

`create` needs a password sign-in, because a token cannot create tokens. Choose the permissions with exactly one of `--preset` or `--scopes`, and always say how long the token lives with `--expires`. The secret is printed alone on standard output (so you can capture it), with a notice on standard error that it is shown only once.

| Option | Meaning |
| --- | --- |
| `--comment`, `-c` | What the token is for |
| `--preset NAME` | `readonly`, `analyst`, `developer`, `automation` or `all` |
| `--scopes`, `-s` | Scope ids, comma separated or repeated, such as `sql.read,jobs.run` |
| `--expires` | Required: `7d`, `30d`, `90d`, `365d`, any `<N>d`, or `never` (only when the workspace policy allows it; the server's error says so otherwise) |
| `--ip CIDR` | Only accept calls from this address or range; repeat for several |
| `--only-env SLUG` | Only work in this environment; repeat for several. (`--env` is the global option that picks the environment for the command itself.) |
| `--rate-class` | `standard`, `restricted` or `minimal` |
| `--principal ID` | Create the token for a service principal (admin.manage) |
| `--allow-admin` | Confirm that admin scopes or `--preset all` are intended. They also need an admin owner and a policy that allows them |

`edit` only narrows a token, and needs a password sign-in too: `--scopes` (a subset of what it has now), `--expires` (shorter than what is left), `--ip`, `--only-env`, `--rate-class` and `--comment`. `rotate` gives the token a new secret and the old one stops working at once. Scopes and restrictions carry over; a legacy token (created before scopes existed, acting with all of its owner's permissions) must choose `--preset` or `--scopes`. It takes `--expires` and `--allow-admin` as well.

A CI job that only runs a job and a dbt build gets the smallest useful token, valid for a month:

```bash
lakehouse login                                                  # password session, once, on your machine
lakehouse tokens create --comment "nightly CI" --preset automation --expires 30d --ip 203.0.113.0/24
# store the printed secret as the CI system's LAKEHOUSE_TOKEN secret
```

When a scoped token calls something it has no scope for, the server answers 403 with `code: token_scope` and the scope it needs. The command line prints that scope and how to get it (create or rotate a token that has it), and the SDK raises `TokenScopeError` with the scope ids in `needs`.

### rbac

Roles, assignments, explanations, access reviews, approvals and roles as code. The rules are in the [security guide](/help/security-guide#access-control-roles-and-assignments). Roles and people are given by name. Changing roles and assignments needs `identity.manage` or `admin.manage` in the workspace (account admins at account scope), and a password session or a token whose scopes allow it. Nobody can hand out a permission they do not hold.

```bash
lakehouse rbac roles list                                                     # kind, risk and how many assignments use each role
lakehouse rbac roles show Analyst
lakehouse rbac roles create "Report writer" -p catalog.read,sql.execute -d "Reads and queries"
lakehouse rbac roles update "Report writer" -p catalog.read,sql.execute,tokens.create --note "needs tokens"
lakehouse rbac roles clone "Data Engineer" --name "Data Engineer, no secrets"   # presets and system roles are cloned, never edited
lakehouse rbac roles delete "Report writer" --reassign-to Analyst             # --reassign-to is required while the role is in use

lakehouse rbac assign ada Analyst --workspace qa --days 30 --note "audit support"
lakehouse rbac assign data-team Editor --scope account                        # every workspace
lakehouse rbac assign mallory Editor --workspace prod --deny                  # a deny beats every allow
lakehouse rbac unassign ada Analyst --workspace qa
lakehouse rbac assignments --principal ada --include-expired

lakehouse rbac explain --principal ada --permission sql.execute --workspace qa
lakehouse rbac explain --principal ada --kind table --object main.sales.orders --needed CAN_READ
lakehouse rbac reviews --workspace prod --stale-days 60                       # table, or --json
lakehouse rbac reviews --csv access-review.csv
lakehouse rbac approvals list --status pending
lakehouse rbac approvals approve 3f9c1a --reason "ticket 4821"
lakehouse rbac approvals reject 3f9c1a --reason "not needed"
```

`assign` and `assignments` use the selected environment as the workspace unless `--workspace` is given; `--scope account` ignores it. If the role holds `admin.manage`, `identity.manage` or `account.admin` and the workspace requires approval, `assign` prints that the request waits for a second administrator. `explain` prints the steps that decided the answer, and exits 1 when access is denied, so a script can test for it. For an object it needs `--kind`, `--object` and `--needed` together. `reviews` flags each assignment (`admin`, `stale`, `never_used`, `expires_soon`, `expired`, `inactive`).

**Roles as code.** `export` writes a `version: 1` YAML file of custom roles and assignments (protected roles are referenced by name, never exported). `import` compares a file with the server and prints a plan; it changes nothing unless you pass `--apply`.

```bash
lakehouse rbac roles export rbac.yaml
lakehouse rbac roles import rbac.yaml                  # dry run (the default): roles_created, assignments_created, skipped, ...
lakehouse rbac roles import rbac.yaml --apply          # make the server match the file
lakehouse rbac roles import rbac.yaml --apply --prune  # also remove custom roles and manual assignments the file does not list
```

```yaml
version: 1
roles:
  - name: Report writer
    description: Reads and queries
    permissions: [catalog.read, sql.execute]
assignments:
  - {principal: ada, principal_kind: user, role: Report writer, scope: "workspace:qa", effect: allow}
  - {principal: data-team, principal_kind: group, role: Editor, scope: account, effect: allow}
```

Import never edits a protected role (it is reported under `skipped`), and applies the same hand-out rules as the web app. Assignments it writes have the source `config`. Run `export` from one workspace and `import` into another to copy access, or use `lakehouse promote --kinds role_assignments` (see below), which copies who holds which role in one workspace, never carries administrative or account scope assignments and lists them in the preview as not promoted. Roles are account-wide, so they are not promoted.

### access-requests

Requests for access from the public request form, for account admins. The concepts are in [Access requests](/help/access-requests). Listing needs the `access_requests.read` scope and deciding needs `access_requests.manage`. Both are restricted scopes you tick by hand (no preset has them), and the token owner must hold the permission, which the Account Admin role and the owner do.

```bash
lakehouse access-requests list --status pending --q acme --limit 100   # also --json
lakehouse access-requests approve ID --message "Welcome"              # creates the invitation, prints the link if the email failed
lakehouse access-requests decline ID --message "Not right now"        # the message is emailed only when a mail server exists
```

Approving or declining twice changes nothing the second time, and a declined request can still be approved. Declining an invited request fails (exit code 1, HTTP 409).

### diagnostics

Find what went wrong and who it touched. Errors are grouped into issues (for example `LH-12`); every request, error and audit row carries a trace id. The concepts are in the diagnostics guide. Reading needs `diagnostics.read`, the `user` command needs `diagnostics.users.read` as well, and `resolve`, `ignore` and `reopen` need `diagnostics.manage`. Admins and owners hold all three.

```bash
lakehouse diagnostics issues --status new,regressed --type server --since 2026-10-16T00:00:00Z --sort count --limit 20   # also --environment, --release, --json
lakehouse diagnostics issue LH-12                  # head, top application frames, last occurrence, who was affected
lakehouse diagnostics issue LH-12 --fixer          # only the markdown report: pipe it to a developer or an AI assistant
lakehouse diagnostics issue LH-12 --fixer --occurrence 101 > fix.md
lakehouse diagnostics trace TRACE_OR_REQUEST_ID    # requests, errors, audit rows, runs and log lines for one request
lakehouse diagnostics user ada --types error,request --since 2026-10-16T00:00:00Z --limit 100   # a person's timeline
lakehouse diagnostics resolve LH-12 --fix-ref "https://example.test/pr/9"   # also: ignore, reopen
```

An issue is named by its number (`12`) or its short id (`LH-12`). `user` takes a user id or a username; it looks the username up in the people list first. The server records every look at a person's timeline in the audit log. Resolving, ignoring or reopening twice changes nothing the second time. A resolved issue that happens again in a later release comes back as regressed. The commands print only what the server returns, which has secrets and personal content removed already.

### lakebase

The managed PostgreSQL instances from a terminal or a CI job. The concepts and the web pages are in the [Managed PostgreSQL guide](/help/managed-postgresql). `--instance` (`-i`) names the instance: `postgres` (default), a clone `postgres-<name>` or a worker server `postgres:<host>`. Reading needs sign-in; changing things needs `engines.manage` (token scope `lakebase.manage`), except database logins, which anyone with `sql.execute` manages for themselves (scope `lakebase.credentials`).

```bash
lakehouse lakebase instances                                          # every instance, its status and version
lakehouse lakebase extensions list -d lakehouse --state installed
lakehouse lakebase extensions install vector -d lakehouse             # also installs what it requires; twice changes nothing
lakehouse lakebase extensions drop vector -d lakehouse                # refused while something uses it
lakehouse lakebase backup enable-archiving --restart                  # WAL archiving; restarts the instance once
lakehouse lakebase backup run --type full --wait                      # exits non-zero when the backup fails
lakehouse lakebase backup list | status | check | verify | expire
lakehouse lakebase restore --at 2026-10-16T09:30:00Z --name before-incident --wait   # a new instance postgres-before-incident
lakehouse lakebase restore --in-place --confirm postgres --wait       # replaces the instance; takes a safety backup first
lakehouse lakebase connect-info                                       # host, port, database and TLS mode of the endpoint
lakehouse lakebase credentials create reporting -d lakehouse -s public,sales --days 7 --allow 203.0.113.0/24
lakehouse lakebase credentials rotate reporting
lakehouse lakebase credentials revoke reporting
```

`credentials create` and `rotate` print the password once on standard output (the messages go to standard error), so `PGPASSWORD=$(lakehouse lakebase credentials rotate reporting 2>/dev/null)` works. Creating a login that already exists changes nothing and prints no password.

Logical replication (the Replication section of the Managed PostgreSQL guide): every command needs `engines.manage` and the token scope `lakebase.manage`, reads included.

```bash
lakehouse lakebase replication status                                 # publishing, restart waiting, who can reach the server as a subscriber
lakehouse lakebase replication publish --on --restart                 # wal_level logical; the restart only happens with --restart
lakehouse lakebase replication publication-create orders_out -t public.orders -t public.items
lakehouse lakebase replication publications | slots | subscriptions
lakehouse lakebase replication login                                   # the subscriber login; its password is printed once
lakehouse lakebase replication subscription-create migrate --host db.example.com --source-database shop --user mig -p orders_pub --sslmode verify-full
lakehouse lakebase replication cutover migrate                         # exits 1 until every table is ready and the source lag is small
lakehouse lakebase replication subscription-drop migrate               # also drops its slot on the source; --force-local when the source is gone
```

`subscription-create` reads the source password from `LAKEHOUSE_SOURCE_PASSWORD` or asks for it without echo; it is stored in the vault and never printed. `login` prints the password once on standard output.

### ai-governance

AI policies and the encryption of AI content from a terminal or a CI job: governance templates (versioned policy bundles), where they apply, a dry run of a prompt, the AI activity record and key management. The concepts and the web pages are in the [AI governance guide](/help/ai-governance). Templates are given by name or id. Reading templates, assignments and the effective policy needs `ai.governance.manage` or `ai.activity.read`; changing anything needs `ai.governance.manage`; the activity summary needs `ai.activity.read` (or `ai.governance.manage`).

```bash
lakehouse ai-governance templates list                                       # built-in and custom templates, version, how many scopes use each
lakehouse ai-governance templates show Confidential                          # the current version in plain sentences (--json: the full body)
lakehouse ai-governance templates export Finance -o finance.yaml             # --format json, --version N for a past version
lakehouse ai-governance templates import finance.yaml --dry-run              # what would change; without --dry-run it creates or adds a version
lakehouse ai-governance templates diff Finance --from 2 --to 3
lakehouse ai-governance templates rollback Finance --to 2                    # adds a new version with the old content; history is kept

lakehouse ai-governance apply --template Confidential --workspace           # the workspace policy
lakehouse ai-governance apply --template Regulated --space sp_9f2c          # override for one Vyx space (or --agent NAME, --endpoint ALIAS)
lakehouse ai-governance apply --template Finance --workspace --pin 2        # fix to version 2 instead of following the latest
lakehouse ai-governance unassign --space sp_9f2c                            # the space follows the next scope up again
lakehouse ai-governance effective --space sp_9f2c --agent sales-bot         # which template wins and why

lakehouse ai-governance test-prompt --template Regulated --model gpt-4o "Card 4111 1111 1111 1111"
echo "Invoice for ada@example.com" | lakehouse ai-governance test-prompt --file draft-policy.yaml -

lakehouse ai-governance activity summary --days 30

lakehouse ai-governance keys status
lakehouse ai-governance keys migrate --dry-run                               # count plaintext rows only
lakehouse ai-governance keys migrate --yes                                   # seal what was stored before encryption was on (--reseal: older key versions)
lakehouse ai-governance keys verify --marker "unique-text-from-a-chat"       # exit 1 when anything is stored in clear
lakehouse ai-governance keys rotate-data --yes
lakehouse ai-governance keys rotate-master --yes --retire-old
```

| Command | What it does |
| --- | --- |
| `templates list`, `show`, `export`, `import`, `diff`, `rollback` | The template lifecycle. `export` writes a YAML (or JSON) document with the name, description and policy; `import` creates the custom template of that name or adds a version, and importing an unchanged document changes nothing. Built-in templates are read-only: export one, give it a new name and import it. `--dry-run` prints the field-level differences and writes nothing |
| `apply --template T`, `unassign` | Name exactly one target: `--workspace`, `--space ID`, `--agent NAME` or `--endpoint ALIAS`. The most specific assignment wins: endpoint, agent, space, workspace, then the built-in `Internal (default)`. Applying what is already applied changes nothing |
| `effective` | The policy that applies for the space, agent and endpoint you name (all optional), where it comes from, its plain-language summary and the scopes that were looked at |
| `test-prompt TEXT` or `-` | Dry run: the decision (`allow`, `warn`, `redact` or `block`), the reasons, the findings, the redacted text and which models may answer. No model is called. `--template` tests another template, `--file` an unsaved policy body, `--model` a gateway alias. Exit 1 when the decision is `block` |
| `activity summary --days N` | Calls, tokens and decisions over the last N days (1 to 366, default 7), by model, template and source. Metadata only: never prompts or answers |
| `keys status` | Whether new content is sealed, the key provider and its health, data key versions, sealed and plaintext rows per store and the state of the re-seal job |
| `keys migrate`, `verify` | `migrate` starts the sealing job (a running job is returned, never doubled); `--dry-run` only counts. `verify` checks that no store holds AI content in clear and, with `--marker TEXT` (at least 4 characters, unique to what you are looking for), that the text is on no disk file. Exit 1 when it finds something |
| `keys rotate-data`, `rotate-master` | Create the next data key version (older content is re-sealed in the background) or rotate the provider's master key (keys are re-wrapped, content is not rewritten). Both ask for confirmation in a terminal; `--yes` skips the prompt, and without a terminal they refuse to run without it. Repeating a rotation while one is unfinished returns that rotation |

**Sessions only.** Legal access, key rotation, erasing a person, recovery bundles and the key provider can never be used with an API token that has limited scopes: the server answers 403 `token_scope`. Run `lakehouse login` (password sign-in) for `keys rotate-data` and `keys rotate-master`. Other commands work with a token whose scopes are `admin.read` (read-only commands, activity included) or `admin.manage` (changes); other token scopes, such as `ai.query` or `ai.manage`, get 403 on every `ai-governance` command. Creating either administrator scope needs the workspace token policy that allows administrator scopes.

### assets, apply and promote

Assets (queries, notebooks, dashboards, alerts, jobs, Vyx spaces, skills, dbt files, Document Intelligence projects, schemas, taxonomies and policies, and more) move between environments as bundles. Secrets are never included. A Document Intelligence schema, taxonomy or policy travels with its whole version history, never documents or results; see the [Document Intelligence guide](/help/docintel-guide#environments-promotion-and-backups).

```bash
lakehouse assets kinds                                                        # what can be moved
lakehouse assets export --kinds jobs,queries -o dev-bundle.json               # from the selected environment
lakehouse assets export --kinds jobs --only jobs:nightly-refresh              # a single asset
lakehouse apply dev-bundle.json --env qa --dry-run                            # what would be created or updated
lakehouse apply dev-bundle.json --env qa                                      # idempotent: unchanged assets are left alone
```

`apply` exits 1 if any asset failed. A bundle is `{"items": [{"kind", "name", "payload"}], "mapping": {...}}`; the optional mapping rewrites engine, warehouse, catalog and schema names and text.

`promote` does the same between two environments on the server, records it in the promotion history and keeps a rollback copy:

```bash
lakehouse promote --from dev --to qa --kinds all --preview                    # new, changed or unchanged, nothing recorded
lakehouse promote --from dev --to qa --kinds jobs --only jobs:nightly-refresh
lakehouse promote --from dev --to prod --kinds jobs,queries --confirm prod --note "release 12"
lakehouse promote --from dev --to prod --kinds jobs --mapping prod-map.json
lakehouse promotions list
lakehouse promotions rollback 87bb7d56e712 --confirm prod
```

A protected target asks for its name: in a terminal you are prompted, in a script pass `--confirm NAME`. `--dry-run` runs the whole promotion without writing. `--mapping` takes a JSON file such as `{"catalog": {"dev": "prod"}, "schema": {"staging": "analytics"}, "text": [{"find": "dev_", "replace": "prod_"}]}`. You need a write role in the target environment, and read-only or frozen targets refuse it.

### doctor

Checks the machine and the server, one line each: `PASS`, `WARN`, `FAIL` or `SKIP` (when an earlier failure makes the check meaningless).

```
$ lakehouse doctor
PASS  python          3.12.4
PASS  sdk             lakehouse-sdk 0.1.0
PASS  config file     /home/ada/.config/lakehouse/config.toml is readable only by you
PASS  settings        profile 'default', http://localhost:8000, environment server default, credential: API token
PASS  transport       https, or http to this machine
PASS  server          http://localhost:8000/api/health answers ok
PASS  authentication  signed in as ada@example.com (API token)
PASS  environment     using the server default, 'dev'
PASS api version Lakehouse Studio 0.1.0, license: Apache License 2.0
WARN  tool: xmlsec1   not found, needed for SAML single sign-on
```

It checks the Python version, the config file mode, the URL, `/api/health`, whether you are signed in, that the environment exists, the server version against the SDK version, and the optional tools `java` (Spark, Unity Catalog), `xmlsec1` (SAML), `uv`, `node` and `pnpm`. Missing optional tools are warnings, never failures. Any `FAIL` makes the exit code non-zero: 3 when sign-in is the only failure, 1 otherwise. `--json` prints the checks as a JSON array.

### service

Runs Lakehouse Studio in the background as your own user: a launchd agent on macOS, a systemd user unit on Linux. See [Deploy](/help/deploy) for the whole production setup.

```bash
lakehouse service install --print                 # show the file that would be installed, change nothing
lakehouse service install                         # write it, enable it and start it
lakehouse service status                          # installed, loaded, running, pid, and whether /api/health answers
lakehouse service stop                            # stop it (it stays installed)
lakehouse service start
lakehouse service uninstall                       # stop it and remove the file; your data is not touched
```

The files come from `deploy/com.lakehouse.studio.plist.template` and `deploy/lakehouse-studio.service` in the checkout, with `@REPO_DIR@`, `@HOME_DIR@`, `@DATA_HOME@`, `@LOG_DIR@` and `@LABEL@` filled in. The service runs `scripts/start-prod.sh`.

| Option | Meaning |
| --- | --- |
| `--root PATH` | The checkout (the folder with `backend/run.sh`). Default: `LAKEHOUSE_ROOT`, or found next to the installed program or in the current folder. A copy installed with `uv tool install` cannot find the checkout on its own, so pass `--root` or run it from inside the checkout |
| `--data-home PATH` | The data directory (`LAKEHOUSE_HOME`). Default: that variable, else `backend/data` in the checkout |
| `--log-dir PATH` | Where logs go. Default: `~/Library/Logs/lakehouse` on macOS; Linux logs to the journal (`journalctl --user -u lakehouse-studio`) |
| `--print` | Print the rendered file and exit (`install` only) |
| `--platform macos\|linux` | Render the other platform's file with `--print` |

On macOS the agent is loaded with `launchctl bootstrap gui/<uid>` and removed with `launchctl bootout`. On Linux it uses `systemctl --user enable --now`; run `sudo loginctl enable-linger $USER` so it keeps running after you log out. On Linux a path with spaces cannot be written into the unit, so such a checkout is refused with a message.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | An error: the server refused or failed the request, could not be reached, a run did not succeed, or a check failed |
| 2 | Usage error: unknown option, missing argument, conflicting inputs |
| 3 | Authentication failure: not signed in, a wrong password, an expired or revoked token |
| 4 | A quality gate was missed: `docintel eval run` or `docintel eval gate` ran fine but the evaluation is below a threshold |

Errors are printed on standard error as `error: <message>`. A 403 from the server is exit 1 with the server's own explanation (for example the missing permission or `environment_read_only`).

## Python SDK

```python
from lakehouse_sdk import Client, AuthError, PermissionDenied, NotFound, ApiError

with Client.from_config() as lh:                # arguments, LAKEHOUSE_* variables, then the saved profile
    result = lh.query("select id, name from warehouse.main.customers", limit=100)
    for row in result.to_dicts():
        print(row["id"], row["name"])
    print(result.row_count, result.truncated, result.duration_ms)

    lh.catalog_list("warehouse.main")
    run = lh.job_run(lh.find_job("nightly-refresh")["id"])
    final = lh.job_wait(run["id"])
    lh.export("select * from warehouse.main.customers", "customers.csv")
    lh.env = "qa"                               # later calls go to another environment
```

Build a client explicitly with `Client("https://studio.example.com", token="lks_...", env="prod")`, with OAuth client credentials of a service principal, `Client("https://studio.example.com", client_id="...", client_secret="dose...")` (the token is fetched and refreshed for you, see `lakehouse_sdk/oauth.py`; giving a token as well is an error), or sign in with `lh.login(username, password)` (raises `MfaRequired`, which carries the `mfa_token` for `lh.login_mfa(token, code)`).

Errors derive from `LakehouseError`. An error status becomes `AuthError` (401), `PermissionDenied` (403), `NotFound` (404), `ConfirmationRequired` (428, `.required` is the name to type) or plain `ApiError`; each carries `.status`, `.detail` (the server's message), `.body` and `.headers`. A server that cannot be reached raises `ConnectionFailed`.

The methods of `Client` follow the CLI: `query`, `export`, `catalog_list`, `catalog_describe`, `dbt_start`, `dbt_wait`, `dbt_stream`, `jobs_list`, `find_job`, `job_run`, `job_wait`, `job_log`, `vyx_answer`, `graph_path`, `graph_impact`, `environments`, `switch_environment`, `tokens_list`, `token_scopes`, `token_create`, `token_edit`, `token_rotate`, `token_revoke`, `assets_export`, `assets_apply`, `promote_preview`, `promote`, `promotions`, `promotion_rollback`, `health`, `about`, `whoami`. `call(method, path, ...)` reaches any route and returns the decoded JSON. Document Intelligence has its own namespace, `lh.docintel` (see [below](#document-intelligence-from-python)).

### Long lists from Python

Every list route pages with `page_size` and `page_token` (see [REST conventions](/help/rest-conventions)). The client follows the tokens for you: `lh.paginate(path, ...)` is an iterator over every item (pages are read lazily), `lh.list_all(path, ...)` collects them, and `lh.page(path, ...)` returns one page and its token.

```python
for row in lh.paginate("/api/settings/audit", params={"action": "token.create"}, page_size=200):
    print(row["ts"], row["actor"])
users = lh.list_all("/api/settings/users")
```

`items=` names the list inside an object answer (`items`, `runs`, `tables`); left out it is found by itself. A bare array's token comes from the `X-Next-Page-Token` header; the helpers read it. `jobs_list`, `tokens_list`, `catalog_list`, `lh.docintel.projects()` and the role helpers of `lh.rbac` already use them, so the `lakehouse` commands built on them show every item, not only the first page.

### Document Intelligence from Python

`lh.docintel` has the methods of the command line. They return the server's JSON as dicts and lists, and name things the way the command does (a project, schema, taxonomy, policy, queue or evaluation set by name or id).

```python
with Client.from_config() as lh:
    run = lh.docintel.process("Invoices", path="invoice.pdf")                   # upload, then parse, classify, extract and decide
    print(run["extraction"]["values"], run["decision"]["outcome"])

    doc = lh.docintel.pull_config("schema", "invoice", project="Invoices")      # a dict you can dump as YAML
    lh.docintel.push_config(doc)                                                # {"action": "unchanged", ...}

    started = lh.docintel.eval_run_start(lh.docintel.find_eval_set("Invoices", "golden")["id"])
    final = lh.docintel.eval_wait(started["id"])
    if not lh.docintel.eval_gate(final["id"], min_field_f1=0.9)["passed"]:
        raise SystemExit(4)
```

The rest follow the same pattern: `projects`, `create_project`, `set_defaults`, `upload`, `documents`, `parse`, `extract`, `classify`, `decide`, `runs`, `wait_run`, `configs`, `versions`, `diff`, `rollback`, `review_next`, `review_action`, `batch_start`, `batch_wait`, `results_csv` and `export_results`. A failed call raises the usual errors; the server's stable error code (`schema_invalid`, `file_too_large`, `version_conflict` and so on) is in `error.body["code"]`. Every route also has a typed function in the generated client (`lakehouse_api/api/docintel/`).

### Access from Python

`lh.rbac` has the methods of `lakehouse rbac`. They return the server's JSON as dicts and lists, and take roles and people by name.

```python
with Client.from_config() as lh:
    lh.rbac.assign("ada", "Analyst", workspace="qa", days=30)             # or scope="account", effect="deny"
    why = lh.rbac.explain("ada", permission="sql.execute", workspace="qa")
    print(why["allowed"], why["reason"])
    report = lh.rbac.reviews(workspace="qa")                              # report["items"], report["flagged"]
    plan = lh.rbac.config_import(lh.rbac.config_export(), dry_run=True)   # nothing is written until dry_run=False
```

The rest: `roles`, `role`, `role_create`, `role_update`, `role_delete`, `role_clone`, `role_usage`, `role_versions`, `registry`, `assignments`, `unassign`, `effective`, `effective_object`, `reviews_csv`, `approvals`, `decide`, `settings` and `set_settings`.

### Access requests from Python

`lh.access_requests` has the methods of `lakehouse access-requests` and returns the server's JSON as dicts.

```python
with Client.from_config() as lh:
    page = lh.access_requests.list(status="pending", q="acme", limit=50)   # page["items"], page["total"], page["counts"]
    done = lh.access_requests.approve(page["items"][0]["id"])             # done["emailed"], done["link"] (only when the email failed)
    lh.access_requests.decline("ID", message="Not right now")
    lh.access_requests.get("ID")["history"]
```

### Diagnostics from Python

`lh.diagnostics` has the methods of `lakehouse diagnostics` and returns the server's JSON as dicts. `fixer` returns the markdown text. Reading needs `diagnostics.read`, the people calls (`users`, `user_timeline`) need `diagnostics.users.read`, and changing an issue needs `diagnostics.manage`.

```python
with Client.from_config() as lh:
    page = lh.diagnostics.issues(status="new,regressed", type="server", since="2026-10-16T00:00:00Z", limit=20)   # page["items"], page["counts"]
    issue = lh.diagnostics.issue(12)                      # head, occurrences, affected users, comments, trace ids
    print(lh.diagnostics.fixer(12))                       # markdown for a developer or an AI assistant
    lh.diagnostics.trace(issue["trace_ids"][0])           # requests, errors, audit rows, runs and log lines
    lh.diagnostics.resolve(12, fix_ref="https://example.test/pr/9")   # also ignore, reopen, assign, comment
```

The rest: `occurrence`, `overview`, `activity`, `users`, `user_timeline`, `settings` and `report`. `comment` and `report` send an idempotency key (`client_id`, generated when you give none), so a retry with the same key never creates a second one.

### AI governance from Python

`lh.ai_governance` has the methods of `lakehouse ai-governance`. They return the server's JSON as dicts and lists and take templates by name or id.

```python
with Client.from_config() as lh:
    lh.ai_governance.template_assign("Confidential", workspace=True)             # or space=ID, agent=NAME, endpoint=ALIAS, pinned_version=N
    result = lh.ai_governance.test_prompt(["Card 4111 1111 1111 1111"], template="Regulated", model="gpt-4o")
    print(result["decision"], result["redacted_texts"], [m["alias"] for m in result["models"] if m["eligible"]])
    plan = lh.ai_governance.template_import(open("finance.yaml").read(), dry_run=True)   # plan["status"], plan["diff"]
    print(lh.ai_governance.activity_summary(days=30)["by_decision"])
    lh.ai_governance.migrate(dry_run=True)                                        # job state and rows per store
```

`rotate_data_key()` and `rotate_master_key()` send an `Idempotency-Key` header (pass `idempotency_key=` to reuse one across retries) and raise `TokenScopeError` when called with an API token: they need a password session (`Client.login`).

### Managed PostgreSQL from Python

`lh.lakebase` has the methods of `lakehouse lakebase`, plus the Data API. They return the server's JSON as dicts and lists; `instance` defaults to `postgres`.

```python
with Client.from_config() as lh:
    lh.lakebase.extension_install("vector", database="lakehouse")
    lh.lakebase.backup_run("full", wait=True)                                             # raises when the backup fails
    lh.lakebase.restore(name="before-incident", at="2026-10-16T09:30:00Z", wait=True)     # a new instance, never in place unless in_place=True and confirm=<instance>
    password = lh.lakebase.credential_create("reporting", database="lakehouse", schemas=["public"], days=7)["secret"]   # shown once
    rows = lh.lakebase.rest("GET", "orders", params={"status": "eq.paid", "limit": 5})    # the Data API, as the token's owner
    lh.lakebase.subscription_create("migrate", {"host": "db.example.com", "database": "shop", "user": "mig", "password": pw, "sslmode": "verify-full"}, ["orders_pub"])
    lh.lakebase.subscription_cutover("migrate")["ready"]                                  # informational: tables ready, worker running, lag from the source, setval statements
```

The rest: `overview`, `start`, `stop`, `restart`, `clone_delete`, `databases`, `database_create`, `database_drop`, `schemas`, `schema_create`, `schema_drop`, `extensions`, `extension_update`, `backup_status`, `backups`, `backup_runs`, `backup_check`, `backup_verify`, `backup_expire`, `archiving_enable`, `backup_settings`, `backup_settings_set`, `restore_job`, `restores`, `connect_info`, `connect_enable`, `connect_disable`, `ca_pem`, `credentials`, `credential_rotate`, `credential_revoke`, `sessions`, `session_terminate`, `data_api`, `data_api_enable` and `data_api_disable`.

### The generated client

For routes that have no helper, `Client.api` gives a fully typed client generated from the server's OpenAPI document. It shares the connection, credentials and environment of the `Client`:

```python
from lakehouse_sdk._generated.lakehouse_api.api.sql import execute_api_sql_execute_post
from lakehouse_sdk._generated.lakehouse_api.models import SqlRequest

with Client.from_config() as lh:
    reply = execute_api_sql_execute_post.sync(client=lh.api, body=SqlRequest(statement="select 1"))
```

Generated functions raise `lakehouse_api.errors.UnexpectedStatus` for an error status. Every route of the API has a module under `lakehouse_api/api/<tag>/`.

## Regenerating the generated client

When the API changes, rebuild `sdk/lakehouse_sdk/_generated/lakehouse_api` and commit the result. Never edit the generated files by hand: the next run replaces them.

```bash
uv tool install openapi-python-client                                  # once
sdk/scripts/generate.sh                                                # reads the schema from backend/app (no server needed)
sdk/scripts/generate.sh --url http://localhost:8000 --env qa           # or from a running server
sdk/scripts/generate.sh --file openapi.json                            # or from a saved document
```

The script dumps `/api/openapi.json`, runs `sdk/scripts/prefilter_schema.py` over it, runs `openapi-python-client` and replaces the output folder, so running it twice on the same schema gives the same files. The pre-filter makes two repairs and changes nothing else (no path, parameter, type or component name):

* FastAPI titles every inline schema ("Params", "Tags", "Config", ...), and the generator drops any model whose title collides with another one, which would silently remove endpoints such as `POST /api/sql/execute`. The cosmetic `title` strings are removed.
* A route registered for several methods at once (the Unity Catalog proxy routes) is published with one operation id for all of them, taken from whichever method Python's set iteration returned first, so the schema differed from one server start to the next and the generator kept one operation and dropped its siblings. The methods of each path are put in a fixed order and every operation id ends with its own method.

Each generated file starts with a `# generated by openapi-python-client` line so tools can skip it.

## Tests

The tests start isolated servers with their own data directory and ports (never your workspace) and exercise the library and the command. From the repository root:

```bash
uv run --no-project --with-editable ./sdk --with pytest pytest sdk/tests
```

Set `LAKEHOUSE_TEST_PORT` to the first port of a free block of 40 to choose where the test servers listen.

## Troubleshooting

* `error: cannot reach http://localhost:8000`: the server is not running. Start it with `backend/run.sh`, `make start` or `lakehouse service install`, or fix `--url`.
* Exit code 3: sign in again (`lakehouse login`) or check `LAKEHOUSE_TOKEN`, or the client ID and secret (`OAuth sign-in failed (invalid_client)`: the secret was revoked, has expired or is for another server, or the service principal is inactive). `lakehouse doctor` shows which credential is in use.
* `API tokens cannot create other tokens`: `create`, `edit` and `rotate` need a password session. Run `lakehouse login` with your password (and unset `LAKEHOUSE_TOKEN`), then repeat the command.
* 403 `token_scope`: the token's scopes do not cover the action. The message names the scopes it needs; `lakehouse tokens rotate` or a new `lakehouse tokens create --scopes ...` fixes it.
* `say how long the token should live`: `--expires` is required when creating a token.
* `unknown environment`: `lakehouse env list` shows the names you may use.
* 403 `environment_read_only` or `deploy_freeze`: the environment's protection rules refuse the action; see [Environments](/help/environments).

## Sign in with the browser (OAuth)

`lakehouse login --browser` signs you in the way `databricks auth login` does: it listens on a free port of 127.0.0.1, opens your browser (or prints the address with `--no-browser`), you sign in as usual (password, second factor, single sign-on or passkey) and choose Allow, and the command exchanges the code with PKCE and saves the profile (mode 600) with a refresh token. Every later command and every `Client.from_config()` refreshes the one-hour access token by itself and rewrites the saved refresh token as it rotates, under a lock so several processes can share a profile. It acts as you with your roles; what needs a password session (creating tokens, security settings) still does. End it with `lakehouse logout` or under Settings, Access tokens, Authorized applications. In Python: `oauth_browser.login(url)` returns the tokens and `Client(url, refresh_token=...)` uses them; a refresh token the server ended raises `AuthError` ("Browser sign-in failed (invalid_grant)"): run `lakehouse login --browser` again.
