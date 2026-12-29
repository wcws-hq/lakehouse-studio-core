# Setup companion API contract

This is the contract between the backend (`backend/app/onboarding/`, `backend/app/routers/onboarding.py`) and the web app (`/get-started`, `/get-started/[step]`, the coachmark overlay and the dock). The backend owns it and keeps it in step with the code. Everything is JSON. Every route needs a browser session (API tokens never reach it, see "Access" below). Errors are `{"detail": "<sentence>", "code": "<short id>"}` with the usual statuses: 401 not signed in, 403 not allowed (`forbidden`), 404 unknown step or object (`not_found`), 409 a step that is blocked (`blocked`, with `blocked_by`) or a clash, 422 invalid input, 428 a protected environment wants its name typed for a delete (`confirmation_required`), 403 `environment_read_only` when the environment is read-only and the call changes workspace data.

The words "workspace" and "environment" mean the same here: one setup state belongs to one environment.

## Concepts

* **Phase**: one of 14 groups, `welcome` (0) to `golive` (13). The list and order come from the server (`phases` in the state), never hard-coded in the client.
* **Step**: one thing the workspace needs. Defined once on the server (id, phase, title, why, how, permissions, dependencies, applicability, check, actions). The client renders steps generically; a new step needs no client change. Step ids look like `security.mfa`.
* **State** of a step, computed live by the server on every read (a short cache of about 5 seconds, bypassed by `GET /steps/{id}` and by every action):
  `not_started`, `in_progress` (some checks pass, or someone started it), `done` (every check passes right now), `needs_input` (cannot progress without something from outside: a cloud credential, a provider key, a mail server, an identity provider, a key service), `skipped` (a person skipped it, with an optional reason, resumable), `not_applicable` (the workspace goals or compliance profile make it irrelevant; the client may offer an opt-in to show it), `blocked` (a step it depends on is not done).
  `done` is never stored: if the real state is undone, the step goes back.
* **Mode**: `admin` for a caller who holds `onboarding.manage` (Owner and Admin by default): the whole companion. `role` for everyone else: a short product tour of what their role can do, plus the steps they are allowed to complete (steps they cannot do are not in `steps`; `hidden_steps` counts them; they can still `ask-admin`).

## Access

* Permission `onboarding.manage` (area `ops`, risk `medium`): save the workspace profile, apply and undo presets, load and remove sample content, change the companion settings, reset another person's tour. Owner and Admin hold it; Security Admin holds it too.
* Everybody signed in may read their own view of the state, keep their own tour state and run the steps whose underlying feature they have the permission for. Every action re-checks that permission (`Step.actions[].permissions`, resolved by `rbac.has_any`) at run time. The registry is never trusted alone, and a preset item is applied only when the caller also holds that item's own permission.
* API tokens: `/api/onboarding/**` is `NEVER` in `scopes.RULES`: a scoped token gets 403 `token_scope`. It is for browser sessions.
* Read-only environments: reading, `PUT /tour`, `POST /ask-admin` and `POST /selftest` work. Everything else that is not a read (actions of every kind, presets, sample content, step skip and resume, profile, settings) is refused by the environment guard with 403 `environment_read_only`, whatever the person's role. The self-test skips its job probe there.

## Routes

### `GET /api/onboarding/state`

