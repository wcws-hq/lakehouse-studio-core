# AI governance

Policy templates for AI calls and the code that enforces them. The user guide is `docs/ai-governance.md` (Part 2). Routers: `routers/ai_governance.py` (templates, assignments, effective policy), `routers/ai_governance_guard.py` (activity, test prompt, review, guard status) and `routers/ai_governance_retention.py` (retention, tool catalog), all under `/api/ai-governance`. Permissions are `ai.governance.manage` and `ai.activity.read`.

| Module | Role |
| --- | --- |
| `model.py` | `PolicyBody`, the one parser and schema of a policy (unknown fields are rejected). Every boundary (API, YAML import, promotion) goes through it. |
| `templates.py` | Template storage: the four built-ins, custom templates, immutable versions, diff, rollback, clone, archive, YAML and JSON export and import, assignments, and the promotion helpers. |
| `db.py` | The `governance.sqlite` connection helper (WAL, one transaction per call) and the triggers that make versions immutable. |
| `effective.py` | `resolve(scope)`: endpoint, agent, space, workspace, then the built-in default. Cached for 2 seconds and dropped on change. An unreadable store gives the Regulated policy (`failsafe`). |
| `scope.py` | `ai_scope(...)` and `current_scope()`: which space, agent or endpoint a call is made for, in a ContextVar. |
| `modelclass.py` | `classify(alias)` as local or external from the connection's `locality` setting or the provider kind. Unknown is external. |
| `guard.py` | The single enforcement point: `GuardedTransport` under every httpx client that talks to the model proxy, `check_route`, `preflight_text` (the dry run) and the proxy hooks for virtual-key calls. |
| `dlp.py` | Detection and redaction: native entities, Presidio on a dedicated worker, secrets, custom patterns, reversible placeholders and the streaming filters. |
| `decisions.py`, `review.py` | The decision log with its bounded write queue, the activity queries, audit rows and notifications, and the review queue with one-time exceptions. |
| `datarules.py` | `pii.*` and masked columns, row and cell caps for data that goes into a prompt. |
| `enforce.py` | SQL write gate, tool and MCP allow-lists, export controls, and the tool catalog. |
| `purge.py` | The retention purge, its schedule, legal hold and history. |
| `plain.py` | A policy and a diff in plain sentences, shared by the API and the editor. |

Invariants:

* **One choke point.** A model call reaches the proxy only through `GuardedTransport`. A new feature that talks to a model must use the gateway module or the agent runtime's client, and must set an `ai_scope` so overrides apply.
* **Fail closed.** An error in the guard refuses the call (`governance_error`), except under the `open` classification. A broken policy store means Regulated, never more open.
* **Versions are immutable.** Editing, rollback and import add versions. The database refuses updates and deletes of a version. A write returns whether it changed anything and does nothing the second time.
* **Policies only remove.** A policy never widens what a person or a space may do: `sql_writes` only tightens `allow_writes`, data rules only remove columns and rows from prompts, and non-interactive callers are refused every write.
* **No prompt text in metadata.** Decisions, review items, audit rows and notifications hold counts, reason codes and hashes. Full prompts exist only at audit level `full_sealed`, sealed for their owner.
* Refusals are HTTP 403 `{error: {message, type: "governance_blocked", code}}` with a plain message that names the policy and what to do.
* The routes of both AI prefixes must enforce their permission themselves with `require(...)`, because the coarse read-only gate skips them (`rbac.SELF_GATED_PREFIXES`), and every new route needs a rule in `auth/scopes.py`.
* Check: `scripts/check_ai_governance.py` (sections `templates`, `promotion`, `model_class`, `guard` and `enforce`; run one with `--only <name>`).
