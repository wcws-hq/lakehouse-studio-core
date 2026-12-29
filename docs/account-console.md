# Account console

The **account console** sits above the workspaces. It manages workspaces (environments), shared metastores, people, usage and the account-wide security policies. Open it from the app switcher in the top bar (*Account console*) or go to `/account`.

Everything in the console needs the **account admin** permission (`account.admin`, held by the built-in **Account Admin** role) or the workspace owner (the oldest active administrator, who always holds everything). A workspace admin (the `admin.manage` permission inside one workspace) manages only that workspace under Settings. Anyone else who opens the console sees a notice, and the API refuses them too.

The console is served by the control plane, so it keeps working whatever state the workspaces are in.

## Workspaces

A workspace here is an [environment](/help/environments). **Workspaces** lists each one with its status, label, region, owner, members and URL (`<proxy address>/__env/<slug>`).

What the account adds to an environment:

* A **label** and a **region**. Both are free tags of up to 80 characters. Every workspace of an install runs on this machine, so the region is a tag, not a placement.
* The **owner**, which is the account admin who created it.
* **Suspend and resume.** A suspended workspace is stopped, and the proxy answers every request for it with `503 environment_suspended`. It is never started again until you resume it, and Start and Restart in Settings are refused. Data and settings are untouched. The default workspace cannot be suspended or deleted.
* **Restrict to assigned users.** Only members and account admins can enter such a workspace. For everyone else it disappears from the environment list and switching to it is refused. A workspace that is not restricted can be entered by every signed-in user.

Create takes a name, slug, region, label, colour, protected flag and a template (empty, or a clone with or without secrets). Delete asks you to type the workspace name and removes data only if you ask.

### Members

The **Members** tab of a workspace shows who holds a role in that workspace and lets you change it. Each entry is a **workspace scope role assignment**, the same records that Settings, Environments, Access edits, so a change applies without a restart. Assignments replace the old per-workspace role overrides (see [Environments](/help/environments)). Rules:

* A workspace must keep at least one administrator.
* An account admin cannot take away their own admin access to a workspace.
* Assignments made in Settings are listed here too.

### Usage per workspace

A workspace page shows its usage with per-warehouse and per-pool detail, see Usage below.

## Metastores

A **metastore** is a named Unity Catalog (OSS) server that belongs to the account. Several workspaces can attach to one metastore and then see the same catalogs, schemas, tables, volumes and permissions. A workspace uses at most one metastore and never needs one: without it, a workspace keeps using its own sidecar.

* **Create** a metastore with a name, region and comment. The account starts a server for it on a port from 8300 to 8399 (50 metastores at most) and keeps its files under `control/metastores/<id>/`. Unity Catalog needs a JDK with `javac`, and the first start installs the server, which takes about a minute.
* **Attach and detach** workspaces on the metastore page. Attaching takes effect within about two seconds and restarts nothing. A workspace that uses another metastore must detach from it first.
* **Start and stop** the server. A metastore cannot be deleted while a workspace is attached. Deleting removes its catalogs, tables and storage, after you type the name.
* **Permissions** are enforced by the workspaces, because the Unity Catalog server has authorization switched off. Grants and owners are stored once per metastore and shared by every attached workspace. Reading a table needs SELECT, adding rows MODIFY or INSERT, changing or dropping an object ownership or MANAGE, and so on. Workspace admins are not restricted. A denial names the privilege and the object and is written to the audit as `metastore.denied`.

Limits: the server is bound to 127.0.0.1 only, but any process on this machine can reach it and skip the checks. Only the `uc` engine is covered. Listing names is not filtered, and volume files, registered models and files on disk are not checked.

## Users, groups and service principals

These pages edit the same records as Settings, Identity and access, because one identity store serves all workspaces. The console adds the account admin flag and the workspaces a person belongs to.