```json
{
  "mode": "admin",
  "can_manage": true,
  "read_only": false,
  "disclaimer": "Presets are starting points, not legal advice. ...",
  "person": {"id": "...", "display_name": "...", "job_title": "", "theme": null, "roles": ["Owner"]},
  "profile": {"industry": "healthcare", "company_size": "51-200", "team_size": "6-20", "goals": ["bi", "governance"],
              "sensitivity": "regulated", "compliance": ["hipaa"], "region": "us", "deployment": "cloud_vm",
              "organization": "", "updated_at": "2026-10-16T10:00:00+00:00", "updated_by": "owner@example.com"},
  "profile_complete": true,
  "options": {"industries": [{"id": "finance", "label": "Finance and banking"}], "company_sizes": [...], "team_sizes": [...],
              "goals": [{"id": "bi", "label": "BI dashboards"}], "sensitivities": [...], "compliance": [...], "regions": [...], "deployments": [...]},
  "phases": [{"id": "welcome", "number": 0, "title": "Welcome and profile", "summary": "...", "total": 2, "done": 1, "percent": 50, "state": "in_progress"}],
  "steps": [ <step view>, ... ],
  "hidden_steps": 0,
  "next_step": "security.mfa",
  "readiness": {"score": 42, "remaining": [{"step_id": "...", "title": "...", "why": "...", "state": "not_started"}], "computed_at": "..."},
  "presets": {"undoable": false, "last_applied_at": null, "last_applied_by": null},
  "sample": {"loaded": false, "items": [{"kind": "table", "name": "sample_retail.sales.orders", "href": "/catalog?..."}]},
  "tour": {"mode": "admin", "show_welcome": true, "completed": false, "dismissed": false, "hints_dismissed": ["sql"],
           "role": "Analyst", "role_tour": {"stops": [{"id": "sql", "title": "...", "body": "...", "route": "/sql", "target": "nav:/sql"}]}},
  "settings": {"invited_tour_enabled": true}
}
```

* `steps` is role aware and ordered by phase then position. Steps whose goals do not apply are included with `state: "not_applicable"` so the client can offer an opt-in.
* `phases[].total` counts applicable steps; `percent` is `done / total`; `state` is `not_started`, `in_progress` or `done`. A phase with `total` 0 has `percent` 100.
* `tour.role_tour` is `null` in admin mode. `tour.role` is the caller's role name (their strongest role). `settings` is present only when `can_manage`.
* `person.theme` is the interface theme the person saved through the `workspace.theme` step (`oled`, `dark`, `light`, `system`) or null; the action `set_theme` returns it in `result.data.theme` so the web app can apply it.
* `tour.show_welcome` is the first sign-in trigger: true while the person never completed or dismissed the tour (the Owner always gets the full flow, invited people only when `settings.invited_tour_enabled`).
* `profile` is `null` until a first save. After that it always carries every field: answers not given yet are `null` (`organization` is `""`) and `goals` and `compliance` are empty lists, because the welcome saves one answer at a time. `profile_complete` is true when industry, size, goals, sensitivity and region are set.

### Step view

```json
{
  "id": "security.mfa", "phase": "security", "title": "Require a second factor",
  "why": "...", "how": ["...", "..."],
  "state": "in_progress", "state_detail": "1 of 2 checks pass",
  "checks": [{"id": "required", "label": "Second factor is required at sign-in", "ok": false, "detail": "Not required yet."}],
  "note": "",
  "actions": [{"id": "require_mfa", "label": "Require for everyone", "kind": "apply", "href": null, "fields": [], "confirm": "...", "description": "...",
               "allowed": true, "external": false}],
  "can_act": true,
  "permissions": ["account.admin"],
  "where": {"route": "/account/security", "target": "nav:/account"},
  "docs": [{"doc": "security-guide", "anchor": "second-factors", "label": "Security guide"}],
  "learn": [],
  "depends_on": [], "blocked_by": [],
  "optional": false, "external": false, "minutes": 2,
  "skipped_reason": null, "skipped_by": null, "skipped_at": null,
  "error": null,
  "ask_admin_sent": false
}
```

* `actions[].kind`: `apply` (one click, changes things), `form` (shows `fields` first), `test` (calls a validator, changes nothing, the answer is `ok` true or false), `link` (open `href`, an app path). `fields[]` = `{name, label, type: "text"|"multiline"|"select"|"multiselect"|"number"|"toggle"|"email-list", options: [["value","Label"]], required, default, help}`. `allowed` is false when the caller lacks the permission (show it disabled with "Ask an admin"). `confirm`, when set, is a sentence to show in a confirm dialog before sending.
* Field values are sent in `params` by field name: `text`, `multiline` and `select` as strings, `multiselect` as a list of option values, `number` as a number, `toggle` as a boolean and `email-list` as a list of strings (a single string with commas, spaces or new lines is accepted too). The server validates every value again and answers 422 naming the field.
* `checks[]` is what the server verified right now. `error` is a short sentence when the check itself failed or timed out (the step is then never done, and Retry means calling `GET /steps/{id}` again).
* `state_detail` is one short human sentence.
* No check or action text ever contains table contents, secrets or personal data: counts, booleans and short labels only.

