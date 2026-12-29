# Access requests

People who do not have an account can ask for one through a public request form. An account admin reviews each request and either approves it, which sends a real invitation, or declines it. Nothing is created automatically. **Open self-signup stays off**: the form only collects requests, and nobody gets in until an administrator decides.

The form is on the public Forewarden site (`/forewarden#request-access`) and is linked from the sign-in page. It is **closed until an account admin turns it on** under Account console, Settings, Access requests.

## What the form collects and what is kept

| Field | Notes |
| --- | --- |
| Name | Required, up to 100 characters. |
| Work email | Required. Checked and lower-cased like every sign-in address. |
| Company | Required, up to 120 characters. |
| Role | Optional, up to 80 characters. |
| Team size | Optional: `1-10`, `11-50`, `51-200`, `201-1000` or `1000+`. |
| What they want to do | Optional, up to 1000 characters. At most two links. |
| Consent | Required: the person agrees to be contacted about the request. |

Angle brackets are refused in every text field, and links are refused in name, company and role. Control characters and invisible direction marks are removed.

Only these fields are stored, together with the time, the decision and a short history of what happened. No IP address, browser details or form token are stored with a request. The email is kept as plain text in the account's control directory (file mode 600), because administrators search and invite by it. The public side never emails the person who submitted the form.

Rows are deleted automatically after the **retention period** (see below), and an administrator can delete a declined request at any time. Per-day counters of what the form did (created, duplicate, existing user, blocked, honeypot) hold numbers only, never addresses, and are kept for 90 days.

## Settings

Account console, **Settings**, section *Access requests*. They are account-wide and changed by account admins only, and every change is audited.

| Setting | Default | Effect |
| --- | --- | --- |
| Accept access requests (`access_requests_enabled`) | Off | When off, the public form says that requests are closed and the API answers 403 `closed`. |
| Default role (`access_requests_default_role`) | The built-in Viewer role | The role an approved person gets in the invitation. It must exist and cannot be the Owner role, a role with administrative permissions or a role with account permissions. |
| Allowed email domains (`access_requests_allowed_domains`) | Empty | Up to 50 lowercase domains. A domain also covers its subdomains. Empty means any domain that is not blocked. When set, a request from another domain is dropped quietly (see the public response). |
| Daily limit (`access_requests_daily_cap`) | 100 | New requests accepted per UTC day, 1 to 10000. After that the form answers 429 until the next UTC day. |
| Keep requests for (`access_requests_retention_days`) | 180 | 7 to 3650 days. Declined, invited and approved requests are deleted this long after the decision, and pending ones this long after they were made. |

**Retention** runs from a scheduler in the control plane, one minute after it starts and then every 6 hours, so a changed setting applies the same day. A run that deletes something writes one `access_request.purged` audit row with the count and the retention in days. It never lists the people.

A built-in list of throwaway mailbox services and placeholder domains (for example `mailinator.com`, `example.com`) is always refused, in addition to your allow-list.

**Public site switch.** The server variable `LAKEHOUSE_PUBLIC_SITE=off` (any case; any other value, or unset, means on) removes the public request form: `GET /api/access-requests/form` and `POST /api/access-requests` answer 404 like an unknown route, and the sign-in page no longer shows "Request access". The admin page and its API stay, so requests already received can still be reviewed. The same variable turns off the public landing page (see the web server notes in the deployment guide). Restart the servers after changing it.

## The admin page

**Account console, Access requests** (needs `access_requests.read` to look and `access_requests.manage` to decide).

* **Filters and counts** for pending, approved, declined and invited requests, and a **search** over name, email and company (case-insensitive). Newest first.
* **Bulk approve and decline** on up to 100 selected open requests. One failure never stops the others, and each row reports its own result.
* **Detail and history.** A request shows who decided, when and with what message, the invitation and its live status (pending, accepted, expired or revoked), and a history of what happened: created, approved, invited, declined, email sent, email failed and approval failed, each with time and actor.
* **Delete** is offered only for declined requests.
* **Audit.** Every change writes an audit row in the account audit log: `access_request.created` (actor `public form`), `approved`, `invited`, `declined`, `deleted` and `purged`. The email in the audit is masked. Approving also writes `invite.create` in the identity audit, marked as coming from an access request.

