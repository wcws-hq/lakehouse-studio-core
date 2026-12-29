# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run pip in the sandbox and turn the result into an environment (or a plain error).

`ensure_env` is the entry point for installs: policy check, cache lookup, build lock, pip run, post-install policy check of every installed distribution (pip cannot
filter transitive dependencies by itself), publish. `query` runs the read-only pip commands (`list`, `freeze`, `show`) against an environment. Both start pip with
`app.sandbox.launch(Spec(kind="pip", ...))`: no network inside, the package proxy (pkgproxy.py) on a unix socket as the only way out, the Python installation and the wheel
cache read-only, and a private run directory plus the build directory as the only writable places.

Output reaches the caller through `emit(stream, text)` as it is written (stream is "stdout" or "stderr"), capped at 200,000 characters per run, with credentials in any
address masked. A run that passes the policy's timeout, downloads more than `max_download_mb`, grows past `max_env_mb` or is cancelled is killed, and the error says which.
"""
import hashlib
import importlib.util
import logging
import os
import re
import secrets
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from packaging.utils import canonicalize_name

from app import sandbox
from app.sandbox import policy as sandbox_policy
from app.sandbox import workspace
from app.sandbox.packages import envs, pkgproxy, sources, wheels
from app.sandbox.packages import policy as pkg_policy
from app.sandbox.packages.requirements import Command, ReqSet, RequirementError, check_policy

log = logging.getLogger("lakehouse.sandbox")

MAX_OUTPUT_CHARS = 200_000
TAIL_CHARS = 6000
WATCH_INTERVAL = 0.5
SIZE_INTERVAL = 2.0
_MIB = 1024 * 1024
STDERR_MARK = "\x1e"
_CREDENTIALS = re.compile(r"(?<=://)[^/@\s:]+(?::[^/@\s]*)?@")

Emit = Callable[[str, str], None]


class PackageError(Exception):
    """An install that cannot proceed or failed. `str(e)` is a plain sentence for the person who ran it."""


class Cancelled(PackageError):
    pass


@dataclass
class Outcome:
    code: int
    tail: str = ""
    reason: str | None = None  # timeout | download | size | cancelled
    downloaded: int = 0
    refused: list[tuple[str, str]] = field(default_factory=list)
    unsandboxed: bool = False


def _nothing(_stream: str, _text: str) -> None:
    return None


def _mask(text: str) -> str:
    """Output as shown to the person: credentials in addresses and the server's data directory (build and cache paths pip prints) are hidden."""
    root = str(workspace.sandbox_root())
    return _CREDENTIALS.sub("***@", text.replace(root, "<server>/sandbox").replace(os.path.realpath(root), "<server>/sandbox"))


def pip_wheel() -> str:
    """The pip the sandbox runs: '' when the Python environment has its own pip, else the wheel Python bundles for ensurepip (importable straight from the file)."""
    if importlib.util.find_spec("pip") is not None:
        return ""
    import ensurepip

    found = sorted((Path(ensurepip.__file__).parent / "_bundled").glob("pip-*.whl"))
    if not found:
        raise PackageError("This server's Python has no pip, so packages cannot be installed. An administrator needs to install Python with ensurepip or pip.")
    return str(found[-1])


def _tail(text: str) -> str:
    return text[-TAIL_CHARS:]


# ---------------------------------------------------------------- one pip process