### `GET /api/onboarding/steps/{id}`

The step view, computed fresh (no cache). 404 for an unknown id. In role mode, a step the caller cannot act on is 404 for them too.

### `POST /api/onboarding/steps/{id}/action`

Body `{"action": "<action id>", "params": {...}}`. Runs one action. Answer:

```json
{"result": {"ok": true, "changed": true, "message": "Second factor is now required.", "data": {}}, "step": <step view>, "readiness": {"score": 44, "remaining": [...]}}
```

* A repeat call answers `changed: false` and changes nothing (every action is idempotent).
* `ok: false` (HTTP 200) means a test or probe said no, for example a provider key that was rejected; the message says why in plain words.
* 403 when the caller lacks the action's permission, 404 for an unknown step or action, 409 `blocked` when a dependency is not done, 422 for invalid params (the message names the field), 403 `environment_read_only` in a read-only environment.
* A `link` action cannot be posted (422).

### `POST /api/onboarding/steps/{id}/skip` and `POST /api/onboarding/steps/{id}/resume`

Skip body `{"reason": "optional text up to 300 characters"}`. Skip marks the step skipped for the whole workspace (allowed for anyone who may complete the step or holds `onboarding.manage`); resume clears it. Both are idempotent and answer `{"step": <step view>, "readiness": {...}}`. A step that is `done` stays done (skipping it answers 409 `already_done`).

### `PUT /api/onboarding/profile`

Body (every field is optional but at least one must be sent, else 422; sending a field updates it, omitted fields are kept):

```json
{"industry": "healthcare", "company_size": "51-200", "team_size": "6-20", "goals": ["bi", "governance"], "sensitivity": "regulated",
 "compliance": ["hipaa"], "region": "us", "deployment": "cloud_vm", "organization": "Acme Health", "job_title": "Head of data"}
```

Enums (ids): `industry` = `finance`, `insurance`, `healthcare`, `retail`, `manufacturing`, `telecom`, `energy`, `public_sector`, `education`, `media`, `logistics`, `saas`, `other`. `company_size` = `1-10`, `11-50`, `51-200`, `201-1000`, `1000+`. `team_size` = `1`, `2-5`, `6-20`, `21-100`, `100+`. `goals` = `bi`, `etl`, `ml`, `docs`, `governance`, `sharing`, `apps` (any subset). `sensitivity` = `public`, `internal`, `confidential`, `regulated`. `compliance` = `gdpr`, `hipaa`, `soc2`, `pci`, `iso27001`, `ccpa`, `none` (`none` excludes the rest). `region` = `us`, `eu`, `uk`, `canada`, `apac`, `latam`, `mea`, `other`. `deployment` = `on_prem`, `cloud_vm`. `organization` is free text up to 120 characters. `job_title` is personal (stored for the caller only, any signed-in person may send it alone); every other field needs `onboarding.manage`. Answer: `{"profile": {...}, "profile_complete": true, "changed": true}` (`changed` false when nothing differs). 422 names the field and the allowed values.

### `GET /api/onboarding/presets?industry=&sensitivity=&compliance=`

Needs `onboarding.manage` (403 otherwise: in role mode there are no presets). All three selectors are optional and default to the saved profile. `compliance` is comma separated. Answer:

```json
{
  "bundle": {"id": "healthcare.regulated.hipaa", "name": "Healthcare, regulated data, HIPAA", "text": "...", "industry": "healthcare", "sensitivity": "regulated",
             "compliance": ["hipaa"], "notes": ["Audit retention of 6 years follows the HIPAA documentation retention period (guidance)."], "disclaimer": "..."},
  "items": [{"id": "ai.template", "area": "ai", "label": "AI governance template", "why": "...", "current": "Internal", "recommended": "Regulated",
             "current_text": "Internal (default)", "recommended_text": "Regulated (no external AI)", "applied": false, "can_apply": true, "reversible": true, "external": false}],
  "suggestions": {"roles": [{"name": "Auditor", "why": "..."}], "groups": [...], "glossary": [{"term": "...", "definition": "...", "domain": "..."}],
                  "domains": [...], "pii_categories": [...], "dq_rules": [...], "sample_dataset": {"id": "healthcare", "title": "..."}, "integrations": [{"id": "...", "why": "..."}]},
  "undoable": false
}
```

