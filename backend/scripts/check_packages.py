#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regression check for package installs (%pip, job libraries, app requirements.txt). Exits non-zero when any check fails. Runs on a laptop with no network.

    cd backend && uv run python scripts/check_packages.py

Against a throwaway LAKEHOUSE_HOME. pip is real (the copy Python bundles) and installs wheels this script builds itself from a local wheel cache in offline mode, so nothing is
downloaded; the index and the proxy are tested against stubs and sockets.

  parsing     the requirement and `%pip` command matrix: names, versions, extras, markers, hashes, `-r` files, workspace wheels; every refused form (editable, VCS, URLs, local
              paths, index options, certificate and path options) with the setting that decides it; custom indexes only over https, without credentials, on a listed host
  policy      allow and block lists with wildcards on direct and on transitive requirements (the environment is removed), offline mode, disabled installs, plain messages
  settings    validation of every field, a damaged file falls back to safe defaults and says so, saving the same values writes nothing
  cache       the key is stable under reordering and changes with the policy, a second call is a cache hit with no pip run, concurrent builds of one set build once, a failed
              build leaves nothing, eviction removes the least recently used environment and never one that a live kernel holds, hashes pass and fail with --require-hashes
  limits      a run past its time, download or disk limit is killed and the error says which; output is capped and masked
  pipspec     the spec pip is launched with: no network, only its own directories writable, the Python and the wheel cache read-only, a clean environment
  proxy       only the policy's hosts on port 443, no loopback or private or metadata addresses, a byte cap that cuts the transfer, the relay inside the sandbox reaches it
  wheels      upload, replace, list with sha256, delete; names, non-wheels, oversize and escaping paths are refused
  kernel      %pip in a real kernel: the first install restarts Python and loses state, the package imports, dbutils.library.restartPython keeps it, uninstall removes it, list
              and show read it, policy refusals are plain errors, an install can be cancelled
  api         GET and PUT /api/sandbox/packages and the wheel endpoints for an administrator, 403 for a viewer, 400 and 422 for bad bodies, changes audited once
