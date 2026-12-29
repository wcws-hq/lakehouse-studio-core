# AI data protection

Encryption at rest for AI content (Vyx chats and conversations, Playground, agent runs, traces, AI query history, sealed guard decisions). The user guide is `docs/ai-governance.md` (Part 1); the threat model and residual risks are in `backend/SECURITY.md`. Stores call the public API in `__init__.py` and import nothing else from here, except to register targets and legal readers.

| Module | Role |
| --- | --- |
| `__init__.py` | Public API: `seal`, `open`, `is_sealed`, `token_version`, `current_version`, `user_subject`, `WORKSPACE_SUBJECT`, `blind_tokens`, `blind_query_terms`, `sealing_enabled`, `seal_query_history`, the errors, `Target` and `register_target`. Imports no store; settings are read lazily with a one second cache. |
| `envelope.py` | The token `ai1.<version>.<base64url(nonce + ciphertext + tag)>`. AES-256-GCM, key from HKDF(data key, subject salt, subject), authenticated data `<subject>\|<label>`. |
| `keyring.py` | One SQLite keyring per environment in `<control dir>/aiprotect/`: wrapped data keys (state active or retired), the wrapped search key, per-subject salts and erase tombstones, and the job table. Also clone and delete of a keyring for environment clone and delete. |
| `authz.py` | Who may open a sealed value: the owner, `system(reason)` blocks, a break-glass grant, and `allow_workspace(permission)` for workspace content. `admin.manage` and `audit.read` are deliberately absent. |
| `blind.py` | The blind index: HMAC tokens of whole words for searching sealed text. |
| `rotation.py` | Data key rotation, master key rotation and re-wrap, provider switch, crypto-erase of a subject, recovery bundle export and import. |
| `migrate.py` | The target registry, the migration and re-seal job runner (batched, throttled, resumable), the startup auto-migration and the verifier. |
| `legal.py` | Break-glass legal access: grants, rate limits, reads through registered readers, revoke, access log, owner notification. |
| `provider.py`, `provider_config.py` | The `KeyProvider` interface and the install-wide provider configuration (`provider.json`, secrets in `Vault('aiprotect')`). Provider modules load lazily by kind. |
| `providers_local.py` | The default provider: `master.json` in the control directory, mode 600. |
| `providers_aws.py`, `providers_azure.py`, `providers_gcp.py`, `providers_vault.py`, `providers_common.py` | External key services over their REST APIs through `netsafe.PinnedTransport`. Verified against local stand-ins only (see `scripts/check_ai_kms.py`). |
| `errors.py` | `Locked` (403), `Erased` (410), `Corrupt` (500), `KeyringError` (409 and others), mapped to JSON by `app.main`. |

Invariants:

* `seal` needs no authorization and never raises for empty input. `open` always asks `authz`. Plaintext that is not a token is legacy content and passes through, which is what the migration reads.
* Keys never sit in an environment's data directory, so a backup or clone of the state directory has none. The keyring of a clone is copied and re-wrapped after the data copy; deleting an environment deletes its keyring.
* Every write path is idempotent: rotation repeats within 30 seconds or with the same `Idempotency-Key` return the earlier result, migration and re-seal skip rows already on the current key version, erase and import report `already`.
* A data key version is retired only when no registered target reports rows on it, and a retired key still decrypts.
* Content is never logged. Audit rows carry ids, reasons and counts only. System reads (`authz.system`) write one `ai.system_access` row per outermost block, so wrap a whole job, not each batch.
* A store registers a `Target` (count, `reseal_batch`, `plaintext_scan`, optionally `version_counts`) at import and a legal reader for each kind of content. Without a target the migration, the verifier and key retirement cannot see the store.
* Nothing here uses a new environment variable. The control directory comes from `LAKEHOUSE_CONTROL_DIR`, and key service hosts on loopback must be listed in `LAKEHOUSE_FETCH_ALLOW_HOSTS`.
* Checks: `scripts/check_ai_encryption.py` (sections per area) and `scripts/check_ai_kms.py`.