### Notification

Each new request raises *Access request received* for **everyone who holds `access_requests.read` at account scope** (the owner, Account Admins and custom roles that carry it). The control plane has no notification center of its own, so the notice is written into the center of **every workspace that has one**, and each person sees it wherever they work. It follows the channels each person chose for that event in that workspace: in-app by default, and email when they turned email on, have an address and a mail server is set up (one email per address). The notice carries the name and company and a link to the page, never the email address.

## Approve and decline

**Approve** creates a real invitation, through the same code as Users, Invite users, with these rules:

* The role is the **default role** from Settings, with **no group and no workspace**. Add workspace access afterwards from the person's page. The invitation lasts as many days as set under Settings, Sign-in methods.
* It is checked against you as the acting admin with the same hand-out rules as any invitation, so you cannot invite someone into a role you may not hand out (403), and a role that would need a second administrator's approval is refused (409). You are the creator of the invitation, so the check runs again when the person accepts.
* Approval is refused (409) when the default role no longer exists or has become administrative, or when the address already has an account.
* The invitation is mailed when an account mail server exists. When the email cannot be sent, the page shows a **copyable link** so you can pass it on yourself. The link is shown once and never stored. Your optional message (up to 500 characters) is saved with the decision and as the invitation's note.
* The request becomes **invited**. The status **approved** is only a claim: it is held while the invitation is made, and a request stays `approved` only when the server stopped between those two steps. Approving it again finishes the job and never creates a second invitation (an older pending invitation to the same address is revoked).
* Approving is safe to repeat: approving an already invited request returns the existing invitation and creates nothing, so a double click or two admins at once never invite the same email twice.
* A **declined** request can still be approved, for example when you change your mind.

**Decline** closes the request. An optional message (up to 500 characters) is emailed to the person only when you write one and a mail server exists. Declining twice changes nothing. A request that is already invited cannot be declined (409): revoke the invitation under Invitations instead. A declined request can be deleted, and the person can ask again after the 24-hour duplicate window.

## The public response and abuse protections

The form is open to the internet, so it is built not to leak anything and not to be a useful target.

* **One answer.** A valid submission always gets the same `202` body and headers, whether it was a new request, the same email within 24 hours (or while its request is still open), an email that already belongs to a user, a blocked or disposable domain, a domain outside your allow-list, or a honeypot hit. Every case does the same lookups and writes one counter, and the answer is held for at least a quarter of a second plus a little random delay, so timing does not tell them apart. Nobody can learn from the form whether an address has an account.
* **Rate limits** with `429` and a `Retry-After` header: 10 submissions per 10 minutes per IP address, 3 per hour per email address, and the **daily limit** across all visitors. One form token can be used 6 times in its life.
* **Honeypot.** A hidden `website` field must stay empty. Bots that fill it get the normal success answer and nothing is stored.
* **Signed minimum-fill token.** The page first fetches a signed token that carries its issue time. A submission is refused (400 `token`) when the token is missing, has a bad signature, is older than 2 hours, is used up, or is **younger than `min_seconds`** (3 seconds), which is faster than a person can fill the form. The page then fetches a new token and the visitor tries again.
* **Body cap.** Bodies larger than 8 KB get 413 (`too_large`).
* **Origin check.** A browser request from another site is refused with 403 `origin`. Requests without an Origin header (curl, scripts) are allowed, which is why the other protections exist.
* **No caching.** Every response carries `Cache-Control: no-store`.
* **Text is data.** What visitors type reaches administrators as plain text only.

## Permissions and API tokens

| Permission | Allows |
| --- | --- |
| `access_requests.read` | List and open requests, and get the new-request notice. |
| `access_requests.manage` | Approve, decline, bulk actions and delete. |

Both are held by the built-in **Account Admin** role and by the owner, and a custom role can carry them at account scope. They are evaluated at **account scope**: a workspace assignment cannot give them.