def _spawn(args: list[str], *, policy: dict[str, Any], emit: Emit, cancel: Callable[[], bool], rw_build: Path | None, ro_extra: list[Path], python_path: list[Path],
           offline: bool, run: Path, size_watch: Path | None = None) -> Outcome:
    """Run `pip <args>` and stream its output. `run` is the private run directory (made here, removed on the way out)."""
    res = sandbox.resolve()
    if res.state == "refused":
        raise PackageError(str(sandbox.refusal(res)))
    wheel = pip_wheel()
    runner = Path(__file__).with_name("pip_runner.py")
    bin_dir = run / "bin"
    if len(os.fsencode(str(run / "pkg.sock"))) > 100:
        raise PackageError("The server's data directory path is too long for the package proxy's socket (about 100 characters at most). An administrator needs to use a shorter data directory.")
    for d in (run, bin_dir, run / "home", run / "tmp"):
        d.mkdir(parents=True, exist_ok=True)
        d.chmod(0o700)
    shutil.copyfile(runner, bin_dir / "pip_runner.py")
    (bin_dir / "pip_runner.py").chmod(0o644)
    sock = run / "pkg.sock"
    proxy = pkgproxy.Proxy(sock, pkg_policy.allowed_hosts(policy), policy["max_download_mb"] * _MIB, offline=offline)
    sandboxed = res.sandboxed
    rw = [str(run)] + ([str(rw_build)] if rw_build is not None else [])
    try:
        proxy.start()
        if sandboxed:
            root = str(workspace.sandbox_root())
            shared = [d for d in ro_extra if str(d).startswith(root + os.sep)]  # the wheel cache is 0700 for the service user; the unit runs as another user in the sandbox group
            for d in (run, *([rw_build] if rw_build is not None else []), *shared):
                sandbox.prepare_workspace(d)
        argv = [sys.executable, "-u", str(bin_dir / "pip_runner.py"), "--sock", str(sock), *(["--pip-wheel", wheel] if wheel else []), "--", *args]
        env = {"PATH": sandbox_policy.SANDBOX_PATH, "HOME": str(run / "home"), "TMPDIR": "/tmp" if sandboxed else str(run / "tmp"), "PYTHONUNBUFFERED": "1",
               "PYTHONNOUSERSITE": "1", "PIP_CONFIG_FILE": "/dev/null", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
               **{k: v for k, v in os.environ.items() if k in ("LANG", "LC_ALL", "LC_CTYPE", "TZ")}}
        if python_path:
            env["PYTHONPATH"] = ":".join(str(p) for p in python_path)
        ro = [*sandbox_policy.python_ro_paths(), *[str(p) for p in ro_extra], *[str(p) for p in python_path]]
        limits = sandbox_policy.limits_for("pip", ceilings=res.ceilings)
        spec = sandbox.Spec(kind="pip", name=run.name, argv=argv, cwd=str(run), env=env, rw=rw, ro=list(dict.fromkeys(ro)), network="none",
                            limits=replace(limits, runtime_seconds=int(policy["timeout_seconds"]) + 60), stdin=False, stderr="merge")
        try:
            handle = sandbox.launch(spec, resolution=res)
        except sandbox.SandboxError as e:
            raise PackageError(str(e)) from None
        return _pump(handle, proxy, policy=policy, emit=emit, cancel=cancel, size_watch=size_watch, unsandboxed=sandbox.unsandboxed(handle))
    finally:
        proxy.close()
        sandbox.remove_tree(run)


def _pump(handle: Any, proxy: pkgproxy.Proxy, *, policy: dict[str, Any], emit: Emit, cancel: Callable[[], bool], size_watch: Path | None, unsandboxed: bool) -> Outcome:
    outcome = Outcome(code=-1, unsandboxed=unsandboxed)
    done = threading.Event()
    deadline = time.monotonic() + policy["timeout_seconds"]
    size_limit = policy["max_env_mb"] * _MIB

    def watch() -> None:
        last_size = 0.0
        while not done.is_set():
            reason = None
            if cancel():
                reason = "cancelled"
            elif time.monotonic() > deadline:
                reason = "timeout"
            elif proxy.exceeded:
                reason = "download"
            elif size_watch is not None and time.monotonic() - last_size > SIZE_INTERVAL:
                last_size = time.monotonic()
                used, _complete = workspace.tree_size([size_watch], size_limit, 1.0)
                if used > size_limit:
                    reason = "size"
            if reason:
                outcome.reason = reason
                handle.kill()
                return
            done.wait(WATCH_INTERVAL)

    threading.Thread(target=watch, daemon=True, name="pip-watch").start()
    shown = 0
    tail = ""
    truncated = False
    try:
        stream = handle.stdout
        while stream is not None:
            raw = stream.readline(65536)
            if not raw:
                break
            text = _mask(raw.decode("utf-8", "replace"))
            kind = "stdout"
            if text.startswith(STDERR_MARK):
                kind, text = "stderr", text[1:]
            tail = _tail(tail + text)
            if shown + len(text) > MAX_OUTPUT_CHARS:
                if not truncated:
                    truncated = True
                    emit("stderr", "\n[pip output is longer than 200,000 characters; the rest is not shown]\n")
                continue
            shown += len(text)
            emit(kind, text)
    finally:
        done.set()
        try:
            outcome.code = handle.wait(30)
        except Exception:  # noqa: BLE001 - a run that will not end is killed and reported below
            handle.kill()
            outcome.code = -9
        handle.close()
    outcome.tail = tail
    if proxy.exceeded and not outcome.reason:
        outcome.reason = "download"
    outcome.downloaded = proxy.bytes
    outcome.refused = list(proxy.refused)
    return outcome