"""
import atexit
import contextlib
import grp
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from unittest import mock

HOME = os.path.realpath(tempfile.mkdtemp(prefix="lh-pkg-", dir="/tmp"))  # short, because a unix socket path is limited to about 100 bytes; /tmp is a link on macOS
atexit.register(shutil.rmtree, HOME, True)
for name in ("LAKEHOUSE_ENV", "LAKEHOUSE_DATA_ROOT", "LAKEHOUSE_DUCKDB_FILE", "LAKEHOUSE_DBT_DIR", "LAKEHOUSE_CONTROL_DIR", "LAKEHOUSE_AUTH_DIR", "LAKEHOUSE_SANDBOX_SOCKET",
             "LAKEHOUSE_FETCH_ALLOW_HOSTS"):
    os.environ.pop(name, None)
os.environ["LAKEHOUSE_HOME"] = HOME
os.environ["LAKEHOUSE_AUTH"] = "enabled"
os.environ["LAKEHOUSE_SANDBOX_GROUP"] = grp.getgrgid(os.getgid()).gr_name
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app import sandbox  # noqa: E402
from app.kernel import manager as kernel_manager  # noqa: E402
from app.main import app  # noqa: E402
from app.sandbox import store as sandbox_store  # noqa: E402
from app.sandbox import workspace  # noqa: E402
from app.sandbox.fake_runner import FakeRunner, Script  # noqa: E402
from app.sandbox.packages import envs, install, pkgproxy, sources, wheels  # noqa: E402
from app.sandbox.packages import policy as pkg_policy  # noqa: E402
from app.sandbox.packages import requirements as rq  # noqa: E402
from app.sandbox.spec import Exit, Spec  # noqa: E402
from app.stores import settings as settings_store  # noqa: E402
from pkgwheel import make_wheel  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("ok    " if ok else "FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def raises(exc, fn, *args, **kw):
    try:
        fn(*args, **kw)
    except exc as e:
        return e
    return None


def stock(*specs) -> dict[str, str]:
    """Put wheels in the cache; returns {file name: sha256}."""
    out = {}
    for spec in specs:
        filename, data = make_wheel(*spec) if isinstance(spec, tuple) else make_wheel(spec)
        wheels.add(filename, io.BytesIO(data))
        out[filename] = hashlib.sha256(data).hexdigest()
    return out


def reset_policy(**changes) -> dict:
    path = pkg_policy.path()
    if path.exists():
        path.unlink()
    pkg_policy.update({"offline": True, **changes})
    sandbox.reset()
    return pkg_policy.get()


def clear_cache() -> None:
    shutil.rmtree(envs.base(), ignore_errors=True)
    envs._holds.clear()  # noqa: SLF001


def parse(*words, policy=None, **ctx):
    return rq.parse_install(list(words), rq.Context(policy=policy or pkg_policy.get(), **ctx))


def ensure(reqset, policy=None, **kw):
    out: list[tuple[str, str]] = []
    env = install.ensure_env(reqset, principal=kw.pop("principal", None), source="check", emit=lambda s, t: out.append((s, t)), policy=policy or pkg_policy.get(), **kw)
    return env, "".join(t for _s, t in out)


class Spy:
    """Counts what is launched while still launching it."""

    def __init__(self) -> None:
        self.specs: list[Spec] = []
        self._real = sandbox.launch

    def __call__(self, spec, **kw):
        self.specs.append(spec)
        return self._real(spec, **kw)

    @property
    def installs(self) -> int:
        return sum(1 for s in self.specs if "install" in s.argv)


def messages(fn, *args, **kw) -> str:
    e = raises((rq.RequirementError, install.PackageError, pkg_policy.PolicyError, wheels.WheelError), fn, *args, **kw)
    return str(e) if e else ""


# ---------------------------------------------------------------- parsing

def section_parsing() -> None:
    print("parsing")
    pol = reset_policy()
    r = parse("requests==2.32.3", "Pandas>=2.0,<3", "uvicorn[standard]>=0.30; python_version >= '3.9'", "typing_extensions")
    check("names are normalized, versions, extras and markers kept", r.names() == ["pandas", "requests", "typing-extensions", "uvicorn"]
          and any(x.line.startswith("uvicorn[standard]") for x in r.reqs) and any(x.line == "requests==2.32.3" for x in r.reqs), str(r.reqs))
    check("the same set in another order has the same digest", parse("b==1", "a==2").digest() == parse("a==2", "b==1").digest())
    check("a later pin of the same project replaces the earlier one", parse("a==1", "a==2").reqs[0].line == "a==2" and len(parse("a==1", "a==2").reqs) == 1)
    check("flags that only mean 'do it again' are accepted", parse("-U", "-q", "--no-cache-dir", "--force-reinstall", "a").names() == ["a"])
    check("--pre and --no-deps are kept as flags", parse("--pre", "--no-deps", "a").pre and parse("--no-deps", "a").no_deps)
    for word, why in (("-e", "editable"), ("--editable", "editable")):
        check(f"{word} is refused ({why})", "Editable" in messages(parse, word, "./x"))
    for text in ("git+https://github.com/x/y.git", "hg+https://h/x", "svn+https://h/x", "bzr+https://h/x", "pkg @ git+https://github.com/x/y.git"):
        check(f"version control address refused: {text[:28]}", "version control" in messages(parse, text), messages(parse, text))
    check("a direct URL is refused unless allow_urls", "direct address" in messages(parse, "https://files.example/x-1.0-py3-none-any.whl") and "URL installs are off" in messages(parse, "https://files.example/x-1.0-py3-none-any.whl"))
    check("a server path is refused (not a workspace file) without a resolver", "Workspace files cannot be used" in messages(parse, "/etc/passwd.whl") or "wheel" in messages(parse, "/etc/passwd.whl"))
    for flag, word in (("--trusted-host", "certificate checks"), ("--proxy", "proxy"), ("--cert", "certificates"), ("--client-cert", "certificates"), ("--target", "where packages are installed"),
                       ("--prefix", "where packages are installed"), ("--root", "where packages are installed"), ("--user", "where packages are installed"), ("--no-verify", "checks"),
                       ("--break-system-packages", "never installed"), ("--config-settings", "build settings"), ("--global-option", "build settings")):
        msg = messages(parse, flag, "x", "a") if flag != "--user" else messages(parse, flag, "a")
        check(f"{flag} is always refused, with a reason", flag in msg and word in msg, msg)
    for flag in ("--index-url", "-i", "--extra-index-url", "--find-links", "-f"):
        msg = messages(parse, flag, "https://idx.example/simple", "a")
        check(f"{flag} is refused unless allow_custom_index", "custom package indexes are off" in msg, msg)
    custom = reset_policy(allow_custom_index=True, extra_hosts=["idx.example"])
    ok = parse("--extra-index-url", "https://idx.example/simple", "a", policy=custom)
    check("a custom index on a listed host over https is allowed and is part of the set", ok.extra_index_urls == ("https://idx.example/simple",) and ok.digest() != parse("a", policy=custom).digest())
    check("a custom index on a host the administrator did not list is refused", "not on your administrator's list" in messages(parse, "--index-url", "https://evil.example/simple", "a", policy=custom))
    check("a custom index over plain http is refused", "https://" in messages(parse, "--index-url", "http://idx.example/simple", "a", policy=custom))
    check("credentials in a custom index address are refused", "user name or password" in messages(parse, "--index-url", "https://u:p@idx.example/simple", "a", policy=custom))
    check("--find-links to a local folder is refused", "https://" in messages(parse, "-f", "/tmp", "a", policy=custom))
    reset_policy(offline=False, allow_urls=True, extra_hosts=["files.example"])
    pol = pkg_policy.get()
    direct = parse("https://files.example/wheel_pkg-1.0-py3-none-any.whl", policy=pol)
    check("a wheel URL on a listed host is allowed with allow_urls", direct.reqs[0].kind == "url" and direct.reqs[0].name == "wheel-pkg", str(direct.reqs))
    check("offline mode: a URL cannot be downloaded", "Offline mode is on" in messages(parse, "https://files.example/wheel_pkg-1.0-py3-none-any.whl", policy={**pol, "offline": True}))
    check("a wheel URL on another host is refused", "list of package hosts" in messages(parse, "https://elsewhere.example/a-1.0-py3-none-any.whl", policy=pol))
    check("a source archive URL is refused even with allow_urls", "wheel (.whl)" in messages(parse, "https://files.example/a-1.0.tar.gz", policy=pol))
    check("an http URL is refused", "https://" in messages(parse, "http://files.example/a-1.0-py3-none-any.whl", policy=pol))
    pol = reset_policy()
    # hashes and requirement files
    good = "a" * 64
    lines = rq.parse_requirements_text(f"# comment\nrequests==2.32.3 \\\n    --hash=sha256:{good} \\\n    --hash=sha256:{'b' * 64}\nflask==3.0.0 --hash=sha256:{good}  # trailing\n", rq.Context(policy=pol))
    check("hashes on continued lines are read and kept sorted", len(lines.reqs) == 2 and lines.reqs[1].hashes == (f"sha256:{good}", f"sha256:{'b' * 64}") and lines.hashed(), str(lines))
    check("a malformed hash is refused", "not a hash pip understands" in messages(rq.parse_requirements_text, "a==1 --hash=md5:zz", rq.Context(policy=pol)))
    check("--require-hashes without a pin on every requirement is refused", "needs one" in messages(rq.parse_requirements_text, f"--require-hashes\na==1 --hash=sha256:{good}\nb==2", rq.Context(policy=pol)))
    files = {"base.txt": "requests==2.0\n-r more.txt\n", "more.txt": "idna==3.0\n", "loop.txt": "-r loop.txt\n", "deep.txt": "-r deep.txt\n"}
    ctx = rq.Context(policy=pol, read_text=lambda path, _c: files[path])
    check("-r includes another file, nested", rq.parse_install(["-r", "base.txt"], ctx).names() == ["idna", "requests"])
    check("-r of a file that includes itself is refused", "includes itself" in messages(rq.parse_install, ["-r", "loop.txt"], rq.Context(policy=pol, read_text=lambda p, _c: files[p])))
    check("-r without a reader (no workspace) is refused", "-r needs a requirements file" in messages(parse, "-r", "x.txt"))
    check("-c constraints are refused", "constraints" in messages(parse, "-c", "c.txt", "a"))
    check("an unknown flag is refused naming it", "--frobnicate" in messages(parse, "--frobnicate", "a"))
    check("an invalid requirement is refused with a hint", "not a valid requirement" in messages(parse, "pandas>>1"))
    check("nothing to install is refused", "needs at least one package" in messages(parse, "-U"))
    # libraries
    libs = rq.normalize_libraries([{"pypi": {"package": " requests==2.0 "}}, {"requirements": "/Workspace/Shared/r.txt"}, {"whl": "/Workspace/Shared/x-1.0-py3-none-any.whl"}])
    check("libraries keep the Databricks shape", libs[0] == {"pypi": {"package": "requests==2.0"}} and libs[1] == {"requirements": "/Workspace/Shared/r.txt"})
    for bad in ("x", [{"jar": "a.jar"}], [{"pypi": "x"}], [{"pypi": {"package": ""}}], [{"whl": ""}], [{"pypi": {"package": "a"}, "whl": "b"}], [1], [{"maven": {"coordinates": "a:b:1"}}]):
        check(f"libraries {json.dumps(bad)[:40]} is refused", raises(rq.RequirementError, rq.normalize_libraries, bad) is not None)
    check("an unsupported library type says what is supported", "pypi, requirements or whl" in messages(rq.normalize_libraries, [{"jar": "a.jar"}]))
    got = rq.from_libraries([{"pypi": {"package": "a==1"}}, {"requirements": "base.txt"}], rq.Context(policy=pol, read_text=lambda p, _c: files[p]))
    check("libraries become one requirement set", got.names() == ["a", "idna", "requests"])
    check("a /Volumes wheel is refused with a plain pointer to the workspace", "Unity Catalog volumes" in messages(rq.from_libraries, [{"whl": "/Volumes/c/s/v/x-1.0-py3-none-any.whl"}], rq.Context(policy=pol)))
    # the %pip command line
    cmds = {"%pip install -U a b==1": ("install", ("-U", "a", "b==1")), "%pip uninstall -y a": ("uninstall", ("a",)), "%pip list": ("list", ()), "%pip freeze": ("freeze", ()),
            "%pip show a b": ("show", ("a", "b")), "%pip install 'a>=1,<2'": ("install", ("a>=1,<2",))}
    for line, (action, args) in cmds.items():
        c = rq.parse_command(line)
        check(f"command: {line}", c.action == action and c.args == args, str(c))
    check("an unknown subcommand names the supported ones", "install, uninstall, list, freeze or show" in messages(rq.parse_command, "%pip download a"))
    check("no subcommand shows the usage", "Usage:" in messages(rq.parse_command, "%pip"))
    check("%pip list --outdated is refused (it needs the network)", "--outdated" in messages(rq.parse_command, "%pip list --outdated"))
    check("%pip show needs a name", "needs a package name" in messages(rq.parse_command, "%pip show"))
    check("%pip uninstall rejects a path", "not a package name" in messages(rq.parse_command, "%pip uninstall ../x"))
    check("merge: the new pin wins, the rest stays", rq.merge(parse("a==1", "b==1"), parse("a==2")).reqs[0].line == "a==2" and rq.merge(parse("a==1", "b==1"), parse("a==2")).names() == ["a", "b"])
    rest, missing = rq.without(parse("a==1", "b==1"), ["A", "zzz"])
    check("without: removes by normalized name and reports what was not there", rest.names() == ["b"] and missing == ["zzz"])


# ---------------------------------------------------------------- policy

def section_policy() -> None:
    print("policy")
    pol = reset_policy(mode="block-list", packages=["Bad_Pkg", "torch-*"])
    check("package names are stored normalized", pol["packages"] == ["bad-pkg", "torch-*"], str(pol["packages"]))
    check("block list: a listed name is refused with the plain sentence", messages(parse, "bad_pkg==1", policy=pol) == "bad-pkg is blocked by the package policy set by your administrator (block list).")
    check("block list: a prefix pattern blocks every match, and nothing else", "torch-cpu" in messages(parse, "torch-cpu", policy=pol) and parse("torch", "tor", policy=pol).names() == ["tor", "torch"])
    pol = reset_policy(mode="allow-list", packages=["tinypkg", "dep-*"])
    check("allow list: a name that is not listed is refused", "allow list" in messages(parse, "other", policy=pol) and "not on the list" in messages(parse, "other", policy=pol))
    check("allow list: listed names and prefixes pass", parse("TinyPkg", "dep_one", policy=pol).names() == ["dep-one", "tinypkg"])
    off = reset_policy(enabled=False)
    check("installs turned off: the plain sentence, before anything runs", messages(ensure, parse("a", policy=off), policy=off) == "Package installs are turned off by your administrator.")
    # transitive violations
    clear_cache()
    stock(("toplib", "1.0", ("deplib",)), ("deplib", "1.0", ()), ("loner", "1.0", ()))
    spy = Spy()
    with mock.patch.object(sandbox, "launch", spy):
        pol = reset_policy(mode="allow-list", packages=["toplib"])
        msg = messages(ensure, parse("toplib==1.0", policy=pol), policy=pol)
        check("allow list: a dependency that is not listed fails the install and names it", "deplib" in msg and "dependency" in msg and "allow list has to name the dependencies" in msg, msg)
        check("the environment was removed after the transitive violation", envs.listing() == [] and not any(p.name.startswith(".build-") for p in envs.base().iterdir() if p.exists()))
        pol = reset_policy(mode="allow-list", packages=["toplib", "deplib"])
        env, out = ensure(parse("toplib==1.0", policy=pol), policy=pol)
        check("allow list naming the dependencies installs both", {p.name for p in env.site.iterdir()} >= {"toplib", "deplib"}, str(list(env.site.iterdir())))
        clear_cache()
        pol = reset_policy(mode="block-list", packages=["deplib"])
        msg = messages(ensure, parse("toplib==1.0", policy=pol), policy=pol)
        check("block list: a blocked dependency fails the install", "deplib" in msg and "block list" in msg, msg)
    # offline
    pol = reset_policy()
    msg = messages(ensure, parse("not-in-cache==9.9", policy=pol), policy=pol)
    check("offline: a package that is not in the wheel cache says so", msg.startswith("Offline mode is on: not-in-cache==9.9 is not in the wheel cache"), msg)
    check("offline: nothing was left behind", envs.listing() == [])
    pol = reset_policy(offline=False)
    with mock.patch.object(sandbox, "network_mode", lambda: "none"):
        check("network off in the sandbox settings: online installs are refused with the way out", "offline mode from the wheel cache" in messages(ensure, parse("a", policy=pol), policy=pol))
    # explaining pip's failures
    base = {"offline": False, "index_url": "https://pypi.org/simple", "allow_sdist": False, "timeout_seconds": 600, "max_download_mb": 500, "max_env_mb": 2048}
    out = install.Outcome(code=1, tail="ERROR: Could not find a version that satisfies the requirement nosuch==1 (from versions: none)\nERROR: No matching distribution found for nosuch==1\n")
    check("not found: names the package and the index, and the wheel-only rule", install.explain(out, base, "x").startswith("pip could not find a version of nosuch==1 in the index https://pypi.org/simple.")
          and "prebuilt wheels" in install.explain(out, base, "x"))
    check("not found with a proxy refusal says which host was refused", "refused pypi.example" in install.explain(install.Outcome(code=1, tail=out.tail, refused=[("pypi.example", "not allowed")]), base, "x"))
    check("hash mismatch is explained", "does not match the hash" in install.explain(install.Outcome(code=1, tail="THESE PACKAGES DO NOT MATCH THE HASHES"), base, "x"))
    check("timeout, download and disk limits are named with the setting", "longer than 600 seconds" in install.explain(install.Outcome(code=-9, reason="timeout"), base, "x")
          and "larger than 500 MB" in install.explain(install.Outcome(code=-9, reason="download"), base, "x") and "more than 2048 MB" in install.explain(install.Outcome(code=-9, reason="size"), base, "x"))
    check("any other failure shows pip's last error line", install.explain(install.Outcome(code=1, tail="x\nERROR: Something odd\n"), base, "a") == "pip failed while installing a: Something odd")
    check("credentials in an address are masked in output", install._mask("fetching https://user:secret@idx.example/simple") == "fetching https://***@idx.example/simple")
    check("the server's data directory is not shown", HOME not in install._mask(f"Looking in links: {workspace.sandbox_root()}/wheels") and "<server>/sandbox/wheels" in install._mask(f"{workspace.sandbox_root()}/wheels"))


# ---------------------------------------------------------------- settings

def section_settings() -> None:
    print("settings")
    path = pkg_policy.path()
    if path.exists():
        path.unlink()
    d = pkg_policy.defaults()
    check("defaults: enabled, pypi, any, wheels only, no urls, no custom index, online", d["enabled"] and d["index_url"] == "https://pypi.org/simple" and d["mode"] == "any" and not d["allow_sdist"]
          and not d["allow_urls"] and not d["allow_custom_index"] and not d["offline"] and d["extra_hosts"] == [] and (d["max_download_mb"], d["max_env_mb"], d["timeout_seconds"], d["max_envs"]) == (500, 2048, 600, 64))
    bad = [({"index_url": "http://pypi.org/simple"}, "https://"), ({"index_url": "https://u:p@pypi.org/simple"}, "user name or password"), ({"index_url": "https://pypi.org/simple?x=1"}, "query"),
           ({"index_url": ""}, "https address"), ({"index_url": "https:///simple"}, "https://"), ({"mode": "maybe"}, "mode must be"), ({"packages": "requests"}, "list"),
           ({"packages": ["bad name"]}, "not a package name"), ({"packages": ["*"]}, "not a package name"), ({"packages": [3]}, "package names"), ({"extra_hosts": ["https://x.example"]}, "not a host name"),
           ({"extra_hosts": ["1.2.3.4"]}, "not IP addresses"), ({"extra_hosts": ["x.example:8443"]}, "not a host name"), ({"extra_hosts": ["bad_host"]}, "not a valid host"), ({"offline": "yes"}, "true or false"),
           ({"max_download_mb": 0}, "between"), ({"max_env_mb": 5}, "between"), ({"timeout_seconds": 5}, "between"), ({"max_envs": 5000}, "between"), ({"max_envs": True}, "whole number"), ({"nope": 1}, "unknown setting")]
    for change, word in bad:
        msg = messages(pkg_policy.update, change)
        check(f"refused: {json.dumps(change)[:60]}", word in msg, msg)
    check("a refused change wrote nothing", not path.exists())
    new, diff = pkg_policy.update({"mode": "block-list", "packages": ["B", "a", "b"], "extra_hosts": ["Packages.Corp.Example."], "max_envs": 8})
    check("a valid change returns the new policy and what changed", new["packages"] == ["a", "b"] and new["extra_hosts"] == ["packages.corp.example"] and set(diff) == {"mode", "packages", "extra_hosts", "max_envs"}, str(diff))
    mtime = path.stat().st_mtime_ns
    time.sleep(0.01)
    _new, diff = pkg_policy.update({"mode": "block-list", "max_envs": 8})
    check("saving the same values again writes nothing", diff == {} and path.stat().st_mtime_ns == mtime)
    path.write_text("{not json")
    settings, problem = pkg_policy.load()
    check("a damaged file gives the defaults and a plain problem", settings == pkg_policy.defaults() and "not valid JSON" in (problem or ""), str(problem))
    path.write_text(json.dumps({"mode": "weird", "index_url": "http://x", "offline": True, "max_envs": 3}))
    settings, problem = pkg_policy.load()
    check("a file with bad values keeps the good ones and falls back for the bad ones", settings["offline"] is True and settings["max_envs"] == 3 and settings["mode"] == "any"
          and settings["index_url"] == "https://pypi.org/simple" and "invalid values" in (problem or ""), str(settings))
    pkg_policy.update({})
    check("the next save writes a clean file", pkg_policy.load()[1] is None)
    check("allowed hosts: pypi brings files.pythonhosted.org, the extras are added, offline allows none", pkg_policy.allowed_hosts({**pkg_policy.defaults(), "extra_hosts": ["a.example"]}) == ["pypi.org", "files.pythonhosted.org", "a.example"]
          and pkg_policy.allowed_hosts({**pkg_policy.defaults(), "offline": True}) == [] and pkg_policy.allowed_hosts({**pkg_policy.defaults(), "index_url": "https://idx.example/simple"}) == ["idx.example"])
    check("the cache key follows the index, source builds and offline mode", len({pkg_policy.fingerprint({**pkg_policy.defaults(), **c}) for c in ({}, {"index_url": "https://idx.example/simple"}, {"allow_sdist": True}, {"offline": True})}) == 4)
    check("the wheel cache's content is part of an offline key", pkg_policy.fingerprint({**pkg_policy.defaults(), "offline": True}, "a") != pkg_policy.fingerprint({**pkg_policy.defaults(), "offline": True}, "b"))


# ---------------------------------------------------------------- cache

def section_cache() -> None:
    print("cache")
    clear_cache()
    shutil.rmtree(wheels.directory(), ignore_errors=True)
    hashes = stock("tinypkg", ("evo", "1.0"), ("evo", "2.0"), ("evo", "3.0"), ("evo", "4.0"))
    pol = reset_policy()
    spy = Spy()
    with mock.patch.object(sandbox, "launch", spy):
        env, out = ensure(parse("tinypkg==1.0", policy=pol), policy=pol)
        check("a first install runs pip and publishes site, meta and log", spy.installs == 1 and (env.site / "tinypkg" / "__init__.py").is_file() and (env.path / "meta.json").is_file()
              and (env.path / "pip.log").is_file() and "Successfully installed tinypkg-1.0" in out, out[-200:])
        check("nothing but the environment is left (no build directory, no request files, no run directory)", sorted(p.name for p in env.path.iterdir()) == ["meta.json", "pip.log", "site"]
              and not [p for p in envs.base().iterdir() if p.name.startswith(".build-")] and not any((workspace.sandbox_root() / "pip").iterdir()) if (workspace.sandbox_root() / "pip").exists() else True)
        meta = json.loads((env.path / "meta.json").read_text())
        check("meta records the requirements, size, python and platform", meta["requirements"] and meta["size"] > 0 and meta["python"].count(".") == 1 and meta["platform"] == envs.platform_tag() and "tinypkg" in meta["projects"], str(meta))
        again, out = ensure(parse("tinypkg==1.0", policy=pol), policy=pol)
        check("the same set again is a cache hit: no pip run, the same environment", spy.installs == 1 and again.key == env.key and "already installed" in out, out)
        reordered, _ = ensure(parse("-U", "tinypkg==1.0", policy=pol), policy=pol)
        check("irrelevant flags do not change the key", reordered.key == env.key and spy.installs == 1)
        check("the build output printed no path of this server", HOME not in out and HOME not in (env.path / "pip.log").read_text())
        # the pip process
        spec = spy.specs[0]
        check("pip runs as kind pip with no network, no stdin and merged output", spec.kind == "pip" and spec.network == "none" and not spec.stdin and spec.stderr == "merge")
        check("the pip run has the runner script, a socket path and install arguments", spec.argv[0] == sys.executable and spec.argv[2].endswith("pip_runner.py") and "--sock" in spec.argv
              and "install" in spec.argv and "--no-index" in spec.argv and "--only-binary=:all:" in spec.argv and "--target" in spec.argv, str(spec.argv))
        check("only the run directory and the build directory are writable", len(spec.rw) == 2 and all(p.startswith(str(workspace.sandbox_root())) for p in spec.rw), str(spec.rw))
        check("offline: the wheel cache and the Python are read-only", str(wheels.directory()) in spec.ro and all(os.path.isabs(p) for p in spec.ro), str(spec.ro))
        check("the environment is clean: no API variables, no tokens, no proxy variables", set(spec.env) <= {"PATH", "HOME", "TMPDIR", "PYTHONUNBUFFERED", "PYTHONNOUSERSITE", "PIP_CONFIG_FILE", "PIP_DISABLE_PIP_VERSION_CHECK", "LANG", "LC_ALL", "LC_CTYPE", "TZ"}, str(sorted(spec.env)))
        check("a unit time limit sits above the policy's timeout", spec.limits.runtime_seconds == pol["timeout_seconds"] + 60)
        # concurrency
        spy.specs.clear()
        threads_out: list = []
        failures_t: list = []

        def worker() -> None:
            try:
                threads_out.append(ensure(parse("evo==1.0", policy=pol), policy=pol))
            except Exception as e:  # noqa: BLE001
                failures_t.append(e)

        ts = [threading.Thread(target=worker) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(120)
        check("four callers asking for one new set at once build it once", spy.installs == 1 and not failures_t and len({e.key for e, _o in threads_out}) == 1 and len(threads_out) == 4, f"{spy.installs} {failures_t}")
        check("the callers that waited say they used the other install", sum("another run" in o or "already installed" in o for _e, o in threads_out) == 3, str([o[:60] for _e, o in threads_out]))
    # hashes
    clear_cache()
    pol = reset_policy()
    good = hashes["tinypkg-1.0-py3-none-any.whl"]
    ctx = rq.Context(policy=pol)
    env, out = ensure(rq.parse_requirements_text(f"tinypkg==1.0 --hash=sha256:{good}\n", ctx), policy=pol)
    check("--require-hashes passes with the right hash", (env.site / "tinypkg").is_dir(), out[-200:])
    clear_cache()
    msg = messages(ensure, rq.parse_requirements_text(f"tinypkg==1.0 --hash=sha256:{'0' * 64}\n", ctx), policy=pol)
    check("a wrong hash fails with a plain sentence and installs nothing", "does not match the hash" in msg and envs.listing() == [] and not [p for p in envs.base().iterdir() if p.name.startswith(".build-")], msg)
    check("the hash is part of the key (a hashed set is not the plain set)", rq.parse_requirements_text(f"tinypkg==1.0 --hash=sha256:{good}\n", ctx).digest() != parse("tinypkg==1.0", policy=pol).digest())
    # failure leaves nothing
    clear_cache()
    msg = messages(ensure, parse("nosuch==1", policy=pol), policy=pol)
    leftovers = [p.name for p in envs.base().iterdir() if p.name != ".locks"] if envs.base().exists() else []
    check("a failed build leaves no environment, no build directory and no run directory", leftovers == [] and not (workspace.sandbox_root() / "pip").exists() or not any((workspace.sandbox_root() / "pip").iterdir()), str(leftovers))
    # eviction and holds
    clear_cache()
    pol = reset_policy(max_envs=2)
    a, _ = ensure(parse("evo==1.0", policy=pol), policy=pol, holder="kernel-a")
    time.sleep(0.05)
    b, _ = ensure(parse("evo==2.0", policy=pol), policy=pol)
    time.sleep(0.05)
    c, _ = ensure(parse("evo==3.0", policy=pol), policy=pol)
    keys = {e["key"] for e in envs.listing()}
    check("above max_envs the least recently used environment that nobody holds is evicted", keys == {a.key, c.key}, f"{[k[:6] for k in keys]}")
    check("the environment a live kernel holds survived, though it was the oldest", a.key in keys)
    envs.release("kernel-a")
    time.sleep(0.05)
    d, _ = ensure(parse("evo==4.0", policy=pol), policy=pol)
    check("once released it is the next to go", {e["key"] for e in envs.listing()} == {c.key, d.key})
    stat = envs.stats()
    check("stats count environments and bytes", stat["count"] == 2 and stat["bytes"] > 0, str(stat))
    lookup_before = json.loads((c.path / "meta.json").read_text())["last_used"]
    time.sleep(0.05)
    envs.lookup(c.key)
    check("a cache hit refreshes last_used", json.loads((c.path / "meta.json").read_text())["last_used"] > lookup_before)
    stale = envs.base() / ".build-abcdef-123456"
    stale.mkdir()
    os.utime(stale, (time.time() - 5 * 3600, time.time() - 5 * 3600))
    envs.evict(10)
    check("a build directory a crash left behind is swept", not stale.exists())
    # a workspace wheel replaces content: the key follows the content
    wheels.add(*(lambda f, d: (f, io.BytesIO(d)))(*make_wheel("tinypkg", "1.0", body="VALUE = 'changed'\n")))
    pol = reset_policy()
    k1 = envs.key_for(parse("tinypkg==1.0", policy=pol).canonical(), pkg_policy.fingerprint(pol, wheels.digest()))
    wheels.add(*(lambda f, d: (f, io.BytesIO(d)))(*make_wheel("tinypkg", "1.0", body="VALUE = 'changed again'\n")))
    k2 = envs.key_for(parse("tinypkg==1.0", policy=pol).canonical(), pkg_policy.fingerprint(pol, wheels.digest()))
    check("offline: replacing a wheel in the cache gives a new key", k1 != k2)
    check("the key changes with the Python version and the platform", envs.key_for("x", "y") != envs.key_for("x", "y", "z") and envs.platform_tag().startswith(f"py{sys.version_info.major}{sys.version_info.minor}-"))


# ---------------------------------------------------------------- limits

def section_limits() -> None:
    print("limits")
    base = {**pkg_policy.defaults(), "timeout_seconds": 1}
    sleeper = ["-c", "import time; time.sleep(60)"]
    from app.sandbox import local_runner

    def handle(*args) -> object:
        spec = Spec(kind="pip", name="pip-limits", argv=[sys.executable, *args], cwd=HOME, env={"PATH": "/usr/bin:/bin"}, rw=[HOME], network="none")
        return local_runner.run(spec)

    proxy = pkgproxy.Proxy(Path(HOME) / "lim.sock", [], 1024 * 1024).start()
    try:
        got: list = []
        t0 = time.monotonic()
        out = install._pump(handle(*sleeper), proxy, policy=base, emit=lambda s, t: got.append(t), cancel=lambda: False, size_watch=None, unsandboxed=True)
        check("a run past the policy's time is killed and reported as a timeout", out.reason == "timeout" and out.code != 0 and time.monotonic() - t0 < 15 and "longer than 1 seconds" in install.explain(out, base, "x"), str((out.reason, out.code)))
        out = install._pump(handle(*sleeper), proxy, policy={**base, "timeout_seconds": 60}, emit=lambda s, t: None, cancel=(lambda: True), size_watch=None, unsandboxed=True)
        check("cancelling kills the run", out.reason == "cancelled" and install.explain(out, base, "x") == "The install was cancelled.")
        proxy.exceeded = True
        out = install._pump(handle(*sleeper), proxy, policy={**base, "timeout_seconds": 60}, emit=lambda s, t: None, cancel=lambda: False, size_watch=None, unsandboxed=True)
        check("a transfer past the download cap is killed and says which limit", out.reason == "download" and "larger than 500 MB" in install.explain(out, base, "x"))
        proxy.exceeded = False
        grow = Path(HOME) / "grow"
        grow.mkdir(exist_ok=True)
        code = f"import time; open({str(grow / 'big')!r}, 'wb').write(b'x' * (3 * 1024 * 1024)); time.sleep(60)"
        out = install._pump(handle("-c", code), proxy, policy={**base, "timeout_seconds": 60, "max_env_mb": 1}, emit=lambda s, t: None, cancel=lambda: False, size_watch=grow, unsandboxed=True)
        check("a build that grows past max_env_mb is killed and says which limit", out.reason == "size" and "more than 1 MB" in install.explain(out, {**base, "max_env_mb": 1}, "x"), str(out.reason))
        got = []
        flood = "import sys\nfor i in range(30000): print('x' * 20 + str(i))\nprint('\\x1eERROR: last words', flush=True)"
        out = install._pump(handle("-c", flood), proxy, policy={**base, "timeout_seconds": 60}, emit=lambda s, t: got.append((s, t)), cancel=lambda: False, size_watch=None, unsandboxed=True)
        shown = sum(len(t) for _s, t in got)
        check("output is capped at 200,000 characters with a note", 190_000 < shown < 205_000 and any("longer than 200,000" in t for _s, t in got), str(shown))
        check("the tail for the error message survives the cap", "last words" in out.tail and out.tail.endswith("last words\n") and out.code == 0)
        got = []
        install._pump(handle("-c", "print('a'); print('\\x1eb')"), proxy, policy={**base, "timeout_seconds": 60}, emit=lambda s, t: got.append((s, t)), cancel=lambda: False, size_watch=None, unsandboxed=True)
        check("stdout and RS-marked stderr lines are told apart", got == [("stdout", "a\n"), ("stderr", "b\n")], str(got))
    finally:
        proxy.close()


# ---------------------------------------------------------------- pipspec (fake helper)

def section_pipspec() -> None:
    print("pipspec")
    clear_cache()
    pol = reset_policy()
    seen: list[str] = []

    def script(spec: Spec) -> Script:
        seen.append((Path(spec.rw[1]) / "req" / "requirements.txt").read_text())  # read while the build directory exists
        return Script(stdout=b"Successfully installed fake-1.0\n", exit=Exit(0))

    helper = FakeRunner.helper(script=script)
    sandbox.install(helper=helper, local=FakeRunner.local(), linux=True)
    sandbox_store.update({"execution_sandbox": "auto", "network_mode": "egress"})
    sandbox.reset()
    env, out = ensure(parse("fake==1.0", policy=pol), policy=pol)
    spec = helper.launched[0]
    check("through the helper, the spec is a pip run with no network and its own directories only", spec.kind == "pip" and spec.network == "none" and len(helper.launched) == 1 and len(spec.rw) == 2)
    check("the output of the unit reaches the caller", "Successfully installed fake-1.0" in out)
    check("the unit gets a time limit and the pip limits", spec.limits.memory_mb == 2048 and spec.limits.runtime_seconds == pol["timeout_seconds"] + 60)
    pol_online = reset_policy(offline=False, extra_hosts=["idx.example"], index_url="https://idx.example/simple")
    sandbox.install(helper=helper, local=FakeRunner.local(), linux=True)
    ensure(parse("fake2==1.0", policy=pol_online), policy=pol_online)
    args = helper.launched[-1].argv
    check("online: the index comes from the policy, wheels only, no --no-index", "--index-url" in args and args[args.index("--index-url") + 1] == "https://idx.example/simple" and "--no-index" not in args and "--only-binary=:all:" in args)
    sdist = reset_policy(offline=False, allow_sdist=True)
    sandbox.install(helper=helper, local=FakeRunner.local(), linux=True)
    ensure(parse("fake3==1.0", policy=sdist), policy=sdist)
    check("allow_sdist drops --only-binary", "--only-binary=:all:" not in helper.launched[-1].argv)
    check("the request file the pip run reads lists what was asked for, nothing else", seen[0] == "fake==1.0\n" and seen[-1] == "fake3==1.0\n", str(seen))
    sandbox.install()
    sandbox.reset()
    clear_cache()


# ---------------------------------------------------------------- proxy

def _connect_through(sock_path: str, target: str) -> tuple[int, bytes, socket.socket]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    s.connect(sock_path)
    s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = s.recv(4096)
        if not chunk:
            break
        data += chunk
    status = int(data.split(b" ", 2)[1]) if data.startswith(b"HTTP/") else 0
    return status, data, s


def section_proxy() -> None:
    print("proxy")
    sock = str(Path(HOME) / "px.sock")
    stub = socket.socket()
    stub.bind(("127.0.0.1", 0))
    stub.listen(4)
    stub_port = stub.getsockname()[1]
    payload = b"z" * 300_000

    def serve() -> None:
        while True:
            try:
                conn, _ = stub.accept()
            except OSError:
                return
            try:
                data = conn.recv(100)
                conn.sendall(b"echo:" + data + payload)
                conn.close()
            except OSError:
                pass

    threading.Thread(target=serve, daemon=True).start()
    real = pkgproxy.netsafe.connect
    proxy = pkgproxy.Proxy(sock, ["pypi.org", "files.pythonhosted.org", "localhost", "metadata.example"], 10 * 1024 * 1024).start()
    try:
        gid = workspace.group_id()
        check("the proxy socket belongs to the sandbox group and is closed to others (the unit's user reaches it through the group)", gid is None or (os.stat(sock).st_gid == gid and os.stat(sock).st_mode & 0o777 == 0o660), oct(os.stat(sock).st_mode))
        for target, word in (("evil.example:443", "not one of the package hosts"), ("pypi.org:80", "only 443"), ("pypi.org:8443", "only 443"), ("[::1]:443", "not one of the package hosts"), ("127.0.0.1:443", "not one of")):
            status, data, s = _connect_through(sock, target)
            s.close()
            check(f"refused: CONNECT {target}", status == 403, data[:60].decode("latin-1"))
        check("the refusals are recorded with plain reasons", any("not one of the package hosts" in why for _h, why in proxy.refused) and any("only 443" in why for _h, why in proxy.refused), str(proxy.refused))
        status, data, s = _connect_through(sock, "localhost:443")
        s.close()
        check("SSRF: an allowed name that resolves to loopback is refused", status == 403 and any(h == "localhost" for h, _w in proxy.refused), data[:80].decode("latin-1"))
        with mock.patch.object(pkgproxy.netsafe, "resolve", side_effect=pkgproxy.netsafe.UnsafeTarget("The address 169.254.169.254 is a cloud metadata address")):
            status, data, s = _connect_through(sock, "metadata.example:443")
            s.close()
        check("SSRF: a name that resolves to a metadata address is refused", status == 403 and any("metadata" in w for _h, w in proxy.refused), str(proxy.refused))
        for method in ("GET http://pypi.org/ HTTP/1.1", "POST / HTTP/1.1", "CONNECT HTTP/1.1"):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(5)
            s.connect(sock)
            s.sendall(method.encode() + b"\r\n\r\n")
            reply = s.recv(200)
            s.close()
            check(f"anything but CONNECT is refused: {method[:16]}", reply.startswith((b"HTTP/1.1 405", b"HTTP/1.1 400")), reply[:40].decode("latin-1"))
        with mock.patch.object(pkgproxy.netsafe, "connect", lambda host, port, timeout=10.0, **kw: socket.create_connection(("127.0.0.1", stub_port), 5)):
            status, data, s = _connect_through(sock, "pypi.org:443")
            s.sendall(b"hello")
            got = b""
            while len(got) < len(b"echo:hello") + len(payload):
                chunk = s.recv(65536)
                if not chunk:
                    break
                got += chunk
            s.close()
        check("an allowed host is tunnelled byte for byte and counted", status == 200 and got == b"echo:hello" + payload and proxy.bytes >= len(payload) and proxy.reached.get("pypi.org") == 1, f"{status} {len(got)} {proxy.bytes}")
        check("the proxy knows which hosts it reached (for the audit row), never a URL", list(proxy.reached) == ["pypi.org"])
        # the relay inside the sandbox
        from app.sandbox.packages import pip_runner

        port = pip_runner.relay(sock)
        with mock.patch.object(pkgproxy.netsafe, "connect", lambda host, port_, timeout=10.0, **kw: socket.create_connection(("127.0.0.1", stub_port), 5)):
            c = socket.create_connection(("127.0.0.1", port), 5)
            c.sendall(b"CONNECT files.pythonhosted.org:443 HTTP/1.1\r\n\r\n")
            head = b""
            while b"\r\n\r\n" not in head:
                head += c.recv(1024)
            c.sendall(b"ping")
            body = b""
            while len(body) < len(b"echo:ping") + len(payload):
                chunk = c.recv(65536)
                if not chunk:
                    break
                body += chunk
            c.close()
        check("the relay forwards a connection on 127.0.0.1 to the proxy's socket", head.startswith(b"HTTP/1.1 200") and body == b"echo:ping" + payload, head[:40].decode("latin-1"))
    finally:
        proxy.close()
        stub.close()
    check("closing the proxy removes its socket", not os.path.exists(sock))
    # the byte cap
    stub2 = socket.socket()
    stub2.bind(("127.0.0.1", 0))
    stub2.listen(2)
    big = b"q" * 4_000_000

    def serve2() -> None:
        try:
            conn, _ = stub2.accept()
            conn.recv(10)
            conn.sendall(big)
            conn.close()
        except OSError:
            pass

    threading.Thread(target=serve2, daemon=True).start()
    capped = pkgproxy.Proxy(sock, ["pypi.org"], 1_000_000).start()
    try:
        with mock.patch.object(pkgproxy.netsafe, "connect", lambda host, port, timeout=10.0, **kw: socket.create_connection(("127.0.0.1", stub2.getsockname()[1]), 5)):
            status, _data, s = _connect_through(sock, "pypi.org:443")
            s.sendall(b"go")
            total = 0
            while True:
                try:
                    chunk = s.recv(65536)
                except OSError:
                    break
                if not chunk:
                    break
                total += len(chunk)
            s.close()
        check("past the byte cap the transfer is cut and the proxy says it was exceeded", capped.exceeded and total < 3_000_000, f"{total} {capped.exceeded}")
    finally:
        capped.close()
        stub2.close()
    offline = pkgproxy.Proxy(sock, ["pypi.org"], 1000, offline=True).start()
    try:
        status, _d, s = _connect_through(sock, "pypi.org:443")
        s.close()
        check("offline: the proxy refuses even a listed host", status == 403 and offline.refused and "offline" in offline.refused[0][1])
    finally:
        offline.close()
    check("the real resolver is what judges addresses", pkgproxy.netsafe.connect is real)


# ---------------------------------------------------------------- wheels

def section_wheels() -> None:
    print("wheels")
    shutil.rmtree(wheels.directory(), ignore_errors=True)
    name, data = make_wheel("wheelpkg", "2.0")
    info = wheels.add(name, io.BytesIO(data))
    check("an upload is stored with its sha256", info["sha256"] == hashlib.sha256(data).hexdigest() and (wheels.directory() / name).read_bytes() == data and info["size"] == len(data))
    listed = wheels.listing()
    check("the listing shows name, size, sha256 and time", listed == [{"name": name, "size": len(data), "sha256": info["sha256"], "uploaded_at": info["uploaded_at"]}] and info["uploaded_at"].endswith("Z"), str(listed))
    _n, data2 = make_wheel("wheelpkg", "2.0", body="VALUE = 'new'\n")
    wheels.add(name, io.BytesIO(data2))
    check("the same name replaces the file and the hash follows", len(wheels.listing()) == 1 and wheels.listing()[0]["sha256"] == hashlib.sha256(data2).hexdigest())
    (wheels.directory() / "byhand-1.0-py3-none-any.whl").write_bytes(make_wheel("byhand", "1.0")[1])
    check("a wheel put in the folder by hand is listed with its hash computed", {w["name"] for w in wheels.listing()} == {name, "byhand-1.0-py3-none-any.whl"})
    d1 = wheels.digest()
    wheels.remove("byhand-1.0-py3-none-any.whl")
    check("delete removes the file and changes the digest", d1 != wheels.digest() and not (wheels.directory() / "byhand-1.0-py3-none-any.whl").exists())
    check("deleting a wheel that is not there is Missing", raises(wheels.Missing, wheels.remove, "nothere-1.0-py3-none-any.whl") is not None)
    for bad, word in (("../evil-1.0-py3-none-any.whl", "file name must look like"), ("x.zip", "file name must look like"), ("notawheel.whl", "not a wheel name"), ("a/b-1.0-py3-none-any.whl", "file name must look like"), ("", "file name must look like")):
        check(f"name refused: {bad!r}", word in messages(wheels.add, bad, io.BytesIO(data)), messages(wheels.add, bad, io.BytesIO(data)))
    check("something that is not a zip is refused", "not a valid wheel" in messages(wheels.add, "notzip-1.0-py3-none-any.whl", io.BytesIO(b"hello")))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("only.txt", "x")
    check("a zip without .dist-info/METADATA is refused", "METADATA" in messages(wheels.add, "nometa-1.0-py3-none-any.whl", io.BytesIO(buf.getvalue())))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x-1.0.dist-info/METADATA", "Name: x\n")
        z.writestr("../../escape.py", "x")
    check("a wheel with a path that leaves the package is refused", "outside the package" in messages(wheels.add, "x-1.0-py3-none-any.whl", io.BytesIO(buf.getvalue())))
    check("an empty file is refused", "empty" in messages(wheels.add, "empty-1.0-py3-none-any.whl", io.BytesIO(b"")))
    with mock.patch.object(wheels, "MAX_WHEEL_BYTES", 100):
        check("over the size cap is TooLarge and leaves nothing", raises(wheels.TooLarge, wheels.add, "big-1.0-py3-none-any.whl", io.BytesIO(data)) is not None
              and not [p for p in wheels.directory().iterdir() if p.name.startswith(".upload")] and not (wheels.directory() / "big-1.0-py3-none-any.whl").exists())
    check("a symlink in the folder is not listed", (lambda: (os.symlink("/etc/hostname", wheels.directory() / "link-1.0-py3-none-any.whl"), all(w["name"] != "link-1.0-py3-none-any.whl" for w in wheels.listing()))[1])())
    os.unlink(wheels.directory() / "link-1.0-py3-none-any.whl")


# ---------------------------------------------------------------- kernel

def section_kernel() -> None:
    print("kernel")
    clear_cache()
    shutil.rmtree(wheels.directory(), ignore_errors=True)
    stock(("kerpkg", "1.0"), ("kerpkg", "2.0"), ("otherpkg", "1.0"))
    pol = reset_policy()
    nb = "nbpkg1"
    principal = {"id": "", "username": "tester"}

    def run(code: str, op: str = "python", owner: str = ""):
        events = list(kernel_manager.execute_stream(nb, {"op": op, "code": code, "credential": None, "widgets": [], "principal": principal, "folder_id": ""}, "http://127.0.0.1:1", owner=owner))
        text = "".join(e["text"] for e in events if e.get("event") in ("stdout", "stderr"))
        return events[-1], text, events

    try:
        done, text, events = run("state = 41\nprint(state)")
        check("a plain cell runs and keeps state", text == "41\n" and done["error"] is None)
        done, text, events = run("%pip install kerpkg==1.0", "pip")
        check("%pip install builds the environment and prints pip's output as stdout events", "Successfully installed kerpkg-1.0" in text and all(e["event"] in ("started", "stdout", "stderr", "done") for e in events), text[-200:])
        check("the cell says Python was restarted, and the done event carries restarted: true", "Python interpreter will be restarted." in text and done.get("restarted") is True and done["error"] is None and done["result"] is None)
        done, text, _e = run("print('state' in globals())\nimport kerpkg\nprint(kerpkg.VALUE)")
        check("state is gone after the restart and the package imports", text == "False\n142\n" and done["error"] is None and not done.get("restarted"), text)
        done, text, _e = run("import sys, kerpkg\nprint(any(p.endswith('/site') and 'pkgenvs' in p for p in sys.path), kerpkg.__file__.split('pkgenvs')[0] != kerpkg.__file__)")
        check("the environment is on the notebook's path through PYTHONPATH, not installed into the server's Python", text == "True True\n", text)
        done, text, _e = run("import importlib.util\nprint(importlib.util.find_spec('kerpkg') is not None)", owner="someone-else")
        check("another person's kernel for the same notebook does not have it", text == "False\n", text)
        kernel_manager.shutdown(nb, "someone-else")
        done, text, _e = run("x = 1\ndbutils.library.restartPython()\nx = 2")
        check("dbutils.library.restartPython ends the cell and the done event says restarted", done.get("restarted") is True and done["error"] is None and "restart" not in done, str(done)[:200])
        done, text, _e = run("import kerpkg\nprint(kerpkg.VALUE, 'x' in globals())")
        check("after restartPython the installed library is still there and the state is gone", text == "142 False\n", text)
        done, text, _e = run("%pip list", "pip")
        check("%pip list shows the installed package without restarting", "kerpkg" in text and "1.0" in text and not done.get("restarted") and done["error"] is None)
        done, text, _e = run("%pip freeze", "pip")
        check("%pip freeze lists it as a pin", "kerpkg==1.0" in text and not done.get("restarted"), text[-120:])
        done, text, _e = run("%pip show kerpkg", "pip")
        check("%pip show prints its metadata", "Name: kerpkg" in text and "Version: 1.0" in text, text[:200])
        done, text, _e = run("%pip install otherpkg", "pip")
        check("installing a second package keeps the first (the set grows)", done.get("restarted") is True)
        done, text, _e = run("import kerpkg, otherpkg\nprint(kerpkg.VALUE, otherpkg.VALUE)")
        check("both import after the set grew", text == "142 142\n", text)
        done, text, _e = run("%pip install kerpkg==2.0", "pip")
        done, text, _e = run("import kerpkg\nprint(kerpkg.VALUE)")
        check("a new pin of the same package replaces the old one", text == "242\n", text)
        done, text, _e = run("%pip uninstall -y otherpkg", "pip")
        check("%pip uninstall removes it from the set and restarts", "Successfully uninstalled otherpkg" in text and done.get("restarted") is True, text[-200:])
        done, text, _e = run("import importlib.util\nprint(importlib.util.find_spec('otherpkg') is not None, importlib.util.find_spec('kerpkg') is not None)")
        check("the uninstalled package is gone, the other stays", text == "False True\n", text)
        done, text, _e = run("%pip uninstall zzz", "pip")
        check("uninstalling something that was never installed warns and does not restart", "Skipping zzz" in text and not done.get("restarted") and done["error"] is None, text)
        # refusals
        for line, word in (("%pip install -e .", "Editable"), ("%pip install git+https://github.com/a/b.git", "version control"), ("%pip install --index-url https://x.example/simple a", "custom package indexes are off"),
                           ("%pip install --trusted-host x a", "certificate checks"), ("%pip frobnicate", "install, uninstall, list, freeze or show"), ("%pip install", "needs at least one package"),
                           ("%pip install -r reqs.txt", "no folder to start from"), ("%pip install nosuchpkg==9", "Offline mode is on")):
            done, text, _e = run(line, "pip")
            err = done["error"] or {}
            check(f"refused in the cell: {line[:44]}", err.get("ename") == "PipError" and word in err.get("evalue", "") and not done.get("restarted"), str(err)[:240])
        check("the failed cell is a normal failed cell: error traceback names PipError", done["error"]["traceback"].startswith("PipError: "))
        done, text, _e = run("%pip install kerpkg\nprint(1)", "pip")
        check("a %pip cell shared with other code is a plain error", "must be the only command in its cell" in (done["error"] or {}).get("evalue", ""), str(done["error"]))
        reset_policy(mode="block-list", packages=["kerpkg"])
        done, text, _e = run("%pip install kerpkg", "pip")
        check("block list: the cell fails with the administrator's sentence", "kerpkg is blocked by the package policy set by your administrator (block list)." in (done["error"] or {}).get("evalue", ""), str(done["error"]))
        reset_policy(enabled=False)
        done, text, _e = run("%pip install otherpkg", "pip")
        check("installs turned off: the cell fails with the plain sentence", "turned off by your administrator" in (done["error"] or {}).get("evalue", ""))
        done, text, _e = run("%pip list", "pip")
        check("and %pip list is refused too", "turned off" in (done["error"] or {}).get("evalue", ""))
        reset_policy()
        # holds
        k = kernel_manager._kernels[(nb, "")]
        held_key = k.env.key if k.env else None
        check("the live kernel holds its environment (eviction cannot take it)", held_key in envs.held())
        kernel_manager.shutdown(nb)
        check("ending the kernel releases the hold", held_key not in envs.held())
        # cancel: an interrupt that arrives while the install runs stops it
        stock(("slowpkg", "1.0"))
        started = threading.Event()
        real_pump = install._pump

        def delayed_pump(handle, proxy, **kw):
            started.set()
            time.sleep(1.0)  # the interrupt arrives while pip is starting
            return real_pump(handle, proxy, **kw)

        result: list = []
        with mock.patch.object(install, "_pump", delayed_pump):
            t = threading.Thread(target=lambda: result.append(run("%pip install slowpkg", "pip")[0]))
            t.start()
            started.wait(20)
            interrupted = kernel_manager.interrupt(nb)
            t.join(60)
        check("interrupt while a %pip cell installs is accepted and the install is cancelled", interrupted is True and result and "cancelled" in (result[0]["error"] or {}).get("evalue", "").lower(),
              str(result[0]["error"] if result else None))
    finally:
        kernel_manager.shutdown(nb)
        kernel_manager.shutdown(nb, "someone-else")
        reset_policy()


# ---------------------------------------------------------------- api

def section_api() -> None:
    print("api")
    clear_cache()
    shutil.rmtree(wheels.directory(), ignore_errors=True)
    pkg_policy.path().unlink(missing_ok=True)
    settings_store.update_token_policy({"allow_admin_scopes": True})

    def person(username: str, role: str):
        role_id = next(r["id"] for r in settings_store.list_roles() if r["name"] == role)
        p = settings_store.create_principal("user", username, username, [role_id], [])
        token = settings_store.create_token(p["id"], creator=p, comment="packages check", lifetime_days=1, all_permissions=True, allow_admin=True)[1]
        return p, {"Authorization": f"Bearer {token}"}

    def audits(action: str) -> list:
        found = settings_store.query_audit(None, action, None, 50, 0)
        return found["items"] if isinstance(found, dict) else found

    client = TestClient(app, base_url="http://localhost:3000", headers={"Origin": "http://localhost:3000"})
    _admin, ah = person("pkg-admin@example.com", "Admin")
    _viewer, vh = person("pkg-viewer@example.com", "Viewer")
    check("anonymous callers get 401", client.get("/api/sandbox/packages").status_code == 401)
    for verb, url, kw in (("get", "/api/sandbox/packages", {}), ("put", "/api/sandbox/packages", {"json": {"offline": True}}), ("post", "/api/sandbox/packages/wheels", {"files": {"file": ("a-1.0-py3-none-any.whl", b"x")}}),
                          ("delete", "/api/sandbox/packages/wheels/a-1.0-py3-none-any.whl", {})):
        check(f"a viewer cannot {verb.upper()} {url.split('/api/sandbox/')[1]}", getattr(client, verb)(url, headers=vh, **kw).status_code == 403)
    r = client.get("/api/sandbox/packages", headers=ah)
    body = r.json()
    check("GET returns policy, choices, bounds, wheels, envs and problem", r.status_code == 200 and set(body) == {"policy", "choices", "bounds", "wheels", "envs", "problem"} and body["problem"] is None
          and set(body["policy"]) == set(pkg_policy.defaults()) and body["choices"] == {"mode": ["any", "allow-list", "block-list"]} and body["wheels"] == [] and body["envs"] == {"count": 0, "bytes": 0}
          and body["bounds"]["max_download_mb"] == {"min": 1, "max": 20480, "default": 500}, r.text[:300])
    for payload, status in (({"mode": "maybe"}, 422), ({"nope": 1}, 422), ({"offline": "yes"}, 422), ({"max_envs": 4.5}, 422), ({"max_envs": True}, 422), ({"index_url": "http://x"}, 400), ({"packages": ["bad name"]}, 400),
                            ({"extra_hosts": ["https://x"]}, 400), ({"timeout_seconds": 1}, 400), ({"packages": "x"}, 422)):
        r = client.put("/api/sandbox/packages", headers=ah, json=payload)
        check(f"PUT {json.dumps(payload)} is {status}", r.status_code == status, f"{r.status_code} {r.text[:120]}")
    check("a refused change wrote nothing", not pkg_policy.path().exists())
    before = len(audits("sandbox.packages.update"))
    r = client.put("/api/sandbox/packages", headers=ah, json={"mode": "block-list", "packages": ["Evil_Pkg", "torch-*"], "offline": True})
    check("a partial change is saved and the whole body comes back", r.status_code == 200 and r.json()["policy"]["packages"] == ["evil-pkg", "torch-*"] and r.json()["policy"]["offline"] is True
          and r.json()["policy"]["index_url"] == "https://pypi.org/simple", r.text[:200])
    entries = audits("sandbox.packages.update")
    check("it is audited once with before and after", len(entries) == before + 1 and entries[0]["details"]["offline"] == {"before": False, "after": True}, str(entries[:1])[:300])
    r = client.put("/api/sandbox/packages", headers=ah, json={"offline": True})
    check("saving the same value again is fine and not audited again", r.status_code == 200 and len(audits("sandbox.packages.update")) == before + 1)
    r = client.put("/api/sandbox/packages", headers=ah, json={"packages": []})
    check("a list replaces the whole list", r.json()["policy"]["packages"] == [])
    # wheels
    name, data = make_wheel("apiwheel", "3.0")
    r = client.post("/api/sandbox/packages/wheels", headers=ah, files={"file": (name, data, "application/octet-stream")})
    check("upload stores the wheel and returns the list", r.status_code == 200 and [w["name"] for w in r.json()["wheels"]] == [name] and r.json()["wheels"][0]["sha256"] == hashlib.sha256(data).hexdigest(), r.text[:200])
    check("the upload is audited with name, size and hash", audits("sandbox.packages.wheel.add") and audits("sandbox.packages.wheel.add")[0]["details"]["sha256"] == hashlib.sha256(data).hexdigest())
    for fname, content, status in (("notes.txt", b"hello", 400), ("x-1.0-py3-none-any.whl", b"not a zip", 400), ("bad name.whl", data, 400), ("", data, 422)):
        r = client.post("/api/sandbox/packages/wheels", headers=ah, files={"file": (fname, content, "application/octet-stream")})
        check(f"upload of {fname or '(no name)'!r} is {status}", r.status_code == status, f"{r.status_code} {r.text[:120]}")
    with mock.patch.object(wheels, "MAX_WHEEL_BYTES", 50):
        r = client.post("/api/sandbox/packages/wheels", headers=ah, files={"file": ("big-1.0-py3-none-any.whl", data, "application/octet-stream")})
        check("an oversize wheel is 413", r.status_code == 413, f"{r.status_code} {r.text[:120]}")
    r = client.get("/api/sandbox/packages", headers=ah)
    check("the failed uploads left nothing and GET lists the one wheel", [w["name"] for w in r.json()["wheels"]] == [name])
    r = client.delete(f"/api/sandbox/packages/wheels/{name}", headers=ah)
    check("delete removes it, audited", r.status_code == 200 and r.json()["wheels"] == [] and audits("sandbox.packages.wheel.delete"))
    check("deleting it again is 404", client.delete(f"/api/sandbox/packages/wheels/{name}", headers=ah).status_code == 404)
    check("a name with a traversal is refused", client.delete("/api/sandbox/packages/wheels/..%2F..%2Fetc%2Fpasswd", headers=ah).status_code in (400, 404))
    pkg_policy.path().write_text("{broken")
    r = client.get("/api/sandbox/packages", headers=ah)
    check("a damaged settings file is shown as a problem with the defaults", r.status_code == 200 and "not valid JSON" in (r.json()["problem"] or "") and r.json()["policy"]["offline"] is False)
    reset_policy()


def main() -> int:
    try:
        for section in (section_parsing, section_policy, section_settings, section_cache, section_limits, section_pipspec, section_proxy, section_wheels, section_kernel, section_api):
            try:
                section()
            except Exception as e:  # noqa: BLE001 - one broken section must not hide the others
                import traceback

                traceback.print_exc()
                check(f"{section.__name__} ran to the end", False, repr(e))
            finally:
                sandbox.install()
                sandbox.reset()
    finally:
        os.environ.pop("LAKEHOUSE_SANDBOX_GROUP", None)
    if failures:
        print(f"\n{len(failures)} check(s) failed:")
        for f in failures:
            print(" -", f)
        return 1
    print("\nall package checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
