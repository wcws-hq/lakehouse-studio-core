# AI governance and data protection

Vyx, the Playground and agents send text to language models and keep what they said. This guide covers the two things the workspace does about that. **Encryption at rest** (Part 1) seals AI content on disk so that a copied database file or backup is unreadable, and so that even administrators cannot read another person's chats without a recorded legal reason. **Governance templates** (Part 2) are versioned policy bundles that decide which models may answer, what may go into a prompt, what Vyx may do with SQL and tools, and how long AI content is kept. Both are enforced in the server, not in the browser.

It is written for workspace administrators, security and compliance staff, and anyone who has to answer the question "where does our data go when someone asks Vyx something". Read [the threat model](#what-this-does-and-does-not-protect) before you promise anything to an auditor.

## Permissions, roles and token scopes

Two permissions control everything here. Both are listed in the permission picker under the area **AI governance**.

| Permission | Risk | What it allows |
| --- | --- | --- |
| `ai.governance.manage` | critical | Create and change templates and assignments, test a prompt, decide review items, run the retention purge, manage encryption keys, run the migration and the verifier, erase a person's AI history, and (together with `audit.read`) open legal access. |
| `ai.activity.read` | high | Read the AI activity dashboard, templates, assignments and the effective policy, the status of encryption, and the retention overview and purge history. Changes nothing. |

Owner and Admin hold both. The preset **Security Admin** holds both on top of its identity and audit permissions. The preset **Auditor** holds `ai.activity.read` only: it can look at templates, activity and encryption status, and it cannot change anything or open legal access. Editor and Viewer hold neither. Read access is also granted by `ai.governance.manage`.

These routes decide access themselves. The coarse "this role is read-only" gate does not apply to `/api/ai-governance` and `/api/ai-protection`, because a Security Admin has no data write permission and still has to edit policies.

### API tokens

A token carries scopes (see [API token scopes](/help/security-guide#api-token-scopes)). For the AI routes:

* A token with `admin.read` can read everything under `/api/ai-governance` and `/api/ai-protection` that its holder's permissions allow, including activity and the effective policy.
* A token with `admin.manage` can also make changes, including `test-prompt`.
* A token with only `ai.query` or `ai.manage` gets `403 token_scope` on both prefixes.
* These routes are **session-only**: a scoped token is refused, and you must sign in with a password session. They are the legal access routes (`/api/ai-protection/legal-access/**`), key rotation (`/rotate/**`), `erase-user`, `export-recovery-bundle`, `import-recovery-bundle` and the key provider routes (`/provider/**`). A token that holds every permission, or a legacy token, still passes these routes, as it does for revealing a secret. Do not issue such tokens to automation.

The CLI key commands `lakehouse ai-governance keys rotate-data` and `rotate-master` therefore only work with a password session.

## Part 1: encryption at rest

### What is sealed

"Sealed" means encrypted with AES-256-GCM so that the stored value looks like `ai1.<version>.<random-looking text>`. Each store seals its own text columns and leaves the facts about an event in clear.

| Store | Sealed | Stays in clear |
| --- | --- | --- |
| Vyx editor chats | title, messages, chat settings, last snippet | id, owner, timestamps, counts |
| Vyx space conversations | titles; per message the question, answer, SQL, columns, rows, chart, step cards (attempts), suggestions, trusted example and feedback comment; benchmark questions, expected and generated SQL, details and previews | ids, space id, owner, ratings, status, timings |
| Playground | conversation title and config, message content and tool calls | ids, owner, model, tokens, timings (the spend log has no text columns) |
| Agents | run input, output, error and steps (arguments, results, text); agent conversations and their messages; evaluation rows, results and run criteria | ids, agent, version, source, status, timings, tokens, cost, tool name |
| MLflow traces | inputs and outputs of every span, most attributes, and a short preview of the first request and the last answer (tag `lakehouse.ai.preview`) | span names and types, times, status, token usage, model, tool kind, trace name, tags (`user`, `user_id`, `scope`, agent, run id, source, and `lakehouse.ai.content` = `sealed.<key version>` or `dropped`) |
| AI query history | the statement and error of rows from the sources Vyx and Export, only when the setting `ai_protection.seal_query_history` is on | id, time, duration, rows, status, source, statement type |
| Guard decisions | the full prompt and answer, only when a template sets audit level `full_sealed` | decision, model, template, counts, reason codes, latency, token counts, a hash of the prompt |

Content with a person is sealed for that person. Content with no person (evaluation sets, rows and results, and MLflow evaluation traces) is sealed for the workspace, and **any signed-in person can read it, auditors included**, because no narrower permission exists for it. Do not put sensitive text into evaluation sets. Benchmark results of a space are sealed for the person who ran the benchmark.

**What deliberately stays in clear.** Metadata has to be searchable and countable: who asked, when, in which space, which model, how many tokens, how long it took, whether it failed. The Ops pages, usage charts, quotas and monitoring depend on it. If a title or a question is sensitive, it is sealed. Column names and table names inside a question are part of the question and are sealed with it. They are not hidden from the model, which sees them.

**Stays in clear, on purpose or for now:** the instructions of an agent version (`agent_versions.config`), and the names and descriptions of evaluation sets and evaluation runs. Do not put sensitive text there. The verifier does not count them as plaintext, because they are not in its list of sealed columns.

Things this does not cover at all: Document Intelligence stored excerpts (handled by that feature), uploaded files, notebook and query contents, and tables in the lakehouse. Those are your data, protected by the usual access rules.

Sealing is on by default (setting `ai_protection.enabled`). Turning it off stops sealing new content. Content already sealed stays sealed and readable by its owner.

### How the keys work

In plain words:

1. The install has one **master key**. With the default provider it is a random 32-byte key in `master.json` in the control directory, mode 600. With an external key service (see [External key services](#external-key-services-kms)) it lives in that service and never touches the disk.
2. Each workspace (environment) has **data keys**, numbered by version. A data key is random, and it is stored wrapped (encrypted) by the master key. The highest active version seals new content. Older versions keep opening what they sealed.
3. Each person gets a **subkey** from the current data key and a per-person random salt, using HKDF. The sealed value is bound to the person and to the field it came from. Moving a sealed value to another person, or into another column, fails to decrypt.
4. A separate **search key** per workspace is used for the word index (below).

This is called envelope encryption. Because content is sealed by data keys and only the data keys are wrapped by the master key, rotating the master key re-wraps a handful of small keys and rewrites no content.

Keys live in `<control dir>/aiprotect/`: the keyring (one SQLite file per environment), `master.json`, `provider.json` and the vault key that protects KMS credentials. That directory is outside every environment's data directory, so neither a backup nor a clone of an environment contains key material. See [Backup and restore](#backup-and-restore-with-keys).

### Who can read sealed content

* **The owner** reads their own content, inside their own request.
* **Administrators and auditors** see metadata only. For another person's content they get the record with the content fields set to `null` and `content_locked: true`. The permissions `admin.manage` and `audit.read` do not decrypt anything. Searching for a word never returns another person's sealed rows.
* **Other people** get `404` for conversations they do not own, as before.
* **System jobs** (migration, re-sealing after rotation, the retention purge and the verifier) read content inside a named system block that writes one audit row `ai.system_access` with the reason and the number of values opened, never the content.
* **Break-glass legal access** is the only exception, described below.

In agent runs, steps, conversations and traces the locked fields come back as `null` with `content_locked: true`. Agent memory now belongs to the person who started the conversation: continuing a conversation id that is not yours answers "Conversation not found" (before, anyone could continue it). The web app shows a "content is encrypted" notice in place of the text in runs, traces, history and Vyx views. A request for content that cannot be opened returns `403` (locked) or `410` (erased). In lists, titles show as "Locked" or "Erased chat" instead of failing.

### Searching sealed history

Search over sealed text uses a **blind index**. For every distinct word of a title or message (lower-cased, at least two characters, at most 2000 words per item) the server stores the first 16 hex characters of an HMAC of the word under the workspace search key. A search turns each query word into the same token and matches rows that contain all of them.

The tradeoff, stated plainly:

* **Exact words only.** Searching `invoic` does not find `invoice`. There is no prefix, substring, fuzzy or phrase match, only "all of these words appear". Words past the 32nd in a query are ignored. A query that has no searchable word returns an empty list.
* **What it leaks.** The index is deterministic, so it reveals which rows share a word and how often a word occurs. A person who can read both the database file and the search key can test guesses ("does any chat contain `salary`?"). Without the search key the tokens look random, and the key sits in a different directory. The sealed text itself stays unreadable.
* The search key is per workspace, so the same word has different tokens in another environment.

Rows written before the blind index existed hold their words in clear and still match until the migration seals them and rebuilds their tokens.

### Break-glass legal access

Sometimes an investigation or a legal request requires reading one person's AI history. Legal access is a narrow, recorded exception.

1. The administrator needs **both** `audit.read` and `ai.governance.manage` (Admin, Owner and Security Admin have them; Auditor lacks the second) and signs in with a password session.
2. In **Settings > AI governance > Legal access** they pick the person and give a **reason of 20 to 500 characters** and a **time to live of 1 to 60 minutes** (15 by default). They cannot name themselves, and the person must exist.
3. The server checks the limits: at most **5 grants per administrator per hour** and **20 per day for the workspace**. Past that it answers `429` with a `Retry-After` header.
4. The grant is written to the audit log as `ai.legal_access.grant`, with the reason and no content. By default the person gets an **in-app message** titled "An administrator opened your AI history". It says that an administrator was given access to their AI history (Vyx chats, conversations and agent runs) for a legal review, until a time in UTC, and gives the reason. It does **not** name the administrator (the audit log does) and carries no content. That message does not follow the person's channel preferences, so they cannot switch it off. The administrator may untick the notification.
5. The grant is usable only by the administrator who got it, until it expires or is revoked. They list items by kind (Vyx chats, Vyx conversations, Playground, AI query history, agent runs, agent conversations, traces) and open one. Every read is audited as `ai.legal_access.read`, permissions are checked again on every read, and the response is sent with `Cache-Control: no-store`. A repeated request while a grant is active returns the same grant.
6. **Revoke** ends the grant at once (`ai.legal_access.revoke`). The **Access log** tab lists every grant and read.

If the audit write for a grant fails, the grant is revoked. Content is decrypted for the reply and is never stored decrypted.

Legal access is not a back door against the owner's wishes. It is visible to the person, limited in time and counted. If your organisation has works-council or privacy rules about reading employee data, those still apply.

### Key rotation

Rotation needs `ai.governance.manage`, a password session and typing the confirmation word shown on the page.

**Data key rotation.** Creates the next data key version. New content is sealed with it at once. A background **re-seal** job then rewrites older rows, in batches of 200 with a short pause between batches, one database transaction per batch, so chatting continues. The Encryption tab shows progress as a percentage, rows per second, an estimate of time left and rows per store and key version. The job is **resumable**: its position is saved after each batch, and after a restart it continues. Cancelling is safe. When no row is left on an older version, that version is marked retired. A version that still has rows, or whose stores cannot say, is not retired. Calling rotate again while an older version is still being re-sealed returns the newest version and restarts the job instead of piling up versions. A repeat with the same `Idempotency-Key`, or within 30 seconds, returns the previous rotation.

**Master key rotation.** The key provider makes a new master key version and every data key and search key of every environment is re-wrapped under it, one transaction per keyring. Content is not touched, so it is quick. An interrupted run finishes the re-wrap on the next call. Old master versions stay available to unwrap older copies of a keyring (for example a keyring from last month's backup). With **retire old** the master versions nothing uses any more are dropped (local provider).

**What retired keys are kept for.** A retired data key still decrypts, so a restored backup of the data or a straggler row still opens. Keys are deleted only with their environment. If you need a hard cut-off for an old key, that is a crypto-erase of a person or an environment, not a rotation.

### Erasing a person (GDPR)

**Erase a person's AI history** (Encryption tab, or `POST /api/ai-protection/erase-user`) destroys that person's salt in this workspace. Everything sealed for them (chats, conversations, runs, traces, guard decisions) can no longer be derived by anyone, including the service. The request needs the person's username as the confirmation, and it works even if the account has been deleted (then use the user id). It is audited as `ai.keys.erase_user`. Reads of erased content return `410` and lists show a placeholder such as "Erased chat". In the Playground the owner can still delete the rows.

What it does not do:

* The rows and their clear metadata remain, until retention deletes them.
* It does not reach copies of the keyring or **recovery bundles** made before the erase. If someone restores such a copy, the salt is back. Delete old bundles and old copies of the control directory when you erase.
* It does not erase what the person put into the model provider's systems, or into tables and notebooks. See [the threat model](#what-this-does-and-does-not-protect).

The erase applies to one workspace. A person with content in several environments has to be erased in each.

### Migrating existing content

Installations that had AI content before this feature hold plaintext. At startup, if sealing is on and some store still has plaintext rows, a **migration** job starts in the background (setting `ai_protection.auto_migrate`, on by default). It works in batches, throttled, without downtime, one job at a time, and is safe to interrupt: restart continues where it left off, and rows already sealed are skipped, so nothing is sealed twice. Each store's database files are also checkpointed and written with `secure_delete`, so the old plaintext pages are overwritten.

* **Dry run:** counts plaintext rows per store and changes nothing (`lakehouse ai-governance keys migrate --dry-run`, or the Migration panel).
* **Progress:** the Encryption tab shows rows sealed and left per store, rate and estimate.
* **Verifier:** `POST /api/ai-protection/verify` (the Verify panel, `lakehouse ai-governance keys verify`) checks every store for plaintext rows. With a marker text (4 to 200 characters) it also scans the raw bytes of every SQLite and WAL file under the data root and the MLflow store for that text, in 4 MiB chunks. Chat once with a unique phrase, then verify with that phrase. `ok` is false if the scan ran out of time (240 seconds), skipped a file over 4 GiB, or a store could not answer. It does not scan the keyring files, which live outside the data root.

Content the job cannot open, because its subject has no key in this workspace's keyring (for example traces sealed in another keyring and copied here), is erased, or whose token is damaged, is skipped with a warning and the job still finishes. Skipped rows stay uncounted as sealed, so the verifier keeps reporting them. A key provider outage still fails the job. After a full run the agents database is checkpointed and vacuumed and `mlflow.db` is vacuumed, so old plaintext does not linger in free pages. Legacy MLflow traces are rewritten in their spans, assessments, previews and evaluation tables. A cloned environment can hold a plain "interrupted" error text until the next migration.

Measured on a throwaway install with 100,322 legacy rows across all stores: the full migration took 86 seconds, a restart after a forced kill at 36,214 rows resumed the same job and finished without sealing any row twice, and `/api/health` stayed responsive during the run (over 1,300 calls: median 2 ms, 99th percentile 292 ms, worst 571 ms). A second run changed nothing.

One limit to remember: the migration cannot remove copies that already exist outside the stores, such as older backup archives, file system snapshots or earlier copies of the data directory.

### Backup and restore with keys

* **Backups contain ciphertext.** The built-in backups (Operations) and any copy of an environment's data directory hold sealed AI content. Without the keys it cannot be read.
* **Keys are in the control directory** (`<LAKEHOUSE_HOME>/control/aiprotect/` by default), not in any environment archive. Back up the control directory and the data from the same moment, and keep both under the same care. A copy of the data without the keys is unreadable, and that is the point.
* **Restoring on the same install** needs nothing extra: the keys are still there.
* **Restoring on another install** needs the keys. Either copy the control directory's `aiprotect/` along, or use a **recovery bundle**: an encrypted file holding the workspace's data keys, search key and person salts, protected by a passphrase of at least 12 characters (scrypt and AES-256-GCM). Export it from the Encryption tab (`POST /api/ai-protection/export-recovery-bundle`), store it offline apart from the backups, and import it on the new install (`import-recovery-bundle`). Import is idempotent, and is refused with `409` when the workspace already holds different keys, unless you pass `replace` and no store holds sealed rows yet. The bundle is protected by its passphrase alone, so it does not depend on the KMS. Import wraps the keys again under the new install's own key provider.
* **Environment clone and restore as new:** the keyring is copied after the data and re-wrapped for the new workspace, so the clone can read its copy. This happens even with "exclude secrets", because otherwise the copied chats would be unreadable. The clone has its own keys from then on.
* **Environment delete:** the environment's keyring is deleted **whether or not** you also delete its data. If you keep the data and delete the environment, the sealed AI content in it is permanently unreadable. That is crypto-erase of the whole environment.
* **Restored without the keys.** If you restore data on an install that has neither the control directory nor the bundle, opening sealed content answers `409` with code `key_missing`. Lists still answer `200`: unreadable chats and conversations show the title "Unreadable (key missing)", AI history rows show metadata only with `content_locked: true`, and agent run and trace previews are withheld. Opening one such item answers `409`, and the owner can still delete unreadable chats and conversations. Nothing is corrupted. Import the bundle and everything reads again.
* **Lost keys cannot be recovered.** If the control directory is lost and there is no recovery bundle, sealed content is gone. Test a restore, including opening a chat, before you rely on it. See [Deploy and operate](/help/deploy) for the backup steps.

### External key services (KMS)

By default the master key is a file on the same host as the data. That protects a copied database or backup, but not someone who copies the whole host. An **external key service** keeps the master key outside the host: the platform sends a data key to the service to wrap and unwrap, and the master key never leaves it. Choose it under **Settings > AI governance > Encryption > Key provider**. The page tests the provider with a real wrap and unwrap before it switches. The switch re-wraps every keyring in one transaction each, keeps the old provider until that finished, and a crash leaves every key readable. Changing it needs typing `change_provider`.

The providers are open source or documented REST APIs, used over plain HTTPS with no vendor SDK except boto3 and the Azure and Google credential libraries. Outbound calls use the same pinned-address check as other outbound connections (private and metadata addresses are refused, and loopback is accepted only when listed in `LAKEHOUSE_FETCH_ALLOW_HOSTS`), redirects are not followed, and the timeouts are 5 seconds to connect and 15 to read. Secrets are stored in the vault, and never returned by the API or written to error text.

| Kind | Config fields (secret fields marked) |
| --- | --- |
| `aws-kms` | `key_id` (required), `region` (required), `endpoint_url`, `access_key_id`, `secret_access_key` (secret), `session_token` (secret) |
| `azure-keyvault` | `vault_url` (required), `key_name` (required), `key_version`, `algorithm`, `tenant_id`, `client_id`, `client_secret` (secret), `authority` |
| `gcp-kms` | `key_name` (required), `service_account_json` (secret), `endpoint` |
| `vault-transit` | `addr` (required), `key_name` (required), `mount`, `token` (secret), `role_id` (secret), `secret_id` (secret), `approle_mount`, `namespace` |

How to create the key:

* **AWS KMS:** a symmetric key with usage Encrypt and decrypt. Give the platform's identity `kms:Encrypt`, `kms:Decrypt` and `kms:DescribeKey`. For rotation add `kms:RotateKeyOnDemand` (key material from KMS) or `kms:EnableKeyRotation`. Leave the key fields empty to use the default AWS credential chain. The stored reference is the key ARN and stays the same across rotation.
* **Azure Key Vault:** an RSA key (the default algorithm is `RSA-OAEP-256`; `RSA-OAEP`, `A256KW` and `A256GCM` are also accepted) with permission to wrap, unwrap, get and, for rotation, create new versions. `A256GCM` needs a Managed HSM AES key. The reference is the key version id. Rotation creates a new key version.
* **Google Cloud KMS:** a symmetric `ENCRYPT_DECRYPT` key. Paste a service account JSON, or leave it empty to use application default credentials. The reference is the key version that wrapped. Rotation makes a new primary version and waits up to 10 seconds for it to become enabled.
* **HashiCorp Vault or OpenBao Transit:** create the key with `derived=true` so Vault itself authenticates the context. Use a token, or AppRole (`role_id` and `secret_id`). The reference is `v<N>`. Rotation adds a version; old versions open only while `min_decryption_version` allows.

What was verified, and what was not. **No provider has been run against the real service.** Each was verified against a local stand-in that checks the exact requests:

| provider | verified against | not verified | exact limits |
|---|---|---|---|
| aws-kms | moto 5.2.4 in-process KMS via boto3: round trip, ARN `key_ref`, wrong or missing context rejected, tampered blob, alias, rotate, health, unknown key. Stubbed botocore errors: `DisabledException`, access denied, read timeout, secret scrubbing. | Real AWS. Disabled-key behaviour on the real service: moto 5.2.4 accepts Encrypt and Decrypt on a disabled or pending-deletion key, so only the error mapping is tested through a stub. Real throttling and retries, IAM and key-policy denials, rotation quotas, and a real VPC endpoint. | The key must be a symmetric encrypt/decrypt key. The ref stays the ARN across rotation. On-demand rotation needs KMS-generated key material; otherwise automatic rotation is enabled. `endpoint_url` is only judged by netsafe, not pinned. |
| azure-keyvault | A local fake of Key Vault REST 7.4 with real RSA-2048 OAEP and AES-GCM, asserting exact method, path, `api-version=7.4`, Bearer header, JSON body fields and base64url. Covers rotate, version pinning, disabled key, the `A256GCM` and `RSA-OAEP` variants, a stub credential, and construction of `ClientSecretCredential` and `DefaultAzureCredential` (no network). | The real Key Vault: actual token acquisition and scope acceptance, `RSA-OAEP-256` support per key type and SKU, the exact `A256GCM` and `A256KW` response shapes on Managed HSM, access policy or RBAC errors, `GET` version resolution without a version, and rotation policy. | Context is bound by an appended SHA-256 digest, not by the service (RSA and A256KW). With RSA-2048 OAEP-256 the data key plus 32-byte digest must be at most 190 bytes. `A256GCM` works only on Managed HSM AES keys. |
| gcp-kms | A local fake of Cloud KMS v1 with real AES-GCM and additionalAuthenticatedData. Asserts exact paths (`:encrypt`, `:decrypt`, `cryptoKeyVersions`, `:updatePrimary`), Bearer header, body fields and standard base64. Covers rotate with an ENABLED poll, a disabled primary, a fake credential, and service-account JSON construction without network. | The real Cloud KMS: actual OAuth token exchange, application default credentials and the metadata server, IAM denials, HSM version generation timing, and regional or Private Service Connect endpoints. | The key must be a symmetric ENCRYPT_DECRYPT key. `key_ref` is the version that encrypted. The AAD is the base64 of canonical sorted-key JSON of the context. |
| vault-transit | A local fake of Transit plus AppRole with real AES-GCM and HKDF context derivation. Asserts exact paths, `X-Vault-Token`, `X-Vault-Namespace`, body fields, base64 `context`, and the 204 on rotate. Also covers a non-derived key, relogin after a 403, and a real local HTTP server through the pinned transport (connection refused and a real read timeout). | Real Vault or OpenBao: actual Transit semantics (`derived` and `convergent` combinations, `min_decryption_version`, `rewrap`), real token lease and renewal, enterprise namespaces, and TLS to a real server. | Derived keys are authenticated by Vault; non-derived keys use the client-side digest. `key_ref` is `vN` from the ciphertext prefix. Old versions open only while `min_decryption_version` allows. |

Further limits worth knowing:

* On Azure, RSA and `A256KW` cannot authenticate the context, so the context is bound as `key || sha256(canonical context JSON)` and checked in constant time after unwrap. The digest is not secret. It stops this application from accepting a blob moved to another workspace or purpose. It does not stop someone who can call the Key Vault key themselves.
* Google application default credentials and the Azure default credential chain (including managed identity) fetch their tokens through the Google and Azure libraries, not through the pinned transport. Their calls, including to the cloud metadata server, are not address-pinned.
* For AWS, `endpoint_url` is checked but not pinned.
* If the KMS is unreachable, sealing new content and opening content whose subkey is not cached fail until it is back. The Encryption tab shows the provider health (checked at most every 15 seconds).
* The control directory still holds the wrapped data keys. Anyone who can use the KMS key from the host (for example any code running as the service user, with its cloud identity) can unwrap them.

### Speed

Measured on a development laptop with a local test install, so treat the numbers as orders of magnitude and measure on your hardware:

* Sealing a 5 KB message: median 0.016 ms. Seal and open together: median 0.045 ms.
* Saving a chat of 200 messages of 5 KB: 19.6 to 20.7 ms sealed against 11.4 to 11.6 ms plain. Opening that chat: 16.7 ms.
* Listing 260 chats decrypts only titles and snippets (491 opens), never the messages. Opening one chat makes 3.
* Rotating the data key six times and the master key once while 60 to 120 chat turns ran with 17 to 18 in flight: no failures, every message read back.

The local provider adds no network call. An external KMS adds a call only when a data key is first unwrapped and cached, not per message. Plan for its latency at startup and after rotation.

### What this does and does not protect

**It protects against:**

* Someone who gets the database files: a stolen disk, a copied data directory, a leaked backup archive, a file-system snapshot, a support bundle. They get ciphertext and clear metadata.
* A copy of an environment (or a clone) taken without the control directory.
* Other people using the API: another user, and an administrator or auditor without a legal access grant, get metadata only.
* Content of a person who left: crypto-erase makes it unreadable.
* Administrators acting without a recorded reason: the only way to read someone else's content is a grant that is limited in time, rate limited, audited and told to the owner.

**It does not protect against:**

* **Editors, and anyone who can run code as the service user.** Notebook kernels, jobs, hosted apps, dbt and agent skills run as the operating system user of the platform. That user can read the control directory (the keyring, `master.json` and the vault key) and the memory of the app. A person who may run code can therefore read the keys and decrypt anyone's content. Roles that run code are as powerful as the platform user, as the [Security guide](/help/security-guide) already says. An external KMS narrows this only if that user has no access to the KMS key, which on the same host it usually has.
* **Root on the host**, and anyone with debugger or memory access to the running process.
* **A compromised application process.** Decrypted content exists in memory while a request runs. A bug that makes the app answer for the wrong person is not stopped by encryption (the sealed value is bound to its owner, which helps against mixing rows, not against a broken access check).
* **Prompts in transit to external models.** Encryption at rest does not apply to a prompt sent to a hosted model. Use Part 2 for that.
* **Plaintext in the model provider's systems.** What an external provider receives, logs and retains is under their terms. Local models keep it on your host.
* **Browser local storage.** Some pages keep results or editor text in the browser (see `backend/SECURITY.md`). Sealing does not reach it.
* **Logs and files outside the app.** Reverse proxy logs, operating system logs, your own exports and screenshots. The app does not log prompt text. Its own access log (uvicorn and the launcher) replaces the words typed into the chat search (`q` on `/api/vyx/editor/chats`) and the history search (`search` on `/api/history`) with "redacted". Other software, such as a reverse proxy in front, logs the full request address including those words unless you configure it not to.
* **Metadata.** Who asked, when, how often, with which model, and how large, is in clear.
* **The blind index leak** described above.

## Part 2: governance templates

### The idea

A **template** is a named policy with a version history. Every control in this part lives in one template. You assign a template to the workspace and, if needed, override it for one Vyx space, one agent or one gateway endpoint. Every model call the app makes looks up the policy that applies and follows it.

Open **Settings > AI governance** to manage templates. The editor shows the plain-language summary of what a template does next to the form.

### The four built-in templates

Built-in templates are the starting points. They cannot be edited or deleted. Clone one to change it. A release that changes a built-in adds a new version of it at the next start.

| Setting | Open (sandbox) | Internal (default) | Confidential | Regulated (no external AI) |
| --- | --- | --- | --- | --- |
| Classification | open | internal | confidential | regulated |
| Allowed models | any | any | approved providers (none approved yet) | local only |
| External model gate | allow | allow | clean only | deny |
| Prompt DLP mode | off | warn | redact | block |
| Personal data to look for (Presidio) | none | none | PERSON, EMAIL_ADDRESS, PHONE_NUMBER, CREDIT_CARD, IBAN_CODE, US_SSN, IP_ADDRESS | EMAIL_ADDRESS, PHONE_NUMBER, CREDIT_CARD, IBAN_CODE, US_SSN, IP_ADDRESS, US_PASSPORT, US_DRIVER_LICENSE, MEDICAL_LICENSE, UK_NHS, CRYPTO |
| Secrets, card numbers | on | on | on | on |
| Restore placeholders | on | on | on | on |
| Scan answers for leaks | on | on | on | on |
| Leave out `pii.*` and masked columns | yes | yes | yes | yes |
| Max rows, max cells sent to a model | no cap | no cap | 50 rows, 2000 cells | 20 rows, 500 cells |
| SQL that changes data | ask | ask | never | never |
| Tools and MCP servers | all | all | all | all |
| Retention (chats, runs, traces) | keep | keep | 365, 180, 90 days | 2555, 365, 365 days |
| Audit level | metadata | metadata | full, sealed | full, sealed |
| Review queue | off | off | queue | queue |
| Allow download of AI content | yes | yes | yes | no |
| Residency note | none | none | none | "Prompts and data stay on this host" |

Notes on the table:

* **Confidential** approves no external connection until you name one in `approved_providers`. So out of the box it behaves like local only. After you approve a connection, an external model is allowed only for prompts that held nothing sensitive (and sensitive findings are replaced before that check).
* **Regulated** blocks only entities of a fixed shape (the list in the row above), plus secrets and card numbers. It leaves out PERSON, LOCATION, DATE_TIME, NRP and URL on purpose: a language model's guesses at names, places and dates would block ordinary prompts, including Vyx's own. **Confidential** keeps PERSON, which is safe there because redaction is reversible. A custom clone can add any of the 16 entities (PERSON, LOCATION, DATE_TIME and NRP among them) if you accept the false positives.
* Presidio findings are filtered after detection: product terms (Vyx, JSON, SQL, Lakehouse Studio and similar), single upper-case acronyms, and names or places that contain digits, dots or underscores are ignored. DATE_TIME counts only for a stated date or time (2024-01-15, 10:30, March 3), never for a plain number such as 10.5 or a phrase such as "last month".
* With nothing assigned, the workspace uses **Internal (default)**.

### Custom templates, versions, diff and rollback

* **Clone** any template (built-in or custom) to start a custom one, or create one from scratch. Names are unique and an archived template keeps its name.
* **Versions are immutable.** Saving a change adds a new version with who and why, and old versions can never be changed (the database refuses updates and deletes). Saving the same content again adds nothing. If someone else saved in between, you get a conflict and have to reload.
* **Diff** compares two versions in plain sentences.
* **Rollback** adds a new version with the content of an old one. History is kept.
* **Archive** a custom template to retire it. An archived template cannot be assigned.
* **Export and import** a template as YAML or JSON (see [Command line](#command-line)). Importing the same document twice changes nothing, and a dry run shows the difference first.

### Assignments, precedence and pinning

An assignment points a scope at a template. The scopes, most specific first:

1. **Gateway endpoint** (a model alias)
2. **Agent**
3. **Vyx space**
4. **Workspace**

For a given call the most specific assignment wins and the others are ignored. It is not a merge. With none, the built-in Internal (default) applies.

An assignment either **follows the latest version** of its template (a new version takes effect for it at once, within about two seconds), or is **pinned** to one version (nothing changes until you change the pin). Pin when a regulator or change board has approved a specific version.

The **Effective policy** view of an assignment answers "which template applies to this space or agent, and why", showing the chain it considered. If the policy store cannot be read, the **Regulated** policy is applied in memory (source `failsafe`) and a log line says so. A broken store never makes the policy more open.

Which scope a feature runs in:

* **Space:** Vyx space chats, benchmarks, and "ask Vyx" from agents and MCP.
* **Agent:** runs, invocations and evaluation targets of an agent.
* **Endpoint:** Playground (the model chosen in the panel), the Vyx editor and notebook assistant when a model is chosen by hand, SQL generation with a chosen model, the gateway's model test and query, Document Intelligence (per model), embeddings through the gateway, and the evaluation judge and model target.
* **Workspace:** everything else, including query summaries, catalog descriptions, the gateway route test and the editor assistant when no model is chosen.

### What each control means

**Classification.** A label (open, internal, confidential, regulated) shown in the UI and on decisions. It is also the only control that changes the failure mode: under `open` a failure inside the guard lets the call through, and under every other classification the call is refused. See [Fail closed](#fail-closed-and-fail-open).

**Allowed models and the external gate.** `local only` allows models of local connections only. `approved providers` allows local models and the connections you name. `any` allows every enabled model. The external model gate adds a rule on top for external models: `allow` (nothing extra), `clean only` (an external call goes through only if the prompt has no sensitive finding, so a prompt with a finding is refused even in warn mode, and under redact the finding is replaced and the call proceeds), and `deny` (no external calls at all).

**Model class and the `locality` setting.** A model is **local** or **external** by its connection. In **AI Gateway**, the provider form has an advanced setting **Where it runs** ("Local to this host or network" or "External service"; the stored key is `locality`). When it is not set, the provider kind decides: Ollama, LM Studio, vLLM and other self-hosted OpenAI-compatible servers are local, hosted clouds are external. A model that cannot be resolved (unknown alias, deleted connection, unknown kind) counts as external. Set it explicitly for any OpenAI-compatible endpoint you run yourself or that is hosted by someone else. The setting is yours to get right: the platform cannot see where a server really runs.

**Prompt DLP (data loss prevention).** Scans the text of a prompt before it leaves.

* Modes: `off`, `warn` (record a finding and send unchanged), `redact` (replace each finding with a placeholder like `<PERSON_1>`) and `block` (refuse the call). `apply to` can limit DLP to calls that go to external models.
* Entities: e-mail addresses, IP addresses, URLs, US social security numbers, card numbers (checked with Luhn) and IBANs (checked) are found directly, without a language model. These need Presidio: PERSON, LOCATION, DATE_TIME, NRP, PHONE_NUMBER, US_PASSPORT, US_DRIVER_LICENSE, MEDICAL_LICENSE, CRYPTO, UK_NHS. Secrets (cloud keys, private keys, tokens, JWTs, connection strings, generic high-entropy assignments) and credit cards can each be switched on or off. **Custom patterns** are regular expressions you name. They are refused if they could run catastrophically long, can match nothing, or are too long, and each scan has a short time limit.
* **Reversible placeholders.** With "restore placeholders" the model gets `<PERSON_1>` and the answer comes back with the real value put back in, so the person reads a natural reply and the model never saw the value. The mapping lives only for the length of the call. The same value gets the same placeholder within a prompt.
* **Streaming.** Streamed answers are filtered as they arrive. The filter may hold back at most 64 characters (a possible partial placeholder) until the next chunk, or up to 16 KB when a private key block is open, so the first token is not delayed noticeably.
* **Detection is not perfect.** Presidio and pattern matching miss things and flag harmless text. Names that look like ordinary words, data in other languages (the model is English), and values split across messages or encoded can slip through. DLP lowers risk. It does not give a guarantee.

**Response leak scan.** With "scan answers" on, an answer that contains a secret or card number is flagged as a leak, and masked under `redact` and `block`. A value that was in the prompt and is repeated is the person's own and is not flagged. Leaks are recorded, produce an audit row and a notification.

**Data rules.** Control what table data goes into a prompt.

* Columns tagged `pii.*` in the catalog, and columns that a data policy masks for the person asking, are left out. Their values are replaced with `[excluded: pii]` or `[excluded: masked]` and the column is dropped from the schema context. See [Governance](/help/governance). The `pii.*` match is by lower-cased column name against the tables the statement reads, so an aliased column is not recognised by that rule, although the engine mask still applies to its value.
* **Max rows** and **max cells** cap result data attached to a prompt. Cut data gets a note `[truncated: N rows omitted by policy]`. 0 means no cap. **Max prompt size** refuses a prompt over that many characters.
* Vyx answers show a `data-policy` step with what was left out.

**SQL that changes data.** Three values, which combine with the space's own setting like this: the policy can only tighten what the space allows, never loosen.

* If the space does not allow writes, writes are refused whatever the policy says.
* `never`: Vyx does not run statements that change data, with a message naming the policy. Run the statement yourself in the SQL editor.
* `ask` and `auto_read` behave the same: reads run on their own, and every statement that changes data (INSERT, UPDATE, DELETE, MERGE, DDL) is saved as a **confirmation** in the chat that you review and run with "Confirm and run".
* **Non-interactive callers are refused.** Where nobody can press confirm (agents, MCP tools, benchmark runs, and the hosted MCP `run_sql` tool with `read_only` off) a write is refused under every mode. This changes earlier behaviour: the hosted MCP `run_sql` with `read_only=false` used to run for a caller with `catalog.write`, and now is refused.
* In the editor panel and SQL assistant, `never` blocks the proposal and `ask` uses the permission card you already get.

**Tools and MCP servers.** `allowed tools` lists the tools (built-in, SQL, search, skill and agent tools) that may be offered or called, by name. `allowed MCP servers` lists MCP servers by server name. MCP tools are governed by the server list only. An empty setting ("all") allows everything. A refused tool is left out of an agent and named in its build warnings, and shows as an error on the Playground and MCP calls. A manual MCP test call in the settings page is not judged.

**Export controls.** With "allow download of AI content" off, these exports answer `403` naming the policy: a Vyx conversation (`/api/vyx/conversations/{id}/export`), a Playground conversation, an agent run and an evaluation run. The Export menu of a Vyx result table still works, because the same person could run the SQL in the editor.

**Retention.** Days to keep chats (editor chats, Vyx conversations, Playground), runs (agent runs, agent conversations, evaluation runs) and traces (Vyx and agent MLflow traces). 0 keeps them for ever. A **purge** deletes what is older, daily with a random delay, in batches, one run at a time. The sealed prompt and answer of guard decisions follow the chat and run days; only those two columns are emptied. **Dry run** counts first. A space or agent with an override uses its own days for its own content. Endpoint overrides do not affect retention. **Legal hold** on a policy purges nothing in its scope, and a hold on the workspace policy purges nothing at all, counted as `skipped_by_hold`. Purged rows are deleted like any other row, and in backups taken before the purge they remain. Each run is listed in the history (last 500) and a notification `ai.retention.purge` is sent.

**Audit level.** `metadata` records one row per call with counts, model, template, timings and reason codes, never text. `full_sealed` also stores the prompt and the answer, sealed for the person who asked, so only they or a legal access grant can read them. `none` writes no row for a plain allowed call. Anything else (warned, redacted, blocked, refused, leak flagged) is always recorded, because it is a security event. Redacted, blocked, refused and leak-flagged decisions also write an audit log row `ai.guard.<decision>`.

**Review queue.** With `review: queue`, every call that was blocked, refused, warned about, redacted or leak-flagged becomes a review item for an administrator with `ai.governance.manage` to approve, reject or escalate. An item holds metadata and reason codes, never prompt text. **Approving a blocked item** lets the same person send the same prompt once, within 30 minutes. It is recorded as allowed with the reason `review exception`. Deciding the same status twice changes nothing.

**Routing constraints.** Per purpose of the AI Gateway routes (Vyx, Vyx fast mode, Playground, SQL helper, summarization, agents, Document Intelligence, embeddings). A constraint on Vyx fast mode applies once that purpose has a route of its own; without one, fast questions follow the Vyx route and its constraint you can require local models or limit the allowed models. The check runs before the route tries its models, and a model the policy forbids is left out. If nothing remains, the call is refused with a message naming the route.

**Residency note.** Free text (up to 500 characters) shown with the policy, for example where processing happens. It is documentation. Nothing enforces a region. The platform cannot know where a hosted provider processes data.

### Where it is enforced

There is **one enforcement point**: every call to the model gateway (the LiteLLM proxy the app manages) goes through a guarded HTTP transport, used by the gateway module and by the agent runtime. A feature, an agent or a tool cannot reach the proxy another way. The guard runs before the request is sent (policy lookup, model class, size cap, DLP) and after the answer (placeholder restore, leak scan, token counts), and records the decision. Route filtering, SQL write rules, tool lists and export rules run at their own points in the app.

**SQL AI functions** (`ai_query`, `ai_gen`, `ai_summarize`, `ai_translate`, `ai_analyze_sentiment`, `ai_fix_grammar`, `ai_mask`, `ai_similarity`, and `ai_generate`) call the model through that same transport, so the policy of the moment applies to every row: Regulated refuses an external endpoint before a request is made, Confidential masks personal data before it leaves and restores it in the answer, and each call is a decision in the activity log with the source `ai-functions`. A refusal by the policy is not retried. The endpoint named in `ai_query` is a gateway endpoint, so a per-endpoint override of the policy applies, and the caller needs CAN_QUERY on it. See [AI functions in SQL](/help/ai-functions).

Calls made with a **gateway virtual key** straight to the proxy get the same preflight and answer checks through hooks in the proxy. Calls made with the app's own master key are judged once by the app's transport, not twice.

**Quotas, direct access and who may consume.** The daily AI token and spend quotas (Settings, Quotas) apply to virtual-key calls as well as to the app's own: the proxy hook checks the key's user against the workspace and personal limits before the call, refuses with the same plain message ("Quota exceeded: ...", HTTP 429) and adds the call's tokens to that user's count afterwards. A call made through the app is counted once, by the app. Each log row names the person it belongs to (the key's user, or the person signed in behind an app call), which is what makes a personal AI spend limit possible; rows from before this was recorded name nobody and count toward the workspace only. An administrator can turn **Direct model access** off (Settings, Workspace settings, Security, setting `gateway.direct_access_enabled`): every virtual key is then refused at the proxy and no key can be created or rotated, while Playground, Vyx, agents and AI functions keep working under the same endpoint permissions and quotas. There is no consumer entitlement here (`workspace-consume` is rejected on purpose, see [SCIM](/help/scim)). The consumer path is the **Can query** level on an endpoint: it lets a person query it from the Playground, the Query dialog or a key made for them, and changes nothing. A person with only that level sees the endpoint page's Overview (code and docs) and the Query action; Metrics, Rate limits and Permissions need Can manage, and routing, editing and keys need an administrator.

**Where it does not apply:**

* Vector embeddings that use the Ollama source directly bypass the gateway and so the guard.
* Anything that talks to a model without going through the gateway: code you run in a notebook, job or hosted app that calls a provider with its own key, and anything on a model server that the app does not manage.
* The Vyx result Export (`/api/export/query`, `/api/export/rows`).
* A policy does not change what the person may query. It limits what goes to a model and what Vyx does.
* Text the person types into a place that is not an AI call (a notebook cell, a dashboard).
* Data already inside a model provider.

### Fail closed and fail open

If the guard itself fails (an error in the scan, a Presidio scan over its 5 second budget, the policy store unreadable), the call is **refused** with the code `governance_error` and the message "The AI governance check failed, so nothing was sent to the model". Under classification **open** the call **goes through** and an audit row `ai.guard.error` records that the guard failed. If the check of an answer fails, the answer is not delivered, unless the policy is open.

### Presidio cost, warm-up and throughput

The pattern-based entities (e-mail, IP, URL, US social security number, card, IBAN, secrets, custom patterns) cost a fraction of a millisecond. Presidio (spaCy `en_core_web_sm`) runs only when the policy selects one of its entities, on one dedicated worker thread per process. At startup the server loads it on a background thread, but only when the workspace policy needs it (Internal does not, Confidential and Regulated do), and startup never waits for it. Otherwise it loads at first use. When it is cold, the first call took 6.3 seconds of preflight in the test (6.6 seconds end to end), and later calls about 18 ms. A scan that waits for the load can wait up to 90 seconds, and one scan of all the texts of a call is limited to 5 seconds.

Measured with a mock model upstream (so model time is about zero), 200 sequential calls per configuration, no errors, preflight time from the decision rows:

| Configuration | Preflight mean / p50 / p95 | End to end (mean) |
|---|---|---|
| Open (no scan) | 0.047 / 0.046 / 0.057 ms | 28 to 29 ms |
| Pattern entities only (warn, redact or block) | 0.15 to 0.18 ms | 27 to 30 ms |
| Presidio on (warn, redact or block) | about 17 / 17 / 20 ms | 45 to 48 ms |
| Built-in Confidential | 17.1 / 16.7 / 19.7 ms | |
| Built-in Regulated, local mock | 21.0 / 20.6 / 23.6 ms | |

Next to a model call that takes seconds, 17 to 21 ms is small, but it is added to every call.

Concurrency: 200 calls with 20 in flight finished without errors in about 2.9 seconds without Presidio (end-to-end mean 275 to 285 ms, which is mostly queueing in the test), and in about 4.8 seconds with Presidio, where preflight rose to about 400 ms because every scan goes through the single worker thread. That puts the ceiling at roughly 58 Presidio scans per second per process. If you need more, use a policy without Presidio entities, or run more processes. Memory: the API process grew from 869 to 901 MB over about 2,400 calls and then stayed at 900 MB over 1,500 more; the model proxy stayed at 319 to 323 MB. The decision recorder wrote 6,702 rows with none dropped and none failed. These numbers come from one machine and one mock model; they were not measured against a hosted provider.

## AI activity dashboard

**Settings > AI governance > Activity** shows what the guard decided: allowed, warned, redacted, blocked, refused (model) and leak flagged, over a chosen number of days, as totals, a time series (by day or hour) and a filterable decision log (decision, model, template, user, source, purpose, dates). Each row has the template and version, scope, reasons, entity counts (never the values), tokens, and the preflight time. The dashboard has a **guard status** card (`GET /api/ai-governance/guard/status`, needs `ai.governance.manage`) with the decision recorder's queue and dropped count and whether the Presidio analyzer is ready. It also shows today's AI token and spend usage against the workspace limits from Quotas, and the health of the decision recorder (it drops the oldest record rather than slow a model call if the disk stalls, and counts what it dropped).

A person with `ai.activity.read` can see this and nothing else. Full prompts are shown only when the row is yours or under a legal access grant. Everyone else sees `content_locked`.

## Notifications and quotas

* `ai.guard.blocked` and `ai.guard.leak_flagged` notify when the guard blocks calls or flags a leak. The first event per template goes out at once. Further ones within 10 minutes are counted and sent as one summary with the count. The window is shared between the app and the model proxy process, so one burst does not notify twice.
* `ai.retention.purge` reports a finished purge, with counts only.
* Legal access sends the owner an in-app message (see above).
* Choose where these go in **Notifications** like any other event. They default to in-app.
* Token and spend limits are set under Settings > Quotas. AI governance does not add limits. It shows usage next to its own activity.

## The UI tour

Open **Settings > AI governance**. Which tabs you see depends on your permissions. With only `ai.activity.read` you see Templates, Assignments and Activity.

| Tab | What it is for | Needs |
| --- | --- | --- |
| Templates | List of templates with version, kind and where they are used. Open one to edit it (sections: General, Models, Prompt protection, Data sent to models, Vyx and agents, Retention, Audit and review, Exports, Routing, Residency note), see the plain summary, the version history, diff, rollback, clone, archive, export and import. | read |
| Assignments | Workspace policy, and overrides for spaces, agents and endpoints. Pin or follow latest. See the effective policy of any scope. | read to view, manage to change |
| Test a prompt | A dry run: paste a prompt (and an optional system message), choose a template, an unsaved draft, or "the policy that applies to a scope" (a space, agent or endpoint). It shows the findings, the decision, the original and the sent text, which chat models the policy allows, and the policy applied. No model is called and nothing is stored. | manage |
| Activity | The dashboard above. | read |
| Review | The review queue. | manage |
| Retention | Purge status per policy, a dry run, "Run now", and the run history. | manage to see the tab and to preview or run a purge. The overview and the run history can also be read through the API with `ai.activity.read`. |
| Encryption | Status (provider health, data keys and versions, coverage per store, people), the sealing switches, key rotation, key provider, migration, verify, erase a person, and the recovery bundle. Also a summary of what encryption does and does not protect. | manage |
| Legal access | Open a person's history for a reason, the grants and the access log. | manage (opening needs `audit.read` too) |

## Command line

`lakehouse ai-governance` covers templates, assignments, test prompts, activity and keys. The full option list is in [SDK and CLI](/help/sdk-cli). Examples:

```
lakehouse ai-governance templates list
lakehouse ai-governance templates show Confidential
lakehouse ai-governance templates export Finance -o finance.yaml
lakehouse ai-governance templates import finance.yaml --dry-run
lakehouse ai-governance templates diff Finance --from 2 --to 3
lakehouse ai-governance templates rollback Finance --to 2
lakehouse ai-governance apply --template Confidential --workspace
lakehouse ai-governance apply --template Regulated --space sp_9f2c
lakehouse ai-governance effective --space sp_9f2c --agent sales-bot
echo "Invoice for ada@example.com" | lakehouse ai-governance test-prompt --template Regulated -
lakehouse ai-governance activity summary --days 30
lakehouse ai-governance keys status
lakehouse ai-governance keys migrate --dry-run
lakehouse ai-governance keys verify --marker "a-unique-phrase-from-a-chat"
```

`test-prompt` exits with 1 when the decision is `block`, and `keys verify` exits 1 when anything is found in clear, so both work in CI.

### Template file format

A template file holds a name, a description and the policy. Unknown keys are refused, and the whole document is validated. Fields you leave out take their defaults.

```yaml
name: Finance
description: Confidential data, local models plus the approved EU connection.
policy:
  classification: confidential
  models:
    mode: approved_providers
    approved_providers: [eu-openai]
    external_gate: clean_only
  dlp:
    mode: redact
    apply_to: all
    presidio_entities: [PERSON, EMAIL_ADDRESS, IBAN_CODE]
    secrets: true
    credit_cards: true
    custom:
      - name: InvoiceNo
        pattern: "INV-[0-9]{8}"
    restore_placeholders: true
    scan_responses: true
  data:
    exclude_pii_columns: true
    exclude_masked_columns: true
    max_rows: 50
    max_cells: 2000
    max_prompt_chars: 200000
  sql_writes: never
  tools:
    allowed_tools: null
    allowed_mcp_servers: [warehouse-docs]
  retention:
    chat_days: 365
    run_days: 180
    trace_days: 90
    legal_hold: false
  audit_level: full_sealed
  review: queue
  allow_export: false
  routing:
    vyx:
      local_only: false
      allowed_models: null
  residency: Processing in the EU only
```

Importing the same file again creates nothing new. A changed file adds a version. The import size is limited to 1,000,000 characters.

## Moving templates between environments

Custom templates and assignments travel with the asset promotion tool (**Settings > Environments > Promote**) as two kinds:

* **AI governance templates** (`ai_governance_templates`): a custom template with its whole version history, matched by name. Built-in templates exist everywhere and are never exported. Versions are imported idempotently by content hash, and a version that was rewritten on one side is refused as "diverged". Undo archives a template that the promotion created.
* **AI governance assignments** (`ai_governance_assignments`): which template applies to the workspace and to each space, agent or endpoint. The target needs the template and the space, agent or endpoint. Find-and-replace mapping rules never rewrite policy text or scope names.

## Troubleshooting

When a call is refused, the message says which policy did it and what to change. Refusals reach the caller as HTTP 403 with `error.type` `governance_blocked` and a `code`.

| Code | What you see | What to do |
| --- | --- | --- |
| `model_not_local` | "The Regulated policy allows local models only. The model X is external." | Choose a local model, or ask an administrator for another policy. If the model really is local, set **Where it runs** to Local on its connection in AI Gateway. |
| `external_denied` | "The ... policy does not allow external models." | Same. |
| `provider_not_approved` | "The Confidential policy allows local models only, because no external connection is approved." or names the approved connections | An administrator adds the connection to the template's approved providers. |
| `route_local_only`, `route_model_not_allowed` | "The route for Vyx has no model the policy allows." | Add a permitted model to the route in AI Gateway, or change the policy's routing constraint. |
| `prompt_too_large` | "The prompt has N characters. The ... policy limits a prompt to M." | Send less data, or ask for a higher cap. |
| `dlp_blocked` | "The prompt contains ... The ... policy blocks prompts with sensitive data." | Remove the data. Test with **Test a prompt**. If it is a false positive, an administrator can approve the item in **Review** to let that exact prompt through once. |
| `external_clean_only` | "... lets only prompts without sensitive data go to an external model." | Remove the data or use a local model. |
| `image_unscannable` | "... but that check reads text only, so an image would bypass it and nothing was sent." | The scan cannot read an image, so when the template scans prompts for an external model (mask, block, or the clean-only gate) no image goes there. Use a local model for images, remove the image, or ask for a template whose scan only warns. A local model sees images under every template. The decision records the number of images (`image_input` on an allowed call) and, under audit level `full_sealed`, a placeholder per image (type, size, short digest), never the image. |
| `governance_error` | "The AI governance check failed, so nothing was sent to the model." | Try again. If it persists, see Operations logs and the activity page (the guard status, `GET /api/ai-governance/guard/status`, shows the recorder queue, dropped records and the Presidio analyzer state). |
| Write refused | "The AI governance policy '...' does not let Vyx run statements that change data." or "...cannot ask in this context" | Run the statement in the SQL editor. For agents and MCP, writes are refused under every mode. |
| Tool refused | "... does not allow the tool 'x'" or "the MCP server 'y'" | Add it to the allow-list of the template that applies. |
| Export refused | 403 naming the policy | The policy disallows download of AI content. |
| `403` with locked content | `content_locked: true` | You are not the owner. Ask for legal access if there is a lawful reason. |
| `410` | "erased" | The person's AI history was crypto-erased. It cannot be recovered. |
| Search finds nothing | Partial word search | Sealed history matches whole words only. |
| "Sealing" shows plaintext rows | Encryption tab | Run the migration, then **Verify**. |
| Key provider unhealthy | Red health in Key provider | Check the credentials and the network path to the KMS. Content already cached keeps working for a short time. |

To see why a call went the way it did, open the row in **Activity**. To see which policy applies to a space or agent, open it in **Assignments**.

## FAQ

**Is any of this on by default?** Encryption is on, and existing content is sealed at the first start. Governance applies the Internal (default) template: secrets and card numbers are warned about, sensitive columns are kept out of prompts, and writes ask for confirmation.

**Do group names go to the model?** Only when a space or agent switches on sharing groups (off by default). The names of the groups of the person asking then go into the prompt, which the guard scans like any other text, so a Regulated policy still keeps them off external models.

**Can an administrator read my Vyx chats?** Not on their own authority. They see metadata. With a legal access grant (reason, short time, rate limit, audited and you are told) they can. Someone who can run code as the service user can read the keys, so keep that group small.

**Do I need an external KMS?** Not to protect copied files and backups. It helps when the master key must be kept apart from the host, or when policy requires a managed key. It does not protect against code running on the host that has access to the KMS.

**Why can I not find part of a word in history?** The search is exact words, so that it can work on sealed text without exposing it.

**Does a Regulated policy mean nothing leaves the building?** It means the app refuses models that are not local, blocks sensitive prompts, and disables AI downloads. It cannot stop a person pasting data elsewhere, or code that calls a provider on its own. Be sure every connection that is really local is marked Local, and every other connection is not.

**What happens to old chats when I switch a template?** Nothing is rewritten. Retention applies from the next purge.

**Can I turn encryption off?** Yes (`ai_protection.enabled`). Existing sealed content stays sealed and readable by its owner. New content is written in clear. The migration seals it again when you turn it back on.

**What if a person's chat is in a backup after I erased them?** The backup holds ciphertext, and the erase destroyed the salt in the live keyring, so the backup cannot be read on this install. A copy of the control directory from before the erase, or an older recovery bundle, still has the salt.

See also [Security guide](/help/security-guide), [Governance](/help/governance), [Vyx](/help/vyx) and [Secrets](/help/secrets).
