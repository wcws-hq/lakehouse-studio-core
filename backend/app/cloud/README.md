# Cloud connections, instances and remote workers

This slice lets you pick where compute runs. You register a cloud account or a VPS provider (or any machine reachable over SSH), launch and manage instances, turn a host into a Lakehouse worker, and the rest of the app routes to it: engines, the SQL editor, SQL warehouses, jobs and dbt.

UI: `/compute/clouds` (connections and SSH hosts), `/compute/clouds/<id>` (host or account detail), `/compute/instances`. API: `/api/clouds`, `/api/instances`, `/api/remote`.

## Code map

| Path | Role |
| --- | --- |
| `app/stores/cloud.py` | SQLite store (`backend/data/cloud/cloud.sqlite`, mode 600): connections, pinned host keys, worker state, bootstrap runs |
| `app/cloud/vault.py` | Fernet encryption of every secret, masking, redaction of error text |
| `app/cloud/keys.py` | ed25519 key generation, public key from a pasted private key |
| `app/cloud/providers/` | One module per provider behind the `Provider` contract in `base.py` |
| `app/cloud/ssh.py` | paramiko layer: pinning, exec, SFTP, tunnels, pooling, reconnect, jump host |
| `app/cloud/hosts.py` | Host view, scan/pin/test, removal |
| `app/cloud/bootstrap.py`, `scripts/` | Idempotent worker setup scripts and the runner that streams them |
| `app/cloud/remote_jobs.py` | Runs job tasks (dbt, SQL, shell) on a host |
| `app/engines/remote_postgres.py` | Engine `postgres:<host name>` through an SSH tunnel |
| `app/routers/{clouds,instances,remote}.py` | HTTP surface |
| `app/cloud/verify/` | Runnable proofs described at the end of this file |

## Secrets

- Cloud credentials, service-account JSON, SSH private keys, passphrases and passwords are stored only in `cloud.sqlite`, encrypted with Fernet. The key is `backend/data/cloud/secret.key` (mode 600, created on first use, directory mode 700). Losing the key file makes stored credentials unreadable; the API then reports that plainly.
- API responses carry a `secrets` map with `{set, hint}` per secret field (at most the last four characters of long values, otherwise dots). Secret values are never returned, never logged, and error text from SDKs and SSH is scrubbed with `vault.redact` before it is returned or logged. Blank secret fields on edit keep the stored value.
- Nothing is read from the frontend bundle or from environment credentials: AWS keys mode never falls back to ambient `AWS_*` variables.
- Audit entries (`connection.*`, `instance.*`, `host.*`, `job.remote_run`) contain identifiers, fingerprints, regions and counts, never secrets and never shell command text.
- Back up `backend/data/cloud/` as a unit (the database is useless without the key). Do not commit it; `backend/data` is runtime state.

## Providers

| Provider | Talks to | Fields | Needs |
| --- | --- | --- | --- |
| AWS EC2 | boto3 | access key, secret, optional session token, or profile; default region; advanced `endpoint_url` | `sts:GetCallerIdentity`, `ec2:DescribeRegions/InstanceTypes/Images/Instances/Vpcs/Subnets/SecurityGroups/KeyPairs`, `ec2:CreateSecurityGroup`, `AuthorizeSecurityGroupIngress`, `DeleteSecurityGroup`, `ImportKeyPair`, `DeleteKeyPair`, `RunInstances`, `CreateTags`, `Start/Stop/Reboot/TerminateInstances`; optional `pricing:GetProducts` |
| Google Compute Engine | Compute v1 REST over httpx, token from google-auth JWT flow | service-account JSON, project, zone | `roles/compute.instanceAdmin.v1` plus `roles/compute.securityAdmin`, or a custom role with the permissions listed in the provider panel (`compute.projects.get`, `compute.zones.list`, `compute.machineTypes.list/get`, `compute.images.getFromFamily`, `compute.instances.*`, `compute.disks.create`, `compute.subnetworks.use/useExternalIp`, `compute.firewalls.create/delete/get`, operations get). No service account is attached to launched VMs |
| Azure VMs | ARM REST over httpx, client-credentials token | tenant, client id, client secret, subscription, resource group, location | Reader on the subscription (regions and sizes are subscription reads) plus Virtual Machine Contributor and Network Contributor on the resource group; the exact actions are in the provider panel. The resource group is created if missing |
| DigitalOcean | REST v2 | token | scopes `account:read`, `regions:read`, `sizes:read`, `image:read`, `droplet:*`, `ssh_key:*`, `firewall:*`, `tag:*` (a full read and write token also works) |
| Hetzner Cloud | REST v1 | token | project token with Read & Write |
| Akamai Linode | REST v4 | token | `linodes:read_write`, `firewall:read_write`, `images:read_only`, `account:read_only` |
| Vultr | REST v2 | API key | instance, firewall, SSH key, account read access. Vultr only accepts API calls from addresses allowed in its API access control, so allow the machine running this API |
| Custom host / any VPS | SSH (paramiko) | host, port, user, key or password, optional bastion | SSH reachable, a user with a writable home; `sudo -n` only if OS packages must be installed |

