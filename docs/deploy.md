# Deploy and operate

This page takes Lakehouse Studio from a checkout to a server other people can use: install, production start, running as a service, a TLS reverse proxy, the sign-in checklist, backups, upgrades and a variable reference. It describes what the code in this repository does; the security reasoning is in `backend/SECURITY.md` and the sign-in details in `backend/app/auth/README.md`.

From the repository root, run `./install.sh --yes` and then `make start`. For a remote server, set the public API address before installing and configure TLS and sign-in before opening access.

## What runs

Two processes, and the launcher starts the rest.

```
browser --> reverse proxy (TLS)
              |-- API paths (see below)   -->  launcher (control-plane proxy)  :8000
              |                                  |--> environment instance "dev"   127.0.0.1:18001
              |                                  |--> environment instance "prod"  127.0.0.1:18002 ...
              `-- everything else         -->  Next.js (web app)               :3000
```

- **Web app**: Next.js, `next start` after `next build`. The browser calls the API directly at the address `NEXT_PUBLIC_API_URL` had when the app was built. There is no rewrite inside Next.js, so a reverse proxy has to send `/api` to the launcher.
- **Launcher**: `python -m app.env.launcher` (`backend/run.sh`). It authenticates every request, picks the environment from the `/__env/<slug>/` prefix, the `X-Lakehouse-Env` header or the `ls-env` cookie, and forwards to that environment's own API process. It streams request and response bodies (server-sent events work) and bridges WebSockets.
- **Environment instances** listen on loopback only, on the instance base port plus 1, 2, 3 and so on. Each environment has its own data, warehouse, schedulers and managed subprocesses (see `backend/app/env/README.md`).

## Requirements

| Need | Version | Used for |
| --- | --- | --- |
| uv | current | installs Python 3.13 and the backend dependencies |
| Node.js | 20.9 or newer (what the pinned Next.js asks for) | building and serving the web app |
| pnpm | the version in `frontend/package.json` (corepack can provide it) | frontend dependencies |
| Full JDK (including `javac`) | 17 or newer, optional | Spark and Unity Catalog features |
| xmlsec1 | optional | SAML single sign-on (`brew install xmlsec1`, `apt install xmlsec1`) |

`./install.sh --dry-run` checks all of this, prints install hints for macOS (brew) and Debian or Ubuntu (apt), and lists every step without running one.

## Install

```
./install.sh --yes
make start
```

The script runs `uv sync` in `backend/`, `pnpm install --frozen-lockfile` and `pnpm build` in `frontend/`, and installs the `lakehouse` command line tool with `uv tool install ./sdk` when `sdk/` is present. Running it again is safe. `--prefix DIR` puts the command line tool under `DIR/bin`; the application itself always runs from the checkout. The web app is built for `NEXT_PUBLIC_API_URL` (default `http://localhost:8000`), so on a server set it first:

```
NEXT_PUBLIC_API_URL=https://studio.example.com ./install.sh --yes
```

`make build` rebuilds the web app alone (it reads the same variable). The address is fixed at build time: change it, rebuild.

## Production start

```
make doctor                # check prerequisites and installation status
make start                 # background; logs in .run/start.log
make stop
make start-fg              # foreground, Ctrl-C stops (same script)
```

