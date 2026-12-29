# Secrets

The secrets manager keeps passwords, tokens and keys in one encrypted place and lets jobs, notebooks, apps, dbt, MCP servers, Git credentials and cloud connections refer to them by name. The stored configuration holds the name, never the value. The value is looked up on the server at the moment a run needs it, and it is replaced with `[REDACTED]` (the text Databricks shows) in the logs and output of that run.

## Concepts

- A **secret** has a scope, a name, a description and a list of **versions**. Each version is an encrypted value with who wrote it, when and why.
- Writing a new value adds a version. Rolling back adds another version that carries an older value. Nothing is ever overwritten, so the history is a complete record of what was current and when.
- The value is **write-only**. Lists, details and version history show a masked marker (`••••`; administrators, who can reveal the value anyway, also see the last four characters of long values), never the value. The only API that returns a clear value to a person is the administrator's Reveal, described below.
- Values are encrypted with Fernet (the same vault code as Git credentials and notification destinations). The key file is created on first use with mode 600, next to the database.

## Scopes

| Scope | Token in references | Where it is stored | Who can reach it |
| --- | --- | --- | --- |
| Workspace | `workspace` | `control/secrets/secrets.sqlite`, shared by every environment | Administrators create it. Each environment decides who may use it (access lists are per environment) |
| Environment | `env` | `data/secrets/secrets.sqlite` of this environment | People you give access to |
| Personal | `user` | Same file as environment secrets, this environment only | Only the person who created it, when a run acts as them |

Environments are isolated, so an environment secret in dev does not exist in prod. Create the secret again in each environment, with that environment's value. Use a workspace secret only for something that is truly the same everywhere.

## Reference syntax

```text
{{secrets/<scope>/<name>}}
```

`<scope>` is `workspace`, `env` or `user`. `<name>` starts with a letter or digit and uses letters, digits, dots, dashes and underscores (up to 128 characters). Names are not case sensitive, as in Databricks: `DB_Password` and `db_password` are the same secret, and a second one that differs only in case is refused. A scope holds at most 1000 secrets (a personal scope counts per person), the same limit as Databricks; a value is 6 characters to 128 KB, the Databricks limit. Examples: `{{secrets/env/warehouse_password}}`, `{{secrets/workspace/slack_token}}`, `{{secrets/user/github_pat}}`. Spaces inside the braces are allowed. The Secrets page has a Copy button for each reference, and the key button in the forms listed below inserts one.

A reference can sit inside a longer text, for example a connection string `postgres://app:{{secrets/env/db_password}}@db/app`. Each distinct secret in a text is looked up once.

In a notebook cell or a Python job task, call the helper instead:

```python
password = secrets.get("env/db_password")
```

## Where references are accepted

A reference is resolved only in these places. Anywhere else it stays literal text.

| Place | What is resolved | When |
| --- | --- | --- |
| Job tasks | Every text in the task configuration (SQL statement, shell command, Python script, notebook and nested job parameters, dbt vars for tasks that run on a host or pool), and the job's parameter values for Python and notebook tasks | When the task starts, as the person who started the run (scheduled runs act as the job's owner) |
| dbt (the dbt page and local dbt job tasks) | The `vars` mapping | When the dbt command starts. The run record keeps the reference |
| Notebook cells and Python job tasks | `secrets.get("scope/name")` | When the helper is called, as the person who runs the cell |
| Hosted apps | The values in the app's environment variables | Each time the app starts, restarts or deploys, as the person who does it |
| MCP servers | The environment values and the auth value | When a tool is called or the server is discovered, as the caller (who needs CAN_USE on the secret) |
| Git credentials | The token or private key | Whenever git runs with the credential, as the credential's owner |
| Cloud connections | The secret fields (keys, passwords, private keys) | Whenever the connection is used, as the person who saved it |

Stored configurations keep the reference text. They are never rewritten with the value, and exports, promotions and API responses carry the reference only.

A resolution that fails (the secret does not exist, or the identity may not use it) stops the run with a message such as `Secret 'env/db_password' was not found, or alice@example.com is not allowed to use it`. Messages never contain a value.

## In SQL: secret(scope, key)