`items[].applied` is true when the current value already equals the recommended one. `can_apply` is false when the caller lacks `onboarding.manage` or the item's own permission. `suggestions` is guidance shown with the preview: it repeats what the items change (groups, glossary terms, domains) and adds what the platform cannot set for you (recommended roles, PII categories to scan, data quality rule ideas, a sample dataset, integrations to connect).

### `POST /api/onboarding/presets/apply`

Body `{"items": ["ai.template", "security.mfa_required"], "industry": "...", "sensitivity": "...", "compliance": [...], "idempotency_key": "<8 to 64 characters>"}`. `items` empty or missing means every item that differs and that the caller may apply. The preview fields default to the saved profile. Needs `onboarding.manage`; each item is also checked against its own permission. Answer:

```json
{"apply_id": "a1b2c3d4e5f6", "replayed": false,
 "applied": [{"id": "ai.template", "label": "...", "from": "Internal", "to": "Regulated"}],
 "unchanged": ["security.mfa_required"],
 "skipped": [{"id": "ai.kms", "reason": "You do not have permission to change this."}]}
```

* The same `idempotency_key` replays the stored answer (`replayed: true`) and changes nothing. A fresh key whose items already match answers `applied: []`.
* Every applied item is audited (`onboarding.preset.apply`, target = the item id, details from and to) and recorded with the previous value so it can be restored.
* Requiring a second factor (`security.mfa_required`) is skipped, with a reason that says why, while the caller has no authenticator app or passkey of their own: the control plane would lock their session out at once and they could not undo it. The same refusal is 409 `would_lock_out` for the `security.mfa` action.

### `POST /api/onboarding/presets/undo`

Body `{"apply_id": "optional"}` (default: the latest apply that was not undone). Restores each item to the recorded previous value, but only when the item still holds what the apply set; an item changed since is skipped with the reason. Answer `{"apply_id": "...", "undone": [{"id": "...", "label": "...", "to": <previous>}], "skipped": [{"id": "...", "reason": "Changed since it was applied."}]}`. When there is nothing to undo the answer is 200 `{"apply_id": null, "undone": [], "skipped": [], "nothing_to_undo": true}`, so a double click is safe. An unknown `apply_id` is 404, a malformed one 422. Calling it twice undoes once.

### `POST /api/onboarding/sample-content` and `DELETE /api/onboarding/sample-content`

Needs `onboarding.manage`. Body (optional): `{"dataset": "retail"|"finance"|"healthcare"|"saas"|"operations"}`, default chosen from the profile industry. Load creates a demo schema (a catalog on engines that can create catalogs) with synthetic tables, a starter query, a starter dashboard with a chart, a notebook, glossary terms and a job, all tagged `sample`, named so they cannot collide with the person's own objects (a name already taken by something not created here is skipped and reported, never overwritten). Answer `{"loaded": true, "changed": true, "created": [{"kind": "table", "name": "...", "href": "..."}], "skipped": [{"kind": "...", "name": "...", "reason": "..."}]}`. The second call answers `changed: false`. DELETE removes exactly the objects the loader recorded (and only while they are still the loaded ones) and answers `{"loaded": false, "changed": true, "removed": [...]}`; again `changed: false` the second time. Sample content is also listed in `GET /state` under `sample`.

### `POST /api/onboarding/selftest`

Runs real end to end probes, each with its own time limit, side effects limited to the setup companion's own throwaway objects (removed afterwards). Answer:

```json
{"ok": false, "passed": 5, "failed": 1, "skipped": 0, "ran_at": "...", "probes": [{"id": "sql", "label": "A SQL query runs", "ok": true, "skipped": false, "detail": "Returned in 41 ms.", "ms": 41}]}
```

Probe ids: `sql`, `catalog`, `job`, `ai_gateway`, `notification`, `backup`. A probe that cannot run here (read-only environment, nothing configured, a permission the caller lacks) is `skipped: true` with the reason in `detail`. A skipped probe is not a failure: `ok` is true when nothing failed, and the go-live step needs a run in the last 14 days with no failure. Needs no special permission beyond being signed in with the permissions each probe needs; a probe the caller may not run is skipped. The last result is kept and shown in `GET /readiness` and `GET /summary`.

### `GET /api/onboarding/readiness`

`{"score": 62, "computed_at": "...", "remaining": [{"step_id": "security.mfa", "title": "...", "why": "...", "state": "not_started", "phase": "security", "skipped_reason": null}], "by_phase": [{"id": "security", "score": 50}], "selftest": <last selftest answer or null>}`.

The score (0 to 100) is the share of applicable, non-optional steps whose check passes right now. Skipped, needs-input, blocked and not-started steps all count as not done and are listed in `remaining`.

### `GET /api/onboarding/summary`

A printable record: `{"generated_at": "...", "workspace": "...", "profile": {...}, "readiness": {...}, "phases": [{"id", "title", "steps": [{"id", "title", "state", "state_detail", "skipped_reason"}]}], "presets": {"applied": [{"apply_id", "at", "by", "items": [...], "undone": false}]}, "sample": {...}, "selftest": {...}, "next": [{"label": "...", "href": "..."}]}`. The same shape for `admin` mode; in `role` mode 403.

### `POST /api/onboarding/ask-admin`

Body `{"step": "security.mfa", "note": "optional up to 300 characters"}`. Notifies every active holder of `onboarding.manage` in the app (event `onboarding.help`, link to the step) and answers `{"notified": 2, "already": false}`. A second ask for the same step by the same person within one hour answers `already: true` and notifies nobody (idempotent). When nobody holds the permission the answer is `notified: 0, already: false`. 404 for an unknown step; the step may be one the caller cannot see.

### `PUT /api/onboarding/tour`

Body, exactly one of: `{"completed": true}`, `{"dismissed": true}`, `{"reopen": true}` (clears completed and dismissed, for the account menu), `{"hint": "<hint id>", "dismissed": true}` (a page tip dismissed for good; `dismissed: false` brings it back), `{"reset_user": "<principal id>"}` (needs `onboarding.manage`: that person's tour starts again). Answer `{"tour": <tour object as in the state>}`. Personal state: viewers may send it (it is allowed even in a read-only environment).

### `PUT /api/onboarding/settings`

Needs `onboarding.manage`. Body `{"invited_tour_enabled": true}`. Answer `{"settings": {"invited_tour_enabled": true}, "changed": false}`.

## Preset bundle keys (server data, for reference)

A bundle is the merge of an industry base, a sensitivity overlay and one overlay per compliance regime (the stricter value wins). Keys: `ai_template` (`Open`, `Internal`, `Confidential`, `Regulated`), `ai_allow_external_models`, `ai_protection` (`enabled`, `seal_query_history`), `ai_retention_days`, `audit_retention_days`, `password_min_length`, `password_require_complexity`, `password_history`, `password_breach_check`, `mfa_required`, `session_idle_hours`, `session_absolute_days`, `trusted_device_days`, `table_access_mode` (`open`, `grants`), `workspace_items_visibility` (`private`; absent in the Open bundle, which leaves the setting as it is), `token_max_lifetime_days`, `docintel` (`retention_days`, `encrypt_at_rest`, `allow_external_models`), `pii_categories`, `masking` (`categories`, `style`), `groups`, `roles`, `glossary`, `domains`, `dq_rules`, `sample_dataset`, `integrations`, `notes`. The preview shows only the keys the platform can apply as items; the rest are suggestions.

## Docs

`docs/getting-started.md` (slug `getting-started`, registered in `backend/app/helpdocs.py`) explains the companion for people.