* **Users**: create (email as username, display name, roles, groups, optional password that meets the account password policy), edit, deactivate, delete, set a password, reset second factors, and assign workspaces with a role in each.
* **Invite users**: single or bulk (CSV) invitations with roles, groups and workspaces chosen up front, plus the **Invitations** tab (resend, revoke, status). See [Sign-in and account lifecycle](/help/sign-in-and-accounts). A person's page also shows their last sign-in and can create a password reset link or require a new password at the next sign-in. Only the owner can reset the password or second factor of the owner or another account admin, and a console reset signs the person out everywhere, ends their trusted devices and requires a new password at the next sign-in.
* **Groups**: members and roles.
* **Service principals**: the same for non-human identities, plus **tokens**: a comment, the scopes (a preset or a hand-picked list), an expiry, and optional IP, environment and rate limits, as described in [API token scopes](/help/security-guide#api-token-scopes). The token secret is shown once.

Guard rails: the owner cannot be deleted, deactivated or lose the account admin flag or the admin permission. Nobody can delete or deactivate themselves, revoke their own account admin flag, or reset their own password or second factor from the console. A change that would take `admin.manage` from the owner or from you is undone and refused. Resetting a password or second factor signs the user out everywhere.

**Provision from an identity provider.** The same people, service principals and groups are served by the Databricks account SCIM API, `/api/2.1/accounts/<account id>/scim/v2` (and the 2.0 twin the SDKs call), for Okta, Microsoft Entra ID, OneLogin and scripts. The account id is the `account_id` that `GET /api/account/settings` returns. Every change goes through the pages above (same guard rails, same entries in the audit log). See [SCIM API](/help/scim), Account level.

## Access requests

People without an account can ask for one through the public request form; open self-signup stays off. **Access requests** lists them with counts per status, filters, a search over name, email and company, bulk approve and decline, and a history per request. **Approve** creates a real invitation with the default role from Settings and no group or workspace (mailed, or shown as a copyable link when email fails); a declined request can still be approved. **Decline** can send an optional message. New requests raise an *Access request received* notice for everyone who holds `access_requests.read`. The page needs `access_requests.read` to look and `access_requests.manage` to decide. Turn the form on, and set the default role, allowed domains, daily cap and retention, under Settings. The full description is in [Access requests](/help/access-requests).

## Roles and assignments

The console manages roles and assignments for the whole account. The rules are in the [security guide](/help/security-guide#access-control-roles-and-assignments); this section covers what is specific to the account.

* **Account scope** assignments apply in every workspace. They are also the only place the `account.*` permissions (`account.admin`, `account.billing.read`) come from. A user's default roles on their page are account scope assignments.
* **Account-level roles**: **Account Admin** (`account.admin` and `account.billing.read`, no access to workspace data on its own), the preset **Billing and Ops Viewer** (usage, cost and platform health; assign it at account scope) and **Security Admin** (users, groups, roles and the audit trail).
* **Workspace scope** assignments name one workspace. The console may change assignments in any workspace. A workspace admin may change them in their own workspace only.
* A custom role can be assigned at account scope or in any workspace. A role that holds only account permissions can be assigned only at account scope.
* **Deny** assignments win over allows at account and workspace scope. The workspace owner cannot be denied.
* An account admin may hand out workspace roles they do not hold themselves, but only account permissions they hold. Granting a role that holds `admin.manage`, `identity.manage` or `account.admin` waits for a second administrator when `require_admin_approval` is on.
* Everything is available over the API (`/api/account/rbac/roles` and `/api/account/rbac/assignments`) and as `lakehouse rbac` commands (see [SDK and command line](/help/sdk-cli#rbac)).
* If every administrator is locked out, `python -m app.auth.recover --grant-admin EMAIL` run on the server restores access.

## Usage and cost

**Usage and cost** shows, for 7, 30 or 90 days, per workspace: queries and failures, active users, SQL warehouse hours, DBU hours, serverless hours, job runs and an **estimated** cost. The figures come straight from each workspace's own files, read-only, so they are available while a workspace is stopped.

How to read them:

* **Compute hours** are the time compute was provisioned, not the time it was busy.
* **Warehouse cost** is DBU hours times 0.55 USD. The rate is an assumption written in the code. This installation has no billing, so treat the cost as a planning figure.
* **Cloud cost** uses the hourly price stored when each serverless worker started.
* Warehouse uptime is kept for 15 days, so the 30 and 90 day views leave out older warehouse hours (the page says so). Deleted warehouses leave no uptime, and the size at the time is not recorded, so a warehouse's current size is used for its whole history.

## Audit log

**Audit log** merges three kinds of source: the *account* trail (workspace create, delete and assignment, account settings, admins, exports), the *control* trail (environment lifecycle, settings, access and promotions) and the audit of **each workspace**. Filter by source, actor, action and text, and by date. **Export** downloads the filtered entries as CSV (the newest 50,000). Cells that start with `=`, `+`, `-` or `@` are prefixed so a spreadsheet does not run them, and each export is itself audited.

The audit table is not tamper evident. Ship rows to storage you cannot edit if that matters (see the [security guide](/help/security-guide)).

## Settings

**Settings** has the account name and these account-wide policies:

| Policy | Effect |
| --- | --- |
| Session idle length and absolute length | Defaults are 12 hours idle and 7 days absolute. The idle length cannot exceed the absolute length. They apply to sessions that already exist, so shortening the idle time signs out sessions idle for longer. |
| Require a second factor | People who sign in with a local password and have no authenticator app or passkey must enrol before they reach the workspace. API tokens, kernels, hosted apps, SSO users and service principals are not gated. Turning it on does not end existing sessions. |
| Branding | Product name, organization name, accent color, welcome message, support contact, terms and privacy links and a logo, shown on the sign-in, invitation and reset pages before anyone is signed in. |
| Password policy | Minimum length (8 to 64, default 12), complexity, history (0 to 24 earlier passwords, default 3) and the optional breached-password check. |
| Sign-in methods | Password sign-in (cannot be switched off unless a single sign-on provider is enabled; the owner can always use a password), passkey sign-in, how many days a trusted device skips the second factor (0 turns it off) and how long an invitation lasts. |
| Email | The account mail server (the same mailto URL format as the notification settings) that sends invitations, password reset links and new sign-in notices, with a test message. |
| IP access lists | Allow lists and block lists of IP addresses and CIDR ranges (IPv4 and IPv6), each with a label and an on/off switch, under one master switch (Enforce IP access lists). While the master switch is on, a request from an address in an enabled block list is refused, and when an enabled allow list exists only its addresses are admitted; everything else gets `403 ip_not_allowed`. All lists together hold at most 1000 addresses; an account holds at most 100 lists. `GET /api/health` and Delta Sharing are exempt. A change that would block your own address is refused (409 `ip_lockout`) unless you confirm it. The page shows your address and tells you before saving. The same lists are available as the Databricks IP Access Lists API at `/api/2.0/ip-access-lists`. The address is the TCP peer, or the visitor when a trusted reverse proxy names them (`LAKEHOUSE_TRUSTED_PROXIES`, `LAKEHOUSE_TRUSTED_PROXY_HEADER`, see [Deploy](/help/deploy)). Without that setup, behind a proxy the address seen is the proxy's, so list the proxy. If everybody is locked out, run `python -m app.auth.recover --disable-ip-access-lists` on the server. |

| Access requests | Whether the public request form is open (off by default), the role given to approved people (default Viewer; never the Owner role or one with administrative or account permissions), allowed email domains (up to 50, empty means any), the daily limit (1 to 10000, default 100) and retention in days (7 to 3650, default 180). See [Access requests](/help/access-requests). |

The page also lists the **account admins** and shows a read-only summary of the single sign-on connections, which you configure under Settings, Security, Authentication (single sign-on and the token policy are changed by account admins only). See [SSO setup](/help/sso-setup).