Common behaviour, enforced by the `Provider` contract:

- Credentials are checked with a real read-only call on save and on "Test credentials" (STS `GetCallerIdentity`, `projects.get`, subscription read, `GET /account`, `GET /profile`, and so on). Errors are the provider's own message with a code (`auth`, `permission`, `not_found`, `invalid`, `quota`, `network`).
- Launch injects an ed25519 public key (generated on this server, or derived from a private key you paste), tags the instance `owner=lakehouse` (labels or `owner:lakehouse` tags where the provider has no key-value tags), creates a per-instance firewall that opens SSH and the extra ports you list from the source range you give and nothing else, and uses Ubuntu 24.04 by default (22.04 selectable).
- VPS plans fix the root disk, so the launch dialog shows the plan's disk instead of a size field (`custom_disk=false`).
- Terminate removes the instance and the firewall, key pair, public IP or NSG created for it. Cleanup that cannot finish inside a request continues in a background thread (AWS security group and key pair, Azure NSG and public IP); what cannot be removed is logged without secrets and tagged `lakehouse:cleanup-error` on the cloud resource. Later listings sweep orphans left by a restart.
- A launch also registers an SSH host (provider `custom`, `source` pointing at the instance) with the generated key. Its address fills in when the cloud reports a public IP and follows later changes. Terminating the instance removes the host.
- Prices: DigitalOcean, Hetzner, Linode and Vultr list prices with the plan; Hetzner prices are in the project's currency, net of VAT; Azure uses the public Retail Prices API; AWS uses the Pricing API for the single selected type; Google's Compute API publishes none, so the estimate says so instead of inventing a number. Estimates cover the instance only (730 hours per month), never storage, traffic or IP charges.

### AWS against a local server

The AWS connection has an advanced `endpoint_url` field for AWS-compatible endpoints. When it is blank, the server-side environment variable `LAKEHOUSE_AWS_ENDPOINT_URL` is used instead; the standard `AWS_ENDPOINT_URL` is ignored for key-based connections. Start moto with `.venv/bin/moto_server -p 5301` and create a connection with `endpoint_url=http://127.0.0.1:5301` and dummy keys. A connection's own `endpoint_url` (and a service account key's `token_uri`) is judged by `app/netsafe.py` like every outbound host: link-local and metadata addresses are never allowed, and loopback and private hosts only when the administrator lists them in `LAKEHOUSE_FETCH_ALLOW_HOSTS` (for moto: `LAKEHOUSE_FETCH_ALLOW_HOSTS=127.0.0.1`). moto ships no Canonical Ubuntu AMIs, so the verify script feeds it a fixture (`MOTO_AMIS_PATH`).

## SSH hosts