# ---------------------------------------------------------------- explaining failures

def explain(outcome: Outcome, policy: dict[str, Any], what: str) -> str:
    """One or two plain sentences for a pip run that did not succeed."""
    if outcome.reason == "cancelled":
        return "The install was cancelled."
    if outcome.reason == "timeout":
        return f"The install took longer than {policy['timeout_seconds']} seconds and was stopped."
    if outcome.reason == "download":
        return f"The download is larger than {policy['max_download_mb']} MB, which is the limit your administrator set, so the install was stopped."
    if outcome.reason == "size":
        return f"The packages need more than {policy['max_env_mb']} MB of disk, which is the limit your administrator set, so the install was stopped."
    tail = outcome.tail
    if "DO NOT MATCH THE HASHES" in tail or "Hashes are required" in tail or "HASH MISMATCH" in tail.upper():
        return "A downloaded file does not match the hash pinned in the requirements (or a requirement has no hash while hash checking is on), so nothing was installed."
    found = re.search(r"No matching distribution found for (\S+)", tail) or re.search(r"Could not find a version that satisfies the requirement (\S+)", tail)
    if found:
        name = found.group(1)
        if policy["offline"]:
            return f"Offline mode is on: {name} is not in the wheel cache. Ask an administrator to upload the wheel."
        if outcome.refused:
            host, why = outcome.refused[0]
            return f"The package proxy refused {host} ({why}), so {name} could not be downloaded."
        extra = "" if policy["allow_sdist"] else " Only prebuilt wheels are installed, so a package that publishes only source code cannot be found."
        return f"pip could not find a version of {name} in the index {policy['index_url']}.{extra}"
    if outcome.refused:
        host, why = outcome.refused[0]
        return f"The package proxy refused {host} ({why}), so the download failed."
    errors = [ln.strip() for ln in re.split(r"[\r\n]+", tail) if "ERROR" in ln]
    line = (errors[-1] if errors else tail.strip().splitlines()[-1] if tail.strip() else f"pip exited with status {outcome.code}")
    return f"pip failed while installing {what}: {line.replace('ERROR: ', '')[:300]}"


# ---------------------------------------------------------------- installs

def _projects(site: Path) -> list[str]:
    """Canonical names of the distributions installed in `site`."""
    names: list[str] = []
    for entry in site.glob("*.dist-info"):
        name = ""
        try:
            for line in (entry / "METADATA").read_text("utf-8", "replace").splitlines():
                if line.lower().startswith("name:"):
                    name = line.split(":", 1)[1].strip()
                    break
                if not line.strip():
                    break
        except OSError:
            pass
        name = name or entry.name.rsplit("-", 1)[0]
        names.append(str(canonicalize_name(name)))
    return sorted(set(names))


def check_installed(site: Path, reqset: ReqSet, policy: dict[str, Any]) -> None:
    """The policy for every distribution pip installed, direct or not."""
    direct = set(reqset.names())
    bad = []
    for name in _projects(site):
        why = pkg_policy.refusal_for(name, policy)
        if why:
            bad.append((name, why, name not in direct))
    if not bad:
        return
    lines = [f"{name} ({'a dependency of your packages' if dep else 'requested'}): {why}" for name, why, dep in bad[:6]]
    hint = " An allow list has to name the dependencies too." if policy["mode"] == "allow-list" else ""
    raise PackageError("The packages were not installed because the package policy set by your administrator refuses " + ("these" if len(bad) > 1 else "this")
                       + ": " + " ".join(lines) + hint)


def _requirement_lines(reqset: ReqSet, files: dict[str, Path]) -> list[str]:
    out = []
    for r in reqset.reqs:
        text = {"pypi": r.line, "url": r.ref, "file": str(files.get(r.ref, ""))}[r.kind]
        out.append(text + "".join(f" --hash={h}" for h in r.hashes))
    return out