`scripts/start-prod.sh` is the production start path. It runs the launcher and `next start` side by side, passes every `LAKEHOUSE_*` variable through, and stops both when either exits, with a non-zero status so a service manager restarts them. It binds loopback by default and turns sign-in on unless you set `LAKEHOUSE_AUTH` yourself (the application's own default is off, for local development).

Fixed ports (change them with the variables below):

| Port | What | Variable |
| --- | --- | --- |
| 3000 | web app (`next start`) | `LAKEHOUSE_WEB_PORT` |
| 8000 | launcher, the address the browser calls | `LAKEHOUSE_API_PORT` |
| 18001 and up | environment instances, loopback only | `LAKEHOUSE_INSTANCE_BASE_PORT` (18000) |

Managed subprocesses of an environment (the AI gateway, MLflow, hosted apps and others) listen on loopback ports computed in `backend/app/paths.py`: a base port plus the environment's offset (0 for `dev`, then +1000, +2000 and so on).

Variables read by the script itself:

| Variable | Default | Meaning |
| --- | --- | --- |
| `LAKEHOUSE_BIND` | `127.0.0.1` | address of the launcher and the web app. Anything other than loopback needs a TLS proxy and `LAKEHOUSE_AUTH=enabled` (the launcher refuses a public bind with sign-in off) |
| `LAKEHOUSE_API_PORT` | `8000` | launcher port |
| `LAKEHOUSE_WEB_PORT` | `3000` | web port |
| `LAKEHOUSE_INSTANCE_BASE_PORT` | `18000` | environment instances use base+1, base+2, ... |
| `LAKEHOUSE_INGEST_MAX_PARALLEL` | `16` | the most concurrent chunk reads an administrator lets a database ingestion pipeline owner set (hard maximum 32); see `docs/ingestion.md` |
| `LAKEHOUSE_AUTH` | `enabled` in this script | see the checklist below |
| `LAKEHOUSE_RUN_DIR` | `<repo>/.run` | pid file (`lakehouse.pid`) |
| `LAKEHOUSE_ENV_FILE` | `~/.config/lakehouse-studio/env` | settings file, see below |

### Settings file

Instead of exporting variables in every unit file, put them in `~/.config/lakehouse-studio/env`, one `KEY=VALUE` per line (`#` comments, optional quotes). The start script reads it, a variable already set in the environment wins, and the same file works from a terminal, systemd and launchd:

```
LAKEHOUSE_HOME=/srv/lakehouse
LAKEHOUSE_ORIGINS=https://studio.example.com
LAKEHOUSE_PUBLIC_URL=https://studio.example.com
LAKEHOUSE_ALLOWED_HOSTS=studio.example.com
LAKEHOUSE_COOKIE_SECURE=1
```

Keep the file readable by the service user only (`chmod 600`).

## Run as a service

The command line tool installs the unit for you, from the templates in `deploy/` (one source, no copy inside the tool):

```
lakehouse service install      # writes the unit or agent, enables it and starts it
lakehouse service status
lakehouse service uninstall
```

On Linux it writes a systemd user unit to `~/.config/systemd/user/lakehouse-studio.service` (from `deploy/lakehouse-studio.service`); run `sudo loginctl enable-linger <user>` so it keeps running after you log out. On macOS it writes `~/Library/LaunchAgents/com.lakehouse.studio.plist` (from `deploy/com.lakehouse.studio.plist.template`) and loads it with launchctl. Both run `scripts/start-prod.sh` and restart it when it fails. Placeholders in the templates are `@REPO_DIR@`, `@HOME_DIR@`, `@DATA_HOME@` (becomes `LAKEHOUSE_HOME`), `@LOG_DIR@` and `@LABEL@`.

Doing it by hand on Linux, as a system-wide service for a dedicated user, is the same unit with `User=lakehouse`, `WantedBy=multi-user.target` and `/etc/systemd/system/` as the location:

```
sudo useradd --system --create-home --shell /usr/sbin/nologin lakehouse
sudo cp deploy/lakehouse-studio.service /etc/systemd/system/
# edit it: replace @REPO_DIR@ @HOME_DIR@ @DATA_HOME@, add User=lakehouse, change WantedBy to multi-user.target
sudo systemctl daemon-reload && sudo systemctl enable --now lakehouse-studio
journalctl -u lakehouse-studio -f
```

The service manager starts programs with a minimal `PATH`. The templates include `/usr/local/bin`, `/opt/homebrew/bin` (macOS) and `~/.local/bin`; if Node.js lives elsewhere (nvm, for instance) add its directory to the `PATH` line.

## Run user code in a sandbox

On Ubuntu 24.04, `./install.sh --ubuntu-extras --yes` uses sudo to install Java 17, PostgreSQL 16 and extensions, PgBouncer, pgBackRest, PostgREST, nftables and build tools. It leaves existing database services alone. On a fresh host, the packaged PgBouncer service stays masked so Studio can manage its own pools. Run the sandbox installer below separately as root.

Notebook kernels (Python and `%sh`), job Python and notebook tasks, hosted apps, model serving endpoints and package installs can run in a confined systemd unit instead of as the platform user. Without it they run as the platform user and can read the data directory, the signing key and the environment file, so install it before you give Editor or `apps.create` to anyone you would not trust with a shell on the server. The design and the reasons are in the [Security guide](/help/security-guide#code-execution-sandbox-the-mechanism-and-why-this-one).

What you need: Linux with systemd, root, Python 3 and a dedicated platform user. If systemd lacks native socket binding controls, including on Ubuntu 24.04, the installer requires Linux 6.7 or newer with Landlock ABI 4, a C compiler, static libc and matching Linux headers. It tests the TCP policy during installation. The optional loopback rules use `nft`.

```
# 1. See what it would change; nothing is written and root is not needed
deploy/sandbox/install-sandbox.sh --dry-run --service-user lakehouse --data-home /srv/lakehouse/data --app-dir /srv/lakehouse/app
# 2. Install it (prints the plan and the diff of /etc/lakehouse/sandbox.json first, then asks)
sudo deploy/sandbox/install-sandbox.sh --service-user lakehouse --data-home /srv/lakehouse/data --app-dir /srv/lakehouse/app
# 3. Check that every control really holds on this machine (creates and removes its own canary files and units)
sudo scripts/vm_sandbox_selftest.sh --python /srv/lakehouse/app/backend/.venv/bin/python
# 4. Let the platform pick up its new group membership, at a moment that suits you
sudo systemctl restart lakehouse-studio
```

The installer puts the helper in `/usr/local/lib/lakehouse-sandbox/`, its units in `/etc/systemd/system/` (`lakehouse-sandbox.socket`, the per-connection service, and two small units that keep the optional nftables rules attached to the sandbox slice), its policy in `/etc/lakehouse/sandbox.json`, and creates the group `lakehouse-sandbox` with the service user in it. It never restarts the platform. Running it again changes nothing that is already right, `--uninstall` removes it (the group stays), and the platform keeps working throughout: until the helper answers, `execution_sandbox` set to `auto` starts runs without isolation and says so.

The service unit shipped in `deploy/lakehouse-studio.service` sets `NoNewPrivileges=true`. That is fine: the platform never runs `sudo`. It connects to a unix socket (`/run/lakehouse-sandbox/helper.sock`, mode 0600, owned by the service user) that systemd hands to a root helper, and the helper starts the unit. A systemd user service works too, because only the user id matters.

After the restart open Settings, Code execution. It shows the state in plain words and which controls the host really enforces. Then decide `execution_sandbox`:

* `auto` (the default) is right for most installs: confined whenever the helper is installed, and refused (never silently unconfined) when it is installed but broken.
* `required` refuses every kernel, job Python task, hosted app, model serving endpoint and package install when the sandbox is missing or incomplete. Use it once the selftest passes.
* `best_effort` runs unconfined with the old resource limits when there is no helper. Use it only on a development machine.

`required` demands namespaces, cgroup limits and IP filtering. Hosted apps may bind TCP only on their assigned port. Landlock does not restrict UDP. Keep the nftables rules enabled to block external inbound traffic to sandbox sockets and restrict which loopback services apps can reach. Local processes can still connect to hosted apps directly. Apps that require authentication must check requests themselves.

Troubleshooting:

| Symptom | Likely cause and fix |
| --- | --- |
| Settings shows "Not sandboxed" with `auto` | the helper is not installed (`/run/lakehouse-sandbox/helper.sock` does not exist). Run the installer |
| "Code execution is turned off" for everyone | `required` (or `auto` with a half-working helper) and a control is missing. The settings page lists which; run `sudo scripts/vm_sandbox_selftest.sh` and read its first lines |
| Runs are refused right after the install with a sentence about the group | the platform has not been restarted since it joined `lakehouse-sandbox`; restart it |
| A kernel or app dies with exit code 226 | a mount or namespace could not be set up; `journalctl -u 'lakehouse-sandbox@*'` has the detail. Often a path in `/etc/lakehouse/sandbox.json` that does not exist on this host |
| A notebook cannot import a module the platform has | the sandbox gets the platform's Python environment read-only and nothing else. Install the package with `%pip` (see [Notebooks](/help/notebooks)) |
| A job or app cannot reach an internal service | by design: loopback, the host's own addresses and cloud metadata are blocked. Reach it through an address outside those ranges, or change `network_mode` on the settings page |

Not confined, on purpose: dbt runs, MCP stdio servers, document parsing and the managed sidecars (MLflow, Feast, Unity Catalog, PostgreSQL). They run as the platform user and are controlled by their own permissions; see the security guide. A model serving endpoint is confined: its scoring process is started through the sandbox as a unit of its own (`sandbox/serving/<id>` is its only writable directory), and its port needs no change to the nftables rules because the platform, not another sandbox, is the only caller.

## Reverse proxy and TLS

Put a TLS-terminating proxy in front and keep the launcher and the web app on loopback. Ready-made configurations, both for one host name:

- `deploy/Caddyfile.example`: automatic certificates, flushing for streams.
- `deploy/nginx.conf.example`: certificate paths from certbot, WebSocket upgrade, buffering off, a rate limit for the two public endpoints.

What both do:

| Path | Goes to |
| --- | --- |
| `/api/*`, `/mcp`, `/mcp/*`, `/__env/*`, `/oidc/*` | launcher, port 8000 |
| everything else | Next.js, port 3000 |

Requirements the proxy has to meet:

- **Streaming.** Notifications, dbt run logs and job output are server-sent events: do not buffer responses and allow long reads (the examples use one hour).
- **WebSockets.** Hosted apps are proxied under `/api/apps/<id>/proxy` and need the `Upgrade` and `Connection` headers passed through.
- **Body size.** Uploads are capped by the application (`LAKEHOUSE_MAX_UPLOAD_MB`, 4096 by default; JSON bodies `LAKEHOUSE_MAX_BODY_MB`, 32). The proxy must allow at least that, or lower both on purpose.
- **Rate limits.** `/api/webhooks/git/*` and `/api/sharing/delta/*` answer without a session by design. Limit them at the proxy (the nginx example does).
- **Forwarded headers.** Pass the public `Host` header on unchanged (Caddy's `reverse_proxy` does; nginx needs `proxy_set_header Host $host`, as the example has). The platform answers only to the host names it is configured with, and does not believe `X-Forwarded-Host`: a proxy that rewrites `Host` to an internal name needs that name in `LAKEHOUSE_ALLOWED_HOSTS` (see "Origins, hosts and cookies"). Send `X-Forwarded-Proto` and `X-Forwarded-For` (Caddy does both by itself; nginx must set `X-Forwarded-For $remote_addr`, which replaces what the visitor sent, not `$proxy_add_x_forwarded_for`, which keeps it). The application takes the client address and the scheme from these headers only when the request comes from a trusted proxy (see "Client address" below); from anyone else they are ignored.
- **Same host name.** With the web app and API on one host, the browser sends cookies without cross-site rules and `NEXT_PUBLIC_API_URL` equals the site address. Using two host names works too: build with the API address, list the web origin in `LAKEHOUSE_ORIGINS`, set `LAKEHOUSE_API_PUBLIC_URL` (or `LAKEHOUSE_ALLOWED_HOSTS`) to the API host so the platform answers to it, and expect cookies to need `SameSite` care.

The web app already sends its own security headers (CSP, frame options, HSTS in production builds). The CSP allows connections to the origin of `NEXT_PUBLIC_API_URL` only.

### Client address

The sign-in throttles, first-run setup, password recovery, the API rate limits, the account IP access lists, API token address lists and Delta Sharing recipient lists all use one client address, worked out by `backend/app/clientip.py`. It is the TCP peer, unless that peer is a trusted proxy that names the caller. A client cannot choose its own address, because the header is believed only when the TCP peer is trusted. Notebooks, jobs and apps on the server reach the API from 127.0.0.1, so an ALLOW list should include it when they must keep working.

| Setting | Why |
| --- | --- |
| `LAKEHOUSE_TRUSTED_PROXIES` | the IP addresses or networks (comma separated) whose requests may name another client. Default `127.0.0.1,::1`, which is a reverse proxy on the same machine. Add the proxy's address if it runs elsewhere |
| `LAKEHOUSE_TRUSTED_PROXY_HEADER` | `X-Forwarded-For` (default): the last entry that is not itself a trusted proxy is the caller. `CF-Connecting-IP`: Cloudflare's single address for the visitor. Use it only when nothing but Cloudflare can reach the proxy, because otherwise a client could send that header itself |

An unparseable header leaves the TCP peer as the address. Invalid values stop the launcher at start. The launcher runs uvicorn with `proxy_headers` off, so nothing else rewrites the address (uvicorn's `FORWARDED_ALLOW_IPS` and `--forwarded-allow-ips` have no effect on it; use the two settings above). The throttles and lists are kept in memory per process.

### Behind Cloudflare

Without any setup, every visitor looks like a Cloudflare address, so sign-in throttles and allow-lists are shared by everybody. The recommended setup is Cloudflare in front of Caddy on the same machine:

1. In `deploy/Caddyfile.example`, uncomment the global options block (`servers { trusted_proxies static <Cloudflare ranges> client_ip_headers CF-Connecting-IP }`, or `trusted_proxies cloudflare` with the third-party module `caddy-cloudflare-ip`) and the line `header_up X-Forwarded-For {client_ip}` in the API `reverse_proxy` block. Caddy then names the visitor only when the request really comes from Cloudflare, and the application reads it from `X-Forwarded-For`.
2. Keep `LAKEHOUSE_TRUSTED_PROXIES` at its default (Caddy is on loopback) and leave `LAKEHOUSE_TRUSTED_PROXY_HEADER` unset.
3. Restrict the origin. A caller who learns the origin address could otherwise bypass Cloudflare, with its protections and its rate limits. Either allow 80 and 443 only from Cloudflare's published ranges, for example with ufw:

```bash
for ip in $(curl -fsS https://www.cloudflare.com/ips-v4; echo; curl -fsS https://www.cloudflare.com/ips-v6); do
  sudo ufw allow from "$ip" to any port 80,443 proto tcp
done
sudo ufw delete allow 80/tcp   # then remove the rules that open 80 and 443 to everyone
sudo ufw delete allow 443/tcp
```

   Or turn on Cloudflare Authenticated Origin Pulls and let Caddy require the client certificate (the commented `tls { client_auth { ... } }` block in the example).

Re-run the loop when Cloudflare changes its ranges (https://www.cloudflare.com/ips/). Setting `LAKEHOUSE_TRUSTED_PROXY_HEADER=CF-Connecting-IP` is only for a proxy that passes Cloudflare's header through untouched, and only when step 3 is in place. With nginx, restore the visitor first with `real_ip_header CF-Connecting-IP` (see the comment in `deploy/nginx.conf.example`).

## Public landing page

With sign-in on, a visitor who has no session cookie sees the public Forewarden page at `/` (it is also served at `/forewarden`), and a signed-in person gets the app at `/` as before. The web server decides this from the request, so it has to see `LAKEHOUSE_AUTH=enabled`: `scripts/start-prod.sh` exports it to both processes, and a service that starts `next start` by hand must set it too. With sign-in off, `/` is always the app. The page makes no signed-in API calls and loads nothing from other origins, so the content security policy is unchanged.

- **Do not cache HTML for `/` at a CDN or proxy.** The same address returns the landing page without a session cookie and the app with one. Cloudflare's default rules do not cache HTML; a "cache everything" rule for the home address would hand one visitor's answer to another.
- **Public address.** The canonical link, share image, sitemap, `robots.txt` and structured data use `NEXT_PUBLIC_SITE_URL`, then `LAKEHOUSE_PUBLIC_URL`, then the origin of `NEXT_PUBLIC_API_URL` behind a shared reverse proxy. A local API address defaults the web address to `http://localhost:3000`. If the web app uses a different address or port, set `NEXT_PUBLIC_SITE_URL` when running `make build`.
- **Requests.** The form on the page sends requests to `/api/access-requests`; an account admin turns it on in Account console, Settings, Access requests (it is off by default) and reviews requests under Access requests. See the Access requests page in Help.
- **Switching it off.** `LAKEHOUSE_PUBLIC_SITE=off` removes the public site: `/` sends a visitor without a session to the sign-in page, `/forewarden`, the sitemap and the request-access form answer 404, `robots.txt` disallows everything, `POST /api/access-requests` answers 404 and the sign-in page hides its request-access link. `/logging-notice` stays. It is read at run time (no rebuild), by the web server and by the API, and is `on` when unset.

## Origins, hosts and cookies

| Setting | Why |
| --- | --- |
| `LAKEHOUSE_ORIGINS` | the exact browser origin of the web app, for example `https://studio.example.com` (several, comma separated). Cookie requests from any other origin get 403, and CORS allows only these. Default `http://localhost:3000`. `*` and `null` are ignored |
| `LAKEHOUSE_PUBLIC_URL` | the web app's public address: used for links in emails and redirects after sign-in, and it makes the session cookie `Secure` when it starts with `https://`. Defaults to the first origin |
| `LAKEHOUSE_API_PUBLIC_URL` | the API's public address when it differs from the address the request used: OIDC redirect URI, SAML URLs, webhook URLs shown in the UI |
| `LAKEHOUSE_ALLOWED_HOSTS` | extra host names the platform answers to (comma separated, names only, no scheme or port), with sign-in on and off. Loopback and the host names of the origins and public URLs are always allowed. Any request with another `Host` header, public pages and health checks included, is refused with 400 and a message that names this setting |
| `LAKEHOUSE_COOKIE_SECURE` | `1` forces the `Secure` flag on cookies. They are also `Secure` for https requests and whenever the public URL is https, which covers a proxy that terminates TLS |

**Required in production.** The platform no longer takes the address people use from the request's `Host` header. Set `LAKEHOUSE_ORIGINS` and `LAKEHOUSE_PUBLIC_URL` to the public address of the web app (for example `https://studio.example.com`, the same value in the settings file and in the Caddy or nginx example), and `LAKEHOUSE_ALLOWED_HOSTS` for every other name that reaches the launcher (an internal DNS name, a load balancer, a monitor). A fresh install on `localhost` needs none of them. Without them, a platform behind Caddy answers every request for its public name with 400 "host name this server is not set up to answer to".

**Why.** The check that stops another site from using a signed-in person's cookie compares the request's `Origin` with the configured origins and with the request's own address. The own address is trusted only when the `Host` header is one of the configured names, so a request that forges `Host: evil.example` next to `Origin: http://evil.example` is refused (400) instead of passing as same-origin. Links in emails and notifications are always built from `LAKEHOUSE_PUBLIC_URL`, never from a header.

**First run on a LAN address.** Opening the platform at `http://192.168.1.5:8000` (or any name nobody configured) with sign-in on answers 400 until that name is allowed. Set `LAKEHOUSE_ALLOWED_HOSTS=192.168.1.5` for API calls from scripts, and, for the web app on that machine's address, `LAKEHOUSE_ORIGINS=http://192.168.1.5:3000` (which allows the host as well) with the web app built for `NEXT_PUBLIC_API_URL=http://192.168.1.5:8000`. The setup code is still required from another machine.

## Sign-in checklist

`backend/SECURITY.md` has the threat model. Before anyone but you uses the workspace:

1. **Turn sign-in on.** `LAKEHOUSE_AUTH=enabled` (the start script does it for you). With it off, every caller is the workspace owner and no role, ACL or data policy separates anyone.
2. **Serve over TLS** behind the reverse proxy above, and set `LAKEHOUSE_ORIGINS` and `LAKEHOUSE_PUBLIC_URL` to the public address and `LAKEHOUSE_ALLOWED_HOSTS` to any other name that reaches the launcher (required: any other `Host` gets 400).
3. **Create the owner.** The first visit shows the setup page, where the owner enters their own full name, their own email and a password. The email is the sign-in name from then on (it is lower-cased, must be a real address, and cannot be `name@localhost`, `.local` or `.invalid`). The placeholder account a new install starts with, named after the operating system user of the service (for example `lakehouse@localhost`), takes that name and email and is never shown to anyone. From a browser on the server itself no code is needed. From anywhere else, or through a proxy (any `X-Forwarded-*` header), enter the setup code: the contents of `<LAKEHOUSE_HOME>/control/setup_code` (the launcher logs the path as "First-run setup is pending"), or the value of `LAKEHOUSE_SETUP_CODE` if you set one. Setup is refused once an owner exists. The owner can change their email later under Settings, User, Profile (a confirmation link goes to the new address when a mail server is set up, otherwise the password is asked).
4. **Run as a dedicated OS user** that owns the data directory (mode 700) and nothing else. Give the Editor role to people you would trust with code that runs on the server: until the execution sandbox is installed, notebooks and jobs run as the platform user and can read everything in the data root. Hosted apps and `%sh` cells need their own permissions (`apps.create`, `shell.execute`), held by Owner and Admin only; add them to a custom role for the few people who need them.
5. **Block link-local and private ranges for outbound traffic** from the host (169.254.0.0/16 and your internal ranges) and keep `LAKEHOUSE_FETCH_ALLOW_HOSTS` to hosts that must be private.
6. **Rate limit** the webhook receiver and the Delta Sharing endpoint at the proxy.
7. **Client address behind a proxy.** Keep `LAKEHOUSE_TRUSTED_PROXIES` to the proxy's address (default: loopback). Behind Cloudflare, follow "Behind Cloudflare" above, and set `LAKEHOUSE_TRUSTED_PROXY_HEADER=CF-Connecting-IP` only if nothing but Cloudflare can reach the proxy.
8. **Restrict what holds credentials:** add ACLs to apps, MCP servers, Git credentials and jobs' owners that hold them.
9. **Back up** the data directory and the control directory together, and ship audit rows to storage you cannot edit.
10. **Optional:** SAML or OIDC single sign-on (see `/help/sso-setup`), second factors for administrators. Single sign-on and the token policy are changed by account admins only.

If you lock yourself out, from a shell on the server with the same `LAKEHOUSE_HOME` as the service: `cd backend && .venv/bin/python -m app.auth.recover` sets a new owner password (add `--user EMAIL --reset-mfa` to clear a second factor). Use the email the owner entered during setup.

## Managed PostgreSQL services

Compute > Managed PostgreSQL runs a managed PostgreSQL cluster inside the application's data directory and fronts it with optional services. The application starts, supervises and stops them; nothing is a system service.

| Service | Program | Port (plus the environment's port offset and the instance's slot) | Listens on |
| --- | --- | --- | --- |
| PostgreSQL | `postgres` (PG16 from the `postgresql` package) | 54329 | 127.0.0.1 |
| Connection endpoint | `pgbouncer` | 54360 | 127.0.0.1, or the address in `LAKEHOUSE_PG_PUBLIC_BIND` after an administrator exposes it |
| Data API | `postgrest` | 54390 | 127.0.0.1; reached only through `/api/lakebase/<instance>/rest/`, which needs a session or an API token |
| Backups | `pgbackrest` (no port) | none | local repository under the data directory by default |

The slot is 0 for the primary instance and 1 to 15 for clones restored from a backup. Packages and exact steps for the Ubuntu server (the same file lists the commands) are in `deploy/postgres-packages.md`:

```
sudo apt install postgresql-16-pgvector postgresql-16-postgis-3 postgresql-16-cron pgbackrest pgbouncer
sudo systemctl disable --now pgbouncer     # the application runs its own PgBouncer per instance
# PostgREST has no Ubuntu package: download the static release, check its sha256, install /usr/local/bin/postgrest (see the file)
```

The Overview tab of Managed PostgreSQL lists each program as found or missing with its version, and a feature whose program is missing says what to install instead of offering a button that cannot work. Install only what you use.

- **PostgreSQL and the contrib extensions** need only the packages that are already installed (`postgresql`, `postgresql-contrib`). The `postgresql` service stays disabled; the application uses its own cluster.
- **External access is off.** The endpoint listens on loopback. To let other machines connect, set `LAKEHOUSE_PG_PUBLIC_BIND` in the service environment, restart, then in the Connect tab require TLS, give at least one credential an allow-list and expose the endpoint (typed confirmation, audited). Open the firewall for the clients' network only, for the PgBouncer port shown on the tab, for example `sudo ufw allow from 203.0.113.0/24 to any port 54360 proto tcp`. Never open the PostgreSQL or PostgREST port. Raw PostgreSQL exposure without TLS and an allow-list is not supported: the endpoint refuses to open without them and returns to loopback if they stop holding.
- **PgBouncer 1.22** (the Ubuntu 24.04 package) cannot disconnect a client whose address was removed from an allow-list; revoked, expired and rotated credentials still lose access at once. Install PgBouncer 1.24 or newer for full behaviour.
- **Backups** go to the same disk by default. Use an S3, Azure, Google Cloud Storage or SFTP repository for protection from losing the machine, and keep the repository passphrase elsewhere. Back up each environment’s data directory (including `lakebase/secret.key`) as described below; a copy without the key cannot unseal the Data API, TLS or repository secrets.
- **Stopping and deleting.** PostgreSQL clusters run detached from the application, so they keep serving across an application restart (stop one from the Overview tab when you want it down). Deleting an environment together with its data shuts its clusters down first; deleting it and keeping the data leaves them running, so stop them from Managed PostgreSQL before you delete.

## Backups

State lives under `LAKEHOUSE_HOME` (default `backend/data`): the control directory (`control/`: sign-in data, sessions, environment definitions, signing keys), one directory per environment (`envs/<slug>/`, and the original workspace in the root of the home) and logs. The DuckDB warehouse and dbt project of the original workspace live in the home as well when `LAKEHOUSE_HOME` is set.

- The Operations area has built-in backups (see "Backups and restore" in `backend/app/ops/README.md`). Archives made there can be encrypted with a passphrase; `LAKEHOUSE_BACKUP_PASSPHRASE` supplies it when decrypting without a prompt (`python -m app.ops.backup_crypto decrypt`). Use them when they cover what you need, and still copy the home directory as described below for a full backup.
- For a full file copy, follow [Backups and restore](/help/operations#backups-and-restore). Stop managed clusters separately before stopping the application. With no path overrides, copy `backend/data/`, `backend/warehouse.duckdb` and `backend/dbt_project/` together. If you set `LAKEHOUSE_HOME`, the warehouse and dbt project default to paths inside it. Include any separately configured storage paths.
- Keep `control/` and the environment directories from the same moment: sealed secrets in an environment (`secret.key` files) must travel with the databases that use them.
- Store backups with the same care as the data root: they contain `auth_secret`, vault keys and password hashes.
- **AI content keys.** Chats, runs and traces of Vyx, the Playground and agents are encrypted, and their keys live in `control/aiprotect/` (the keyring per environment, `master.json`, `provider.json` and the vault key), or under `LAKEHOUSE_CONTROL_DIR` when you set it. The archives made in the Operations area and a copy of an environment's directory hold only the encrypted content, so they are unreadable without that folder. Copy the whole control directory with the data, keep both from the same moment, and also export a **recovery bundle** (Settings, AI governance, Encryption) and store it offline with its passphrase. To restore on another machine, restore the control directory (with an external key service configured, that machine must reach the same key), or import the bundle, which does not depend on the key service. Details in [AI governance and data protection](/help/ai-governance#backup-and-restore-with-keys).
- Test a restore on an isolated host before you need it. Install the same version, restore the files and ownership using the same path settings, start the platform and check sign-in, queries and encrypted content.

## Upgrade

1. Review the release notes. Complete any [Managed PostgreSQL backups](/help/managed-postgresql#backups-and-recovery) and stop managed clusters.
2. Run `make stop` or `lakehouse service stop`, then take a full file backup as described above.
3. Update the checkout without overwriting the saved state.
4. Run `./install.sh --yes` with the same `NEXT_PUBLIC_API_URL` as before.
5. Run `make start` or `lakehouse service start`. Schema migrations run at startup.
6. Check `make doctor` and `/api/health`. To roll back, stop the application and restore both the previous version and its matching data backup.

## Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| Pages load, every API call fails or the browser says it could not reach the API | the web app was built for another API address. Set `NEXT_PUBLIC_API_URL` to the public address and run `make build` again |
| 403 "origin not allowed" after sign-in or on any change | the browser origin is not in `LAKEHOUSE_ORIGINS` (scheme, host and port must match exactly) |
| 400 "host name this server is not set up to answer to" | the `Host` header of the request is not a configured name. Add the name to `LAKEHOUSE_ALLOWED_HOSTS` (or set `LAKEHOUSE_ORIGINS` and `LAKEHOUSE_PUBLIC_URL` to the public address) and restart. Check that the proxy passes `Host` on unchanged; the launcher log lists the names it accepts ("Host names this platform answers to") |
| Signing in works but the next request is signed out | the cookie is `Secure` and the page is plain http, or the proxy rewrites the host. Use https end to end, or sign in on `localhost` for a local test |
| Launcher exits at start with "refusing to listen" | `LAKEHOUSE_BIND` is not loopback and `LAKEHOUSE_AUTH` is `disabled`. Turn sign-in on or bind `127.0.0.1` |
| Setup page asks for a code | you opened it from another machine or through a proxy. Read `control/setup_code` in the home directory, or set `LAKEHOUSE_SETUP_CODE` |
| The owner shows as `name@localhost` after an upgrade | that install finished setup before owners entered their own email. Sign in, open Settings, User, Profile and change the email |
| Live logs, notifications or job output arrive in bursts | the proxy buffers responses. Use the settings in the example configurations |
| 502 or "environment is starting" right after a start | the environment instance is still booting. Wait a few seconds; `logs` are in `<home>/logs/<env>.log` |
| `address already in use` | another process holds 3000, 8000 or the instance ports; change them with the port variables, or `make stop` |
| Node or uv not found under the service manager | its `PATH` is minimal. Add their directories to the `PATH` line of the unit |
| Spark or Unity Catalog features fail to start | Java 17 or newer is missing (`make doctor`) |
| SAML connection cannot be enabled | `xmlsec1` is not installed |

`make doctor` reports missing prerequisites and the install state in one pass.

## Environment variables

Every `LAKEHOUSE_*` variable the code reads, with the file that reads it. "unset" means the feature is off or the value is derived. The web app additionally reads `NEXT_PUBLIC_API_URL` at build time and `NODE_ENV`; the tracing code also honours the standard `OTEL_EXPORTER_OTLP_ENDPOINT`.

### Sign-in, network and security

| Name | Default | Meaning | Source |
| --- | --- | --- | --- |
| `LAKEHOUSE_AUTH` | `disabled` (the production start script sets `enabled`) | `enabled` enforces sign-in, `disabled` makes every caller the workspace owner | `backend/app/auth/config.py` |
| `LAKEHOUSE_ORIGINS` | `http://localhost:3000` | exact browser origins allowed for cookie requests and CORS | `backend/app/auth/config.py` |
| `LAKEHOUSE_PUBLIC_URL` | first origin | public address of the web app | `backend/app/auth/config.py` |
| `LAKEHOUSE_API_PUBLIC_URL` | the address of the request | public address of the API for links handed to outsiders | `backend/app/auth/config.py` |
| `LAKEHOUSE_ALLOWED_HOSTS` | unset | extra Host names the platform answers to, sign-in on or off (other Hosts get 400) | `backend/app/auth/config.py` |
| `LAKEHOUSE_COOKIE_SECURE` | unset | `1` forces the `Secure` cookie flag | `backend/app/auth/config.py` |
| `LAKEHOUSE_SETUP_CODE` | random, kept in `control/setup_code` | fixed first-run setup code for setup from another machine | `backend/app/auth/config.py` |
| `LAKEHOUSE_PUBLIC_SITE` | `on` | `off` turns the public landing page, its sitemap, the request-access form and `POST /api/access-requests` off and sends signed-out visitors to the sign-in page; anything other than `off` leaves it on | `frontend/src/proxy.ts`, `backend/app/auth/config.py` |
| `LAKEHOUSE_AUTH_DIR` | the data root (the control directory under the launcher) | where the signing key and setup code live | `backend/app/auth/config.py` |
| `LAKEHOUSE_IDENTITY_DB` | the settings database (the control directory's `identity.sqlite` under the launcher) | shared identity database | `backend/app/stores/settings.py` |
| `LAKEHOUSE_SAML_ALLOW_PRIVATE_HOSTS` | unset | `1` lets SAML metadata be fetched from loopback and private hosts | `backend/app/auth/saml.py` |
| `LAKEHOUSE_FETCH_ALLOW_HOSTS` | unset | comma or space separated hosts, IPs and CIDRs that outbound connections (the source of a Managed PostgreSQL subscription included) may reach even though they are private | `backend/app/netsafe.py` |
| `LAKEHOUSE_GIT_MAX_CLONE_MB` | `1024` | most MB a Git folder clone may write (objects and working tree together) before it is stopped and removed; a clone also stops after 180 seconds or 200,000 files | `backend/app/git/ops.py` |
| `LAKEHOUSE_ALLOW_UNSANDBOXED_SKILLS` | unset | `1` lets skill Python run without the sandbox | `backend/app/agents/skills.py` |
| `LAKEHOUSE_MAX_BODY_MB` | `32` | size cap for JSON, form and text request bodies | `backend/app/limits.py` |
| `LAKEHOUSE_MAX_UPLOAD_MB` | `4096` | size cap for every other request body (uploads) | `backend/app/limits.py` |
| `LAKEHOUSE_PAGE_TOKEN_TTL_SECONDS` | `3600` | how long a `page_token` handed out by a list route stays valid (1 second to 7 days; an expired token is a 400 and the client starts the list again), see [REST conventions](/help/rest-conventions) | `backend/app/pagination.py` |
| `LAKEHOUSE_MAX_INSTALL_MB` | `2048` | most MB of data files one Marketplace install of a shared table may copy (413 over it, before the download and while it streams) | `backend/app/limits.py` |
| `LAKEHOUSE_MAX_INSTALL_ROWS` | `50000000` | most rows one Marketplace install may copy | `backend/app/limits.py` |

### Locations and environments

| Name | Default | Meaning | Source |
| --- | --- | --- | --- |
| `LAKEHOUSE_HOME` | `backend/data` | base directory of the original workspace, `envs/`, `control/` and `logs/` | `backend/app/paths.py` |
| `LAKEHOUSE_CONTROL_DIR` | `<home>/control` | control-plane state shared by every environment | `backend/app/paths.py` |
| `LAKEHOUSE_DATA_ROOT` | `LAKEHOUSE_HOME` | one environment's state directory (set by the launcher per instance) | `backend/app/paths.py` |
| `LAKEHOUSE_DUCKDB_FILE` | `backend/warehouse.duckdb` | the environment's DuckDB warehouse (set by the launcher per instance) | `backend/app/paths.py` |
| `LAKEHOUSE_DBT_DIR` | `backend/dbt_project` | the environment's dbt project (set by the launcher per instance) | `backend/app/paths.py` |
| `LAKEHOUSE_ENV` | unset | slug of the environment a process serves; unset means a plain single workspace | `backend/app/paths.py` |
| `LAKEHOUSE_PORT_OFFSET` | `0` | added to every managed-subprocess port of an environment | `backend/app/paths.py` |
| `LAKEHOUSE_AI_DB` | `<data root>/ai.sqlite` | AI store path (also handed to the gateway process) | `backend/app/stores/ai.py` |
| `LAKEHOUSE_DOCS_DIR` | `docs/` at the repository root | directory the Help center reads documents from | `backend/app/helpdocs.py` |


### Limits, runtime and operations

| Name | Default | Meaning | Source |
| --- | --- | --- | --- |
| `LAKEHOUSE_SQL_TIMEOUT_SECONDS` | `1800` | statement timeout of the DuckDB engine | `backend/app/engines/duckdb_engine.py` |
| `LAKEHOUSE_DUCKDB_MEMORY_LIMIT` | unset (DuckDB default, 80% of the machine's memory) | memory limit of each environment's DuckDB engine, for example `8GB` or `60%`. It applies per environment process | `backend/app/engines/duckdb_engine.py` |
| `LAKEHOUSE_DUCKDB_THREADS` | unset (every core) | threads of the DuckDB engine | `backend/app/engines/duckdb_engine.py` |
| `LAKEHOUSE_DUCKDB_TEMP_DIR` | unset (next to the database file) | absolute directory where DuckDB spills what does not fit in memory, ideally on the data disk | `backend/app/engines/duckdb_engine.py` |
| `LAKEHOUSE_WAREHOUSE_LOCK_TIMEOUT` | `120` | seconds to wait for the warehouse file lock | `backend/app/engines/duckdb_engine.py`, `backend/app/env/clone.py` |
| `LAKEHOUSE_EXPORT_MAX_ROWS` | `1000000` | default and ceiling of rows in a result export | `backend/app/routers/export.py` |
| `LAKEHOUSE_WORKERS` | `1` | API processes per environment: the primary plus fronts that serve the reads and small writes listed in `app/env/routing.py`; read by the control plane; about 1.1 GB each (docs/scale.md) | `backend/app/workers.py` |
| `LAKEHOUSE_WORKER_ROLE` | `primary` | set by the control plane for the front processes (`front`); never set it by hand | `backend/app/workers.py` |
| `LAKEHOUSE_API_THREADS` | `2` | threads for light blocking work in each API process | `backend/app/concurrency.py` |
| `LAKEHOUSE_API_ENGINE_SLOTS` | `2` | requests that run SQL or read a table at once in one API process, for their first second | `backend/app/concurrency.py` |
| `LAKEHOUSE_API_LONG_SLOTS` | half the cores, at least `4` | engine requests that run longer than `LAKEHOUSE_API_FAST_SECONDS` that may run at once in one process | `backend/app/concurrency.py` |
| `LAKEHOUSE_API_FAST_SECONDS` | `1` | how long an engine request holds a fast place before it takes a long one | `backend/app/concurrency.py` |
| `LAKEHOUSE_API_IO_SLOTS` | `16` | requests that wait on a model or a remote service at once in one process | `backend/app/concurrency.py` |
| `LAKEHOUSE_MAX_INFLIGHT` | cores times 8, between `64` and `256` | requests the control plane forwards to one environment at once; `0` turns the gate off | `backend/app/admission.py` |
| `LAKEHOUSE_QUEUE_MAX` | `max(256, 8 x LAKEHOUSE_MAX_INFLIGHT)` | requests that may wait for a place; more are answered 503 with `Retry-After` | `backend/app/admission.py` |
| `LAKEHOUSE_QUEUE_WAIT_SECONDS` | `10` | how long a request waits for a place before 503 with `Retry-After` | `backend/app/admission.py` |
| `LAKEHOUSE_MAX_INFLIGHT_PER_USER` | `32` | requests of one person in flight or waiting; the next is answered 429 with `Retry-After` | `backend/app/admission.py` |
| `LAKEHOUSE_MAX_STREAMS` | `20000` | open notification streams the control plane holds (own connection pool) | `backend/app/env/proxy.py` |
| `LAKEHOUSE_SIGNIN_SLOTS` | the cores, at most 16 | password hashes that run at once (32 MiB each) | `backend/app/auth/hashgate.py` |
| `LAKEHOUSE_SIGNIN_MEMORY_MB` | `512` | memory budget for password hashes; bounds the slots | `backend/app/auth/hashgate.py` |
| `LAKEHOUSE_SIGNIN_WAIT_SECONDS` | `20` | how long a sign-in waits for a hash slot before 503 with `Retry-After` | `backend/app/auth/hashgate.py` |
| `LAKEHOUSE_WAREHOUSE_LINGER_SECONDS` | `20` | seconds the DuckDB warehouse stays open after its last statement; `0` closes it at once | `backend/app/engines/duckdb_engine.py` |
| `LAKEHOUSE_KERNEL_CELL_TIMEOUT` | `600` | wall-clock seconds per notebook cell | `backend/app/kernel/manager.py` |
| `LAKEHOUSE_KERNEL_CELL_CPU` | `1200` | CPU seconds per cell | `backend/app/kernel/manager.py` |
| `LAKEHOUSE_KERNEL_CPU_LIFETIME` | `14400` | CPU seconds a kernel process may use in total | `backend/app/kernel/manager.py` |
| `LAKEHOUSE_KERNEL_MEMORY_MB` | `4096` | resident memory of a kernel process group | `backend/app/kernel/manager.py` |
| `LAKEHOUSE_SANDBOX_SOCKET` | `/run/lakehouse-sandbox/helper.sock` | where the platform finds the sandbox helper (see Run user code in a sandbox) | `backend/app/sandbox/systemd_runner.py` |
| `LAKEHOUSE_SANDBOX_GROUP` | `lakehouse-sandbox` | the group that owns sandbox workspaces; must match `sandbox_group` in `/etc/lakehouse/sandbox.json` | `backend/app/sandbox/workspace.py` |
| `LAKEHOUSE_EXECUTION_SANDBOX` | `auto` | the `execution_sandbox` mode (`auto`, `required`, `best_effort`) of every environment that has not saved a sandbox policy; a saved policy wins. `provision.sh` sets `required` | `backend/app/sandbox/store.py` |
| `LAKEHOUSE_KERNEL_MAX_PER_USER` | `5` | live kernels per user | `backend/app/kernel/manager.py` |
| `LAKEHOUSE_KERNEL_MAX_TOTAL` | `64` | live kernels per environment | `backend/app/kernel/manager.py` |
| `LAKEHOUSE_APPS_MAX_RUNNING` | `20` | hosted apps running at once | `backend/app/apps/manager.py` |
| `LAKEHOUSE_DOCINTEL_PLUGINS` | empty | comma separated Python modules that register extra Document Intelligence engines (each exposes `register(registry)`) | `backend/app/docintel/builtin.py` |
| `LAKEHOUSE_DOCINTEL_WORKER_MAX_RSS_MB` | `4096` | memory a Document Intelligence parser process may use before it is stopped and replaced | `backend/app/docintel/parse/worker.py` |
| `LAKEHOUSE_DOCINTEL_WORKER_IDLE_SECONDS` | `600` | idle time after which a warm parser process exits | `backend/app/docintel/parse/workers.py` |
| `LAKEHOUSE_LOG_FORMAT` | `text` | `json` writes one JSON object per log line | `backend/app/ops/tracing.py` |
| `LAKEHOUSE_RELEASE` | version in `backend/pyproject.toml` | the release name Diagnostics stores with every error, so an issue can show the release it appeared in and a resolved issue that returns on a newer release is flagged as regressed (use a git tag or build number) | `backend/app/diagnostics/failures.py` |
| `LAKEHOUSE_OTLP_ENDPOINT` | unset (falls back to `OTEL_EXPORTER_OTLP_ENDPOINT`) | OTLP/HTTP trace export endpoint | `backend/app/ops/tracing.py` |
| `LAKEHOUSE_BACKUP_PASSPHRASE` | unset (prompted) | passphrase for decrypting an encrypted backup non-interactively | `backend/app/ops/backup_crypto.py` |
| `LAKEHOUSE_VAPID_SUBJECT` | `mailto:admin@lakehouse.local` | contact claim sent with web push notifications | `backend/app/notify/push.py` |

### Integrations

| Name | Default | Meaning | Source |
| --- | --- | --- | --- |
| `LAKEHOUSE_AWS_ENDPOINT_URL` | unset | custom S3 or AWS endpoint (for example a local S3-compatible store) | `backend/app/cloud/providers/aws.py`, `backend/app/serverless/credentials.py` |
| `LAKEHOUSE_SERVERLESS_IMAGES` | `~/.cache/lakehouse-studio/serverless-images` | cache of local serverless worker images | `backend/app/serverless/local.py` |
| `LAKEHOUSE_SKY_BIN` | `sky` on `PATH`, else `~/.local/bin/sky` | the SkyPilot command | `backend/app/serverless/skypilot.py` |
| `LAKEHOUSE_PG_PASSWORD` | unset | password dbt reads for a managed remote Postgres (export it on any host that runs dbt against it) | `backend/app/cloud/bootstrap.py`, `backend/app/engines/remote_postgres.py` |
| `LAKEHOUSE_PG_PUBLIC_BIND` | unset (off) | IP address of a network interface (for example `0.0.0.0`) that a Managed PostgreSQL PgBouncer endpoint may listen on when an administrator exposes it from the Connect tab. Unset keeps every endpoint on 127.0.0.1. See "Managed PostgreSQL services" | `backend/app/lakebase/pooler.py` |
| `LAKEHOUSE_PG_TUNING_FILE` | unset | absolute path of a `postgresql.conf` fragment (server sizing) that every Managed PostgreSQL cluster includes when it starts; it must not set what the Managed PostgreSQL features write. `provision.sh` writes the tier's values there | `backend/app/lakebase/confd.py` |

### Command line tool and SDK (client side)

| Name | Default | Meaning | Source |
| --- | --- | --- | --- |
| `LAKEHOUSE_URL` | the profile's URL | server address | `sdk/lakehouse_sdk/config.py` |
| `LAKEHOUSE_ENV` | the profile's environment | environment slug sent with requests | `sdk/lakehouse_sdk/config.py` |
| `LAKEHOUSE_TOKEN` | the profile's token | API token | `sdk/lakehouse_sdk/config.py` |
| `LAKEHOUSE_CLIENT_ID` | the profile's `client_id` | OAuth client id of a service principal (used with `LAKEHOUSE_CLIENT_SECRET` when no token is set); the program fetches a one hour access token from `/oidc/v1/token` | `sdk/lakehouse_sdk/config.py`, `sdk/lakehouse_cli/main.py` |
| `LAKEHOUSE_CLIENT_SECRET` | the profile's `client_secret` | OAuth secret of that service principal | `sdk/lakehouse_sdk/config.py`, `sdk/lakehouse_cli/main.py` |
| `LAKEHOUSE_PROFILE` | the default profile | profile name | `sdk/lakehouse_sdk/config.py` |
| `LAKEHOUSE_CONFIG` | `~/.config/lakehouse/config.toml` | profile file path | `sdk/lakehouse_sdk/config.py` |
| `LAKEHOUSE_ROOT` | found next to the program or in the current folder | the checkout (the folder with `backend/run.sh`) that `lakehouse service` installs the service for; `--root` does the same | `sdk/lakehouse_cli/service.py` |
| `LAKEHOUSE_SOURCE_PASSWORD` | asked for without echo | password of the source PostgreSQL for `lakehouse lakebase replication subscription-create`; the server seals it in its vault and never returns it | `sdk/lakehouse_cli/lakebase.py` |

### Set by the platform for processes it starts (do not set these yourself)

| Name | Meaning | Source |
| --- | --- | --- |
| `LAKEHOUSE_API_URL` | where kernels, jobs and hosted apps reach their own environment through the launcher | `backend/app/paths.py`, `backend/app/env/manager.py` |
| `LAKEHOUSE_SQL_CALLBACK_URL`, `LAKEHOUSE_SQL_CALLBACK_TOKEN` | address and per-run credential a dbt run uses to call the document functions (`ai_extract`, ...) of its models back into the API | `backend/app/docintel/sqlfuncs/callbacks.py` |
| `LAKEHOUSE_PROXY_PID` | launcher process id; instances exit when it disappears | `backend/app/env/instance.py` |
| `LAKEHOUSE_API_SOCKET` | unix socket a sandboxed notebook kernel uses to reach the API (the platform forwards only the kernel's own request paths); set instead of `LAKEHOUSE_API_URL` inside a sandbox | `backend/app/kernel/worker.py`, `backend/app/sandbox/bridge.py` |
| `LAKEHOUSE_PARENT_PID` | parent process id for the AI gateway process | `backend/app/ai/litellm_hooks.py` |
| `LAKEHOUSE_APP_ID`, `LAKEHOUSE_APP_NAME`, `LAKEHOUSE_APP_PORT`, `LAKEHOUSE_BASE_PATH`, `LAKEHOUSE_APP_TOKEN` | identity, port, URL prefix and SQL token of a hosted app | `backend/app/apps/manager.py` |
| `LAKEHOUSE_RESOURCE_<KEY>` and `LAKEHOUSE_RESOURCE_<KEY>_PERMISSION` | the object bound to an app resource | `backend/app/apps/resources.py` |
| `LAKEHOUSE_JOB_PARAMETERS` | JSON job parameters for a serverless or remote run | `backend/app/serverless/worker/runner.py` |
| `LAKEHOUSE_WORKER_DB` | warehouse path of a serverless worker | `backend/app/serverless/local.py` |
| `LAKEHOUSE_SIDECAR_TOKEN`, `LAKEHOUSE_SERVE_MODEL_PATH`, `LAKEHOUSE_FEAST_REPO`, `LAKEHOUSE_FEAST_REGISTRY_TTL` | settings of the model serving and feature serving sidecars | `backend/app/ml/guard.py` |
| `LAKEHOUSE_API` | address used by the standalone verification scripts under `backend/app/cloud/verify` and `backend/app/serverless/verify` | `backend/app/cloud/verify/ssh_check.py` |

Variables read only by `scripts/start-prod.sh` are listed under Production start above.