- Host keys are pinned per host, separately for the target and for a bastion. Nothing authenticates until the key is pinned: a password or a signature is never presented to an unverified machine. Scan shows the presented fingerprint (`SHA256:...`, the format `ssh-keygen -lf` prints); you pin it after comparing it with the one the host reports. A key that later differs raises `key_changed` and blocks every connection; the pin is only replaced by an explicit confirmed action (`host.repin`). Changing a host's address or port clears its pins.
- Hosts launched by Lakehouse use trust on first use, because nobody can read the fingerprint of a machine that has not booted yet. The pin is recorded with mode `tofu` and audited. Adopted hosts default to manual pinning.
- `ssh.py` provides streaming exec with a pty (cancel sends Ctrl-C, then closes the channel; exit code 130 on cancel, 124 on timeout), SFTP upload and a directory sync that skips unchanged files, local port forwarding bound to 127.0.0.1, a pooled session per host with 30 s keepalive and automatic reconnect, and jump hosts through a `direct-tcpip` channel. Tunnels take their channel from the current pooled session for every new connection, so they survive a reconnect.
- Secrets passed to remote commands must use stdin: environment values show up in the remote process list.

## Lakehouse worker

"Set up as Lakehouse worker" uploads idempotent scripts and runs them over SSH with the log streamed to the page. Everything lives under `$HOME/.lakehouse` of the login user, so no root is needed except for OS packages.

- DuckDB and dbt: a venv at `~/.lakehouse/worker/venv` (uv, python 3.12 when available) with `dbt-core`, `dbt-duckdb`, `dbt-postgres` and `duckdb`, and a database at `~/.lakehouse/worker/warehouse.duckdb`.
- PostgreSQL: cluster at `~/.lakehouse/postgres/data`, `listen_addresses=127.0.0.1`, scram-sha-256, unix socket inside the data directory, database and role `lakehouse`, a generated password that is stored encrypted here and never printed, passed through a mode 600 file that is deleted after use, and a marked `@reboot` crontab block so it comes back after a reboot. Re-running keeps the cluster and the password. Existing binaries are used (PATH, `/usr/lib/postgresql/*/bin`, Homebrew); on Linux with `sudo -n` it installs packages with apt or dnf; on macOS it never installs system packages and fails with the instruction instead.
- Spark (optional): JDK 17 or newer, `pyspark` matching this backend's version in the worker venv, mode `local` or `standalone` (master and worker on loopback). Spark Connect is not offered: `backend/.venv` has `grpcio` but not the complete `pyspark[connect]` extra set, so it could not be verified.
- A verification step runs after setup (DuckDB `select 42`, `dbt --version`, `select version()` and the loopback check for PostgreSQL, a Spark count) and is shown as a checklist; "Verify again" re-runs it.
- Removing a host from the registry does not uninstall anything on it. To clean a machine, stop Postgres (`pg_ctl -D ~/.lakehouse/postgres/data stop`), delete `~/.lakehouse` and remove the crontab block between `# BEGIN lakehouse-postgres` and `# END lakehouse-postgres`.

## Routing

- Engine: a host with the PostgreSQL worker registers `postgres:<host name>`. It appears on the Engines page, in the SQL editor engine picker, when creating SQL warehouses and in the catalog. Queries go through an SSH tunnel to the host's loopback Postgres, the tunnel and session reopen on demand, and health reports the real reason (SSH unreachable, key problem, Postgres not listening, ready). Start and stop on the Engines page open and close the tunnel. The engine registers when the app starts for hosts that already have a worker, without touching the network.
- Jobs: tasks gain a "Run on" target (this server, or a host). dbt tasks sync `backend/dbt_project` to `~/.lakehouse/projects/lakehouse` on the host, generate a `profiles.yml` for the worker, run the worker venv's dbt with streamed output, and honour cancel. SQL tasks run on the host's DuckDB or PostgreSQL. A new "Shell command" task type runs only on a host (never locally). Tasks without a target behave exactly as before.
- dbt targets: each host shows generated `profiles.yml` snippets (worker DuckDB, Postgres as seen from the host with `LAKEHOUSE_PG_PASSWORD`, Postgres through the tunnel).

## Security notes