An API token needs the **token scope** of the same name: `access_requests.read` for reads and `access_requests.manage` for the rest (it includes read). Both are **restricted** scopes. They can be put on a token only by an owner who is an administrator and who holds the permission, only when the token policy allows administrator scopes, and only when you tick them. `admin.manage` does not imply them, and no preset (`readonly`, `analyst`, `developer`, `automation`) includes them, so a token made from a preset gets 403 on these routes. The rest of the account console stays closed to scoped tokens. See the [security guide](/help/security-guide#api-token-scopes).

## SDK and command line

```bash
lakehouse access-requests list --status pending       # also --q ada --limit 100 --json
lakehouse access-requests approve a1b2c3d4e5f6 --message "Welcome"
lakehouse access-requests decline a1b2c3d4e5f6 --message "We cannot onboard you yet"
```

`list` prints id, status, name, email, company and time, and `--json` prints the whole answer. `approve` says whether the invitation was emailed; when it was not, it prints the invitation link on its own line. Exit codes are the usual ones (see [SDK and command line](/help/sdk-cli#exit-codes)).

```python
from lakehouse_sdk import Client

with Client.from_config() as lh:
    page = lh.access_requests.list(status="pending", q="acme", limit=50)
    for r in page["items"]:
        print(r["id"], r["email"], r["company"])
    done = lh.access_requests.approve(page["items"][0]["id"])
    print(done["emailed"], done["link"])        # the link is set only when the email could not be sent
    lh.access_requests.decline("a1b2c3d4e5f6", message="Not right now")
    print(lh.access_requests.get("a1b2c3d4e5f6")["history"])
```

A request has `id`, `name`, `email`, `company`, `role`, `team_size`, `intent`, `status`, `created_at`, `updated_at` (epoch seconds), `decided_by` (`{id, name}` or null), `decided_at`, `decision_message`, `invite_id` and `invite_status`. Single requests also carry `history`. Bulk actions are available over the API and in the web app.

## API reference

Public routes need no sign-in. Admin routes need `access_requests.read` (GET) or `access_requests.manage` (the rest).

| Route | Purpose |
| --- | --- |
| `GET /api/access-requests/form` | `{open, token, min_seconds, message}`. The token is `null` when closed. |
| `POST /api/access-requests` | Submit a request. 202 uniform success; 400 `invalid` (with per-field `fields`) or `token`; 403 `closed` or `origin`; 413 `too_large`; 429 `rate_limited` with `Retry-After`. |
| `GET /api/account/access-requests?status=&q=&limit=50&offset=0` | `{items, total, counts}`. Limit 1 to 200. An unknown status is 400. |
| `GET /api/account/access-requests/{id}` | One request with its history. 404 when unknown. |
| `POST /api/account/access-requests/{id}/approve` | Body `{message}`. Returns `{request, invite, link, emailed, email_error}`. 403, 404 or 409 when refused. |
| `POST /api/account/access-requests/{id}/decline` | Body `{message}`. Returns `{request, emailed}`. 409 when invited. |
| `POST /api/account/access-requests/bulk` | Body `{action, ids, message}`, 1 to 100 ids. Returns `{results}` with `{id, ok, status, link, emailed, error}` per id. |
| `DELETE /api/account/access-requests/{id}` | Declined requests only (409 otherwise). Deleting a missing id is 200. |

## Troubleshooting

| What happened | Check |
| --- | --- |
| The form says requests are closed | Account console, Settings, Access requests: turn on *Accept access requests*. |
| A person says they sent a request but it is not listed | The form gives the same answer for duplicates, existing users, blocked or disposable domains and domains outside the allow-list. Check the allowed domains, and look for an existing user or an earlier request from the same address. |
| Visitors get "Too many requests" | The per-IP, per-email or daily limit was reached. The daily limit resets at 00:00 UTC; raise it in Settings if it is too low. |
| The form keeps asking to try again | The token expired, was used up or the page was submitted in under 3 seconds. Reload the form and submit again. |
| Approve says the email failed | Settings, Email: send a test message. Copy the link shown on the page and send it yourself. |
| Approve is refused | The default role may have been deleted or made administrative (pick another in Settings), the address may already have an account, or you may not hand that role out. |
| Decline returns 409 | The request is already invited. Revoke the invitation under Invitations. |
| Nobody sees the new-request notice | Only people who hold `access_requests.read` get it, on the channels they chose for *Access request received* in each workspace. |
| An API token gets 403 | It needs the `access_requests.read` or `access_requests.manage` scope, ticked by hand, and its owner must be an account admin. |