def _install_args(reqset: ReqSet, policy: dict[str, Any], build: Path, req_file: Path) -> list[str]:
    args = ["install", "--target", str(build / "site"), "--no-warn-script-location", "--progress-bar", "off", "-r", str(req_file)]
    if not policy["allow_sdist"]:
        args += ["--only-binary=:all:"]
    if reqset.pre:
        args += ["--pre"]
    if reqset.no_deps:
        args += ["--no-deps"]
    if reqset.hashed():
        args += ["--require-hashes"]
    if policy["offline"]:
        args += ["--no-index", "--find-links", str(wheels.directory())]
    else:
        args += ["--index-url", reqset.index_url or policy["index_url"]]
        for url in reqset.extra_index_urls:
            args += ["--extra-index-url", url]
        for url in reqset.find_links:
            args += ["--find-links", url]
    return args


def _record(principal: dict[str, Any] | None, source: str, target_id: str, outcome: str, details: dict[str, Any]) -> None:
    if not principal:
        return
    try:
        from app.stores import settings as settings_store

        settings_store.record_audit(principal.get("username", ""), "sandbox.packages.install", "packages", target_id, source[:120], {"source": source[:120], **details}, outcome,
                                    actor_id=principal.get("id"))
    except Exception as e:  # noqa: BLE001 - an audit failure must not fail the install; it is logged
        log.warning("could not record the package install audit row: %s", e)


def _audit(principal: dict[str, Any] | None, source: str, reqset: ReqSet, outcome: str, details: dict[str, Any]) -> None:
    """One audit row per install: who, from where, which requirement set, how it ended. Never an address with credentials (none are accepted) or pip's output."""
    _record(principal, source, reqset.digest()[:16], outcome, {"packages": reqset.names()[:50], **details})


def audit_refusal(principal: dict[str, Any] | None, source: str, reason: str) -> None:
    """An install request that was refused before anything ran (a blocked package, a refused option): who asked, from where, and the plain reason."""
    _record(principal, source, "", "denied", {"reason": reason[:300]})


def ensure_env(reqset: ReqSet, *, principal: dict[str, Any] | None, source: str, emit: Emit = _nothing, cancel: Callable[[], bool] = lambda: False,
               holder: str | None = None, policy: dict[str, Any] | None = None) -> envs.Env:
    """The environment for `reqset`, built when it is not cached. `source` names the caller for the audit row ("notebook <id>", "job 3 run 9 task etl", "app <id>");
    `holder` keeps the environment from eviction while a kernel or app uses it. PackageError (a plain sentence) when it cannot be installed."""
    policy = policy or pkg_policy.get()
    try:
        check_policy(reqset, policy)
    except RequirementError as e:
        _audit(principal, source, reqset, "denied", {"reason": str(e)[:200]})
        raise PackageError(str(e)) from None
    if not reqset:
        raise PackageError("There is nothing to install.")
    principal_id = (principal or {}).get("id", "")
    staged: dict[str, Path] = {}
    file_hashes: list[str] = []
    for r in reqset.reqs:
        if r.kind == "file":
            try:
                blob, _name = sources.file_path(r.ref, principal_id)
            except RequirementError as e:
                raise PackageError(str(e)) from None
            staged[r.ref] = blob
            file_hashes.append(f"{r.ref}={_sha256(blob)}")
    if sandbox.network_mode() == "none" and not policy["offline"]:
        raise PackageError("The sandbox has no network (Settings > Sandbox > Network is off), so packages can only be installed in offline mode from the wheel cache. "
                           "Ask an administrator to turn on offline mode and upload the wheels.")
    key = envs.key_for(reqset.canonical(), pkg_policy.fingerprint(policy, wheels.digest() if policy["offline"] else ""), "\n".join(sorted(file_hashes)))
    hit = envs.lookup(key)
    if hit is not None:
        emit("stdout", "Requirements are already installed in a cached environment.\n")
        _finish(hit, holder, policy)
        return hit
    try:
        with envs.build_lock(key, cancel):
            hit = envs.lookup(key)  # another caller built it while this one waited
            if hit is not None:
                emit("stdout", "Requirements were installed by another run at the same time; using that environment.\n")
                _finish(hit, holder, policy)
                return hit
            env = _build(reqset, key, policy, staged, principal=principal, source=source, emit=emit, cancel=cancel)
    except InterruptedError as e:
        raise Cancelled(str(e)) from None
    _finish(env, holder, policy)
    return env


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _finish(env: envs.Env, holder: str | None, policy: dict[str, Any]) -> None:
    if holder:
        envs.hold(env.key, holder)
    envs.evict(policy["max_envs"])