- Egress: this server connects to whatever host or endpoint a connection names (an SSH host, a cloud API, an `endpoint_url`). Cloud API endpoints and token URIs and external PostgreSQL engine hosts are judged by `app/netsafe.py` (metadata and link-local addresses refused; SSH hosts and PostgreSQL engines may be on a private network). Creating and editing connections requires the `engines.manage` permission; keep it limited. Run the API where outbound access to those targets is intended.
- Firewalls: launches open only SSH and the extra ports you list, only from the source range you give. The launch dialog warns about `0.0.0.0/0` and can prefill your address (`/api/instances/my-ip` asks `checkip.amazonaws.com` from this server, so it is the address of the machine running the API, which is only yours when you run it locally). Outbound traffic is left open because bootstrap needs package indexes and PyPI. PostgreSQL is never opened to the network: it is bound to loopback and reached through the SSH tunnel.
- Keys: generated launch keys are ed25519, stored encrypted, and shown nowhere. Prefer a dedicated key per host. The Postgres password is generated per host.
- Passwords for SSH are supported but key authentication is recommended; a password is only sent after the host key is pinned.
- Bastions need `AllowTcpForwarding yes`; the bastion's own key must be pinned before the target can be scanned.

## What was verified

Run from `backend/` with `.venv/bin/python -m app.cloud.verify.<name>`. Every script tears down what it starts and exits non-zero on failure. Counts are from the last run.

| Script | What it ran against | Result |
| --- | --- | --- |
| `aws_moto` | moto server and the running API: validate, regions, types, Ubuntu images, launch with exact security-group rules, key pair, tags, list, stop, start, reboot, terminate with cleanup, API launch and actions, orphan sweep | 78 checks, live against moto |
| `ssh_check` | real `sshd` processes (as the current user) and the running API: scan, pin, unpinned and changed-key refusal, exec streaming, cancel, timeout, SFTP, tunnels and reconnect, bastion, passwords never sent to unpinned hosts, API flows, audit contents | 125 checks, live |
| `worker_check` | real `sshd`, Homebrew PostgreSQL 16 and the running API: bootstrap DuckDB+dbt and PostgreSQL, password handling, engine `postgres:<host>` in the engines list and catalog, queries, reconnect after the SSH session was killed, health messages, shell/SQL/dbt job tasks on the host, cancel, audit | 65 checks, live |
| `gcp_requests` | local fakes for the token and Compute endpoints; request shapes compared with the Compute v1 discovery document | 77 checks, request shape only |
| `azure_requests` | local fakes for AAD, ARM and the retail price API; bodies and URLs compared with the Azure REST specs (Compute 2024-07-01, DiskRP 2024-03-02, Network 2024-05-01, Resources 2024-03-01, Subscriptions 2022-12-01) | 143 checks, request shape only |
| `rest_do_hetzner` | recorded `httpx` transport; bodies compared with the DigitalOcean OpenAPI and Hetzner `cloud.spec.json` schemas | 49 checks, request shape only |
| `rest_linode_vultr` | recorded `httpx` transport; Linode bodies compared with the Linode OpenAPI schema, Vultr with its SDK models | 177 checks, request shape only |

The acceptance flow was also driven by hand in a browser against the live API: add a custom host (local `sshd`) through the UI, scan and pin its key, test the connection, set up PostgreSQL and the DuckDB+dbt worker with the streamed log, query `postgres:<host>` from the SQL editor and from a SQL warehouse, run a job with a dbt task and a shell task on the host with streamed output, and list, launch, stop, start and terminate an instance against moto from the Instances page.

### Not verified

- No real AWS, Google, Azure, DigitalOcean, Hetzner, Linode or Vultr account was used. For Google, Azure and the four REST providers the proof is that the requests this code sends match the documented shapes and that the code parses documented-shape responses; whether a provider accepts them, quotas, organisation policies, real timing of long-running operations and real billing are unproven. Provider-specific unknowns (for example `pd-balanced` on Hyperdisk-only machine families, Azure Gen2 image support per size, Vultr firewall delete timing) surface as the provider's own error at launch.
- AWS: the Pricing API shape, profile-based authentication with a working profile, restricted IAM policies, and the real terminate wait were not exercised (moto terminates instantly and has no Pricing API; its prices therefore read "not published").
- Package installation through `apt` or `dnf` with `sudo -n` on Linux was not run (only macOS was available); the missing-binaries failure text is untested. `@reboot` persistence was not tested by rebooting.
- Windows hosts, restricted login shells and RSA or ECDSA host keys on real internet-facing servers.