`secret('<scope>', '<name>')` returns the value of a secret inside a SQL statement, the way the Databricks [`secret` function](https://docs.databricks.com/gcp/en/sql/language-manual/functions/secret) does. The scope is `workspace`, `env` or `user`, as in a reference.

```sql
SELECT sha2(secret('env', 'api_key'), 256) AS fingerprint;
SELECT secret('env', 'api_key');          -- shows [REDACTED]
```

The value is looked up on the server when the statement runs, inside the engine, for the person the statement acts as. The statement text, the query history and the audit trail keep the call (`secret('env', 'api_key')`), never the value.

- **Arguments.** Both arguments are string literals. A bound `:name` parameter counts, because it becomes a literal before the statement runs. A column, an expression or a missing argument is refused with `INVALID_SECRET_LOOKUP.SECRET_FUNCTION_SCOPE_NOT_CONSTANT`, `INVALID_SECRET_LOOKUP.SECRET_FUNCTION_KEY_NOT_CONSTANT` or `WRONG_NUM_ARGS.WITHOUT_SUGGESTION`, as in Databricks. Key names are not case sensitive, like everywhere else.
- **Who.** The person whose statement it is needs CAN_USE on the secret (administrators hold every level, and a `user` secret works only for its owner), the same check as a reference or `secrets.get`. A missing secret and a secret the person may not use get the same message, `INVALID_SECRET_LOOKUP.SECRET_FUNCTION_LOOKUP_FAILED`, so a refusal does not tell which secrets exist. An API token needs the `secrets.use` scope next to a SQL scope (`sql.read` or `sql.write`), and the person still needs CAN_USE: a token never has more than its owner.
- **Where it works.** The SQL editor and its API, SQL warehouses, exports, notebooks (`sql()` and SQL cells), SQL tasks of jobs, alerts, dashboard datasets and dbt models. A dashboard dataset runs with the dashboard's credentials: the publisher's with publisher credentials (the lookup is the publisher's, and a viewer sees the masked result like anyone), or the viewer's with individual credentials, who then needs CAN_USE.
- **Limit and audit.** A person may make 120 secret lookups a minute; a statement counts each distinct secret once, however many rows call it, and a refused lookup counts too. Each statement and secret writes one `secret.use` audit row (context `SQL statement`, or `dbt <command> run <id>` for a dbt run); a refusal is a `denied` row. A secret that a statement reads is looked up once for the whole statement, so a rotation reaches the next statement.
- **Other engines.** Only the DuckDB engine can look a secret up inside the engine. PostgreSQL, Spark, chDB and Unity Catalog (OSS) refuse the call with `INVALID_SECRET_LOOKUP.SECRET_FUNCTION_NOT_SUPPORTED`: the only way there would be to put the value into the text of the statement, where the engine may log it.
- **Not included.** `try_secret` and `list_secrets`, the two related Databricks functions, do not exist here. The Secrets page lists the secrets you may see.

### What is hidden

Wherever the value appears in a result, an error message, a query history row, an export, a notebook output or a job run, it is replaced with `[REDACTED]`, as Databricks does for `secret()` output. The match is exact on the value (also inside a list, struct or map key), so concatenation is covered: `secret('env', 'k') || '-x'` shows `[REDACTED]-x`. A transformed value is not recognised, exactly as Databricks documents: `upper()`, `reverse()`, `substr()` or `base64()` of a secret show their result, and a comparison such as `secret('env', 'k') = 'abc'` yields a boolean, not the value. Give CAN_USE only to people you would trust with the value.

### Writes

To avoid storing a secret by accident, a statement that writes (INSERT, UPDATE, DELETE, MERGE, CREATE TABLE AS, COPY and the like) may use a secret only inside `sha`, `sha1`, `sha2`, `md5` or `aes_encrypt`, which Databricks also allows for DML. Any other call in such a statement is refused, also when a view brings it in: `CREATE VIEW v AS SELECT secret(...)` is allowed because a view stores the call, and `CREATE TABLE t AS SELECT * FROM v` is then refused. As in Databricks this is a guard against accidents, not against code that transforms the value on purpose.

### dbt

A dbt model may call `secret()`. dbt runs in its own process, so each call goes back to the API with a credential minted for that run (the channel the document functions use). It acts as the person who started the run, is audited with the run as its context, and is looked up once per run. The run log, node results and summary are masked with the values the run resolved. dbt itself does not check what a model does with the value: a model that materializes `secret(...)` stores it, so hash it. The `secret()` call is not allowed in a hand-started `dbt run` outside Lakehouse Studio, which has no credential.

## Access control

Secrets use the same object access lists as other kinds, with three levels. Each includes the ones before it.

| Level | What it allows |
| --- | --- |
| CAN_READ | See the name, description, versions and last use. Never the value |
| CAN_USE | Refer to the secret from a run. Using a secret does not give the right to read it |
| CAN_MANAGE | Write a new version, roll back, edit the description, delete, and change the access list |

Two permissions gate the levels. `secrets.read` (Editor, Viewer, Admin) is needed to list secrets and see their metadata. `secrets.manage` (Editor, Admin) is needed to create secrets and to change the ones you hold CAN_MANAGE on. Viewers can read metadata of secrets they were granted and can change nothing. Administrators hold every level.

Unlike other objects, a secret with an empty access list is **closed**, not open: administrators and the person who created it (who is added with CAN_MANAGE at creation) reach it, nobody else. Add people or groups from the shield button on the Secrets page. Access lists are kept per environment, which matters for workspace secrets: grant access in each environment that needs it.

Connections that hold a reference delegate it. A Git credential or cloud connection resolves its references as the person who saved it, who needs CAN_USE on the secret when saving and at every use. Everyone who may use the connection (its own sharing rules decide) reaches the secret through it.

## Reveal

Administrators can reveal a value from the Secrets page (the eye button). Reveal needs a written reason, is limited to 5 reveals per administrator per minute (in each environment's API process), and writes a `secret.reveal` audit row with the reason and the version. The value is shown once and forgotten when the dialog closes. A denied or rate limited attempt is audited too. Nobody else, including the creator and CAN_MANAGE holders, can read a value through the API.

## What is audited

| Action | Written when |
| --- | --- |
| `secret.create`, `secret.update`, `secret.rollback`, `secret.delete` | A secret is created, gets a new value, is rolled back or deleted |
| `secret.access` | The access list of a secret is changed |
| `secret.use` | A reference, `secrets.get` or the SQL function `secret()` is resolved. The row names the secret, its version and the context (job, run and task, notebook, SQL statement, app, dbt run, MCP server). A refused resolution is recorded with outcome `denied` |
| `secret.reveal` | An administrator reveals a value, or tries to and is refused |

No row, response or log carries a value. Each secret also keeps `last used at`, who and where, shown in the table.

## Masking in logs and output

For each run, the values it resolved are masked as `[REDACTED]` in:

- job task logs, task values and result tables, and the task error;
- dbt run logs, node results and summaries, and the files dbt keeps itself (`logs/dbt.log` and `target/run_results.json` of the project), which are masked in place when the run ends;
- notebook cell output (text, results, errors and the variables panel), for values fetched with `secrets.get`, in the kernel itself before anything leaves it;
- SQL results, error messages, exports and the notebook, job and dashboard output of a statement that calls `secret()` (see [In SQL](#in-sql-secretscope-key));
- the hosted app's log as shown in the app's Logs tab;
- audit row details (any value this API process has resolved).

Masking is exact match on the value, its JSON-escaped form, and each long line of a multi-line value such as a PEM key. It is a safety net against accidents (a print, an exception, an echoed statement), not a barrier against code that means to leak: a value that is transformed (base64, reversed, split across several writes) is not recognised. A value of fewer than 6 characters cannot be saved, because masking it would hide ordinary words.

## Rotation guidance

1. Write the new value from the Secrets page (Edit, then a new value and a comment). It becomes the current version at once.
2. Runs that start afterwards use it. A running job task, notebook kernel variable or app process keeps the value it already read: restart apps and re-run notebook cells that must pick up the change. Git credentials and cloud connections cache the resolved value for up to 60 seconds.
3. Change the credential at the provider before or together with the new version, then check the next run.
4. If the new value is wrong, roll back from the version history. The rollback adds a new version, so the history shows what happened.
5. Rotate any value that was ever typed into a place that is not a secret (a literal in a job, a notebook cell or a log) and replace it by a reference.

## Environments and promotion

Secrets never travel in promotion payloads. A job promoted from dev to prod keeps `{{secrets/env/db_password}}` as text, and the target environment must have its own secret with that name. Create it in the target environment before the first run. Cloning an environment with "exclude secrets" leaves the environment's secrets (the `secrets` directory and the access lists) behind; a full clone copies them with their key. Workspace secrets live in the control directory and are not part of any environment's state.

## Limitations

- **Code that runs on the server can read the key.** Notebook kernels, jobs, hosted apps and dbt run as the platform's operating system user, which can read the data root and the key files (see `backend/SECURITY.md`). Encryption protects backups, copies of the database file and the API. It does not protect a secret from someone who can run code in the same environment. CAN_USE decides who may reference a secret in the application, not what code you allow to run.
- A person who may use a secret in a run can make that run print it in a form masking does not recognise. Give CAN_USE to people you would trust with the value.
- Apps receive the value in their process environment and may log it. The app's log file on disk is written by the app and is not masked; only the view in the app's Logs tab is, and only for values resolved since the API last started.
- Shell tasks that run on a host over SSH get the resolved value inside the command line, where the host's process list may show it. Prefer a Python task and `secrets.get`, or pass the value through the job's parameters.
- A task value that equals a secret is masked, so a downstream task sees `[REDACTED]`.
- Personal secrets are per environment. There is no secret scope that follows a person across environments.
- Access lists and last-use stamps of workspace secrets are kept per environment, but the audit rows of a use go to the environment that made it.
- Deleting a secret does not edit the jobs, apps and connections that refer to it. They fail with a clear message until a secret with that name exists again.