def _build(reqset: ReqSet, key: str, policy: dict[str, Any], staged: dict[str, Path], *, principal: dict[str, Any] | None, source: str, emit: Emit,
           cancel: Callable[[], bool]) -> envs.Env:
    build = envs.new_build_dir(key)
    envs.mark_build(build, True)
    run = workspace.sandbox_root() / "pip" / f"p{secrets.token_hex(3)}"
    started = time.monotonic()
    try:
        # The requirement list and any workspace wheels are copied into the run directory, which pip reads and the person's code never sees.
        req_dir = build / "req"
        req_dir.mkdir()
        copies: dict[str, Path] = {}
        for ref, blob in staged.items():
            name = next(r.line for r in reqset.reqs if r.ref == ref)
            target = req_dir / name
            shutil.copyfile(blob, target)
            copies[ref] = target
        req_file = req_dir / "requirements.txt"
        req_file.write_text("\n".join(_requirement_lines(reqset, copies)) + "\n", "utf-8")
        emit("stdout", f"Installing {', '.join(r.line for r in reqset.reqs)}\n" if len(reqset.reqs) <= 8 else f"Installing {len(reqset.reqs)} requirements\n")
        outcome = _spawn(_install_args(reqset, policy, build, req_file), policy=policy, emit=emit, cancel=cancel, rw_build=build,
                         ro_extra=[wheels.directory()] if policy["offline"] and wheels.directory().is_dir() else [], python_path=[], offline=policy["offline"], run=run,
                         size_watch=build)
        if outcome.reason == "cancelled":
            raise Cancelled(explain(outcome, policy, source))
        if outcome.code != 0 or outcome.reason:
            message = explain(outcome, policy, ", ".join(reqset.names())[:80])
            _audit(principal, source, reqset, "failure", {"error": message[:300], "downloaded_bytes": outcome.downloaded})
            raise PackageError(message)
        shutil.rmtree(req_dir)
        try:
            check_installed(build / "site", reqset, policy)
        except PackageError as e:
            _audit(principal, source, reqset, "denied", {"error": str(e)[:300], "downloaded_bytes": outcome.downloaded})
            raise
        used, _complete = workspace.tree_size([build], policy["max_env_mb"] * _MIB + 1, 5.0)
        if used > policy["max_env_mb"] * _MIB:
            message = explain(replace(outcome, reason="size"), policy, "")
            _audit(principal, source, reqset, "failure", {"error": message, "downloaded_bytes": outcome.downloaded})
            raise PackageError(message)
        (build / "pip.log").write_text(_mask(outcome.tail), "utf-8")
        env = envs.commit(build, key, {"requirements": [r.key() for r in reqset.reqs], "size": used, "python": f"{sys.version_info.major}.{sys.version_info.minor}",
                                       "platform": envs.platform_tag(), "projects": _projects(build / "site") if (build / "site").exists() else []})
        _audit(principal, source, reqset, "success", {"downloaded_bytes": outcome.downloaded, "env_bytes": used, "seconds": round(time.monotonic() - started, 1),
                                                      "sandboxed": not outcome.unsandboxed})
        return env
    except BaseException:
        if build.exists():
            envs.discard(build)
        raise
    finally:
        envs.mark_build(build, False)


# ---------------------------------------------------------------- read-only pip commands

def query(command: Command, env: envs.Env | None, *, emit: Emit = _nothing, cancel: Callable[[], bool] = lambda: False, policy: dict[str, Any] | None = None) -> int:
    """Run `pip list`, `freeze` or `show` over the base Python plus `env` (when there is one) and stream the output. Returns pip's exit status."""
    policy = policy or pkg_policy.get()
    if not policy["enabled"]:
        raise PackageError("Package installs are turned off by your administrator.")
    run = workspace.sandbox_root() / "pip" / f"p{secrets.token_hex(3)}"
    args = [command.action, *command.flags, *command.args]
    paths = [env.site] if env is not None else []
    outcome = _spawn(args, policy={**policy, "timeout_seconds": min(policy["timeout_seconds"], 120)}, emit=emit, cancel=cancel, rw_build=None, ro_extra=[], python_path=paths,
                     offline=True, run=run)
    if outcome.reason == "cancelled":
        raise Cancelled("Cancelled.")
    if outcome.reason == "timeout":
        raise PackageError("pip took too long to answer.")
    return outcome.code
