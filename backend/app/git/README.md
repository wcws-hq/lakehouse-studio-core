# Git folders

Repositories are cloned into `data_dir('git', 'repos')`, one folder per repo id. The API is `app/routers/git.py`
(`/api/git`), push webhooks are `app/routers/webhooks.py` (`/api/webhooks/git/<provider>/<repo-id>`).

| Module | Role |
| --- | --- |
| `credentials.py` | HTTPS tokens and SSH keys for GitHub, GitLab, Azure DevOps, Bitbucket and generic hosts. Fernet-encrypted (`vault.py`), masked in responses, bound to a host, handed to git through a one-shot askpass or `GIT_SSH_COMMAND`, never logged. |
| `ops.py` | Every git operation (clone, status, stage, commit, push, pull, merge, log, diffs, conflicts, files) through GitPython's command runner and the system git, with no hooks, prompts or credential helpers. |
| `service.py` | Repo lifecycle and notebooks: a notebook file opens in the editor through a linked workspace node under Workspace > Git folders and is written back to its file on every save. |
| `jobsource.py` | Job tasks with `config.source = {type: "git", repo_id, branch, path}`: a detached `git worktree` per task run, removed afterwards; the commit is stored on the run (`job_runs.git`). |
| `webhooks.py` | Signature checks (GitHub `X-Hub-Signature-256`, GitLab `X-Gitlab-Token`, generic HMAC), replay table, branch filters, delivery log, starts the linked jobs with trigger `git_push`. |

Security notes: every route that changes anything needs `catalog.write` (coarse gate `rbac.MANAGE_PERMISSIONS` and `routers/git.py::_writer`), on top of
the Git folder's access list; reads follow the folder's access list only. URLs may only be `https://`, `http://`, `ssh://`, `user@host:path` and, for admins,
`file://` or an absolute path; they may not embed credentials, start with `-`, use `git://` or any `transport::address` form (`ext::`, `fd::`). The host is resolved
through `app.netsafe` when the repository is added and again before every clone, fetch, pull and push: loopback, private, shared and unique-local addresses are refused
unless the server administrator lists the host in `LAKEHOUSE_FETCH_ALLOW_HOSTS` (the one allow-list of every outbound feature), and link-local and cloud metadata
addresses are never allowed. git is told to connect to the address that passed (`http.curloptResolve`, ssh `HostName`), redirects are not followed, and a refused host and
an unresolvable one get the same 422 text. Every git command runs with `base_env()`: no system or global git config, no hooks, credential helpers, submodule work or
transports beyond https, ssh and http (plus file for an admin's local repository). A clone runs in a scratch directory with a 180 second limit and a size cap
(`LAKEHOUSE_GIT_MAX_CLONE_MB`, default 1024 MB, and 200,000 files); a stopped clone leaves nothing behind. A credential is only sent to its own host and never
over plain http (except loopback); SSH uses a pinned `known_host` line when stored, otherwise accept-new in
`data/git/known_hosts`; TLS verification is never disabled. The webhook path is public (see `PUBLIC_PREFIXES` in
`app/auth/middleware.py`) and authenticated by the per-repo secret only. A credential can be attached to a repository by its
owner, by admins, or by anyone once the owner has shared it (`credentials.shared`); cloning from a path or `file://` URL
needs `admin.manage`. The receiver refuses a client address after 10 failed deliveries in a minute and stops logging
rejections for a repository after 20 (`webhooks.py`). The threat model and residual risks are in `backend/SECURITY.md` (penetration test of 2026-10-18).

Behaviour notes: file paths from the API are repo-relative and may not contain `..` or `.git`; a path whose real location
(after following symlinks) leaves the working tree is refused, and deleting or moving needs a non-empty path. Deleting
or moving a file removes the workspace notebook that mirrored it, and folders left empty are removed (git does not track
them). A branch with unmerged commits is only deleted with `?force=true`. A conflict where one side deleted the file is
resolved with `{"path", "remove": true}`. Git folders in the workspace tree are renamed and deleted on their own page, not
through the workspace tree.

Development note: `uvicorn --reload` watches `*.py` files, and cloned repos contain some. Start the dev server with
`--reload-dir app` so repo checkouts under `data/` do not restart it (a restart interrupts running jobs).
