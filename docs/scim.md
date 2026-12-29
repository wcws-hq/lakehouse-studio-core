# SCIM API

Lakehouse Studio offers the Databricks workspace SCIM 2.0 API, so scripts and identity providers that already provision a Databricks workspace can provision this one: the same paths, the same request and response shapes, the same filter and paging parameters. It is a thin layer over Settings > Identity and access. It has no rules of its own: every change goes through the same functions as the Settings pages, so the same guards, the same approvals and the same audit events apply. The account level API that Databricks recommends is described under [Account level](#account-level) below.

Base path: `/api/2.0/preview/scim/v2` on the API address, the one `NEXT_PUBLIC_API_URL` names (the reverse proxy of [Deploy](/help/deploy) has to send `/api` to the launcher, which includes this path).

| Resource | Path | Operations |
| --- | --- | --- |
| Users | `/Users`, `/Users/{id}` | list, create, get, replace (PUT), patch, delete |
| Service principals | `/ServicePrincipals`, `/ServicePrincipals/{id}` | list, create, get, replace (PUT), patch, delete |
| Groups | `/Groups`, `/Groups/{id}` | list, create, get, replace (PUT), patch, delete |
| Me | `/Me` | get (the caller's own User record) |

Requests and responses use `application/scim+json` (plain `application/json` is accepted too). Successful deletes answer `204` with no body. The Databricks reference is the [Workspace Users API](https://docs.databricks.com/api/workspace/users), [Groups API](https://docs.databricks.com/api/workspace/groups) and [Service Principals API](https://docs.databricks.com/api/workspace/serviceprincipals).

## Who may call it

| Call | Needs |
| --- | --- |
| List, or read someone else's record | `identity.read`, `identity.manage` or `admin.manage` |
| Create, replace, patch, delete | `identity.manage` or `admin.manage` |
| `GET /Me`, and `GET /Users/{your own id}` | any signed-in person or token |
| Read a group you own; add or remove its members with `PATCH` | being an owner of that group |

The built-in Owner, Admin and Security Admin roles hold these permissions; Editor, Analyst and Viewer do not. A refused call answers `403` in the SCIM error shape and is written to the audit log as `permission.denied`. The Databricks reference states no restriction on listing; here the full lists are limited to people who may read identity (see Directory minimisation in the [security guide](/help/security-guide)).

Sign in with an API token (`Authorization: Bearer <token>`) or a browser session. A session must send a trusted `Origin` header on writes, like every other API of the web app.

### A token for provisioning

A scope-limited token reaches this API with the `admin.read` scope (reads) and `admin.manage` (writes). Those are administrator scopes: the token policy switch **Allow administrator access on tokens** must be on (the token policy section of Settings > Tokens) and the token's owner must hold `admin.manage`. `/Me` needs no scope.

For the smallest blast radius, give a provisioning token to a service principal that holds only the Security Admin role (`identity.manage` and `identity.read`) and make it an all-permissions token. Such a token carries exactly what its owner holds, so it can manage people and groups and nothing else:

1. Create the service principal under Settings > Identity and access (or `POST /ServicePrincipals` below) and give it the Security Admin role under Assignments.
2. Under Settings > Tokens, create a token for that service principal with the all-permissions choice and a lifetime. Creating a token for someone else needs a signed-in session, not another token; the secret is shown once.
3. Give the token to the identity provider as its bearer token.


Rotate it like any token. With `require_admin_approval` on, giving that role to the service principal waits for a second administrator, as for any administrative grant.

## Examples

```bash
BASE=https://lakehouse.example.com
H='Authorization: Bearer '$TOKEN
S=$BASE/api/2.0/preview/scim/v2

# Create a user (201). A second create answers 409 with scimType "uniqueness".
curl -s -X POST $S/Users -H "$H" -H 'Content-Type: application/scim+json' \
  -d '{"schemas":["urn:ietf:params:scim:schemas:core:2.0:User"],"userName":"ada@example.com","displayName":"Ada Lovelace"}'

# Find one user, then the second page of ten.
curl -s -G $S/Users -H "$H" --data-urlencode 'filter=userName eq "ada@example.com"'
curl -s -G $S/Users -H "$H" --data-urlencode 'startIndex=11' --data-urlencode 'count=10' --data-urlencode 'sortBy=userName'

# Deactivate (the person cannot sign in and their tokens stop working; nothing is deleted).
curl -s -X PATCH $S/Users/$ID -H "$H" -H 'Content-Type: application/scim+json' \
  -d '{"schemas":["urn:ietf:params:scim:api:messages:2.0:PatchOp"],"Operations":[{"op":"replace","path":"active","value":false}]}'

# A group with members, then add and remove members.
curl -s -X POST $S/Groups -H "$H" -H 'Content-Type: application/scim+json' \
  -d '{"displayName":"data-team","members":[{"value":"'$ID'"}]}'
curl -s -X PATCH $S/Groups/$GID -H "$H" -H 'Content-Type: application/scim+json' \
  -d '{"schemas":["urn:ietf:params:scim:api:messages:2.0:PatchOp"],"Operations":[{"op":"add","path":"members","value":[{"value":"'$OTHER'"}]}]}'
curl -s -X PATCH $S/Groups/$GID -H "$H" -H 'Content-Type: application/scim+json' \
  -d '{"schemas":["urn:ietf:params:scim:api:messages:2.0:PatchOp"],"Operations":[{"op":"remove","path":"members[value eq \"'$OTHER'\"]"}]}'

# Delete (204; again 404).
curl -s -X DELETE $S/Users/$ID -H "$H" -w '%{http_code}\n'

# Give a person an entitlement, then take it away (each is a no-op when repeated).
curl -s -X PATCH $S/Users/$ID -H "$H" -H 'Content-Type: application/scim+json' \
  -d '{"schemas":["urn:ietf:params:scim:api:messages:2.0:PatchOp"],"Operations":[{"op":"add","path":"entitlements","value":[{"value":"databricks-sql-access"}]}]}'
curl -s -X PATCH $S/Users/$ID -H "$H" -H 'Content-Type: application/scim+json' \
  -d '{"schemas":["urn:ietf:params:scim:api:messages:2.0:PatchOp"],"Operations":[{"op":"remove","path":"entitlements[value eq \"databricks-sql-access\"]"}]}'
```

## Behaviour

* **Lists.** `ListResponse` with `totalResults`, `startIndex` (first item is 1), `itemsPerPage` and `Resources`. `count` is at most 100 (also the default); `count=0` returns only the total. `sortBy` (`userName`, `displayName`, `emails`, `id`, `active`; `displayName` for groups) and `sortOrder` (`ascending` or `descending`). `attributes` keeps the named attributes, `excludedAttributes` drops them.
* **Filters.** `attr op "value"` with `eq`, `ne`, `co`, `sw` (and `ew`), joined by `and` and `or` (`and` binds tighter), no parentheses: the simple expressions Databricks documents. Comparison ignores case. Users: `id`, `userName`, `displayName`, `emails`, `active`; service principals: `id`, `displayName`, `applicationId`, `active`; groups: `id`, `displayName`, `externalId`. At most 200 conditions. A filter that is not supported answers `400` with `scimType` `invalidFilter`.
* **PATCH.** `Operations` with `add`, `remove` and `replace` (the `op` is case insensitive), with a `path` or with an object value. Users and service principals: `active` (true, false, `"False"` as Microsoft Entra ID sends it, or `[{"value":"false"}]` as the Databricks documentation shows), `displayName`, and `name.givenName` and `name.familyName` (stored together as the display name). Groups: `members` (`add`, `remove` with values or with `members[value eq "id"]`, `replace`), `displayName`, `externalId`. Profile attributes an identity provider commonly maps (`title`, `locale`, `phoneNumbers`, enterprise extension fields and the like) are accepted and not stored. Anything else answers `400` with `invalidPath`.
* **PUT** replaces what can be changed (`displayName`, `active`; for groups `displayName`, `externalId` and the full `members` list). Members that a single sign-on claim manages are not removed by a `PUT`.
* **Idempotent.** Repeating a PUT, a PATCH or a member add or remove changes nothing and writes no audit row. A repeated DELETE answers `404`. A repeated create answers `409`.
* **Errors.** `{"schemas":["urn:ietf:params:scim:api:messages:2.0:Error"],"detail":"...","status":"409"}` with a `scimType` where SCIM names one (`uniqueness`, `invalidValue`, `invalidFilter`, `invalidPath`, `invalidSyntax`). `status` is text, as in SCIM. The other APIs of the web app answer in Databricks's `error_code` and `message` shape; SCIM errors keep their own. A request that never reaches the API (no credential, a token without the scope) is answered by the sign-in layer in the general shape.
* **Groups.** A group may be a member of a group (`members` holds users, service principals and groups; a member's `$ref` says which); `groups` on a group lists its parents. A group cannot be nested in itself or in one of its members.
* **Audit.** The same events as the Settings pages: `user.create`, `user.update`, `user.delete`, `service_principal.*`, `group.create`, `group.update`, `group.members`, `group.delete`, and `permission.denied` for refusals. The actor is the person or the owner of the token.
* **Entitlements.** `entitlements` on Users, ServicePrincipals and Groups are readable and writable; see the Entitlements section.

## What differs from Databricks

| Topic | Databricks | Here |
| --- | --- | --- |
| Entitlements | `workspace-access`, `databricks-sql-access`, `allow-cluster-create`, `allow-instance-pool-create` (and `workspace-consume`) are written on users, groups and service principals | Writable on all three, see Entitlements below. Each is a named set of existing permissions. `workspace-consume` is `400`. New people get no default entitlements |
| `admins` group | A reserved group; members are workspace administrators | A group named `admins` is an ordinary group with no meaning. Administrators hold the Admin role (or any role with `admin.manage`) |
| `roles` | Cloud instance profiles | Not supported (`400` when set with content) |
| `userName`, `emails` | Cannot be changed through the workspace API | The same. `externalId` is kept on groups only (Databricks reserves it on users) |
| `groups` on a user | Accepted on create | A user's groups change through the Groups resource. Sending the current list is accepted, a different list is `400` |
| `name` | `givenName` and `familyName` | Only a display name is stored; `name` is accepted on write and not returned |
| Service principal `applicationId` | Chosen by the platform | A stable UUID derived from the id; it cannot be chosen |
| Resource ids | Numbers as text | Opaque hexadecimal text |
| Listing | No restriction is stated in the reference | `identity.read` or more (the Editor, Analyst and Viewer roles cannot) |
| Account SCIM (`/api/2.1/accounts/{id}/scim/v2`) | Provisioning at account level, which Databricks recommends | Offered, see [Account level](#account-level). This section describes the workspace level API (a legacy configuration at Databricks). People, groups and roles are shared by every workspace of the installation |
| Delete | Removes the user from the account and its workspaces | Removes the person, their role assignments, group memberships and ownerships, tokens, sessions and sign-in methods. Notebooks and other items they created stay in the workspace |
| Deactivate | Cannot authenticate or use the API; permissions and objects stay | The same: no sign-in, tokens stop working, roles and items stay, reactivating restores access |
| Approval | Not applicable | Adding a member to a group that holds an administrative role follows `require_admin_approval`: the add answers `409` ("sent for approval"), is queued, and a second administrator approves it. Asking again returns the same request |

## Entitlements

An entitlement is a named set of permissions, so access has one source: the permissions people hold. Giving one assigns a hidden system role at workspace scope (account scope when the server runs without a named workspace); taking it away removes only that assignment. What a person can do is always the union of their roles and their entitlements.

| Entitlement | Permissions it grants |
| --- | --- |
| `workspace-access` | `catalog.read` |
| `databricks-sql-access` | `sql.execute`, `warehouses.use` |
| `allow-cluster-create` | `warehouses.manage` (Databricks needs it to create a SQL warehouse) |
| `allow-instance-pool-create` | `engines.manage` (Lakehouse has no instance pools: a serverless pool is the cluster, so this covers serverless pools, clusters and engines) |

* **Reading.** `entitlements` lists every one whose whole set of permissions the person, service principal or group holds, from a role, a group (nested ones too), being the owner, or a grant. Administrators and the owner show all four. The Settings pages show where each comes from; `GET /api/rbac/effective/principal/{id}` and `GET /api/rbac/explain` do too.
* **PATCH.** `add`, `replace` and `remove` on `entitlements` (`value` as `[{"value":"x"}]`, or `entitlements[value eq "x"]` to remove one; `remove` with no name takes away every grant made on the holder). Several operations in one request build on each other and are one change. Without a `path` an object `{"entitlements": [...]}` works too.
* **POST and PUT.** A non-empty `entitlements` grants (POST) or replaces the grants (PUT: the list is complete, so one omitted that only a grant gave is taken away). An empty or missing list changes nothing, because identity providers send an empty list on every sync.
* **One a role or group gives cannot be removed on the person.** The answer is `400` and names the role or group (Databricks shows such a toggle greyed out); change the role or the group instead. Granting one that is already held is accepted and stores nothing. A grant that a role also covers can be removed: the grant goes and the person still holds the entitlement through the role.
* **Who may.** `identity.manage` or `admin.manage`, and never more than the caller holds: an identity manager who holds no SQL permission cannot give or take away `databricks-sql-access` (`403`, audited as `permission.denied`, nothing changes). A token needs `admin.manage` to write; when the server has no named workspace the grants are stored at account scope and no token can change them.
* **Audit.** One `user.update`, `service_principal.update` or `group.update` row with `entitlements` from and to; a repeat leaves no row. A holder created with entitlements records them in `*.create`.
* **Unknown names and `workspace-consume`** are `400`.

## What cannot be done through SCIM

The guards of the Settings pages hold here too, so a provisioning client cannot be used to get around them:

* The owner is never deleted, deactivated or renamed by anyone else, and nobody deletes or deactivates themselves.
* A person who administers a workspace is changed only by someone who manages identity there, and an account admin only by the owner.
* Nobody hands out a permission they do not hold. A group owner who holds less than the group gives cannot add anyone, themselves included, and adding yourself to a group that gives more than you hold is audited as `rbac.self_elevation`.
* Group owners change the members of their own group and nothing else; renaming, deleting, creating groups and listing all groups need identity management.
* Members that come from single sign-on claims are managed there and cannot be removed here.
* Roles are never granted through SCIM, with one exception at account level: the `account_admin` role of a user (see Account level below). Use assignments (Settings > Identity and access > Assignments, or `/api/rbac/assignments`).

## Account level

The account level API is what Databricks recommends for provisioning, and it is served here too. Identity is shared by every workspace of the installation, so a user, group or service principal made through it exists in all of them, and nothing in it assigns anyone to a workspace (that is the account console, Workspaces > Members, or `PUT /api/account/users/{id}/workspaces`). It is the account console's user, service principal and group pages over SCIM: every change goes through the console's functions, so the console's guard rails apply and the same entries are written to the account audit log (Account > Audit): `user.create`, `user.update`, `user.delete`, `service_principal.*`, `group.create`, `group.update`, `group.delete`, `account_admin.grant`, `account_admin.revoke`, and `permission.denied` for refusals. The code behind both levels is shared (`backend/app/scim_core.py`), so parsing, filters, paging, PATCH and errors behave the same.

Base paths, with the account id from `GET /api/account/settings` (`account_id`, a UUID made once for this installation). Any other id answers `404`.

| Path | Notes |
| --- | --- |
| `/api/2.1/accounts/{account_id}/scim/v2/Users`, `/ServicePrincipals`, `/Groups` and their `/{id}` | The recommended version. At most 100 resources a page (the default too) |
| `/api/2.0/accounts/{account_id}/scim/v2/...` | The twin that the Databricks SDKs and Terraform call. Same resources and behaviour, up to 10000 a page (the default too) |

There is no `/Me` at account level (the Databricks reference has none). The Databricks references are the [Account SCIM v2.1 document](https://docs.databricks.com/_extras/documents/account-scim-2_1.pdf) and the [Account Users API](https://docs.databricks.com/api/scim/v1/get-account-user).

### Who may call the account API

Only an account admin: the owner, anyone holding the Account Admin role, or a service principal holding it (give it under Assignments at account scope). Editor, Analyst, Viewer, an identity manager and a workspace administrator who is not an account admin get a `403` in the SCIM error shape, audited as `permission.denied` in the account log. A wrong account id is a `404` for an account admin and a `403` for everyone else.

An API token works when its owner is an account admin. An **all-permissions** token acts as its owner. A **scope-limited** token reaches this API with the same scopes as the workspace API (`admin.read` to read, `admin.manage` to change; the token policy switch for administrator scopes applies). That is the one place the account side accepts a scoped token, and it stays narrow: the token's limits cap every check behind a write, so a scoped token can create and change people, service principals and groups and their members, but it can never grant or take away the `account_admin` role, delete or deactivate the owner or another account admin, or use the rest of the account console (that is `403 token_scope`). A scoped token of someone who is not an account admin gets `403`. A Read-only token, or one with other scopes, gets `403 token_scope`.

For provisioning, the least power comes from a dedicated service principal that holds only the Account Admin role, with an all-permissions token (Settings > Tokens for that service principal, or `POST /api/account/service-principals/{id}/tokens`, which needs a signed-in session). Such a token carries what the service principal holds: the account console and this API, no workspace data. Databricks restricts its SCIM token to the account SCIM API alone; a token here cannot be limited that precisely, so keep it secret and rotate it like any token.

### What differs from the workspace API

| Topic | Account level |
| --- | --- |
| `roles` | The account role. `[{"value":"account_admin"}]` on a user makes the user an account admin: with `POST`, `PUT` (the list is then complete, an empty list takes the role away, leaving `roles` out changes nothing) and `PATCH` (`add`, `replace`, `remove`, also as `roles[value eq "account_admin"]`). Any other role name is `400`. A user who is made an admin must be active. When `require_admin_approval` is on, a grant by someone other than the owner waits for a second administrator and answers `409`; a user created in the same request is taken back, so a retry does not meet "already exists" |
| Service principals | A service principal that holds the Account Admin role shows `roles` with `account_admin`. It cannot be given or lose it through SCIM (`400`): give the role under Assignments. Only users carry the admin flag of the console |
| `entitlements` | Not present: they are a workspace attribute. Writing a non-empty list is `400` |
| Group `roles` | Not written: groups hold roles through assignments. A non-empty list is `400`, an empty one is ignored |
| `externalId` | Kept on groups only. On users it is accepted and not stored |
| Filters | The workspace filters (`eq`, `ne`, `co`, `sw`, `ew`, `and`, `or`) at both versions. Databricks documents only exact filters for 2.1 (`userName`, `displayName`, `externalId`, `applicationId`); those work |
| Paging | 2.1: at most 100 (default 100). 2.0: up to 10000 (default 10000) |
| Errors | The SCIM error body of the workspace API (`schemas`, `scimType`, `detail`, `status`). Databricks' 2.1 document shows `{"error_code","message"}`; clients that read the HTTP status work with either |
| `name` | Folded into `displayName`, not returned, as in the workspace API. `meta` is not returned |
| Delete | Removes the person, their workspace assignments, role assignments, group memberships, tokens, sessions and sign-in methods, everywhere |
| Deactivate | The person cannot sign in and tokens stop working in every workspace; nothing is deleted |
| Owner and account admins | The owner cannot be deleted, deactivated, or lose the account admin role, by anyone. Nobody deletes or deactivates themselves or takes the role from themselves. Only the owner deletes or deactivates another account admin (`403` for other account admins); any account admin may give or take the role of someone who is not the owner, as in the console |
| Groups | Members are users, service principals and groups (nesting, cycles are `400`); adding to a group that holds an administrative role follows `require_admin_approval` (`409`, the request is sent) |

```bash
BASE=https://lakehouse.example.com
H='Authorization: Bearer '$TOKEN
A=$BASE/api/2.1/accounts/$ACCOUNT_ID/scim/v2   # the account id: GET $BASE/api/account/settings

curl -s -X POST $A/Users -H "$H" -H 'Content-Type: application/scim+json' \
  -d '{"schemas":["urn:ietf:params:scim:schemas:core:2.0:User"],"userName":"ada@example.com","displayName":"Ada Lovelace"}'
curl -s -G $A/Users -H "$H" --data-urlencode 'filter=userName eq "ada@example.com"'
curl -s -X PATCH $A/Users/$ID -H "$H" -H 'Content-Type: application/scim+json' \
  -d '{"schemas":["urn:ietf:params:scim:api:messages:2.0:PatchOp"],"Operations":[{"op":"add","path":"roles","value":[{"value":"account_admin"}]}]}'
```

Checked by `backend/scripts/check_scim_account.py`: both versions through the control plane in process and through a real launcher with API tokens.

## Identity providers

Databricks documents Okta, Microsoft Entra ID and OneLogin connectors for its account-level SCIM API: see [Sync users and groups from your identity provider using SCIM](https://docs.databricks.com/gcp/en/admin/users-groups/scim/). Point a SCIM 2.0 connector at the account level API (`https://<API host>/api/2.1/accounts/<account id>/scim/v2`, bearer token as above), or, for a single legacy workspace connector, at the workspace API (`https://<API host>/api/2.0/preview/scim/v2`). Map `userName`, `displayName` and `active` for users and `displayName` and `members` for groups. The request shapes IdPs send (`"active": "False"` as text, `Operations` with a capitalised `op`, `members[value eq "id"]` paths, `name.givenName`, an empty `groups` list on create) are accepted; the provisioning flow has been exercised with those shapes locally. It has not been run against a live Okta, Entra ID or OneLogin tenant. If you also use single sign-on group claims, see [SSO setup](/help/sso-setup): memberships that a claim manages cannot be changed here.

How each connector takes the URL and the token (the connector pages of Databricks, [Okta](https://docs.databricks.com/gcp/en/admin/users-groups/scim/okta), [Microsoft Entra ID](https://docs.databricks.com/gcp/en/admin/users-groups/scim/aad) and [OneLogin](https://docs.databricks.com/gcp/en/admin/users-groups/scim/onelogin)):

| IdP | Where the base URL goes | Where the token goes |
| --- | --- | --- |
| Okta (Databricks app, Lifecycle Management) | Provisioning > **Provisioning Base URL** | Provisioning > **Provisioning API Token**, then **Test API Credentials** |
| Microsoft Entra ID (Azure Databricks SCIM Provisioning Connector) | Provisioning > **SCIM API endpoint URL**, Provisioning Mode Automatic | **Secret Token**, then **Test Connection** |
| OneLogin (SCIM Provisioner with SAML, SCIM v2 Core) | Configuration > **Databricks subdomain** (the field takes the whole URL) | **SCIM Bearer Token**, then API Connection > Enable |

The account SCIM base URL is `https://<API host>/api/2.1/accounts/<account id>/scim/v2`. The account id is shown as `account_id` by `GET /api/account/settings`. Entra ID needs `userName` and `emails.value` to be the same address, as Databricks notes. Groups made in the IdP are matched by `displayName` or created; OneLogin only imports the groups that already exist here.
