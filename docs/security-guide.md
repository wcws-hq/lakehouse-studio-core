# Security guide

This guide summarises how Lakehouse Studio protects data and what it leaves to you. It builds on `backend/SECURITY.md`, which has the detail and the residual risks of every hardening finding. Read the checklist below before anyone but you uses the workspace.

## The model in one paragraph

Lakehouse Studio is one workspace for one organisation, and an account can hold several workspaces (environments). Signed-in people are not equally trusted: **roles** granted by **assignments** (to a person, a service principal or a group, at account or workspace scope), **object access lists**, **data policies** (row filters and column masks) and per-environment protection rules decide what each person may read and change. With `LAKEHOUSE_AUTH=disabled` (the default, for one person on loopback) there is a single caller, the workspace owner, and none of those checks separate anyone. See [Concepts](/help/concepts) for the terms and [Access control](#access-control-roles-and-assignments) for the rules.

## Trust boundaries

| Boundary | What protects it |
| --- | --- |
| Browser and API | Session cookie, API token or kernel credential. Every route decides access from the resolved person. |
| Governed SQL | Data policies are enforced by rewriting each statement in the governed engine. Code that reads table files directly (Delta history, change feed and merge, Delta Sharing, raw file exports) cannot be rewritten and is refused where a policy applies. See [Governance](/help/governance). |
| Code runners | Notebook kernels (Python and `%sh`), job Python and notebook tasks, hosted apps and package installs run in a **sandbox** on a Linux server where the sandbox helper is installed: their own user id, their own workspace, no view of the control directory, the keys or other people's data, limits and a network policy ([the mechanism](#code-execution-sandbox-the-mechanism-and-why-this-one)). Where it is not installed (macOS, a server not set up yet, `best_effort`) they run as the **operating system user of the platform** and can read the data root, including the control directory and every `secret.key`; policies and ACLs do not hold against them. dbt runs, MCP stdio servers, document parsing and the managed sidecars always run as the platform user. |
| Public request form | The only unauthenticated write route is `POST /api/access-requests`, which stores a request and nothing else. It is closed unless an account admin turns it on, answers every valid submission the same way, and is protected by rate limits, a daily limit, a honeypot, a signed minimum-fill token, an 8 KB body cap and an Origin check. See [Access requests](/help/access-requests). |
| Outbound connections | Hosts that a user names (MCP servers, notification destinations, Delta Sharing providers, ingestion sources) are judged by one module that resolves names once, checks every address and connects to an address that passed. |

**Not enforced by the application itself:** operating system isolation between users (the sandbox helper provides it for code runners, not for the rest), egress filtering for everything but sandboxed runs, rate limiting beyond the webhook receiver and the public request form, and tamper evidence of the audit table.

## Access control: roles and assignments

One module decides every permission question, and every route, the SQL engine and the web app ask it. There is no second mechanism.

### Roles and presets

A **role** is a named set of permissions. Each permission has a plain label and a risk level (low, medium, high, critical) in the permission picker. Roles come in four kinds:

* **System roles**: Owner, Admin, Editor, Viewer and Account Admin.
* **Presets**: Analyst, Data Engineer, ML Engineer, Auditor, Security Admin, and Billing and Ops Viewer.
* **Custom roles**: roles you create. Every change keeps a version with who made it and why. Before you save a change, the role editor shows how many people and groups will gain or lose access.
* **Migrated roles**: generated when an older installation was upgraded. A role named `Migrated deny <code>` holds exactly the permissions that an old per-environment role override took away, and is attached with a deny assignment (see [Environments](/help/environments)). Migrated roles cannot be edited; remove their assignments when you no longer need them.

System roles and presets are protected templates. You clone them and edit the copy. They cannot be edited or deleted, and promotion never creates or changes them. A role that is in use cannot be deleted until you choose a role to move its assignments to.

### Assignments and scope

An **assignment** gives a role to a person, a service principal or a group. It has a **scope**: **account** (every workspace, and the only place the `account.*` permissions apply) or **workspace** (one environment). An assignment is **allow** or **deny**, may carry an **expiry** (a date, or a number of days), a note, and a source (`manual`, `sso`, `config` or `migrated`). An expired assignment stops counting at once, without anyone removing it. The `max_assignment_days` setting adds an expiry to administrative grants made without one.

Changing assignments at a workspace needs `identity.manage` or `admin.manage` held at that workspace. Account admins and the owner may change them anywhere. The default roles on a person's page in Settings are account scope assignments, so they apply in every workspace.

### Groups

People, service principals and other groups can be members of a group, and a role assigned to a group reaches every member. Groups can **nest**: members of a child group get what its parents have. Nesting is cycle safe. A group can have **owners**, who may add and remove members of that group only, and only people whose permissions do not exceed their own. Groups and memberships that come from single sign-on claims (for example a groups claim mapped in [SSO setup](/help/sso-setup)) are marked **managed**. They are synchronised at each sign-in and cannot be removed by hand. Manual memberships stay manual.

### The directory of users and groups

Seeing everyone in the workspace is a permission of its own, **`identity.read`** ("See users and groups", medium risk). The Owner, Admin, Security Admin and Auditor roles hold it, and so do holders of `identity.manage` or `admin.manage`. The full lists of users, service principals and groups, with email addresses, roles and group memberships, answer 403 to everyone else, and the refusal is written to the audit log. Everyone can still read their own profile.

Sharing something with a person must not need that list, so every signed-in person can search a **people and group picker**: `GET /api/directory/principals?q=<text>` needs at least 2 characters, returns at most 10 matches (20 with `limit`), covers active people only and returns just an id, a display name and a username (a group: an id and a name). `ids=` or `usernames=` (up to 50) resolves ones a screen already holds. Share and access dialogs, owner pickers and notification recipients use it. A group owner sees the groups they own in the group tree and may open them. A token needs `workspace.read` for the picker and `admin.read` for the full lists.

The Databricks workspace SCIM API (`/api/2.0/preview/scim/v2`, see [SCIM API](/help/scim)) manages people, service principals and group membership through the same guards, approval rule and audit events as the pages above. It is not a second authority: an Editor, Analyst or Viewer reads only their own record, a group owner changes only their group's members, and a token needs the `admin.read` or `admin.manage` scope.

### How effective permission is computed

For a person in a workspace:

1. Collect every **allow** assignment at account scope and at that workspace, given directly or through any group the person belongs to (nested groups included), that has not expired. The union of those roles' permissions is the starting set.
2. Remove the permissions of every **deny** assignment at those scopes. **Deny wins** over any allow, however it was granted.
3. Keep only `account.*` permissions that come from account scope.
4. If the request uses an API token, keep only what the token's scopes allow (see [API token scopes](#api-token-scopes)).

The **workspace owner** is break-glass: the owner always holds everything, cannot be denied, and the Owner assignment cannot be removed.

### Object access

A permission says what kind of thing a person may do. An **object access list** says which objects. Both are required, and the explain view shows both. For an object:

1. The API token's ceiling applies first.
2. `admin.manage` bypasses object access lists. For catalogs, schemas and tables, so does `catalog.admin` (the data steward permission).
3. A **deny rule** on the object or on any container above it, for the person or any group of theirs (nested included), beats everything below.
4. If no access list or allow rule exists on the object or anywhere in its chain, the object is **open** to anyone who holds the permission, with three exceptions. Secrets are closed until someone is given access. Catalogs, schemas and tables follow the workspace's [table access mode](#table-access). Folders, notebooks, saved queries and dashboards follow the workspace's [workspace items visibility](#workspace-items), which is private by default: only the creator, administrators and the people the item is shared with see it, and everyone has full permission in the Shared folder.
5. Otherwise the person gets the highest level from the entries on the object or on its containers. Folders pass access to what they hold (folder to notebook, query and dashboard), and catalogs pass it down to schemas and tables.

Inherited entries show as read-only in the share dialog.

**Jobs.** A person who may view or run a job but not manage it (no CAN_MANAGE, not the owner, not an administrator) still gets the job and its runs, redacted: the tasks keep their names and types but no configuration, parameter defaults and values are blank, task output is empty, and the response carries `redacted: true` (`can_manage: false` on the job). The job and run pages say so. Reading task logs and editing, deleting or repairing remain refused.

### Table access

One setting per workspace, `table_access_mode`, decides what a table with no grant means, and one resolver (`rbac.py`) answers it for every path: the Catalog Permissions and Policies tabs, the SQL editor, notebooks, dashboard datasets, Vyx, jobs, MCP and agent `run_sql`, exports, document SQL functions, the Delta endpoints, and the explorer, lineage, graph and Discover lists.

| Mode | Meaning |
| --- | --- |
| `grants` | A table is readable only with a grant (or access-list entry) on it, its schema or its catalog, or by owning it or a container of it. This is the default of a new workspace. |
| `open` | Every member with `catalog.read` reads every table nobody restricted. A grant, an access-list entry or an allow rule on a table or a container closes it to everyone not named. A workspace that existed before the setting keeps this mode. |

In both modes administrators (`admin.manage`) and data stewards (`catalog.admin`) pass, a deny rule beats every grant, and an owner (the creator, the person a dbt run acts as, or a name set in Catalog > Permissions) holds every privilege on what they own. Privileges map to levels: BROWSE, USE CATALOG and USE SCHEMA give CAN_VIEW (list and describe); SELECT gives CAN_READ; MODIFY, INSERT, UPDATE and DELETE give CAN_EDIT (which includes reading); MANAGE and ALL PRIVILEGES give CAN_MANAGE. CREATE TABLE, CREATE SCHEMA, CREATE VOLUME and CREATE FUNCTION let a person create inside a container and never read what is already there. A grant to `account users` reaches every signed-in person. A person with a grant inside a catalog or schema can browse to it.

On the SQL path every statement is parsed for people the mode limits: reads need SELECT on each table, INSERT, UPDATE, DELETE and MERGE need MODIFY, CREATE TABLE and CREATE VIEW need CREATE TABLE on the schema, CREATE SCHEMA needs CREATE SCHEMA on the catalog, DROP and ALTER need MANAGE. Commands that cannot be analysed are refused, and so are reading files by path, ATTACH, COPY and ClickHouse (chDB) for limited people, because those reach data without naming a table. A refusal says which privilege is missing and who can grant it (the owners and MANAGE holders of the object chain, or a workspace administrator). Decisions are cached per person and object until grants, roles or policies change, so a 20-table statement costs about a millisecond and listing 5,000 tables asks the database nothing.

Switching modes is Settings > Identity and access > Data access (`PUT /api/rbac/data-access`). The page previews the change (for example "412 tables become restricted"). Moving to `grants` first creates grants of SELECT and MODIFY to `account users` on the widest object that has no restriction of its own, so nobody loses access they have today; objects that already have grants stay as closed as they are. Narrow access from there with normal revokes. A dry run changes nothing. Shared metastores (Unity Catalog attached through the account console) use the same decision with the metastore's own grants and owners and are always in `grants` mode.

Limits: names can still be learned through `SHOW` statements and `information_schema` queries, which list objects without reading them; hide names with the explorer, Discover and the engine metadata endpoints, which are filtered. The dbt command line and any child process with its own database connection run as the operating system user, not under table grants (that is `code.execute`); record who ran a dbt build and treat `code.execute` as shell access.

### Workspace items

The workspace browser has the three special folders of Databricks. None can be renamed, moved or deleted. **Workspace** is the root and lists the others. **Shared** gives every signed-in person full permission (CAN_MANAGE) on what is filed in it, as Databricks does. **Users** holds one home folder per person, `Users/<username>`, private to that person and to administrators in private mode, kept when the person is deactivated, and created at first visit and at upgrade for every existing person. Items created outside the browser, for example from the query list, land in the creator's home. **Git folders** sit beside them.

One setting per workspace, `workspace_items_visibility`, decides what a folder, notebook, saved query or dashboard with no access list (of its own or inherited from its folder) means.

| Mode | Meaning |
| --- | --- |
| `private` | Only the creator, administrators (`admin.manage`) and the people, groups or `account users` named on its access list see and use it. This is the default of every new workspace and of an upgraded one. |
| `open` | Everyone who holds the permission (for example `workspace.read`) sees and uses every item nobody restricted, as in Databricks, where only home folders are private by default. What is filed in `Users/<username>` or `Users/Unassigned` stays private. The folder layout stays; nothing is moved back. |

* **No permission.** A person without permission does not see the item in lists, search, Recents, lineage or Discover, and opening it by link gives a 403 page. This is stricter than Databricks, where names in a reachable folder can still be listed.
* **Levels.** CAN_VIEW views, CAN_RUN runs, CAN_EDIT clones, exports and edits, CAN_MANAGE creates, imports, deletes, moves, renames and changes permissions. Administrators hold CAN_MANAGE on everything.
* **Creator.** Folders, notebooks, saved queries and dashboards record the username of the person who made them. Only administrators change the access list of Users, Shared and Git folders; the owner of a home may share it or anything in it.
* **Upgrade.** Items under the old single Home moved into the home of their recorded owner, and the old Drafts folder was dissolved the same way. Items with no recoverable creator are in the administrators-only `Users/Unassigned`. Dashboards made before creators were recorded went to the person who published them, otherwise to Unassigned. Every person's home was created, Shared got its list, and one audit row, `workspace.visibility.default`, was written.
* **Read time filtering.** Lists, search, Recents, lineage, Discover and AI search drop hidden items for each person when they read, so a hidden name, count or text match never leaks.
* **References from jobs and alerts.** Creating a reference to a notebook, saved query or dashboard needs the level on that item. The run-as identity must hold that level at run time. A person who can view the job or alert sees the referenced item's name only if they can view the item. Run results stay visible to whoever can view the run, but never the item's source.
* **Switching.** Settings > Identity and access > Workspace items, or `PUT /api/rbac/workspace-visibility` (`admin.manage`). It previews the counts first, deletes and shares nothing, is idempotent and is audited as `workspace.visibility`.
* **Visual Data Prep flows and the generic item routes.** A flow has no access list of its own: it is filed in a folder (its creator's home unless it was moved) and uses that folder's list, and its creator and administrators hold every level. The same decision applies on `/api/prep/flows/{id}` and on the generic routes `/api/workspace/items/{kind}/{id}` (read, rename, move, favorite, copy, trash, restore): read is CAN_VIEW on the folder, rename and move CAN_MANAGE, favorite CAN_EDIT, copy CAN_VIEW on the flow and CAN_EDIT on the folder the copy lands in. Changing or copying a flow also needs `catalog.write`, as on `/api/prep`, so an Analyst can never change a flow even in a folder shared with it. The generic routes serve only the kinds they know (folder, notebook, query, file, alert, dashboard, prep flow); any other kind answers 404, and a new kind starts closed until its authorizer is written (`routers/workspace._AUTHORIZERS`). A flow that does not exist answers like a hidden one (403, 404 for administrators).

Limits: private mode is an application boundary, like every access list. Code that runs as the platform user (kernels, jobs, apps) reads the workspace files directly, and a copy of an item is a new item owned by whoever made the copy. Results that a run wrote stay visible to whoever can view the run.

### ML, AI and platform objects

Experiments, registered models, serving endpoints, feature views, agents, MCP servers, skills, AI Search indexes, evaluation sets, hosted apps, jobs, ingestion pipelines, Document Intelligence projects and review queues follow the same rule as Databricks: the creator holds CAN_MANAGE, administrators hold everything, and nobody else holds anything until an access list gives it. The workspace setting above decides the unshared case: nothing in `private`, the first level (read, view or use) in `open`. No default ever reaches CAN_EDIT or CAN_MANAGE on these kinds. A permission such as `sql.execute` or `catalog.write` lets a person use a feature; it does not give them somebody else's object. The fixed shared defaults are CAN_RUN on Vyx spaces (finding F13), CAN_QUERY on gateway endpoints that administrators publish, and CAN_USE on shared extraction schemas, taxonomies and policies. A job is not one of them since round two of the penetration test (vuln-0001): its creator is the job's owner (Databricks IS OWNER), and in `open` mode everyone else holds CAN_VIEW, which shows the job and the status, timings and errors of its runs. Logs and task output need CAN_MANAGE_RUN, task settings and parameter values CAN_MANAGE. Run lists, the Jobs API, Discover, the knowledge graph, Learn and the health overview leave out the jobs and runs a person may not see. An ingestion pipeline (CAN_VIEW, CAN_RUN, CAN_MANAGE) is private to its creator and administrators the same way: it used to be readable, with its sources, paths, schedule and target, by every signed-in person.

* **Read-only roles can ask, query and comment where the access list says so.** The request gate refuses every change to a role without a write permission, except the allow-list in `app/auth/object_posts.py`: Playground chat, Query on a serving or gateway endpoint, asking a Vyx space and notebook comments. Each entry passes only when the resolver grants CAN_QUERY (endpoint), CAN_RUN (Vyx space) or CAN_VIEW (notebook) on the object the request names, and the route checks again. No grant, or a grant on another object, keeps the 403. A Vyx answer for such a role never changes data, and a token needs the scope of the route.

* **Every creation path records the creator,** and the upgrade records it for existing objects (store, audit log, else `unassigned`, which is for administrators only).
* **Run as.** A hosted app and a job run as their creator, so changing them needs CAN_MANAGE. Agent runs, AI Search queries and MCP tool calls run as the person who asks, so an agent never lends its author's grants to anyone.
* **Credentials.** An MCP server's connection details, hosted app environment values, gateway provider keys and key hashes are masked or hidden below CAN_MANAGE; the AI gateway's provider settings, usage and logs are for administrators and `ai.activity.read` holders.
* **Reads leak nothing.** Lists, search, the knowledge graph (node, neighbours, paths, impact, counts, glossary links, export), lineage, Discover, tool catalogs and "used by" panels drop what a person cannot see, and a hidden object answers 404 like a missing one. `scripts/check_ml_ownership.py` and `scripts/check_workspace_privacy.py` sweep every GET route for unique markers.

The [governance guide](/help/governance) lists the permission levels. The audit trail records each access change as `permissions.update`.

### Safety rules

* Nobody can hand out a permission they do not hold themselves. Account admins may hand out workspace roles. Putting a permission into a role, a group's roles or an assignment all follow this rule.
* The last standing administrator cannot be removed, demoted, denied or deactivated.
* Granting yourself something you do not already hold is recorded in the audit log as `rbac.self_elevation`.
* With the setting `require_admin_approval` on, granting a role that holds `admin.manage`, `identity.manage` or `account.admin` waits for a second administrator. The person who asked cannot approve their own request. Pending requests are listed by `lakehouse rbac approvals list` and in the access settings of the web app.

### Who can change what

Roles, groups, people, credentials, single sign-on and the token policy are **account-wide**: one identity database serves every workspace. A workspace administrator (`admin.manage` or `identity.manage` in one workspace) cannot use that to reach the account or other workspaces.

* **Owner.** Can do everything, and is the only one who can reset, delete or deactivate the owner or an account admin.
* **Account admin.** Changes roles on people, service principals and groups (they apply in every workspace), invitations that carry roles or groups, single sign-on, the token policy, the access settings (`require_admin_approval`, `max_assignment_days`) and pre-assigned workspaces.
* **Access requests.** Looking at requests needs `access_requests.read` and deciding on them needs `access_requests.manage`. Both are account-scope permissions held by the Account Admin role and the owner, so a workspace administrator cannot use them. Approving creates an invitation under the invitation rules below, with the default role from the account settings and no group or workspace. See [Access requests](/help/access-requests).
* **Workspace administrator.** Assigns roles inside their own workspace, resets and manages ordinary people, and invites people with no roles or groups. They cannot reset, delete or deactivate the owner, an account admin, or another person who administers the same workspace (or the account) unless they manage identity there themselves. They can read, but not change, single sign-on and the token policy. Changing a role's permissions or deleting a role that is assigned somewhere, and changing a group's members, owners, nesting or existence, needs standing at every scope where it is used.
* **Group owner.** Adds and removes members of their own group, and cannot hand out more than they hold. Group owners named before this change keep that right.

In practice:

* Nobody resets their own password or second factor through the administrator routes (use Profile), and nobody deletes or deactivates themselves.
* An administrator reset signs the person out of every session and trusted device, and a password reset always requires a new password at the next sign-in.
* **Invitations.** Roles and groups on an invitation apply in every workspace, so issuing one needs `identity.manage` at account scope or the account admin role, and nothing beyond what the inviter holds (the Owner role only from the owner; administrative roles go through approval when `require_admin_approval` is on). The check runs again when the invitation is accepted, also through single sign-on, against the inviter as they are then. If the inviter lost the role, was deactivated or deleted, the invitation is revoked, nothing is granted and the audit log gets an `invite.accept` entry with outcome denied. A workspace administrator can invite people with no roles and assign roles in the workspace afterwards.
* Refusals of these account-level changes are audited as `permission.denied`.
* Group access-list entries are per workspace and cannot be checked against account scope, so any identity manager can still add people to a group that holds no role.

### Switching exports and downloads off

Two switches in **Settings, Workspace settings, Security, Downloads and exports** take whole classes of files out of a workspace. Both are on by default and belong to one workspace (an environment), and a person with `admin.manage` in that workspace changes them (an Owner or Admin; Editor, Analyst and Viewer cannot). Every change is audited as `settings.update` with the old and the new value.

* **Notebook exporting** (`enableExportNotebook`). Off: `GET /api/workspace/notebooks/{id}/export` (every format), `GET /api/workspace/nodes/{id}/archive` (a folder as a zip) and the promotion export of the notebooks kind (`POST /api/environment/assets/export`) answer 403.
* **Results download** (`enableResultsDownloading`). Off: `POST /api/export/query` and `POST /api/export/rows` (CSV, TSV, Excel, JSON, Parquet, the SQL editor, notebook, dashboard, Vyx and Document Intelligence grids), the dashboard PDF (`GET /api/dashboards/{id}/pdf`) and the Document Intelligence table and results CSV (`format=csv`) answer 403.

The refusal is `403 {"detail": "Notebook exporting is turned off for this workspace. Ask a workspace administrator to turn it on in Settings, Workspace settings, Security.", "code": "workspace_setting_disabled", "setting": "notebooks.export_enabled"}`; the same body, with Results download, for the other switch. It comes first, before the route reads anything for the file, so it says nothing about whether an id exists. Showing a result on screen, running a query, opening and editing a notebook, and the JSON of a table are never affected.

Set them from the Security page, with `PUT /api/settings/workspace` (`notebooks.export_enabled`, `results.download_enabled`, booleans) or with the Databricks workspace-conf API, which keeps every value a string:

```
PATCH /api/2.0/workspace-conf    {"enableExportNotebook": "false", "enableResultsDownloading": "false"}
GET   /api/2.0/workspace-conf?keys=enableExportNotebook,enableResultsDownloading
```

Only these two keys are served; any other key (including `enableTokensConfig` and `enableIpAccessLists`, which have their own APIs here) and any value other than `"true"` or `"false"` is a 400 `INVALID_PARAMETER_VALUE`, and a body with one bad key changes nothing. A token needs `admin.read` to read and `admin.manage` to change them. The web app hides the Export and Download buttons from the `capabilities` of `GET /api/settings/whoami`; people see the change after they reload the page, and the server refuses in the meantime.

What the switches cannot do, honestly: the grid builds CSV, TSV and JSON of the rows already on screen in the browser (the web app hides those buttons, but the server never sees that file), still offers **Copy to clipboard** (Databricks keeps that behind a separate switch), anyone allowed to read a result can read it on screen or through `POST /api/sql/execute`, and a notebook that is open in the browser is already in the browser. They stop files the server writes, not the right to look. Backups (`admin.manage`), workspace file and volume downloads, MLflow artifact downloads, audit and diagnostics exports, AI conversation and run exports and the dashboard definition file (`.lvdash.json`) are separate features and are not controlled by these two switches.

A third switch of the same kind, **Direct model access** (`gateway.direct_access_enabled`, on by default, `PUT /api/settings/workspace` or the AI Gateway block of the Security page), controls the AI Gateway's virtual keys. Off: the proxy refuses every virtual key with 403 `direct_access_disabled`, and `POST /api/gateway/keys` and `POST /api/gateway/keys/{id}/rotate` answer the `workspace_setting_disabled` body above with `"setting": "gateway.direct_access_enabled"`. Revoking a key still works, and the app's own calls (Playground, Vyx, agents, AI functions) are unaffected. It is not part of the workspace-conf API.

### Access reviews

The access review report lists every assignment with who holds it, how (directly or through which group), who granted it and when, when it was last used, and flags: `admin`, `stale` (unused for 90 days by default), `never_used`, `expires_soon`, `expired` and `inactive`. Object access-list entries (jobs, secrets, Document Intelligence projects and the rest) and Catalog > Permissions grants appear as extra rows with the source `object`, the level or privilege as the role, and `kind:id` of the object as the scope; entries to a group are listed per member with the group in `via`, and a grant to `account users` is listed for everyone. Those rows cannot be revoked from the review. Export it as CSV from the web app or with `lakehouse rbac reviews --csv review.csv`, and run it on a schedule.

### Roles as code

`GET /api/rbac/config` (or `lakehouse rbac roles export`) writes custom roles and assignments as a `version: 1` document that names roles and principals, never ids. `lakehouse rbac roles import FILE` shows a plan by default (`--dry-run`); `--apply` makes the changes and `--prune` also removes what the file does not list. Import follows the same safety rules as the web app and never edits a protected role. Assignments it writes have the source `config`.

### Caching

Permissions are read from a snapshot of the identity database. A change made in the same process is visible at once. Other processes (another workspace's server) notice the change through the database file signature, and a 30 second maximum age is the backstop. An expiry takes effect at the moment it passes. Plan on a change being visible everywhere within about half a minute.

### Recovery

If no administrator is left, run `python -m app.auth.recover --grant-admin EMAIL` on the server. See `backend/app/auth/README.md`.

## Who may run code

The permission `code.execute` is held by the built-in **Editor** and **Admin** roles, never by Viewer. It gates running a Python or SQL notebook cell, reading or interrupting a kernel, starting dbt runs, creating or running jobs with dbt, Python or notebook tasks, writing or test-calling skill Python, calling a skill tool over MCP, creating, starting, re-pointing or editing a model serving endpoint (a served model is code), starting a training run, and changing the feature store (see [Training and the feature store start processes](#training-and-the-feature-store-start-processes)). Custom roles that held only `sql.execute` do not get it. Hosted apps and `%sh` are not part of it, see the next section.

Give Editor to people you would trust with code that runs on the server. Until the execution sandbox is installed that code runs as the platform user, so it is as strong as a shell; with the sandbox it runs in its own workspace with a limited view of the server. Everything else (SQL, catalog, dashboards, Vyx) works for Viewer and for roles without it, under data policies.

Hardening that limits the damage without removing the trust:

* One kernel per notebook and person, so a cell never runs in memory that holds another person's credential. Limits on time, CPU, memory, output and processes per kernel (`backend/app/kernel/README.md`).
* Child processes (kernels, dbt, apps, MLflow, serving, the gateway) get an **allow-list environment**, not a copy of the server's, so a shell that exported `AWS_ACCESS_KEY_ID` or `OPENAI_API_KEY` does not pass it on. Configure such credentials as connections, providers or environment variables in the app.
* Agent skills run only inside an operating system sandbox (`sandbox-exec` on macOS, `bwrap` on Linux). Without one they refuse to run unless the operator sets `LAKEHOUSE_ALLOW_UNSANDBOXED_SKILLS=1`.
* Hosted apps run the SQL hook as their creator, read-only, so the policies of the creator apply to everyone who uses the app. Give apps that expose data an access list.

## Code execution sandbox: the mechanism and why this one

**The problem.** A notebook kernel, a job's Python or notebook task, a `%sh` cell, a hosted app and a package install all run code that a person wrote. If that code runs as the platform's operating system user it can read the signing key, the control directory (identity, secrets vault, AI keys), other environments' data and other people's files, the platform's settings file with its secrets, and it can mint a credential for anyone through the files it read. Roles and data policies do not hold against it. The execution sandbox closes this on Linux servers by giving each run a view of the machine that holds its own workspace and little else.

**What was evaluated.** The target is an Ubuntu 24.04 server with systemd and no Docker.

| Option | Verdict | Why |
| --- | --- | --- |
| `systemd-run --user` transient units | rejected | The user manager cannot load the BPF cgroup filters (`IPAddressDeny`), delegated cgroup controllers are not guaranteed, and mount namespaces need unprivileged user namespaces, which Ubuntu 24.04 restricts with AppArmor (`kernel.apparmor_restrict_unprivileged_userns`). It would work on one machine and fail on the next. |
| bubblewrap, or `unshare` with user namespaces | rejected for kernels and apps | The same user namespace restriction (bubblewrap needs an AppArmor profile on 24.04), no cgroup memory, task or CPU limits, and one more package to install. It stays where it already is, in the agent skill runner. |
| A sudoers rule for a helper | rejected | The shipped service unit sets `NoNewPrivileges=true`, which makes `sudo` unusable from inside the service, and weakening that is a bad trade. |
| A dedicated unprivileged user per run | used as one layer | File modes alone hide nothing, enforce no limits and need every file on the server to have the right mode. Each sandbox does run as its own throw-away user (below). |
| **Transient system units started by a small root helper behind a systemd socket** | **chosen** | Full systemd sandboxing, cgroup limits and IP filters, no setuid, works under `NoNewPrivileges`, uses only what Ubuntu already has, and every request is validated and written to the journal. |

**How it works.** `lakehouse-sandbox.socket` (mode 0600, owned by the service user) starts `deploy/sandbox/lakehouse-sandbox-helper` (root, Python standard library) once per connection. The platform sends one JSON request: the program, its environment, the directories it may write and read, a network mode and limits. The helper checks every field against `/etc/lakehouse/sandbox.json` (which directories may ever be bound, which programs may run, the ceilings for limits), then starts a transient unit with `systemd-run --pipe --wait` whose properties are fixed in the helper. A request cannot name a systemd property, a user, a path outside the allowed roots, or ask to run as root; the program never runs as root. Input and output travel as framed messages over the same socket, and when the connection closes the helper kills the unit.

**What the unit gives a run.**

* A fresh unprivileged user id for every run (`DynamicUser=yes`), in the group `lakehouse-sandbox`, no capabilities, `NoNewPrivileges`, a system call filter that keeps Python, numpy, pandas, DuckDB, matplotlib, Streamlit, uvicorn, Flask and pip working and removes mounting, ptrace, kernel modules, `io_uring` and similar.
* A filesystem in which `/srv`, `/opt`, `/mnt`, `/media`, `/var/lib`, `/var/log`, `/var/tmp`, `/run` and `/home` are empty or absent, everything else is read-only, `/tmp` is private, and only the run's own workspace is writable. What the platform adds back read-only is its Python environment, the package environment of the notebook and a snapshot of the workspace files the person may read. The control directory, the signing key, the settings file, other people's scratch and other apps' directories do not exist for it.
* A clean environment. The platform builds it from a fixed allow-list plus the environment's own variables and secrets resolved for the person who runs the code; nothing is inherited from the API process.
* Limits enforced by the kernel's cgroups, not by polling: memory (no swap), number of tasks, CPU share, run time, open files, file size, no core dumps. A fork bomb stops at the task limit; a memory bomb is killed and reported as out of memory. The size of a run's scratch space is watched by the platform.
* Network: by default outbound connections are allowed except to loopback, the machine's own addresses, link-local and cloud metadata addresses (169.254.169.254 and the Alibaba and AWS IPv6 equivalents) and any ranges an administrator adds. With `network_mode` set to none, kernels and package installs get an empty network namespace and hosted apps keep only loopback.
* No servers in notebooks, job Python or package installs: the unit's system call filter denies `bind`, `listen`, `accept` and `accept4`, so code cannot open a listening port, on loopback, on a unix socket or anywhere else. Connecting out, name lookups, UDP clients, `asyncio` and `multiprocessing` pools and queues are unaffected (they use `connect`, `sendto`, `recvfrom` and `socketpair`). Code that needs a listener fails with a permission error: `multiprocessing.Manager` and the `forkserver` start method (the default from Python 3.14) are examples; use `fork` or `spawn`. Receiving a file descriptor over an existing connection, or connecting to a listener somebody else opened, is not binding and is not stopped. Units run natively on arm64 or amd64 only (`SystemCallArchitectures=native`), so there is no 32-bit `socketcall` way around the filter. Package installs with no network (what the platform uses) are the one exception: pip's relay listens inside the unit's own empty network namespace, which nothing outside the unit can reach.
* Data access stays governed. A kernel has no loopback at all; it talks to the API through a unix socket that the platform serves and that forwards only the few `POST` paths the kernel credential is accepted for (SQL, secrets, notebook runs, volumes, tables). SQL runs as the person who ran the cell. Files in volumes go through the volume endpoints (see below), not through the disk.

**Setting and fallback.** `execution_sandbox` is `auto`, `required` or `best_effort`. `required` refuses runs when the helper is missing or lacks namespaces, cgroup limits or the IP filter, with a sentence an administrator can act on. `auto` is `required` where the helper is installed and a loud `best_effort` where it is not (macOS, a Linux server that has not been set up): the server logs a warning, records a diagnostic, marks each run as unsandboxed in the UI and the audit detail, and an administrator sees the state on the settings page. `best_effort` always runs unconfined with the old resource limits.

**What is not stopped.**

* Until the helper is installed, or with `best_effort`, nothing above applies and code runs as the platform user. This guide's older warnings about Editor still describe that state.
* dbt runs, MCP stdio servers, document parsing and the managed sidecars (MLflow, Feast, Unity Catalog, PostgreSQL, Spark) are not sandboxed by this mechanism; they run as the platform user and are controlled by their own permissions. The scoring process of a model serving endpoint is the exception: it is started through the sandbox like a hosted app.
* On Ubuntu 24.04, systemd lacks native socket binding controls. The sandbox installer builds a static Landlock launcher that gives each hosted app and its children permission to bind TCP only on the assigned port. The launcher refuses to start the app if it cannot apply this restriction. Landlock does not restrict UDP. Keep the nftables rules enabled to drop external traffic to sandbox sockets and restrict which loopback services an app can reach. Without them, `loopback_filter` is false.
* Any process on the machine, including another hosted app, can connect to a hosted app's port on loopback without going through the platform proxy. Notebook kernels cannot (they have no loopback). The nftables rules cannot tell one local sender from another without a per-run rule, so this is not closed: an app that must not be reachable around the proxy has to check the requests it serves.
* Hosted apps need loopback (they serve on it and call the API there), so unlike kernels they are not cut off from it by the IP filter, only by the optional rules.
* The wall between sandboxes is a different user id, a different mount view and a different cgroup. It is not a virtual machine: a kernel vulnerability that escapes seccomp and namespaces would escape it. Keep the server's kernel updated.
* A person who can run code can still use whatever the platform lets that run reach: the API as the person who ran the cell, secrets they may use, volumes they may read or write, and outbound internet.

**Checking it.** `scripts/vm_sandbox_selftest.sh` runs real units on the server and prints PASS, FAIL or SKIP for each attempt to read the control directory, a planted secret and another run's workspace, to connect to a loopback listener and the metadata address, to bind a port, to fork-bomb inside the task limit, to exceed the memory limit, and to run as root or with capabilities. A SKIP means the host cannot enforce that control and says why. Run it after every install and every operating system upgrade. See Run user code in a sandbox in the deployment guide.

## Who may run apps and shell commands

Two permissions, both in the Build and run area with risk **high**, are held by **Owner and Admin** by default and by no other built-in or preset role (Editor, Analyst, Viewer, Data Engineer, ML Engineer and the rest do not have them):

* `apps.create` creates, deploys, starts, restarts and edits the source of hosted apps. An app is a long-running program on the server that acts with its creator's data access. Stopping, deleting and reading the logs of an app stay with CAN_MANAGE on that app, so an Editor who made an app before this change can still shut it down and delete it, but cannot start, restart, deploy or edit it. The 403 says that `apps.create` is missing and that a workspace administrator can grant it.
* `shell.execute` runs `%sh` cells in notebooks. The check sits where `%sh` is expanded, so a `%sh` in a notebook that another notebook runs with `%run` or `dbutils.notebook.run` is checked for the same account. A refused cell is an ordinary failed cell ("PermissionError", with the message) and no kernel is started for it. A job's notebook task is checked for the account the job **runs as**, when the job is saved, when its Run as account changes, and again when the run executes, because a notebook can change after the job was saved.

Editors keep `code.execute` for Python and SQL notebooks, jobs and dbt. `shell.execute` gates the `%sh` magic, it does not stop Python code from starting a process with `subprocess`; what that code can reach is the job of the execution sandbox, not of this permission. Job tasks of type shell run on a remote host or serverless pool you named and are unchanged.

To give someone either permission, clone Editor under Settings, Identity and access, add the permission and assign the clone. Nobody can hand out a permission they do not hold. A custom role keeps exactly what it held: neither permission is added to existing custom roles, and a database created before this change gets them on Owner and Admin the next time the server opens it (the built-in roles are defined in code and brought up to date at start, with a new role version). A role that holds only `apps.create` is still treated as read-only by the coarse write gate, so give builders `catalog.write` as well (clone Editor).

API tokens fail closed: the scope families `apps.manage` (for `apps.create`) and `workspace.run`, `jobs.run` and `jobs.manage` (for `shell.execute`) are the only ones that carry them, besides the administrator scope that includes every other, and a token never holds more than its owner's role. A token with any other scope cannot create or run an app or a `%sh` cell even when its owner is an Admin. Putting `apps.manage` on a token needs `apps.create` on the creator's role.

## Who may use Git folders

Everything that changes a Git folder needs `catalog.write` (Owner, Admin, Editor, Data Engineer and ML Engineer hold it; Analyst, Viewer and Auditor do not): adding a Git folder, saving, changing or deleting a credential, fetch, pull, push, commit, stage, branches, merges, file edits, moves and deletes, opening a notebook from a repository, the webhook secret and push triggers. Git folders are workspace folders, so this is the same permission as for other workspace items (the `git.write` token scope also needs it). The folder's access list applies on top: a role without `catalog.write` cannot change a Git folder even where it is `CAN_MANAGE` on it. Lists, status, history, trees, files and diffs stay open to whoever the folder's access list lets in. The 403 says the `catalog.write` permission is missing and that a workspace administrator can grant it; the Git pages disable the controls with that reason. The inbound push webhook (`/api/webhooks/git/...`) is separate and stays public, signed by each repository's own secret.

A Git folder makes the server run `git` against a URL a person typed, so the address is treated like every other outbound connection: only `https`, `http`, `ssh` and `user@host:path` are accepted (and `file://` or a path on the server for administrators); `git://`, `ext::` and the other `transport::address` forms, URLs that start with `-` and URLs with a password are refused. Loopback and private hosts are refused unless the server administrator lists them in `LAKEHOUSE_FETCH_ALLOW_HOSTS` (a self-hosted Git server on your network needs an entry such as `git.corp.example`); link-local and cloud metadata addresses are never allowed. A refused host and a host that does not resolve get the same answer, so it cannot be used to find out what the server can reach. The host is checked again before every clone, fetch, pull and push and git connects to the address that passed. Redirects are not followed: use the final clone address. Clones stop after 180 seconds or when they pass `LAKEHOUSE_GIT_MAX_CLONE_MB` (default 1024) megabytes or 200,000 files, and git runs without hooks, submodule updates, credential helpers or your own git config. `backend/SECURITY.md` lists what remains.

## Model serving runs the model's code

A registered model is code: loading it imports the model's Python and unpickles its objects (cloudpickle, joblib, `mlflow.pyfunc` models-from-code). Whoever logs a model through the MLflow API or `/api/models` can put any code in it, and the scoring process runs that code as soon as an endpoint starts. Before the 2026-10-18 penetration test an Analyst could log a model, register it, create an endpoint with `start: true` and have the server run it as the platform's operating system user (`id` printed the service account). The fix has four parts:

* **`code.execute` is required to create, start, re-point or edit an endpoint** (`POST /api/serving`, `POST /api/serving/{name}/start`, `PATCH /api/serving/{name}`). The request gate refuses it first (`rbac.EXECUTE_ROUTES`, 403 "This action needs the code.execute permission"), even for a role with `admin.manage` but without `code.execute`, and the route asks again (`You cannot create serving endpoints: the code.execute permission is missing from your role. A workspace administrator can grant it.`) on top of CAN_MANAGE on the endpoint. No new permission was added: `code.execute` already means "run Python on the server", which is what a served model is.
* **What still works without it.** Listing and reading endpoints, metrics, querying with CAN_QUERY (an Analyst or a Viewer can query an endpoint someone shared with them), and stopping, deleting and reading the logs of an endpoint with CAN_MANAGE, so a manager who lost the permission can still shut an endpoint down. Registering a model version stays data: it starts nothing.
* **Automatic starts keep an owner.** An endpoint that starts without a request (a restart of the server, a wake from zero, a cold start on a request) runs on the authority of the person who last started or re-pointed it. That person must still be active and hold `code.execute`; otherwise the endpoint is `failed` with the reason and a request answers 409 with it, until someone who holds the permission and CAN_MANAGE starts it again. Moving a registered-model alias that an endpoint follows counts as re-pointing it and needs `code.execute` too.
* **The process runs in the sandbox.** With the helper installed the endpoint's process is a unit of its own (`app/ml/serve_proc.py`): its directory `sandbox/serving/<id>` holds the downloaded model and is the only place it can write, the control directory, the keys and other people's directories do not exist for it, and it may bind only its own port. Without the helper it behaves like hosted apps and kernels: a loud warning, the run is marked unsandboxed (`sandboxed: false` in the endpoint view and the Overview tab), and `execution_sandbox: required` refuses it.

API tokens fail closed here too: the scope `serving.manage` (create, edit, start, stop and delete endpoints, marked as running code) needs `code.execute` on the owner's role to be put on a token, and `ml.write` no longer reaches `/api/serving`. An all-permissions token of an Analyst still cannot create an endpoint, because the token never holds more than its owner's role.

What this does not stop: with `code.execute` a person can still serve code, so give it to people you would trust with a notebook. The files of an already registered version can be changed by whoever can edit the experiment that holds them; an endpoint loads them again at its next start. Keep the sandbox installed where more people than administrators hold `code.execute`. `backend/SECURITY.md` lists every place the platform loads a model or an unpickled file and what guards it.

## Training and the feature store start processes

Training a sample model (`POST /api/experiments/train`) starts a Python process on the server, and every change to the feature store runs Feast: creating or deleting an entity, a feature view or a feature service re-renders the repository and runs `feast apply`, and applying, materializing and starting the feature server do the same kind of work. None of it runs code a person wrote (the training script is the platform's, the algorithm is one of a closed list, and the repository's `definitions.py` is rendered from the stored definitions with escaped string literals), but each starts a process of the platform's own user on request, so a role that "cannot run code" must not be able to start them.

* **Training needs `code.execute`** at the request gate (`rbac.EXECUTE_ROUTES`: 403 "This action needs the code.execute permission: it trains a model on the server") and again in the route ("You cannot train models: the code.execute permission is missing from your role. A workspace administrator can grant it."), on top of SELECT on the table and CAN_EDIT on an existing experiment. An Analyst can still read experiments, runs and models.
* **Changing the feature store needs `code.execute` and `catalog.write`**: creating and deleting entities, views and services, `POST /api/features/apply` and `POST /api/features/materialize`, and `POST /api/features/server/start` (this one needs `code.execute` only, plus CAN_MANAGE on every feature view). The object levels still apply on top (CAN_MANAGE to delete a view, CAN_EDIT to materialize it). Reading the lists, looking features up (`online`, `historical`) and stopping the server need neither. Editor, Admin, Data Engineer and ML Engineer hold both permissions; Analyst and Viewer hold neither.
* **Training reads the table as the person who started it.** The job reads through the governed engine with the requester's identity, so row filters and column masks apply to what the model learns from. A feature view cannot be built over a table with a row filter or column mask for the person, because its export is shared with everyone who reads the view.
* **The job has a time limit** (60 minutes), and its process gets an allow-listed environment (no signing key, provider keys or cloud credentials) with only the credential of the managed MLflow server added.
* **API tokens fail closed.** The scope `ml.run` (training, and the feature store's changes; marked as running code) needs `code.execute` and `catalog.write` on the owner's role to be put on a token, and `ml.write` no longer reaches `POST /api/experiments/train` or the feature store's changes (403 `token_scope`). Reading the source table of a run or a view also needs the `catalog.read` scope, as for every token. An all-permissions token of an Analyst is refused by the role.

What this does not do: the training and Feast processes are not run through the execution sandbox. Serving can be sandboxed because the model never needs the platform; training must log to the managed MLflow server, which the sandbox's loopback rules deliberately keep out of reach of hosted apps, and the Feast repository lives outside the sandbox's writable directories. They run as the platform's operating system user with the allow-listed environment above. Give `code.execute` to people you would trust with a notebook.

## Process and execution gate inventory

Two rounds of penetration testing found the same mistake: a route that starts work on the server, loads something executable or returns run output, protected only by the gate every writer passes (`sql.execute`, `catalog.write`). `backend/scripts/check_process_gates.py` keeps the list below honest. It scans the source for process, `eval`, deserialization and library sinks (a new one fails until it is classified with the permission, object level or sandbox that protects it), checks that each route in its `GATES` list refuses a person who may write but may not run code (the request gate or the route itself must name the permission) and that its token scope carries the permission, checks that every route that reads run, log or trace output asks the resolver or a permission, and follows the call graph from every route to the classified sinks, so a route nobody listed fails with its name. `--self-test` proves each failure. The table is the same data.

| Routes | What starts or loads | Gate: permission, object level | Sandbox | Token scope |
| --- | --- | --- | --- | --- |
| `POST /api/serving`, `/start`, `PATCH /api/serving/{name}`, model alias moves | the model's Python in a scoring process | `code.execute` (request gate and `serving._runner`), endpoint CAN_MANAGE | serving sandbox (systemd unit on Linux, else the platform user) | `serving.manage` |
| `POST /api/workspace/notebooks/{id}/run`, `run-child`, kernel interrupt and variables | notebook cells | `code.execute`, notebook CAN_RUN; `%sh` also `shell.execute` | kernel sandbox | `workspace.run` |
| `POST /api/jobs`, `PUT /api/jobs/{id}`, run, run-as, retry, `/api/2.1/jobs/*` | notebook, Python, shell and dbt tasks | `code.execute` of the run-as identity, job CAN_MANAGE or CAN_MANAGE_RUN | kernel sandbox for notebook and Python tasks, none for dbt and shell | `jobs.manage`, `jobs.run` |
| `POST /api/dbt/runs`, cancel, run log | dbt on the project | `code.execute` (route dependency); node error text in the explorer needs it too | none | `dbt.run` |
| `POST /api/skills`, import, edit, restore, tool call; agent run and invoke, Playground send (Python skill tools) | a skill's Python | `code.execute`, skill CAN_EDIT or CAN_USE; agents run tools as the caller | OS sandbox (refuses to run without one) | `ai.manage` |
| `POST /api/evals/runs` | the MLflow recorder child | `code.execute` (request gate and `ml_permissions.runner`), eval set CAN_RUN | none | `ai.manage` |
| hosted apps: create, deploy, start, restart, source files, variables | the app's process | `apps.create` (`apps._builder`), app CAN_MANAGE | app sandbox | `apps.manage` |
| `/api/git/**` | git on the clone | `catalog.write` (request gate and `git._writer`), Git folder level | none; clone URLs pass netsafe | `git.write` |
| `POST /api/experiments/train`, feature store changes | training child, `feast apply` | `code.execute` (+ `catalog.write` for the feature store), experiment and view levels | none (outside the sandbox's port range) | `ml.run` |
| SQL on any engine | Spark `TRANSFORM ... USING`, `reflect()`, `ADD JAR`, `CREATE FUNCTION AS`; ClickHouse `executable()`; DuckDB `INSTALL`/`LOAD` | `code.execute` in `governance/codeguard.py`, for every statement of every engine | none | `sql.read`, `sql.write` (a token cannot hold `code.execute`) |
| `POST /api/serverless/pools/{id}/run` (Python, dbt, shell) | the pool's worker | `engines.manage`, and `code.execute` (`shell.execute` for a shell) | none | `compute.manage` and `workspace.run` |
| engines, UC server, clouds, instances, remote hosts, serverless pools, Managed PostgreSQL processes, clusters | platform processes with fixed argv, fixed commands over SSH | `engines.manage` | none | `compute.manage`, `lakebase.manage` |
| AI gateway, sandbox packages, backups | LiteLLM, pip in its sandbox | `admin.manage` | package installer sandbox | `admin.manage` |
| MCP servers | a stdio server runs a configured command | `engines.manage` to register or change one, server CAN_USE to call it | none | `ai.manage` |
| document and AI Search upload parsers | fixed parser workers over the document | `docintel.run`, `catalog.write` | none; the document is data | `docintel.run`, `vector.manage` |

Readers of run output: job runs and logs (job level through `_visible_run`), dbt runs (`code.execute`), ingestion runs (CAN_VIEW on the pipeline, and log and error also need `catalog.write`), app logs, serving logs and requests (object levels), agent, evaluation, experiment and trace readers (object levels), serverless runs and artifacts (`engines.manage` or the person who started the run), query history (your own, everyone's with `audit.read`). Each is in the `READERS` list of the check.

Residual: training, Feast, dbt, shell and pool runs run as the platform's operating system user without the sandbox (the MLflow port is outside the sandbox's app ports; dbt and pools need the warehouse and the repository). Opening a skill list imports each skill's Python once inside the OS sandbox. `engines.manage` is the operator permission: it starts platform processes and registers stdio MCP servers, so give it only to administrators. Outbound fetches are governed by `netsafe`, not by this list.

## Deployment checklist

1. **Turn sign-in on** (`LAKEHOUSE_AUTH=enabled`) before anyone else uses the workspace. Serve it over TLS behind a reverse proxy that passes the public `Host` header on. Set `LAKEHOUSE_ORIGINS` and `LAKEHOUSE_PUBLIC_URL` to the public address of the web app (required: the platform answers only to the host names it is configured with), `LAKEHOUSE_ALLOWED_HOSTS` to any other name clients use to reach it, and `LAKEHOUSE_API_PUBLIC_URL` to the public API address. Use `LAKEHOUSE_COOKIE_SECURE=1` when TLS ends at the proxy.
2. **Run as a dedicated OS user** that owns `data/` (mode 700) and nothing else.
3. **Block** 169.254.0.0/16 and your private ranges for outbound traffic from the host. Keep `LAKEHOUSE_FETCH_ALLOW_HOSTS` to the hosts that must be private.
4. **Give access narrowly.** Apps, MCP servers, job owners and skill creators get what they need and no wider. Add ACLs to anything that holds credentials.
5. **Rate limit** the webhook receiver (`/api/webhooks/git/`) and the Delta Sharing endpoint (`/api/sharing/delta/`) at the proxy. Both are reachable without a session by design.
6. **Client address behind a proxy.** The sign-in throttles, the account IP access lists, token address lists and sharing recipient lists all use the caller's address. The launcher believes `X-Forwarded-For` only from the addresses in `LAKEHOUSE_TRUSTED_PROXIES` (default `127.0.0.1,::1`, a proxy on the same machine) and takes the last entry that is not itself a trusted proxy. Behind Cloudflare, set `LAKEHOUSE_TRUSTED_PROXY_HEADER=CF-Connecting-IP` only when nothing but Cloudflare can reach the proxy, otherwise a client can send that header itself. The recommended setup is Cloudflare, then Caddy on the same machine, with the firewall allowing 80 and 443 only from Cloudflare's ranges; see [Deploy](/help/deploy).
7. **Back up** `data/` and the control directory together, and ship audit rows to storage you cannot edit.
8. **Review account policies** in the [account console](/help/account-console): session lengths, required second factor, [IP access lists](#ip-access-lists).

The launcher refuses to start with sign-in off and a non-loopback `--host`. With sign-in on or off, the proxy answers 400 to a Host header that is not loopback or a configured name (`LAKEHOUSE_ALLOWED_HOSTS`, the hosts of `LAKEHOUSE_ORIGINS`, `LAKEHOUSE_PUBLIC_URL` and `LAKEHOUSE_API_PUBLIC_URL`), which blocks DNS rebinding and a forged Host. The check that stops another site from using a signed-in person's cookie accepts only an Origin from `LAKEHOUSE_ORIGINS` or the request's own origin on a configured Host; `X-Forwarded-Host` is never believed. With sign-in off, a write from an origin that is not allowed also gets 403.

## IP access lists

The account can limit who reaches it by address, as Databricks does. An **ALLOW list** names the addresses that may connect, a **BLOCK list** names addresses that never may. A list has a label, an enabled switch and one or more IP addresses or CIDR ranges (IPv4 and IPv6; an IPv4-mapped IPv6 address counts as the IPv4 address). All lists together hold at most 1000 addresses, and an account holds at most 100 lists. A master switch, **Enforce IP access lists**, turns the whole feature on and off; while it is off every address connects and the lists are only saved.

* **Rules.** A request from an address in an enabled BLOCK list is refused, even when an ALLOW list names it. When at least one enabled ALLOW list exists the address must be in one of them. With no enabled list every address passes. An address the platform cannot read is refused while any list is in force.
* **Where it applies.** The control-plane proxy judges every request and WebSocket first, whatever credential it carries: browser sessions, API tokens, OAuth access tokens and the token endpoint `/oidc/v1/token`, kernel credentials, sign-in and first-run setup. Each environment's API process judges the address in the proxy's signed claim again, so a request that reaches an instance port directly has no claim and is refused (`direct_access_denied`). A refusal is 403 `ip_not_allowed`. Exempt: `GET /api/health` and Delta Sharing (`/api/sharing/delta/`), which has recipient address lists of its own.
* **Who sets it.** Account admins, under Settings, IP access lists in the account console, or with the Databricks IP Access Lists API at `/api/2.0/ip-access-lists` (`GET`, `POST`, and `GET`, `PUT`, `PATCH`, `DELETE` on `/{list_id}`) using a browser session or an all-permissions token of an account admin. A scope-limited token never holds account standing, so it gets 403 whatever scopes it carries. Every change is audited with a before and after summary.
* **Lockout guard.** A change that would stop your own address from passing (a block list that covers it, an allow list set that leaves it out, turning the switch on over such lists) is refused with 409 `ip_lockout` (`error_code` `INVALID_STATE`) and audited as denied. Repeat it with `?force=true` only when you mean it.
* **Address.** The address is the TCP peer, or the visitor when a trusted proxy names them (`LAKEHOUSE_TRUSTED_PROXIES`, `LAKEHOUSE_TRUSTED_PROXY_HEADER`). A header from any other peer is ignored. Notebooks, jobs and apps on the server itself call back from 127.0.0.1, so add it to an ALLOW list if they should keep working.
* **Recovery.** If a changed address locked everybody out, run `python -m app.auth.recover --disable-ip-access-lists` on the server. It switches the feature off and disables every list, deletes none, and takes effect on the next request of the running platform.
* **Upgrade.** The single account allow list of earlier versions became one enabled ALLOW list labelled `Account allow list`, with the switch on, the first time the new version started.

## Authentication

* **Passwords** are hashed with scrypt. Sign-in is throttled per address and per user, and password confirmations share a counter. The account password policy (minimum length 12 by default, optional complexity, history, an offline common-password and strength check, optional breached-password lookup) applies to every way a password is set. See [Sign-in and account lifecycle](/help/sign-in-and-accounts).
* **Second factors**: authenticator app (TOTP), passkeys (WebAuthn) and single-use recovery codes under Profile, Security. An account-wide policy can require one. A passkey can also sign in on its own (user verification required), and a signed, revocable **trusted device** cookie can skip the second factor for a limited time.
* **Invitations and resets**: invitation links and password reset links are random, stored only as hashes, single use and expire (reset links after 30 minutes, only the newest works). "Forgot password" and the sign-in flow answer the same way for accounts that exist and ones that do not.
* **Sessions** have an idle and an absolute limit from the account policy, are listed and revocable by their owner, and a revoked session fails its next request. New-device sign-ins raise an in-app notice and an email when a mail server exists.
* **API tokens** carry scopes (see [API token scopes](#api-token-scopes)) and cannot create, edit or rotate tokens, or change security settings. All of those need a browser session. Token scopes only narrow what the owner can already do; they never add permission.
* **Single sign-on** through OpenID Connect and SAML is covered in [SSO setup](/help/sso-setup).
* **Setup and recovery**: the first owner is created with a setup code when sign-in is first turned on. The owner enters their own name and email, which replace the operating system placeholder (`name@localhost`) the install started with. If you are locked out, `python -m app.auth.recover` on the server resets the owner's password or second factor, and `--grant-admin EMAIL` gives a person the Admin role again.
* **Session cookie** is `Secure` on https, and the web app clears all `lakehouse.*` browser storage on sign-out or when a different person signs in.
* The control-plane proxy refuses paths with `.` or `..` segments and sends only `{"status": "ok"}` from the health endpoint when sign-in is on.

Intentionally public routes are listed in `backend/app/auth/README.md`. Each checks its own proof (setup code, password, signed state, signed SAML message, per-repository HMAC, a recipient token, or a loopback hosted-app token).

## API token scopes

An API token is a bearer credential for scripts, CI and MCP clients. A **scope** is one named capability a token carries, such as `sql.read` or `jobs.run`. What a token may do is always the **intersection** of its owner's permissions (the result of the computation above) and its scopes: a token never exceeds the person or service principal it belongs to, and a scope the owner lacks grants nothing. Scopes are the last step in that computation and also cap object access. A scoped token is denied on any route that has no scope mapping, so a route added later is closed to tokens until it is mapped. A few routes need no scope: `GET /api/settings/whoami`, `/api/health`, `/api/auth/me`, `/api/auth/status` and `/api/auth/scopes`.

Scope ids are `area.level`. Some scopes imply others (`sql.write` also grants `sql.read`), and the token shows the expanded list as its effective scopes. Every scope has a risk level of read, write or admin, and a token's risk is the highest among its effective scopes.

| Area | Scopes |
| --- | --- |
| SQL | `sql.read`, `sql.write` |
| Catalog | `catalog.read`, `catalog.write` |
| Workspace (notebooks, files, dashboards) | `workspace.read`, `workspace.write`, `workspace.run` |
| Jobs | `jobs.read`, `jobs.run`, `jobs.manage` |
| dbt | `dbt.read`, `dbt.run` |
| AI and Vyx | `ai.read`, `ai.query`, `ai.manage`, `gateway.query` |
| Machine learning | `ml.read`, `ml.write`, `ml.run`, `ml.serve`, `serving.manage`, `vector.query`, `vector.manage` |
| Knowledge graph | `graph.read` |
| Data quality | `quality.read`, `quality.run`, `quality.manage` |
| Export | `export.download` |
| Secrets | `secrets.use` |
| Notifications | `notifications.read`, `notifications.manage` |
| Git | `git.read`, `git.write` |
| Compute | `compute.read`, `compute.manage` |
| Apps | `apps.read`, `apps.use`, `apps.manage` |
| Ingestion | `ingest.read`, `ingest.write` |
| Governance | `governance.read`, `governance.manage` |
| Administration | `admin.read`, `admin.manage` |
| Access requests | `access_requests.read`, `access_requests.manage` |

The two access request scopes fail closed: reading needs `access_requests.read`, everything else needs `access_requests.manage` (which includes read), and the token owner must hold the matching account-scope permission. They are **restricted** scopes: the owner must be an administrator, the token policy must allow administrator scopes, and you tick them by hand. `admin.manage` does not imply them and no preset includes them, so `readonly`, `analyst`, `developer` and `automation` cannot reach these routes. They are the only part of the account console a scoped token can open.

`lakehouse tokens scopes` (or `GET /api/auth/scopes`) prints the live registry with a plain-language description of each scope and the routes it opens. Scopes that run code are marked as such in the registry.

**Presets** are named bundles for common cases:

| Preset | Scopes |
| --- | --- |
| `readonly` | `catalog.read`, `workspace.read`, `jobs.read`, `dbt.read`, `ai.read`, `ml.read`, `graph.read`, `quality.read`, `git.read`, `apps.read`, `compute.read`, `ingest.read`, `notifications.read` |
| `analyst` | `readonly` plus `sql.read` and `export.download` |
| `developer` | `readonly` plus `workspace.write`, `workspace.run`, `jobs.manage`, `dbt.run`, `sql.write`, `catalog.write`, `git.write` |
| `automation` | `jobs.read`, `jobs.run`, `dbt.read`, `dbt.run`, `catalog.read`, `sql.read` |
| `custom` | None: you tick the scopes yourself (web app) |
| `all` | All permissions of the owner. Needs an admin owner and the admin scope policy below |

### Limits on a token

* **Expiry is a required choice.** Pick 7, 30, 90 or 365 days or a number of days up to the workspace maximum. A token that never expires is possible only when the policy allows it.
* **IP allow-list of one token.** CIDR ranges this token is accepted from. A call from elsewhere gets 403 `token_ip_not_allowed`. Empty means any address. This is separate from the account's [IP access lists](#ip-access-lists), which judge every request before any credential is read.
* **Environment restriction.** The environments the token works in. A call to another gets 403 `token_environment_not_allowed`. Empty means every environment.
* **Rate class.** `standard`, `restricted` or `minimal`, each a lower request rate than the one before.
* **Narrowing later.** A token can be edited to fewer scopes, a shorter life or tighter limits, never wider.
* **Quota and idle revocation.** One person or service principal holds at most 600 tokens. A token that has not been used for 90 days is revoked automatically and the revoke is audited as `token.revoke` by `system` (rotating a token starts the 90 days again), the same rule as Databricks personal access tokens.

### What a scoped token can never do

* Create, edit or rotate tokens, or change the token policy. A browser session is required, so a leaked token cannot mint another.
* Read secret values. `secrets.use` lets a job, a notebook or a SQL statement (the `secret()` function) use a secret at run time, and nothing returns the value to the caller: a result shows `[REDACTED]`. The token still needs a SQL scope for `secret()`, and its owner still needs CAN_USE on the secret.
* Gain admin. `admin.read` and `admin.manage`, and the `all` preset, need an admin owner, the policy switch *allow admin scopes* and an explicit confirmation when the token is created (`--allow-admin` on the command line). An "All permissions" token is held to the same rule every time it is used, not only when it is made: while the switch is off, a token that stores `*` answers 403 `token_admin_not_allowed` as soon as its owner holds `admin.manage` (for example after a promotion), and works again when the promotion ends or the switch is turned on.
* Hold more than the person who made it. A token with chosen scopes may hold only scopes whose permissions its creator holds, and a token for somebody else needs `admin.manage` and standing over that person. An "All permissions" token stores no list: it is exactly the owner's permissions of the moment, so removing a permission from the person (or demoting them) shortens the token at once, and giving it back restores it.
* Reach the account. Account permissions (`account.admin`, `account.billing.read`) and account-scope management never come through a scope-limited token, and `/api/account/**` answers 403 `token_scope` ("Sign in to the web app instead"). Legacy tokens and "All permissions" tokens still act as their owner, account console included, which is what they are documented to do. Keep them few.

The MCP endpoint at `/mcp` respects scopes in the same way: a tool call is checked against the token, and a tool whose route the token does not cover is refused. `tools/list` shows only the tools the caller can run, that is those the token's scopes cover and the owner's role allows (a Viewer's list has no `run_sql`, `query_history`, skill or Document Intelligence tools); a call of any other tool is still refused.

### Token policy

The account admin (in a browser session) sets the policy under Settings, Workspace admin, Advanced, *Token policy*. Workspace administrators can read it. Every change is audited.

| Setting | Meaning |
| --- | --- |
| Tokens enabled | Off: no token can be created and existing tokens are rejected |
| Maximum lifetime | 1 to 3650 days. The default offered when creating a token is 90 days, or the maximum if that is lower |
| Allow tokens without expiry | Off by default |
| Allow admin scopes | Off by default |
| Disable legacy tokens | When on, tokens created before scopes existed stop working |

### Legacy tokens

Tokens created before scopes existed are **legacy**: they act with every permission of their owner and are listed as *legacy full access* with admin risk. They keep working until the policy disables them. Replace each one: rotate it (`lakehouse tokens rotate TOKEN_ID --preset automation`, or the *Rotate* action in the web app), choosing scopes or a preset. The old secret stops working at once and the new one is shown once, so update the place that uses it in the same step. Narrowing a legacy token to chosen scopes also ends its legacy status.

### When a scope is missing

A refused call answers 403 with a body like this, naming what the token needs:

```json
{"detail": "This API token's scopes do not allow this action. It needs: sql.write", "code": "token_scope", "needs": ["sql.write"]}
```

Every JSON error also carries the Databricks fields next to `detail`: `error_code` (for example `PERMISSION_DENIED`, `NOT_FOUND`, `ALREADY_EXISTS`, `INVALID_PARAMETER_VALUE`, `RESOURCE_EXHAUSTED`), `message` (the same text as `detail`) and `details` (the request id, the invalid fields of a 422, the retry delay of a 429). Code written for the Databricks SDKs can branch on `error_code`; the web app and the `lakehouse` command keep reading `detail`.

The command line and the SDK (`TokenScopeError.needs`) surface the scope ids. An expired or revoked token answers 401. `GET /api/settings/whoami` called with a token adds a `token` object (scopes, effective scopes, preset, expiry, limits), and its `permissions` are already the intersection.

## OAuth for service principals

A service principal can sign in without a person: it holds up to five **OAuth secrets**, and a script exchanges its client ID and a secret for an access token that lasts one hour (the OAuth 2.0 client credentials grant, as in Databricks OAuth M2M). Use it instead of a long-lived API token for pipelines and CI.

* **Secrets.** Settings, Identity and access, Service principals, *OAuth secrets* (administrators). A secret lives 1 minute to 730 days (the web app offers 1 to 730 days, 90 by default; the Databricks style API defaults to 730 days) and is shown once, in the dialog that creates it. Only a salted HMAC-SHA256 is stored, compared in constant time; the database never holds the secret, and the list shows the last four characters of the secret's id, when it was created, expires and was last used, and from which address. At most five secrets are active; an expired one does not count. Revoke a secret and the access tokens it issued stop working at once.
* **Who may.** Creating, listing and revoking needs `admin.manage` and standing over the service principal, the same rule as issuing an API token for it (`rbac_admin.guard_target`): the workspace owner and account admins are managed by the owner, and an administrator is managed by someone who manages identity there. An Editor, Analyst, Viewer, an anonymous caller and every kind of token are refused. Creating a secret needs a browser session: an API token or an OAuth access token can never mint a secret or a token. A token that holds `admin.read` can list; revoking needs a session or an all-permissions token.
* **The API.** `/api/settings/service-principals/{id}/secrets` (Settings), `/api/2.0/accounts/servicePrincipals/{id}/credentials/secrets` (the Databricks workspace style) and `/api/2.0/accounts/{account_id}/servicePrincipals/{id}/credentials/secrets` (the account style, for account admins; a wrong account id is a 404 only an account admin sees). `lifetime` is `"3600s"`; `scopes` must be empty or `all-apis`, since scoped secrets are not built. Revoking twice is safe: the second call is a 404 and writes no audit row.
* **The token endpoint.** `POST /oidc/v1/token` on the same address as the API, with `grant_type=client_credentials`, optional `scope=all-apis`, and the client ID and secret as HTTP Basic or as `client_id` and `client_secret` fields (not both). The client ID is the application ID SCIM shows as `applicationId`. The answer is `{"access_token", "token_type": "Bearer", "expires_in": 3600, "scope": "all-apis"}` (`expires_in` is lower when the secret ends within the hour). `assume_group` is refused.
* **Errors are RFC 6749 bodies**: `invalid_request` (also for a wrong content type, a body over 8 KiB, a repeated or malformed field, an Origin header), `unsupported_grant_type`, `invalid_scope` for any scope but `all-apis`, `unauthorized_client` while API tokens are switched off, `temporarily_unavailable` with `Retry-After` (429), and `invalid_client` (401 with `WWW-Authenticate: Basic`). An unknown client ID, a wrong secret, an expired or revoked secret and a deactivated service principal all give the same `invalid_client`, so nothing tells a guesser which part was right.
* **Limits.** 300 requests a minute per address and 60 tokens a minute per client ID, with `Retry-After`. After failures over ten minutes the caller is locked out with 429: 8 for one client ID from one address, 20 for one address, and 30 for one client ID from every address; the last applies only to an address that already failed against that client ID, so a stranger cannot lock a working client out. A locked-out address is refused even with the right secret. The account IP allow-list (`app/env/proxy.py`) is checked first.
* **Not a browser endpoint.** Nothing reads a cookie or a session, a request with an Origin header is refused, no CORS header is ever sent, and the answer is `Cache-Control: no-store`. The reverse proxy must send `/oidc/*` to the launcher next to `/api/*` (`deploy/Caddyfile.example`, `deploy/nginx.conf.example`).
* **What the access token is.** A row of the API token table marked with its secret (`lks_oauth_...`), so the middleware, scope gate, audit of token use and per-token rate class apply as for any token. It acts as the service principal. It is left out of token lists and out of the 600 token quota and the idle revocation, and no token route can read, change, rotate or revoke it. It ends when it expires, when its secret is revoked, and when the service principal is deactivated (switching it on again does not bring a token back) or deleted.
* **`all-apis` scope map (fail closed).** The token carries a fixed list: every scope in the registry except the administrator ones (`admin.read`, `admin.manage`, the access request scopes), which are added, for `admin.read` and `admin.manage` only, while the token policy switch *allow admin scopes* is on when the token is issued. The service principal's own permissions still cap the list in every workspace, so an Editor service principal never gets more than an Editor. It is never the all-permissions token: a route that has no scope rule, a route that needs a session (`NEVER`, such as revealing a secret value) and the account console stay closed.
* **Audit.** `service_principal.secret.create` and `.revoke` (by the administrator, with the secret's id and dates, in the workspace audit log, or the account audit log for the account style), `oauth.token.issue`, `oauth.token.denied` (for a client ID that is a real service principal, with the reason: `bad_secret`, `expired`, `inactive`, `revoked`) and `oauth.token.lockout`, each with the caller's address. A stranger guessing client IDs writes only a lockout row, never one row per guess. No row holds a secret or an access token.
* **Not built.** Scoped secrets (Databricks Beta), `assume_group`, the account-level token path `/oidc/accounts/{id}/v1/token`, and the well-known document (`/oidc/.well-known/oauth-authorization-server`, not part of the documented M2M flow).

The SDK and command line fetch and refresh the token themselves: `LAKEHOUSE_CLIENT_ID` and `LAKEHOUSE_CLIENT_SECRET` (see `docs/sdk-cli.md`).

## The public request form

Sign-in stays closed to strangers: open self-signup is off. The one public write route, `POST /api/access-requests` (with `GET /api/access-requests/form`), lets a visitor leave a name, work email, company and optional details for an administrator to review. It is closed until an account admin enables it and it never creates an account or reveals whether an email already has one: valid submissions get one identical `202` answer. Protections: rate limits with `Retry-After` (10 per 10 minutes per IP address, 3 per hour per email address), a daily limit across all visitors, a honeypot field, a signed token that must be at least 3 seconds and at most 2 hours old, a body limit of 8 KB, an Origin check for browsers and `Cache-Control: no-store`. The answer is held for at least a quarter of a second so timing does not separate the cases. An optional allow-list of domains and a built-in list of disposable domains drop requests quietly. The public side never emails the visitor. Nothing a visitor types gets access: approving creates an invitation with the default role (never an administrative or account role) and no workspace, checked against the approving admin. Stored requests (no IP address, no token) are purged after the retention period, and every state change is audited. New requests notify everyone who holds `access_requests.read`, in every workspace's notification center, with name and company only. See [Access requests](/help/access-requests).

## Data at rest

* The process umask is `077`. The data root, the control directory and every data directory are mode 0700, and files are owner-only.
* Secrets stored by the app are sealed with Fernet using a key kept next to the data they protect (for example notification destination URLs, ingestion credentials, engine passwords). This protects copies of one database file, backups and API responses. It does **not** protect against code running as the platform user.
* Environment variables marked secret are encrypted with a key derived from the install secret and masked in the UI and API.
* For secrets with access lists, versions and an audit trail, use the secrets manager, see [Secrets](/help/secrets). The SQL function `secret(scope, key)` uses a secret inside a statement for the person who runs it: the value is looked up inside the engine, shown as `[REDACTED]` in results, errors, history and exports, refused to be stored by a statement that writes unless hashed, audited as `secret.use` and limited to 120 lookups a minute per person. It needs CAN_USE on the secret, runs only on the DuckDB engine, and does not protect against a person who transforms the value (`reverse()`, `upper()`): give CAN_USE only to people you would trust with the value.
* Data kept in the browser (query results, editor text) is stored per user and removed on sign-out. Rows can still be read from the profile while the user stays signed in. Use separate browser profiles on shared machines.

## AI content and governance

Vyx chats, Playground conversations, agent runs and traces are **encrypted at rest** per person, administrators and auditors see metadata only, and a **governance template** decides which models may answer, what may enter a prompt and what Vyx may do with SQL and tools. The full description, the limits and the threat model are in [AI governance and data protection](/help/ai-governance). The advice that matters most:

* **Back up the control directory with the data, from the same moment.** The keys are in `control/aiprotect/`, not in any environment backup. Data without keys is unreadable, and keys without a copy are a loss you cannot undo. Export a recovery bundle and keep it offline with its passphrase ([AI governance](/help/ai-governance#backup-and-restore-with-keys)).
* **Keep the group that can run code small.** Until the execution sandbox is installed, anyone who runs notebooks or jobs (Editor, Admin), hosted apps (`apps.create`) or `%sh` (`shell.execute`) runs as the platform user and can read the keys. Encryption protects copies of files and other people's API access, not a person with a shell. Give `apps.create` and `shell.execute` to few people.
* **Give `ai.governance.manage` to few people.** It is critical risk: it changes policies, rotates keys, erases people's history and (with `audit.read`) opens legal access. `ai.activity.read` is the read-only counterpart, held by the Auditor preset. Break-glass legal access needs both `audit.read` and `ai.governance.manage`, a written reason and a short time, and the person is told.
* **Mark every model connection honestly as local or external** in AI Gateway. Policies such as Regulated trust that setting.
* **Pick a template deliberately.** Out of the box the workspace uses Internal (default), which warns about secrets and keeps `pii.*` and masked columns out of prompts. Use Confidential or Regulated for sensitive data, and test with **Test a prompt**.
* **AI writes need a person.** Vyx never runs a statement that changes data on its own: it asks for confirmation in the chat, and agents and MCP tools are refused writes altogether.
* **Scoped tokens cannot manage keys or open legal access.** Those routes need a password session.

## Diagnostics and what is logged

Diagnostics (Operations > Diagnostics) records request metadata, page views and errors for every person, never passwords, typed text, query results, SQL text, AI prompts or request and response bodies. Reading it needs `diagnostics.read`; a person's own timeline needs `diagnostics.users.read` and every look is audited. Client addresses are stored as keyed hashes unless an administrator switches raw storage on. A person can export their data and an administrator can erase it. Read [Diagnostics](/help/diagnostics) for the full list and for retention.

## What status and configuration pages show to whom

Reading is open to every signed-in role, but how the server is wired is not. The engines, compute, cloud connection, remote host, workspace, agents and AI status pages return names, kinds, status, versions and capabilities to everybody, and keep the rest for people who manage the thing (`app/auth/config_view.py` does it for every one of them):

| Page and API | Needs | What the others do not get |
| --- | --- | --- |
| Compute, Engines: `GET /api/engines`, `/api/compute/resources` | `engines.manage` | Folders, hosts and ports of an engine's connection, its dbt profile, the address of a host |
| Cloud connections and SSH hosts: `GET /api/clouds`, `/api/remote/hosts` | `engines.manage` | A connection's endpoint, account, user and host, the identity it signs in as, hints and references of stored secrets, a host's address, port, user, bastion, worker folders and ports; the setup log, dbt profiles and tunnels of a host answer 403 |
| Workspaces: `GET /api/environments` | Account admin, or `admin.manage` in that workspace | The data folder, instance port, process id and last error |
| Agents and AI status: `GET /api/agents/status`, `/api/ai/status`, `/api/gateway/status` | `admin.manage` | The tracking server's address and process, this server's MCP address, the gateway's process, port, folders and version, the local model server's address |

The gateway status keeps `base_url` for every signed-in person because the Playground's "Get code" examples are built from it. The web app shows a neutral label where it showed such a value ("Hidden (needs engines.manage)") and disables the buttons that need the permission with a tooltip that says so. The list of cloud instances (`GET /api/instances`) follows the same rule: without `engines.manage` an instance has no public or private address, a search does not match addresses, and the error text of a connection that cannot be reached is scrubbed.

### The OpenAPI document and the interactive docs

`/api/openapi.json`, `/api/docs` and `/api/redoc` need a sign-in and no more: an anonymous caller gets 401, a signed-in person of any role 200, a token that acts as its owner 200, and a scope-limited token 403. They were deliberately not narrowed to administrators: the route list is the product's REST reference, a route's authorization (not its absence from a list) protects it, and `sdk/scripts/generate.sh --url` reads the document with an API token. The SDK's default source is the application itself, no HTTP involved. To close them completely, block the three paths at the reverse proxy.

## Outbound connections

`LAKEHOUSE_FETCH_ALLOW_HOSTS` lists host names (`*.corp.example`), IP addresses and CIDR ranges that may be private, for example `localhost,10.20.0.0/16,mcp.corp.example`. Link-local and cloud metadata addresses are never allowed. Loopback and private addresses are refused unless listed. If an existing MCP server, destination, provider, pipeline or Git folder stops working after an upgrade because it points at a private host, the error message names this variable (Git folders judge ssh remotes the same way; the other SSH features do not need an entry).

Some paths are judged just before use rather than pinned to the checked address (Apprise destinations, files that the Delta Sharing client downloads, the S3 endpoint of ingestion sources), so also block metadata and private ranges at the host firewall.

## Network exposure of helper services

* The Unity Catalog server is bound to loopback by a Java agent. Its own authorization is off, so any process on the machine can call it. Run the platform on a host without other users or untrusted local code.
* Model serving and the Feast feature server require a per-start bearer token that only the platform sends. A model serving endpoint also runs through the execution sandbox (see [Model serving runs the model's code](#model-serving-runs-the-models-code)), so with the helper installed the scoring process cannot read the control directory, the keys or other people's data.
* Hosted apps are arbitrary servers on loopback ports and cannot carry such a token. They are protected by the proxy (access control on `/api/apps/{id}/proxy/*`) and by keeping sign-in on, not by their ports.
* The MLflow tracking server on its own port refuses every request that does not carry the platform's own credential, so a notebook, job, hosted app or terminal on the machine that finds the port gets 401 (`app/ml/guard.py`, started by `app/ml/tracking_server.py`; before this change the port answered anyone). The credential is a random token made when the platform process starts, held in memory, never written to disk or put in the environment of child processes (only the training and evaluation children of the platform get it, in their own environment). The MLflow web UI on that port is gone with the open access: the Experiments, Models and Traces pages show the same things with the workspace's access levels.
* People and their code reach MLflow through the platform's API: `MLFLOW_TRACKING_URI` is the workspace address (`/__env/<name>` after it for an environment other than the default) and `MLFLOW_TRACKING_TOKEN` an API token, so the real `mlflow` client works unchanged, from the server machine or any other. Every call is checked in `app/ml/gateway.py` on top of the usual sign-in, token scopes and account rules: experiments, runs, metrics, artifacts, traces, logged models, registered models and versions need the same levels as the REST routes (CAN_READ to read, CAN_EDIT to log and tag, CAN_MANAGE to delete or restore an experiment, CAN_MANAGE_STAGING_VERSIONS for stages), an object the caller cannot read answers 404 like a missing one, searches show only what the caller can read, and an experiment or model made through the client belongs to its creator (CAN_MANAGE) and is private until shared. A token with `ml.read` reads and searches, `ml.write` also changes. Paths the platform does not list are refused with 403, among them MLflow's own AI gateway, webhooks, datasets, scorers, workspaces, GraphQL, presigned and multipart artifact URLs and the OTLP trace intake (traces are stored with the experiment's artifacts instead).
* What this does not stop: code that runs as the platform's operating system user can still read `mlflow.db` and the artifact files, or the memory and process environment of the MLflow server, so the access levels are an application boundary, not a defence against code execution on the host. Run the platform on a host without other users or untrusted local code, and keep notebooks and jobs in the sandbox when they run other people's code.

## Auditing

Every change and denial is written to the environment's audit log, including role, assignment, approval and group changes, self-elevation, and config imports. The `audit.read` permission reads it, so grant it carefully. It shows who did what and when, but it does not open another person's sealed AI content (chats, history statements, agent runs, traces): those come back as metadata with `content_locked`, unless a legal access grant is active (see [AI governance](/help/ai-governance)). Other audit rows can still carry statement text from non-AI features. The audit table is not append-only: the application deletes only through the admin purge endpoint (`POST /api/settings/audit/purge`, which records its own entry), but anyone who can run code can edit the database. Ship rows to write-once storage if you need tamper evidence. Account admins read all trails in the account console.

### The audit log as a SQL table

`system.access.audit` shows the environment's audit log to SQL, in the columns of the Databricks table of that name (`account_id`, `workspace_id`, `version`, `event_time`, `event_date`, `source_ip_address`, `user_agent`, `session_id`, `user_identity`, `service_name`, `action_name`, `request_id`, `request_params`, `response`, `audit_level`, `event_id`, `identity_metadata`). It is the same rows as the Audit log page, newest first, inside the retention window (the `audit_retention_days` setting, 365 days by default), so a purge, an export and the hash chain are unaffected. Run it in the SQL editor, a notebook, a job or a dashboard on the `duckdb` engine; any other engine answers that the table is on duckdb only.

* **Who.** Holders of `audit.read` (the Owner, Admin, Security Admin and Auditor roles, or any custom role given it), decided by the same resolver as every other permission and capped by an API token's scopes (a token needs `admin.read`). Everyone else gets 403 from the SQL path, and the audit table is absent from their `information_schema`, `SHOW TABLES` and the catalog browser (the `system` catalog still shows the two lineage tables to anyone with `catalog.read`). Running SQL also needs `sql.execute`: the preset Auditor reads the table in the catalog browser and the Audit log page but cannot send a statement.
* **Read-only.** INSERT, UPDATE, DELETE, MERGE, TRUNCATE, CREATE, ALTER, DROP, COMMENT, GRANT, REVOKE, a new owner and a view over it are refused with a message that says so, for everyone including the Owner. `CREATE TABLE ... AS SELECT` from it is a read, and makes an ordinary table that has the audit rows in it, so give `audit.read` the same care as before.
* **How it is bounded.** One snapshot is read per statement (a statement that names it twice sees one snapshot), at most 250,000 rows. A workspace with more rows in its window gets an error that asks for a filter on `event_date` or `event_time`, for example `WHERE event_date >= current_date() - INTERVAL 7 DAY`, and that filter is applied while reading, so the same table answers once it is narrow enough.
* **What `service_name`, `action_name` and `response` mean here.** `service_name` is a Databricks service name where one fits (`accounts` for sign-in, people, groups, tokens and roles; `workspace`, `secrets`, `jobs`, `databrickssql`, `unityCatalog` and others) and the first part of the action otherwise; `action_name` is Databricks' name for the events it has (`login`, `generateDbToken`, `createGroup`) and otherwise the verb first form of the action (`token.rotate` is `rotateToken`); the action as recorded is `request_params['audit_action']`. `response.status_code` is 200 for success, 403 for denied, the status in the row's details (or 500) for a failure, with `response.error_message` where the row has a reason. Account-level events (sign-in through the control plane, the account console) are written to the control plane's own audit log, not to an environment's table, so `audit_level` is always `WORKSPACE_LEVEL`.
* **Lineage tables.** `system.access.table_lineage` and `system.access.column_lineage` are in the same catalog and are described in the next section; they need `catalog.read`, not `audit.read`.

### Lineage as SQL tables

`system.access.table_lineage` (26 columns) and `system.access.column_lineage` (28) hold lineage events in the columns, order and types of the Databricks tables of those names. Lineage is recorded when a statement writes a table, not derived afterwards: `GovernedEngine.execute` (`governance/lineage_capture.py`) parses the statement once the engine has run it (sqlglot) and stores, for CREATE TABLE AS, CREATE VIEW, INSERT ... SELECT, INSERT ... VALUES and MERGE, one row per source table and the target, the columns that feed each target column where the parse can say, who did it (`created_by`), the entity it ran in (`entity_type`, `entity_id`, `entity_run_id`, `entity_metadata`: a notebook cell, a job task with its run, an alert's saved query, an ingestion pipeline run) and the statement id of the query history row. Ingestion and a dbt run report what they wrote through the same module because they do not run a statement through the governed engine (`dbt` is a child process). A table is only named when the engine knows it, so a CTE, a file function or a temporary table is never a row, and neither the SQL text nor a literal is stored (`check_lineage_tables.py` searches the file for a marker the statements held).

* **Who sees which rows.** Reading either table needs `catalog.read` (an API token also needs the `catalog.read` scope for object access, the same as for the tables themselves). Workspace administrators (`admin.manage`) see every row. Everyone else sees a row when the resolver lets them see its source table or its target table (`kg.access.Gate.sees_table`, CAN_VIEW from a grant, the owner, a data steward or an open table; the Lineage page uses the same Gate). In a row seen through one end only, the other end's full name, catalog, schema, name, path (and column) are NULL and its type stays, as Databricks shows a table you cannot see as a masked node; a column a data policy masks for the reader is NULL too. A row with neither end visible is not in their table. A table whose name holds a dot is shown to administrators only, because it cannot be told from a three part name. `created_by`, the entity and the statement id are visible with the row: someone who may see a table may see who wrote it.
* **Read-only.** The same refusals as the audit table (INSERT, UPDATE, DELETE, MERGE, TRUNCATE, CREATE, ALTER, DROP, COMMENT, GRANT, REVOKE, a new owner, a view over them), and `CREATE TABLE ... AS SELECT` from them is a read (and itself a write with no source table).
* **Never in the way.** A failure in capture (the store, the engine's catalog, the parse) or running out of its 2 second budget leaves the statement's result as it was: it is logged with the statement id (`lineage capture failed`) and counted, nothing more. A statement longer than 200,000 characters is not parsed. Capture is idempotent per statement id: the rows of one statement are unique over its ids and names, so a repeat stores nothing.
* **Bounded.** 365 days (a rolling year, as Databricks), applied by readers before any purge and by a purge thread (`ops/lineage_retention.py`: a minute after start, then every six hours; one `lineage.purge` audit row with counts); each table is trimmed to 1,000,000 and 5,000,000 rows, oldest first; one statement adds at most 100 sources and 5,000 column rows; one statement snapshot reads at most 250,000 rows (an error that asks for an `event_date` filter, as for the audit table). The store is `lineage.sqlite` in the environment's state directory, which the file guard keeps out of every SQL engine's reach.
* **What it does not see.** Reads that write nothing, paths (`source_path` and `target_path` are NULL), `CLONE`, engines other than duckdb and PostgreSQL, and anything that ran before this change (no backfill: the derived graph has no time, creator, run or statement id to copy). The Delta create, write and merge routes (`/api/delta`) take a query, not a statement, so each records the write as the `CREATE TABLE ... AS` or `INSERT ... BY NAME` it stands for, with no statement id. Code that runs as the platform's OS user (a notebook without the sandbox, a job's Python task) can write `lineage.sqlite` directly, like every other store: the tables are a record of what the governed paths did, not evidence against code that bypasses them.

### Job history as SQL tables

`system.lakeflow.jobs` (20 columns) and `system.lakeflow.job_tasks` (10) hold the versions of every job and of each of its tasks, in the columns, order and types of the Databricks tables of those names (`job_tasks` has one more column, `task_type`). A version is written by `stores/jobs.py` in the transaction of the change that made it (create, a save, a new owner, a new Run as, delete), only when the content differs from the newest version, so a save that changes nothing leaves no row, no audit row and no new `updated_at`. The store is `job_versions` and `job_task_versions` in `jobs.sqlite` in the environment's state directory, which the file guard keeps out of every SQL engine's reach.

* **Who sees which rows.** Reading either table needs `catalog.read` (an API token also needs the scope that gives object access to jobs, `jobs.read`, or it sees no row). Then the rows follow the job, as the Jobs page does: the single resolver decides, `jobs` rows need CAN_VIEW on the job and `job_tasks` rows CAN_MANAGE (the page hides tasks from everyone else, they can hold credentials in their settings; the tables carry no task settings, only keys, dependencies, type and timeout). The rows of a job that no longer exists are for administrators and for the person who owned it when it was deleted, as for a run of a deleted job.
* **Read-only.** The same refusals as the other system tables, for `system.lakeflow` too (a schema cannot be created, dropped or changed either).
* **Bounded.** 365 days, applied by readers and purged hourly with the run purge; the newest row of each job and task is kept, so a deleted job stays described by its deletion row.
* **Not covered.** No history before this change except one first version per existing job at its last update. The one-time jobs behind `runs/submit` are not recorded. Code that runs as the platform's OS user can write `jobs.sqlite` directly, like every other store.

### SQL and the platform's own files

Table grants and data policies decide who reads a table. They never covered a file, and a SQL engine can open files: `read_blob`, `read_csv`, `sqlite_scan`, `ATTACH` and `COPY` in DuckDB, `file()` in chDB, `csv.`path`` in Spark. The state directory holds `settings.sqlite` (settings and the audit log), `identity.sqlite` (people, roles, password and token hashes), the warehouse and every environment's data, so a statement that could open them could read the identity database or rewrite who holds which role. Before this check, any administrator could do that, and in a workspace on the old `open` table access mode so could any Editor with `sql.execute`.

Every statement now passes `app/governance/fileguard.py` first, whoever sends it (administrators and the Owner too) and whichever way it arrives (SQL editor, warehouses, notebook `%sql`, jobs, alerts, dashboards, apps, the SDK and CLI, the Delta create-from-query routes). It is refused with 403 (and audited as `data_policy.denied`) when it names a path inside the state directory, a glob that can reach one or that matches a link leading into it (symlinks are followed; `file:` and `~` forms, upper case spellings and relative paths are resolved), calls a file function with an argument that is not a literal (a path built with `concat`, a variable or a parameter cannot be checked before it runs), runs SQL given as text, or changes a setting that moves where files are found (`file_search_path`, `home_directory`, `extension_directory`, `enable_external_access` and the like). Volume files, Delta tables of the environment and every file outside the state directory stay readable as before.

What this does not cover: code that runs as the platform's operating system user (a notebook cell without the execution sandbox, a hosted app, a job's Python task, `dbt run`, which runs the SQL of its project as that user) can open the files directly. The guard is a check on the text of SQL; the sandbox and the operating system user are the boundary for code. See `backend/SECURITY.md`.

**Volume files in SQL need READ VOLUME and WRITE VOLUME.** The file guard keeps SQL away from the platform's state; volumes are meant to be read, but each one has its own privilege, and a statement used to skip it: `read_csv('<volumes>/duckdb/<catalog>/<schema>/<volume>/file.csv')` returned the file's rows to an Analyst who got 403 from the volume's file list (found by the 2026-10-18 penetration test). For anyone table access limits, the SQL path now traces every literal path of a file reader and of `COPY (SELECT ...) TO` to the one volume it really lies in (`app/governance/volume_paths.py`: `..`, links, upper case spellings and every match of a pattern are followed) and asks the resolver for READ VOLUME (readers) or WRITE VOLUME (COPY) on it, the question the volume routes ask. A path that cannot be traced to one volume is refused, as is anything that is not a literal path or that is not a plain file reader (`read_text`, `read_blob`, `glob()`, `delta_scan`, `iceberg_scan`, `sqlite_scan`, `ATTACH`, `EXPORT DATABASE`, `COPY` from a file). Administrators and data stewards are not limited. Limits to know: the check is made when the statement is planned, so a link placed in a volume by code that runs on the server (a notebook without the sandbox, a job's Python task, `dbt run`) between the check and the read is not seen, and code that runs as the platform user reads volume files directly anyway; in a workspace still in `open` table access mode with no grants and no data policies nothing limits a person's SQL, so file readers there reach every file outside the state directory.

## Residual risks, honestly

* Without the sandbox helper (macOS, a server not set up, `best_effort`) code runners are trusted users of the machine: none of the in-app limits turn them into a sandbox. With it they are confined, but by a user id, namespaces and a system call filter on a shared kernel, not by a virtual machine.
* Isolation between environments is separate data directories and processes, not separate operating system users. Use a dedicated OS user or a container per environment if that matters.
* Masking by name and shape cannot recognise a secret in a neutral field name. Pass credentials through the dedicated `auth` or secret fields.
* Policies do not follow data into objects created by people they do not cover.
* Role changes reach other processes within about 30 seconds. A person removed from a role may keep working in a long running request until it ends.
* Deny rules and denies stop what the application checks. Code that runs as the platform user is not bound by them (see Trust boundaries).
* An access list protects an object by its id. Copies made by someone with access are new objects with their own lists.
* A workspace administrator can still reset the credentials of ordinary people who also have access elsewhere. Until the execution sandbox is installed, code an Editor runs is code run as the platform user, so treat Editor accordingly.
* AI content is sealed at rest, but the keys sit in the control directory, so anyone who can run code as the platform user (Editors included) can read them and decrypt everyone's AI history. An external key service helps only if that user cannot call it. See [AI governance and data protection](/help/ai-governance#what-this-does-and-does-not-protect).
* The allow-lists and throttles are in memory per process, as before.

For the details of each finding, the exact limits and the recommended mitigations, read `backend/SECURITY.md`.

## Data access from sandboxed code

Code in a notebook cell, a job's Python or notebook task cannot read the warehouse or the folders that hold volume files, so the platform gives it governed replacements that run as the person who ran the code: `sql()`, `table()`, `dbutils.fs`, `read_volume()`, `write_volume()` and `open_volume()`. They call `POST /api/kernel/volumes/{list,read,stat,write,delete,mkdir}` and `POST /api/kernel/tables/read` with the cell's short-lived credential, which the API accepts on those paths and the other paths in `middleware.KERNEL_POSTS` only, and only with POST. Volume calls make the same checks, in the same order, as the Catalog's volume routes (READ VOLUME, WRITE VOLUME, then whether the volume exists), table reads go through the SQL endpoint's own function so grants, masks and row filters apply, and a token's scopes cap the credential. Paths are opened one component at a time without following links, so `..`, an absolute path or a link planted inside a volume cannot reach anything outside it. A write moves a finished file into place in one step, the same bytes written twice change nothing, and writes and deletes are recorded in the volume's history and the audit log. Limits: 8 MiB per call, 64 MiB per file, 10,000 entries per listing. What changes for authors is in [Notebooks and Python code](/help/notebooks#what-changed-for-python-users).

## Sandbox settings and what the platform does around a run

The helper and the unit are described above. This section is about the platform's side: when a run is confined, what it is given, and what an administrator and a person see.

**The setting.** Settings > Sandbox (`GET` and `PUT /api/sandbox/settings`, `admin.manage`, audited as `sandbox.settings.update` with the old and new values) holds `execution_sandbox`:

* `auto` (default): runs are confined whenever the helper is installed. On macOS, or on a Linux host where it is not installed, runs start without isolation and the server says so. If the helper is installed but does not answer, or lacks `namespaces`, `cgroup_limits` or `ip_filter`, runs are refused rather than started unconfined, so a crashed helper never turns the sandbox off without anyone noticing.
* `required`: runs are refused unless the helper is installed and complete. A person who runs a cell, a job task or starts an app sees "Code execution is turned off on this server until an administrator finishes the sandbox setup." The administrator sees what is missing, `deploy/sandbox/install-sandbox.sh` and `docs/deploy.md#run-user-code-in-a-sandbox` on the Settings page.
* `best_effort`: runs start without isolation, with the old resource limits only. The server logs one warning per process start and records a diagnostic; every kernel and app reports that it is not sandboxed, and an app's log line says `unsandboxed`.

Whether the helper answers is checked with a ping that is reused for 10 seconds, so a helper that goes down is noticed within seconds. `GET /api/sandbox/status` tells anyone signed in the state in a sentence; only `admin.manage` also gets the helper's version and capabilities, what is missing and the fix. The same page carries `network_mode` (`egress` or `none`), extra blocked address ranges, and memory, task, CPU, file and scratch limits per kind (kernel, app, pip). An administrator can lower a limit but never raise it above the helper's ceiling, and an operator's `LAKEHOUSE_KERNEL_MEMORY_MB` still applies (the lower value wins). A damaged settings file falls back to these defaults and says so; it never loosens anything.

**What a run is given.** Only locale variables, the environment's own variables and a few fixed values; never a copy of the API's environment (the signing key, provider keys, cloud credentials and tokens stay out). The fixed `PATH`, `HOME` and `TMPDIR` cannot be overridden by an environment variable, and loader variables such as `LD_PRELOAD` are refused inside a sandbox. A kernel works in the person's scratch directory (`sandbox/users/<principal>/scratch`), which survives kernel restarts; a kernel that grows it past the scratch limit is stopped and the scratch emptied. The platform prepares directories without following symlinks and deletes them the same way, because the code in the sandbox can plant links and hard links in the places the platform shares with it.

**How a kernel reaches the API.** It has no loopback network, so the platform listens on a unix socket in the kernel's run directory and forwards only `POST` to the paths the kernel credential is accepted for, with a 16 MiB body cap, one request per connection and timeouts. Cookies and `Authorization` headers never go upstream. The credential and every check are the API's own.

**Hosted apps.** An app runs with its own directory as the only writable place, and may bind only its own port where systemd can enforce that (it needs the BPF framework; Ubuntu 24.04's build lacks it, see above). The platform copies its output into the app's log, masking secret values the app was started with; the log file is opened without following symlinks. The helper stops a unit when the API's connection to it closes, so a sandboxed app does not survive an API restart: it is shown as stopped, with a line in its log, and a person starts it again. Without the helper, apps behave as before and survive an API reload.

## Workspace files

A workspace file is a node of kind `file` in the workspace tree. Who may do what is the notebook vocabulary through the same resolver (`rbac.can_object`, kind `file`, inherited from the folder): CAN_VIEW reads and downloads, CAN_EDIT saves, CAN_MANAGE renames, moves, deletes and shares. The workspace setting `workspace_items_visibility` applies, so a file in another person's private home does not exist for you: every file route answers 404, the same as for an id that was never made, and the file is left out of listings, search and folder downloads. A token is capped by its scopes: without `workspace.write` it cannot upload, save, create, rename, copy or trash, without `workspace.read` it reads nothing.

Bytes are never executed or rendered by the platform. A download is an attachment with `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src 'none'; sandbox`; text (HTML and SVG included) is sent as `text/plain` and everything else as `application/octet-stream`, so an uploaded page cannot run in this origin. Content is stored on the platform's disk (`workspace_files/<id>/<sha256>`, mode 0600, never in the SQLite row), written to a temporary file first and moved into place, so a crash cannot leave a row that points at half a file.

Limits: 50 MiB per file, 200 files and 200 MiB per upload request, 2 MiB for the browser editor (`app/workspace_files/limits.py`, shown by `GET /api/workspace/files/limits`). Names follow the other workspace items (no `/`, `\`, control or bidirectional characters, not `.` or `..`), so a path cannot leave its folder. Two people saving the same file are told apart by the hash of the version they opened: the later save gets 409 and nothing is written.

Runs get a copy, not the original. `app/workspace_files/snapshot.py` materialises into a directory the caller owns (0750, files 0640) only the files the run's person may read, removes links and anything it did not write, never follows a link and refuses a path that would leave the directory. Files of a Git folder are mirrored from the working tree and written back on save; they are renamed and deleted on the Git folder page.


## Package installs

`%pip` in a notebook, the `libraries` of a job task and an app's `requirements.txt` all install through one path (`app/sandbox/packages`). This section says what that path stops and what it does not.

How it works: the requirements are parsed and checked against the administrator's policy (Settings > Sandbox > Packages, `GET/PUT /api/sandbox/packages`, `admin.manage`, every change audited). pip then runs in its own sandbox unit with no network, writing only into a build directory; the Python installation and the wheel cache are read-only. The only way out is a small proxy the platform runs on a unix socket: it accepts CONNECT to the index host (plus `files.pythonhosted.org` for pypi.org) and the administrator's extra hosts, on port 443 only, resolves the name itself and refuses loopback, private, link-local and cloud metadata addresses, caps the bytes downloaded and logs only host names. The finished environment is cached by the hash of the requirement set, Python version, platform and the parts of the policy that change what resolves, and a kernel or app gets it read-only on its PYTHONPATH. Every install is audited (who, from where, the package set hash, outcome, bytes downloaded); refused requests are audited as denied.

What the controls give you:

- Supply chain: pin versions, and for the strongest guarantee pin hashes (`--hash=sha256:...`). When any requirement carries a hash pip runs with `--require-hashes` and refuses everything that does not match, including dependencies without a pin. A wrong hash installs nothing.
- Allow and block lists apply to every installed package, dependencies included: after pip finishes the platform reads every installed distribution and discards the environment if one is refused. An allow list therefore has to name the dependencies too; the error lists the ones it refused.
- Wheels only by default (`--only-binary=:all:`): installing a source distribution runs the package's build code, so `allow_sdist` is off until an administrator turns it on.
- Offline mode: pip runs with `--no-index --find-links` on the wheel cache an administrator uploads to, and the proxy refuses every host. This is the setting for servers that must not talk to an index at all, and the only way private packages arrive unless a custom index is allowed.
- URLs, custom indexes and `--find-links` are off; when allowed they need https, no credentials in the address and a host on the administrator's list. `--trusted-host`, version control addresses and editable installs are always refused.
- Limits: download size, environment size, time and the number of cached environments (least recently used first, never one a live kernel or app holds). A run past a limit is killed and the error says which.

What it does not stop: a wheel runs no code when it is installed, but its code runs when the notebook imports it, with the notebook's own permissions, so a malicious or typo-squatted package that is allowed is as dangerous as any code you run. The lists are on names, not on content, and the policy cannot tell a good release from a compromised one: hash pinning and an allow list with a vetted wheel cache are the defence. The proxy cannot see inside the TLS tunnel, so a listed host can serve anything. Where no sandbox is available (macOS, or `best_effort`) the same relay and proxy run but pip is not confined. Package environments are shared by identical requirement sets, so a package that modifies files at import time cannot change them (they are read-only), but they are visible to everyone who asks for the same set. For apps, a `requirements.txt` is read from the app's own folder at deploy and start, installed before the process starts, and a failure fails the deployment with pip's reason; the app folder is writable by the app, so the file can be changed by the app's own code and is checked again at the next start.

Real pip behind the sandbox (network none plus the proxy relay under systemd) needs a Linux host with the helper installed; see "Run user code in a sandbox" in docs/deploy.md.

## OAuth sign-in for the command line and SDK

People can sign programs in with the browser instead of a password or a long-lived token. The program (`lakehouse login --browser`) sends you to `/oidc/v1/authorize`; after your normal sign-in you see a page that names the program and what it asks for and choose Allow or Deny. The program gets a one-hour access token that acts as you with your roles (never the account console, security settings or, unless the token policy allows, administration) and a refresh token that rotates and expires after 30 days without use. If a refresh token is ever used twice, the whole sign-in ends and you get a notice. You see and end your programs under Settings, Access tokens, Authorized applications; deactivating a person ends all of them. A person whose account must still set up a second factor cannot allow a program. Audit actions: `oauth.consent.allow`, `oauth.consent.deny`, `oauth.token.issue`, `oauth.token.refresh`, `oauth.token.denied`, `oauth.code.replay`, `oauth.refresh.reuse`, `oauth.grant.revoke`.
