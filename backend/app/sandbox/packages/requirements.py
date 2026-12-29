# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a person asks pip for, parsed, checked against the administrator's policy and reduced to a canonical set.

Three places produce requirements: a `%pip install ...` cell, a job task's `libraries` list and an app's requirements.txt. All of them end up as a `ReqSet`:
requirement lines (normalized by `packaging`), the hashes pinned for them, references to workspace wheel files and the few pip flags the platform allows. Nothing
here runs pip or touches the network. Every refusal is a `RequirementError` whose text is a plain sentence naming the thing that was refused and the setting
that decides it, written for the person who typed it.

Refused outright, whatever the policy says: editable installs, version control URLs (there is no git inside the sandbox), `--trusted-host` (it would switch off
certificate checks), and the options that would move pip out of the directory the platform gave it (`--target`, `--prefix`, `--root`, `--user`, `--proxy`, `--cert`,
`--client-cert`, `--no-verify`). Refused unless the administrator allows them: direct URLs and workspace wheel files (`allow_urls`), `--index-url`, `--extra-index-url`
and `--find-links` (`allow_custom_index`: https only, no credentials, host in `extra_hosts`), source builds (`allow_sdist`).
"""
import hashlib
import re
import shlex
from dataclasses import dataclass, field, replace
from typing import Any, Callable
from urllib.parse import urlsplit

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename

from app.sandbox.packages import policy as pkg_policy

MAX_REQUIREMENTS = 200
MAX_FILE_DEPTH = 5
MAX_LINE_CHARS = 2000
MAX_REQUIREMENTS_FILE_BYTES = 256 * 1024
VCS_SCHEMES = ("git+", "hg+", "svn+", "bzr+")
HASH = re.compile(r"^(sha256|sha384|sha512):[0-9a-f]{32,128}$")


class RequirementError(ValueError):
    """A request that cannot be honoured. `str(e)` is a plain sentence for the person."""


@dataclass(frozen=True)
class Req:
    """One thing to install. kind `pypi`: `line` is the normalized requirement ("requests[socks]>=2.31"); `file`: `ref` is a workspace file's id (a wheel);
    `url`: `ref` is an https address of a wheel or archive."""
    name: str  # canonical project name
    line: str
    kind: str = "pypi"
    ref: str = ""
    hashes: tuple[str, ...] = ()

    def key(self) -> str:
        return f"{self.kind}|{self.line}|{self.ref}|{','.join(sorted(self.hashes))}"


@dataclass(frozen=True)
class ReqSet:
    reqs: tuple[Req, ...] = ()
    pre: bool = False
    no_deps: bool = False
    require_hashes: bool = False
    index_url: str = ""  # a custom index a person named (allow_custom_index); empty: the policy's
    extra_index_urls: tuple[str, ...] = ()
    find_links: tuple[str, ...] = ()

    def names(self) -> list[str]:
        return [r.name for r in self.reqs]

    def hashed(self) -> bool:
        return self.require_hashes or any(r.hashes for r in self.reqs)

    def canonical(self) -> str:
        """A string that is the same for the same set whatever order it was asked in; the cache key hashes it."""
        parts = sorted(r.key() for r in self.reqs)
        flags = ["pre" if self.pre else "", "nodeps" if self.no_deps else "", "hashes" if self.hashed() else "", self.index_url, *self.extra_index_urls, "|", *self.find_links]
        return "\n".join([*parts, "--", *flags])

    def digest(self) -> str:
        return hashlib.sha256(self.canonical().encode()).hexdigest()

    def __bool__(self) -> bool:
        return bool(self.reqs)


@dataclass
class Context:
    """Who is asking and where relative workspace paths start. `files` reads a workspace file as the person (see sources.py); a test or a caller with no
    workspace passes its own."""
    policy: dict[str, Any]
    username: str = ""
    principal_id: str = ""
    base_folder_id: str = ""
    resolve_file: Callable[[str, "Context"], tuple[str, str]] | None = None  # path -> (file id, file name)
    read_text: Callable[[str, "Context"], str] | None = None  # path -> text of a requirements file the person may read
    seen: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- options

_IGNORED_FLAGS = {"-q", "--quiet", "-qq", "-v", "--verbose", "-U", "--upgrade", "--force-reinstall", "--no-cache-dir", "--disable-pip-version-check", "--no-warn-script-location",
                  "--no-input", "--prefer-binary", "--no-color", "--upgrade-strategy-eager", "-y", "--yes", "--no-clean", "--ignore-installed", "-I", "--no-warn-conflicts",
                  "--use-pep517", "--no-build-isolation", "--no-compile", "--compile"}
_IGNORED_WITH_VALUE = {"--progress-bar", "--upgrade-strategy", "--retries", "--timeout", "--exists-action"}
_ALWAYS_REFUSED = {
    "--trusted-host": "it would switch off certificate checks for that host",
    "--proxy": "package downloads go through the platform's own proxy",
    "--cert": "package downloads use the platform's certificates",
    "--client-cert": "package downloads use the platform's certificates",
    "--target": "the platform decides where packages are installed",
    "-t": "the platform decides where packages are installed",
    "--prefix": "the platform decides where packages are installed",
    "--root": "the platform decides where packages are installed",
    "--user": "the platform decides where packages are installed",
    "--no-verify": "it would switch off checks",
    "--break-system-packages": "packages are never installed into the server's Python",
    "--isolated": "pip settings are controlled by the platform",
    "--config-settings": "build settings are controlled by the platform",
    "-C": "build settings are controlled by the platform",
    "--global-option": "build settings are controlled by the platform",
    "--install-option": "build settings are controlled by the platform",
    "--no-build-isolation-check": "build settings are controlled by the platform",
    "--python": "packages are installed for this notebook's Python only",
    "--constraint": "constraints files are not supported; pin the versions in the requirements instead",
    "-c": "constraints files are not supported; pin the versions in the requirements instead",
    "--dry-run": "it installs nothing",
    "--report": "it writes files",
    "--src": "the platform decides where packages are installed",
    "--editable": "editable installs need the source on disk",
    "-e": "editable installs need the source on disk",
    "--no-index": "package sources are set by your administrator (offline mode)",
}


def _refuse_option(flag: str) -> RequirementError:
    why = _ALWAYS_REFUSED.get(flag)
    if why:
        return RequirementError(f"{flag} is not supported in %pip here: {why}.")
    return RequirementError(f"{flag} is not supported in %pip here. Supported: package names with versions, -r <workspace file>, --pre, --no-deps, --require-hashes, -U and -q.")


def _check_custom_url(flag: str, value: str, policy: dict[str, Any]) -> str:
    if not policy["allow_custom_index"]:
        raise RequirementError(f"{flag} is blocked by the package policy set by your administrator (custom package indexes are off). Ask an administrator to turn on "
                               "'allow custom index' and list the host, or to upload the package to the wheel cache.")
    try:
        text = pkg_policy.check_index_url(value, flag)
    except pkg_policy.PolicyError as e:
        raise RequirementError(str(e)) from None
    host = (urlsplit(text).hostname or "").lower()
    if host not in policy["extra_hosts"] and host != (urlsplit(policy["index_url"]).hostname or "").lower():
        raise RequirementError(f"The host {host} in {flag} is not on your administrator's list of package hosts, so it cannot be used.")
    return text


# ---------------------------------------------------------------- one requirement

def _split_hashes(line: str) -> tuple[str, tuple[str, ...]]:
    """("name==1.0", ("sha256:...",)) from `name==1.0 --hash=sha256:...`."""
    head, *rest = re.split(r"\s+--hash[= ]", " " + line.strip())
    hashes = []
    for h in rest:
        value = h.strip().split()[0] if h.strip() else ""
        if not HASH.match(value.lower()):
            raise RequirementError(f"'{value[:70]}' is not a hash pip understands; write --hash=sha256:<64 hex characters>")
        hashes.append(value.lower())
    return head.strip(), tuple(sorted(set(hashes)))


def _wheel_name(filename: str) -> str:
    try:
        return str(parse_wheel_filename(filename)[0])
    except InvalidWheelFilename:
        raise RequirementError(f"'{filename[:80]}' is not a wheel file name (expected name-version-python-abi-platform.whl)") from None


def _local_path_like(text: str) -> bool:
    return text.startswith(("/", "./", "../", "~", "file:")) or "\\" in text or bool(re.match(r"^[A-Za-z]:[\\/]", text)) or text.lower().endswith((".whl", ".tar.gz", ".zip"))


def parse_requirement(text: str, ctx: Context) -> Req:
    """One requirement. RequirementError for anything the policy or the platform does not allow."""
    raw, hashes = _split_hashes(text)
    if not raw:
        raise RequirementError("An empty requirement was found.")
    if len(raw) > MAX_LINE_CHARS:
        raise RequirementError("A requirement line is longer than 2000 characters.")
    policy = ctx.policy
    lowered = raw.lower()
    if lowered.startswith(VCS_SCHEMES) or re.search(r"@\s*(git|hg|svn|bzr)\+", lowered):
        raise RequirementError("Installing from a version control address (git+, hg+, svn+, bzr+) is not supported: there is no git inside the sandbox. "
                               "Build a wheel and upload it to the workspace, or ask your administrator to add it to the wheel cache.")
    if _local_path_like(raw) or re.match(r"^[a-z][a-z0-9+.-]*://", lowered):
        return _direct(raw, hashes, ctx)
    try:
        req = Requirement(raw)
    except InvalidRequirement:
        raise RequirementError(f"'{raw[:80]}' is not a valid requirement. Write a package name with an optional version, like requests or pandas==2.2.2.") from None
    if req.url:
        if req.url.lower().startswith(VCS_SCHEMES) or re.match(r"^(git|hg|svn|bzr)\+", req.url.lower()):
            raise RequirementError("Installing from a version control address (git+, hg+, svn+, bzr+) is not supported: there is no git inside the sandbox.")
        direct = _direct(req.url, hashes, ctx)
        return replace(direct, name=str(canonicalize_name(req.name)))
    name = str(canonicalize_name(req.name))
    refusal = pkg_policy.refusal_for(name, policy)
    if refusal:
        raise RequirementError(refusal)
    return Req(name=name, line=str(req), hashes=hashes)


def _direct(target: str, hashes: tuple[str, ...], ctx: Context) -> Req:
    """A URL (needs `allow_urls`) or a workspace wheel file (the person's own content, read through the workspace resolver) named as a requirement."""
    policy = ctx.policy
    if re.match(r"^https?://", target, re.I):
        if not policy["allow_urls"]:
            raise RequirementError(f"'{target[:80]}' is a direct address, which the package policy set by your administrator does not allow (URL installs are off). "
                                   "Install a package by name, upload the wheel to the workspace, or ask an administrator to allow URL installs.")
        if policy["offline"]:
            raise RequirementError("Offline mode is on, so nothing can be downloaded from an address. Upload the wheel to the workspace or ask an administrator to add it to the wheel cache.")
        try:
            text = pkg_policy.check_index_url(target.split("#")[0], "the address")
        except pkg_policy.PolicyError as e:
            raise RequirementError(str(e)) from None
        host = (urlsplit(text).hostname or "").lower()
        if host not in pkg_policy.allowed_hosts(policy):
            raise RequirementError(f"The host {host} is not on your administrator's list of package hosts, so '{target[:80]}' cannot be downloaded.")
        file = urlsplit(text).path.rsplit("/", 1)[-1]
        if not file.lower().endswith(".whl"):
            raise RequirementError("A direct address must point at a wheel (.whl) file; source archives are not installed from addresses.")
        name = _wheel_name(file)
        refusal = pkg_policy.refusal_for(name, policy)
        if refusal:
            raise RequirementError(refusal)
        return Req(name=name, line=file, kind="url", ref=text, hashes=hashes)
    if "://" in target or target.startswith("file:"):
        raise RequirementError(f"'{target[:80]}' uses an address type that is not supported. Use https:// to a wheel file or a workspace file path.")
    if ctx.resolve_file is None:
        raise RequirementError("Workspace files cannot be used here.")
    if not target.lower().endswith(".whl"):
        raise RequirementError(f"'{target[:80]}' is not a wheel (.whl) file. Only wheels are installed from files.")
    file_id, file_name = ctx.resolve_file(target, ctx)
    name = _wheel_name(file_name)
    refusal = pkg_policy.refusal_for(name, policy)
    if refusal:
        raise RequirementError(refusal)
    return Req(name=name, line=file_name, kind="file", ref=file_id, hashes=hashes)


# ---------------------------------------------------------------- requirements files

def _logical_lines(text: str) -> list[str]:
    out: list[str] = []
    buf = ""
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        line = buf + line
        buf = ""
        line = re.sub(r"(^|\s)#.*$", "", line).strip()
        if line:
            out.append(line)
    if buf.strip():
        out.append(re.sub(r"(^|\s)#.*$", "", buf).strip())
    return [ln for ln in out if ln]


class _Builder:
    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.reqs: dict[str, Req] = {}
        self.pre = self.no_deps = self.require_hashes = False
        self.index_url = ""
        self.extra: list[str] = []
        self.find: list[str] = []

    def add(self, req: Req) -> None:
        if len(self.reqs) >= MAX_REQUIREMENTS and req.name not in self.reqs:
            raise RequirementError(f"At most {MAX_REQUIREMENTS} requirements can be installed in one environment.")
        self.reqs[req.name] = req  # one entry per project: a later pin replaces an earlier one

    def option(self, flag: str, value: str | None) -> None:
        """One flag. `value` is None for a flag that takes none."""
        policy = self.ctx.policy
        if flag in _IGNORED_FLAGS:
            return
        if flag in ("--pre",):
            self.pre = True
        elif flag == "--no-deps":
            self.no_deps = True
        elif flag == "--require-hashes":
            self.require_hashes = True
        elif flag == "--only-binary":
            return  # wheels only is what the platform already does (unless the administrator allows source builds)
        elif flag == "--no-binary":
            if not policy["allow_sdist"]:
                raise RequirementError("--no-binary is blocked by the package policy set by your administrator (source builds are off: only wheels are installed).")
        elif flag in ("-i", "--index-url"):
            self.index_url = _check_custom_url(flag, value or "", policy)
        elif flag == "--extra-index-url":
            url = _check_custom_url(flag, value or "", policy)
            if url not in self.extra:
                self.extra.append(url)
        elif flag in ("-f", "--find-links"):
            url = _check_custom_url(flag, value or "", policy)
            if url not in self.find:
                self.find.append(url)
        elif flag in _IGNORED_WITH_VALUE:
            return
        else:
            raise _refuse_option(flag)

    def file(self, path: str) -> None:
        ctx = self.ctx
        if ctx.read_text is None:
            raise RequirementError("-r needs a requirements file in the workspace, and none can be read here.")
        if len(ctx.seen) >= MAX_FILE_DEPTH:
            raise RequirementError(f"Requirements files are nested more than {MAX_FILE_DEPTH} levels deep with -r.")
        if path in ctx.seen:
            raise RequirementError(f"The requirements file {path} includes itself.")
        text = ctx.read_text(path, ctx)
        if len(text.encode()) > MAX_REQUIREMENTS_FILE_BYTES:
            raise RequirementError(f"The requirements file {path} is larger than {MAX_REQUIREMENTS_FILE_BYTES // 1024} KB.")
        ctx.seen.append(path)
        try:
            for line in _logical_lines(text):
                self.line(line)
        finally:
            ctx.seen.pop()

    def line(self, line: str) -> None:
        """One logical line of a requirements file."""
        if not line.startswith("-"):
            self.add(parse_requirement(line, self.ctx))
            return
        try:
            tokens = shlex.split(line)
        except ValueError:
            raise RequirementError(f"The line '{line[:80]}' has unbalanced quotes.") from None
        self.tokens(tokens)

    def tokens(self, tokens: list[str]) -> None:
        """The words after `%pip install`, or one option line of a file."""
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            i += 1
            if not tok.startswith("-") or tok == "-":
                self.add(parse_requirement(tok, self.ctx))
                continue
            flag, eq, inline = tok.partition("=") if tok.startswith("--") else (tok, "", "")
            if not eq and len(tok) > 2 and not tok.startswith("--") and tok[:2] in ("-r", "-i", "-f", "-c", "-e", "-t", "-C"):
                flag, inline, eq = tok[:2], tok[2:], "="  # -rrequirements.txt
            takes_value = flag in ("-r", "--requirement", "-i", "--index-url", "--extra-index-url", "-f", "--find-links", "--only-binary", "--no-binary", "-c", "--constraint",
                                   "--trusted-host", "--proxy", "--cert", "--client-cert", "--target", "-t", "--prefix", "--root", "-e", "--editable", "--config-settings", "-C",
                                   "--global-option", "--install-option", "--python", "--src", *_IGNORED_WITH_VALUE)
            value: str | None = None
            if takes_value:
                if eq:
                    value = inline
                elif i < len(tokens):
                    value, i = tokens[i], i + 1
                else:
                    raise RequirementError(f"{flag} needs a value.")
            if flag in ("-r", "--requirement"):
                self.file(value or "")
            elif flag in ("-e", "--editable"):
                raise RequirementError("Editable installs (-e) are not supported: there is no source checkout inside the sandbox. Install the package from a wheel instead.")
            else:
                self.option(flag, value)

    def done(self) -> ReqSet:
        reqs = tuple(sorted(self.reqs.values(), key=lambda r: r.name))
        if self.require_hashes and any(not r.hashes for r in reqs):
            missing = next(r for r in reqs if not r.hashes)
            raise RequirementError(f"--require-hashes is on, but {missing.line} has no --hash pin. With hash checking every requirement needs one "
                                   "(`name==version --hash=sha256:...`), and so does every package it depends on, or add --no-deps.")
        return ReqSet(reqs, self.pre, self.no_deps, self.require_hashes, self.index_url, tuple(self.extra), tuple(self.find))


def parse_install(tokens: list[str], ctx: Context) -> ReqSet:
    """The arguments after `%pip install` (already split into words)."""
    b = _Builder(ctx)
    b.tokens(tokens)
    result = b.done()
    if not result.reqs:
        raise RequirementError("%pip install needs at least one package, for example %pip install requests==2.32.3 or %pip install -r requirements.txt")
    return result


def parse_requirements_text(text: str, ctx: Context) -> ReqSet:
    """The content of a requirements.txt (an app's, a job library's). May be empty."""
    b = _Builder(ctx)
    for line in _logical_lines(text):
        b.line(line)
    return b.done()


MAX_LIBRARIES = 50


def normalize_libraries(value: Any) -> list[dict[str, Any]]:
    """A task's `libraries` as stored: [{"pypi": {"package": "x==1"}}, {"requirements": "/path"}, {"whl": "/path"}]. RequirementError for any other shape or library type
    (jar, egg, maven and cran libraries have no meaning for a Python task on this server). Policy and workspace files are checked when the task runs."""
    if not isinstance(value, list):
        raise RequirementError("libraries must be a list such as [{\"pypi\": {\"package\": \"requests==2.32.3\"}}]")
    if len(value) > MAX_LIBRARIES:
        raise RequirementError(f"A task can have at most {MAX_LIBRARIES} libraries.")
    out: list[dict[str, Any]] = []
    for lib in value:
        if not isinstance(lib, dict) or len(lib) != 1:
            raise RequirementError("Each library must be an object with one key: pypi, requirements or whl.")
        (kind, item), = lib.items()
        if kind == "pypi":
            package = item.get("package") if isinstance(item, dict) else None
            if not isinstance(package, str) or not package.strip() or len(package) > MAX_LINE_CHARS:
                raise RequirementError("A pypi library needs a package, for example {\"pypi\": {\"package\": \"requests==2.32.3\"}}.")
            normalized: dict[str, Any] = {"package": package.strip()}
            if item.get("repo"):
                if not isinstance(item["repo"], str):
                    raise RequirementError("A pypi library's repo must be a text address.")
                normalized["repo"] = item["repo"].strip()
            out.append({"pypi": normalized})
        elif kind in ("requirements", "whl"):
            if not isinstance(item, str) or not item.strip() or len(item) > 1000:
                raise RequirementError(f"A {kind} library needs the workspace path of a file, for example {{\"{kind}\": \"/Workspace/Shared/{'requirements.txt' if kind == 'requirements' else 'pkg-1.0-py3-none-any.whl'}\"}}.")
            out.append({kind: item.strip()})
        else:
            raise RequirementError(f"The library type '{str(kind)[:30]}' is not supported: tasks run Python on this server, so use pypi, requirements or whl.")
    return out


def from_libraries(libraries: list[dict[str, Any]], ctx: Context) -> ReqSet:
    """A job task's `libraries` (Databricks shape: {"pypi": {"package": "x==1"}}, {"requirements": "/path"}, {"whl": "/path"}) as one set."""
    b = _Builder(ctx)
    for lib in libraries:
        if not isinstance(lib, dict) or len(lib) != 1:
            raise RequirementError("Each library must be one of {\"pypi\": {\"package\": ...}}, {\"requirements\": ...} or {\"whl\": ...}.")
        (kind, value), = lib.items()
        if kind == "pypi":
            package = value.get("package") if isinstance(value, dict) else None
            if not isinstance(package, str) or not package.strip():
                raise RequirementError("A pypi library needs a package, for example {\"pypi\": {\"package\": \"requests==2.32.3\"}}.")
            if isinstance(value, dict) and value.get("repo"):
                b.option("--index-url", str(value["repo"]))
            if package.lstrip().startswith("-"):
                b.line(package)
            else:
                b.add(parse_requirement(package, ctx))
        elif kind == "requirements":
            if not isinstance(value, str) or not value.strip():
                raise RequirementError("A requirements library needs the path of a requirements file in the workspace.")
            b.file(value.strip())
        elif kind == "whl":
            if not isinstance(value, str) or not value.strip():
                raise RequirementError("A whl library needs the path of a wheel file in the workspace.")
            if value.strip().startswith("/Volumes/"):
                raise RequirementError("Wheels in Unity Catalog volumes cannot be installed yet. Put the wheel in the workspace and use its workspace path.")
            b.add(parse_requirement(value.strip(), ctx))
        else:
            raise RequirementError(f"The library type '{str(kind)[:30]}' is not supported. Use pypi, requirements or whl.")
    return b.done()




# ---------------------------------------------------------------- sets

def merge(base: ReqSet | None, new: ReqSet) -> ReqSet:
    """`base` with `new` added: a project named in both takes the new entry, flags are kept."""
    if base is None:
        return new
    reqs = {r.name: r for r in base.reqs}
    reqs.update({r.name: r for r in new.reqs})
    extra = tuple(dict.fromkeys((*base.extra_index_urls, *new.extra_index_urls)))
    find = tuple(dict.fromkeys((*base.find_links, *new.find_links)))
    return ReqSet(tuple(sorted(reqs.values(), key=lambda r: r.name)), base.pre or new.pre, base.no_deps or new.no_deps, base.require_hashes or new.require_hashes,
                  new.index_url or base.index_url, extra, find)


def without(base: ReqSet, names: list[str]) -> tuple[ReqSet, list[str]]:
    """(the set without the named projects, the names that were not in it)."""
    wanted = [str(canonicalize_name(n)) for n in names]
    missing = [n for n in wanted if n not in base.names()]
    reqs = tuple(r for r in base.reqs if r.name not in wanted)
    return replace(base, reqs=reqs), missing


def check_policy(reqset: ReqSet, policy: dict[str, Any]) -> None:
    """The policy again, for a set built earlier (before the administrator changed it)."""
    if not policy["enabled"]:
        raise RequirementError("Package installs are turned off by your administrator.")
    for r in reqset.reqs:
        refusal = pkg_policy.refusal_for(r.name, policy)
        if refusal:
            raise RequirementError(refusal)
    if (reqset.index_url or reqset.extra_index_urls or reqset.find_links) and not policy["allow_custom_index"]:
        raise RequirementError("Custom package indexes are blocked by the package policy set by your administrator.")
    if any(r.kind == "url" for r in reqset.reqs) and not policy["allow_urls"]:
        raise RequirementError("Installing from a URL is blocked by the package policy set by your administrator.")


# ---------------------------------------------------------------- the %pip command

READ_COMMANDS = {
    "list": {"--format": 1, "--not-required": 0, "--exclude-editable": 0, "--include-editable": 0, "-l": 0, "--local": 0, "-e": 0, "--editable": 0},
    "freeze": {"--all": 0, "--exclude-editable": 0, "-l": 0, "--local": 0},
    "show": {"-f": 0, "--files": 0, "-v": 0, "--verbose": 0},
}
COMMANDS = ("install", "uninstall", *READ_COMMANDS)


@dataclass(frozen=True)
class Command:
    action: str  # install | uninstall | list | freeze | show
    args: tuple[str, ...] = ()  # install: the words after `install`; uninstall: package names; others: pip's arguments
    flags: tuple[str, ...] = ()


def parse_command(line: str) -> Command:
    """`%pip install -U requests` -> Command("install", ("-U", "requests")). RequirementError for an unknown subcommand or a bad shape."""
    try:
        words = shlex.split(line.strip()[len("%pip"):], comments=True)
    except ValueError:
        raise RequirementError("The %pip line has unbalanced quotes.") from None
    if not words or words[0] in ("-h", "--help", "help"):
        raise RequirementError("Usage: %pip install <package> [<package> ...] | -r <requirements file>; %pip uninstall <package>; %pip list; %pip freeze; %pip show <package>.")
    action, rest = words[0], words[1:]
    if action not in COMMANDS:
        raise RequirementError(f"%pip {action[:30]} is not supported here. Use %pip install, uninstall, list, freeze or show.")
    if action == "install":
        return Command("install", tuple(rest))
    if action == "uninstall":
        targets = [w for w in rest if not w.startswith("-")]
        flags = [w for w in rest if w.startswith("-")]
        for f in flags:
            if f not in ("-y", "--yes", "-q", "--quiet"):
                raise _refuse_option(f)
        if not targets:
            raise RequirementError("%pip uninstall needs a package name, for example %pip uninstall requests")
        for n in targets:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", n):
                raise RequirementError(f"'{n[:40]}' is not a package name.")
        return Command("uninstall", tuple(targets))
    allowed = READ_COMMANDS[action]
    out: list[str] = []
    names: list[str] = []
    i = 0
    while i < len(rest):
        w = rest[i]
        i += 1
        flag, eq, _val = w.partition("=")
        if w.startswith("-"):
            if flag not in allowed:
                raise RequirementError(f"{flag} is not supported in %pip {action} here (this server has no outbound access for it, or it is not needed).")
            out.append(w)
            if allowed[flag] and not eq:
                if i >= len(rest):
                    raise RequirementError(f"{flag} needs a value.")
                out.append(rest[i])
                i += 1
        else:
            names.append(w)
    if action == "show":
        if not names:
            raise RequirementError("%pip show needs a package name, for example %pip show requests")
        for n in names:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", n):
                raise RequirementError(f"'{n[:40]}' is not a package name.")
    elif names:
        raise RequirementError(f"%pip {action} takes no package names.")
    return Command(action, tuple(names), tuple(out))
