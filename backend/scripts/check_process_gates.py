#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Static check: every place the server starts a process, runs or loads code, or returns run output is classified and gated. Exits non-zero when one is not.

    cd backend && uv run python scripts/check_process_gates.py            # the check
    cd backend && uv run python scripts/check_process_gates.py --self-test  # proves the check fails on a new sink, an ungated route and an unclassified route
    cd backend && uv run python scripts/check_process_gates.py --list-sinks  # every sink module with what it does, for whoever has to classify a new one

Two rounds of penetration testing found the same bug twice: a route that starts server side work or reads run output, protected only by the coarse gate every writer passes
(`sql.execute`, `catalog.write`). This check keeps the third one from shipping. It reads the source and the route table (the app is imported, nothing is started, no network):

  sinks      an AST scan of backend/app for process, eval, deserialization, model and library loading. A module with a sink that is not in SINK_MODULES fails, so a new runner
             cannot land without someone writing down which permission, object level or sandbox protects it (a module that no route reaches says so). A stale entry fails too.
  gates      every route in GATES: the coarse gate (`rbac.route_denial`) or the route's own dependency or handler must name the permission, for a person who may write but may not
             run code and for a Viewer; a token scope must map the route to a scope that carries the permission, and a token that holds only read scopes must be refused.
  readers    every route in READERS (run, log, trace and output readers): the handler asks the resolver (`rbac.decide_object` and friends) or a permission.
  complete   every route that reaches a code-class sink through the call graph of the repo (conservative, name based) is in GATES, or in NOT_EXECUTING with the reason. A route this
             finds that is in neither fails with its name, the module it reaches and the path through the call graph.

The lists are data: a change to a route, a permission or a sink is a change here, in the same commit.
"""
import argparse
import ast
import collections
import inspect
import os
import re
import shutil
import sys
import tempfile
import types
from pathlib import Path
from typing import Any, NamedTuple

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
sys.path.insert(0, str(BACKEND))

# ----------------------------------------------------------------------------------------------------------------------------------------------- sinks

# What the scan looks for. Each rule is (kind, what it is); the scan resolves import aliases (`import subprocess as sp`, `from subprocess import run`).
PROCESS_ROOTS = {"subprocess"}
PROCESS_NOT_CALLS = {"TimeoutExpired", "CalledProcessError", "SubprocessError", "CompletedProcess", "DEVNULL", "PIPE", "STDOUT"}  # exceptions and constants of subprocess
DESERIALIZE_ROOTS = {"pickle", "cloudpickle", "joblib", "dill", "marshal", "shelve"}
EXEC_LIBRARIES = {  # importing these is a sink: the library starts a process or runs code of its own
    "git": "GitPython (runs the git binary)",
    "feast": "Feast (applies and serves a feature repository)",
    "mcp.client.stdio": "starts a local MCP server command",
    "pyspark": "Spark session (SQL can call JVM code: governance/codeguard.py)",
    "chdb": "embedded ClickHouse (executable(): governance/codeguard.py)",
}


class Sink(NamedTuple):
    kind: str  # process | eval | deserialize | load-model | import | library
    what: str
    line: int
    function: str | None  # dotted name of the enclosing function or method, None at module level


def dotted(node: ast.AST) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _imports(tree: ast.Module) -> dict[str, str]:
    """Local name -> the dotted name it stands for (`sp` -> `subprocess`, `run` -> `subprocess.run`)."""
    names: dict[str, str] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                names[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(n, ast.ImportFrom) and n.module and not n.level:
            for a in n.names:
                names[a.asname or a.name] = f"{n.module}.{a.name}"
    return names


def _call_sink(name: str, call: ast.Call) -> tuple[str, str] | None:
    root, last = name.split(".")[0], name.split(".")[-1]
    non_literal = bool(call.args) and not isinstance(call.args[0], ast.Constant)
    if root in PROCESS_ROOTS and last not in PROCESS_NOT_CALLS:
        return "process", name
    if name in ("os.system", "os.popen", "pty.spawn") or name.startswith(("os.exec", "os.spawn")) or (root == "asyncio" and "create_subprocess" in last):
        return "process", name
    if name in ("eval", "exec", "compile") and non_literal:
        return "eval", name
    if root in DESERIALIZE_ROOTS and last in ("load", "loads", "Unpickler"):
        return "deserialize", name
    if name == "yaml.unsafe_load" or (name in ("yaml.load", "yaml.full_load") and not any(k.arg == "Loader" and "Safe" in (dotted(k.value) or "") for k in call.keywords)):
        return "deserialize", name
    if name == "torch.load" or (last == "load_model" and root in ("mlflow", "torch")):
        return "load-model", name
    if (last == "import_module" or name == "__import__") and non_literal:
        return "import", name
    if root == "runpy" or last in ("spec_from_file_location", "exec_module") or name in ("ctypes.CDLL", "ctypes.cdll.LoadLibrary", "ctypes.PyDLL"):
        return "import", name
    if last in ("exec_command", "invoke_shell"):
        return "process", name  # a command on a remote host over SSH (paramiko channel)
    if name in ("multiprocessing.Process", "multiprocessing.Pool", "concurrent.futures.ProcessPoolExecutor"):
        return "process", name
    return None


class _Finder(ast.NodeVisitor):
    """Collects the sinks of one module. A sink inside a nested function belongs to the function or method that holds it (the call graph does not index nested functions)."""

    def __init__(self, known: dict[str, str]) -> None:
        self.known = known
        self.classes: list[str] = []
        self.function: str | None = None  # the outermost function or method being visited
        self.found: list[Sink] = []
        self.library_names: dict[str, str] = {}  # local name -> what the library it came from does
        self.reported: set[tuple[str | None, str]] = set()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if self.function is None:
            self.classes.append(node.name)
            self.generic_visit(node)
            self.classes.pop()
        else:
            self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if self.function is None:
            self.function = ".".join([*self.classes, node.name])
            self.generic_visit(node)
            self.function = None
        else:
            self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_Call(self, node: ast.Call) -> None:
        name = dotted(node.func)
        if name:
            head, _, rest = name.partition(".")
            hit = _call_sink(self.known.get(head, head) + ("." + rest if rest else ""), node)
            if hit:
                self.found.append(Sink(hit[0], hit[1], node.lineno, self.function))
        self.generic_visit(node)

    def _library(self, node: ast.stmt, module: str, names: list[tuple[str, str]]) -> None:
        for lib, what in EXEC_LIBRARIES.items():
            if module == lib or module.startswith(lib + "."):
                self.found.append(Sink("library", f"import {module} ({what})", node.lineno, self.function))
                self.library_names.update({local: what for local, _ in names})
                return

    def visit_Import(self, node: ast.Import) -> None:
        for a in node.names:
            self._library(node, a.name, [(a.asname or a.name.split(".")[0], a.name)])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and not node.level:
            self._library(node, node.module, [(a.asname or a.name, a.name) for a in node.names])

    def visit_Name(self, node: ast.Name) -> None:
        """A function that uses a name it imported from one of those libraries is a sink of its own (the import alone, at module level, is not)."""
        what = self.library_names.get(node.id)
        if what and self.function and isinstance(node.ctx, ast.Load) and (self.function, node.id) not in self.reported:
            self.reported.add((self.function, node.id))
            self.found.append(Sink("library", f"uses {node.id} ({what})", node.lineno, self.function))


def scan_source(source: str) -> list[Sink]:
    """Every sink in one module's source, with the function it sits in."""
    tree = ast.parse(source)
    finder = _Finder(_imports(tree))
    finder.visit(tree)
    return finder.found


def read_sources(root: Path) -> dict[str, str]:
    """Module name -> source text, for every module under `root` (the `app` package)."""
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*.py")):
        parts = list(path.relative_to(root.parent).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        out[".".join(parts)] = path.read_text(encoding="utf-8")
    return out


def scan_tree(sources: dict[str, str]) -> dict[str, list[Sink]]:
    """Module -> sinks, for the modules that have any."""
    found = {module: scan_source(text) for module, text in sources.items()}
    return {module: sinks for module, sinks in found.items() if sinks}


def timeouts_missing(source: str) -> list[int]:
    """Lines of `subprocess.run`, `call`, `check_call` and `check_output` without a `timeout`: a child that hangs would hold its request thread for ever."""
    known = _imports(ast.parse(source))
    lines: list[int] = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Call) and (name := dotted(n.func)):
            head, _, rest = name.partition(".")
            resolved = known.get(head, head) + ("." + rest if rest else "")
            if resolved in ("subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output") and not any(k.arg in ("timeout", None) for k in n.keywords):
                lines.append(n.lineno)
    return lines


# ------------------------------------------------------------------------------------------------------------------------------------------ call graph

# Method names of the standard types: a call such as `rows.append(x)` or `path.read_text()` is never taken for a call into this repo by name.
BUILTIN_METHODS = frozenset("""get set items keys values append add pop update read write close join split rsplit strip lstrip rstrip format copy clear extend remove insert count index find
replace lower upper startswith endswith encode decode sort setdefault discard exists mkdir open is_file is_dir resolve dump dumps load loads flush seek tell readline readlines
read_text write_text read_bytes write_bytes unlink rglob glob iterdir stat joinpath with_suffix relative_to as_posix isoformat strftime total_seconds hexdigest digest
fetchall fetchone fetchmany cursor commit rollback executemany executescript info debug warning error exception model_dump model_dump_json model_validate model_copy
wait result done cancel terminate kill poll communicate acquire release notify notify_all is_set set_result submit shutdown""".split())
UNIQUE_METHODS = 1  # a call on an object of unknown type is taken for a call of the method of that name when the repo has at most this many methods called so


class Graph:
    """A conservative, name based call graph of the `app` package. A function or method is a node (`module:func`, `module:Class.method`; nested functions belong to the one that
    holds them). A reference to a function, class or module level instance resolves through the imports; a call on an object whose type is not known (`thing.start()`) resolves
    to the method of that name when the repo has only a few of them. It over-approximates on purpose (an unclassified route is a prompt to look, not a verdict) and it misses what
    Python resolves at run time by other means: that is why GATES, the explicit list of routes, is the proof and this the net around it."""

    def __init__(self, sources: dict[str, str]) -> None:
        self.trees = {m: ast.parse(text) for m, text in sources.items()}
        self.imports: dict[str, dict[str, tuple[str, ...]]] = {}
        self.classes: dict[str, dict[str, ast.ClassDef]] = {}
        self.instances: dict[str, dict[str, str]] = {}
        self.funcs: dict[str, tuple[str, ast.AST, str | None]] = {}
        self.methods: dict[str, list[str]] = collections.defaultdict(list)
        self.class_methods: dict[tuple[str, str], dict[str, str]] = {}
        for module, tree in self.trees.items():
            self.imports[module] = self._imports(module, tree)
            self.classes[module] = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
            self.instances[module] = {t.id: dotted(n.value.func) or "" for n in tree.body if isinstance(n, ast.Assign) and len(n.targets) == 1
                                      and isinstance(t := n.targets[0], ast.Name) and isinstance(n.value, ast.Call)}
            self._index(module, tree.body, "", None)
        self.edges: dict[str, set[str]] = {}

    def _imports(self, module: str, tree: ast.Module) -> dict[str, tuple[str, ...]]:
        package = module if self._is_package(module) else module.rpartition(".")[0]
        names: dict[str, tuple[str, ...]] = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    names[a.asname or a.name.split(".")[0]] = ("mod", a.name if a.asname else a.name.split(".")[0])
            elif isinstance(n, ast.ImportFrom):
                base = n.module or ""
                if n.level:
                    keep = package.split(".")
                    keep = keep[:len(keep) - (n.level - 1)]
                    base = ".".join(keep + ([n.module] if n.module else []))
                for a in n.names:
                    names[a.asname or a.name] = ("from", base, a.name)
        return names

    def _is_package(self, module: str) -> bool:
        return any(m.startswith(module + ".") for m in self.trees)

    def _index(self, module: str, body: list[ast.stmt], prefix: str, cls: str | None) -> None:
        for n in body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fid = f"{module}:{prefix}{n.name}"
                self.funcs[fid] = (module, n, cls)
                if cls:
                    self.methods[n.name].append(fid)
                    self.class_methods.setdefault((module, cls), {})[n.name] = fid
            elif isinstance(n, ast.ClassDef):
                self._index(module, n.body, f"{prefix}{n.name}.", n.name)

    # -- symbols
    def symbol(self, module: str, name: str, depth: int = 0) -> tuple[str, Any] | None:
        """('func', fid) | ('class', (module, class)) | ('var', (module, name)) | ('module', module), following re-exports."""
        if module not in self.trees or depth > 5:
            return None
        if f"{module}:{name}" in self.funcs:
            return "func", f"{module}:{name}"
        if name in self.classes[module]:
            return "class", (module, name)
        if name in self.instances[module]:
            return "var", (module, name)
        imp = self.imports[module].get(name)
        if imp is None:
            return None
        if imp[0] == "mod":
            return "module", imp[1]
        full = f"{imp[1]}.{imp[2]}"
        if full in self.trees:
            return "module", full
        return self.symbol(imp[1], imp[2], depth + 1)

    def resolve(self, module: str, name: str) -> tuple[str, Any] | None:
        """The symbol a dotted name stands for in `module`: `rbac.has_permission`, `Manager.start`, `manager.start` (a module level instance)."""
        parts = name.split(".")
        sym = self.symbol(module, parts[0])
        i = 1
        while sym and sym[0] == "module" and i < len(parts):
            nxt = f"{sym[1]}.{parts[i]}"
            sym = ("module", nxt) if nxt in self.trees else self.symbol(sym[1], parts[i])
            i += 1
        if sym and sym[0] == "var":
            cls = self._class_of_instance(sym[1])
            sym = ("class", cls) if cls else None
        if sym and sym[0] == "class" and i < len(parts):
            fid = self.class_methods.get(sym[1], {}).get(parts[i])
            return ("func", fid) if fid else None
        return sym if sym and sym[0] != "module" and i >= len(parts) else None

    def _class_of_instance(self, var: tuple[str, str]) -> tuple[str, str] | None:
        module, name = var
        sym = self.resolve(module, self.instances[module][name]) if self.instances[module].get(name) else None
        return sym[1] if sym and sym[0] == "class" else None

    def _targets(self, sym: tuple[str, Any] | None) -> set[str]:
        if sym is None:
            return set()
        if sym[0] == "func":
            return {sym[1]}
        if sym[0] == "class":
            return {f for n, f in self.class_methods.get(sym[1], {}).items() if n in ("__init__", "__post_init__", "__enter__", "__call__")}
        return set()

    def _local_types(self, module: str, node: ast.AST) -> dict[str, tuple[str, str]]:
        """Parameters annotated with a class of the repo, and `x = Class(...)` inside the function."""
        types_: dict[str, tuple[str, str]] = {}
        args = node.args  # type: ignore[attr-defined]
        for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
            ann = a.annotation
            name = ann.value if isinstance(ann, ast.Constant) and isinstance(ann.value, str) else dotted(ann) if ann is not None else None
            sym = self.resolve(module, name) if name else None
            if sym and sym[0] == "class":
                types_[a.arg] = sym[1]
        for n in ast.walk(node):
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and (name := dotted(n.value.func)):
                sym = self.resolve(module, name)
                if sym and sym[0] == "class":
                    for t in n.targets:
                        key = t.id if isinstance(t, ast.Name) else dotted(t) if isinstance(t, ast.Attribute) else None
                        if key:
                            types_[key] = sym[1]
        return types_

    def edges_of(self, fid: str) -> set[str]:
        if fid in self.edges:
            return self.edges[fid]
        module, node, cls = self.funcs[fid]
        local = self._local_types(module, node)
        called = {id(n.func) for n in ast.walk(node) if isinstance(n, ast.Call)}
        out: set[str] = set()
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                out |= self._targets(self.symbol(module, n.id))
            elif isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load):
                name = dotted(n)
                parts = name.split(".") if name else []
                found: str | None = None
                if parts:
                    if parts[0] in ("self", "cls") and cls and len(parts) == 2:
                        found = self.class_methods.get((module, cls), {}).get(parts[1])
                    elif parts[0] in local and len(parts) >= 2:
                        found = self.class_methods.get(local[parts[0]], {}).get(parts[1])
                    elif len(parts) >= 3 and f"{parts[0]}.{parts[1]}" in local:
                        found = self.class_methods.get(local[f"{parts[0]}.{parts[1]}"], {}).get(parts[2])
                    if found:
                        out.add(found)
                    else:
                        sym = self.resolve(module, name)  # type: ignore[arg-type]
                        if sym:
                            out |= self._targets(sym)
                            found = "resolved"
                        elif (imp := self.imports[module].get(parts[0])) and imp[0] == "mod" and not imp[1].startswith("app"):
                            found = "third party"  # a call on a third party module is not a call into this repo
                if not found and id(n) in called and n.attr not in BUILTIN_METHODS:
                    candidates = self.methods.get(n.attr, [])
                    if len(candidates) <= UNIQUE_METHODS:
                        out.update(candidates)
        out.discard(fid)
        self.edges[fid] = out
        return out

    def walk(self, start: str | list[str], depth: int | None = None) -> dict[str, int]:
        """Function -> distance, for everything reachable from `start` (a function or several) within `depth` calls."""
        seen = {s: 0 for s in ([start] if isinstance(start, str) else start) if s in self.funcs}
        todo = list(seen)
        while todo:
            cur = todo.pop(0)
            if depth is not None and seen[cur] >= depth:
                continue
            for nxt in self.edges_of(cur):
                if nxt not in seen:
                    seen[nxt] = seen[cur] + 1
                    todo.append(nxt)
        return seen

    def path(self, start: str, goals: set[str]) -> list[str]:
        """The shortest chain of calls from `start` to any of `goals`, for the message that names a route."""
        prev: dict[str, str | None] = {start: None}
        todo = [start]
        while todo:
            cur = todo.pop(0)
            if cur in goals:
                chain: list[str] = []
                node: str | None = cur
                while node:
                    chain.append(node)
                    node = prev[node]
                return chain[::-1]
            for nxt in self.edges_of(cur):
                if nxt not in prev:
                    prev[nxt] = cur
                    todo.append(nxt)
        return []

    def reverse_reach(self, goals: set[str]) -> set[str]:
        """Every function from which one of `goals` can be reached."""
        reverse: dict[str, set[str]] = collections.defaultdict(set)
        for fid in self.funcs:
            for nxt in self.edges_of(fid):
                reverse[nxt].add(fid)
        seen = set(goals)
        todo = list(goals)
        while todo:
            for caller in reverse.get(todo.pop(), ()):
                if caller not in seen:
                    seen.add(caller)
                    todo.append(caller)
        return seen


# ----------------------------------------------------------------------------------------------------------------------------------- what is classified

# Every module of backend/app with a sink (`--list-sinks` prints them), and what protects it. The class says how a route may reach it:
#   code      runs code, a command or an artifact a person supplied. Every route that reaches it through the call graph is in GATES or in NOT_EXECUTING.
#   service   starts or stops a process of the platform itself with an argv the platform builds (MLflow, the AI gateway, Postgres, the Unity Catalog server ...): an administrator's
#             permission, never a person's program.
#   data      runs fixed code over a person's data (document parsers, OCR, converters): the document is data, not code.
#   internal  no route hands it anything it executes (verification harnesses, tables of module names, the server's own temporary files).
# The reason must name the permission, the object level or the sandbox that protects it, or say `internal, no route reaches it`.
SINK_MODULES: dict[str, tuple[str, str]] = {
    "app.kernel.worker": ("code", "notebook cells and job Python tasks run in the kernel worker: code.execute (route dependency on /api/workspace/notebooks/*/run, scope workspace.run), notebook CAN_RUN; "
                                  "%sh needs shell.execute (kernel/magics.py); started through sandbox.launch (kernel spec)"),
    "app.kernel.manager": ("code", "starts the kernel processes of notebooks through sandbox.launch: code.execute and notebook CAN_RUN on every route that reaches it; its two `ps` calls have fixed argv"),
    "app.sandbox.local_runner": ("code", "the unsandboxed fallback of sandbox.launch: runs what apps, serving endpoints, kernels and skills hand it; each caller holds code.execute, apps.create or CAN_MANAGE first"),
    "app.sandbox.packages.pip_runner": ("code", "pip of the package installer, run inside its own sandbox: admin.manage (/api/sandbox/packages, token scope admin.manage)"),
    "app.agents.skill_runner": ("code", "exec of a skill's Python inside the skill sandbox: code.execute and skill CAN_USE or CAN_EDIT (routers/skills.py, agents/tools.py), OS sandbox"),
    "app.agents.skills": ("code", "launches the skill runner through sandbox.launch: code.execute and skill CAN_USE; the agent's skill tools run as the caller, so they need code.execute too"),
    "app.apps.runner": ("code", "the supervisor of a hosted app's process: apps.create and app CAN_MANAGE (routers/apps.py _builder), sandbox.launch (systemd unit on Linux)"),
    "app.apps.manager": ("code", "starts, stops and watches hosted app processes: apps.create to create, deploy, start, restart and edit the source, CAN_MANAGE to stop and delete; sandbox.launch"),
    "app.apps.git_source": ("code", "clones the Git source of an app: apps.create and app CAN_MANAGE, the repository URL passes netsafe"),
    "app.routers.dbt": ("code", "dbt runs: code.execute (route dependency on POST /api/dbt/runs, cancel and the run log, token scope dbt.run)"),
    "app.dbtaccess": ("code", "the dbt command line of a run: code.execute (POST /api/dbt/runs, job dbt tasks need code.execute at save)"),
    "app.dbtvalidate": ("code", "`dbt parse` and `dbt compile` of a scratch copy of the project for the editor's check, on fixed argv with a timeout: code.execute (POST /api/dbt/files/validate, route dependency, token scope dbt.run)"),
    "app.dbtmeta": ("service", "`dbt parse` of the project for the explorer, on fixed argv with a timeout, run on demand when the project's files changed: the macros it evaluates are the project's own, written by code.execute holders (dbt files, Git folders), and every reader of the catalog triggers it, not supplies it"),
    "app.routers.experiments": ("code", "the training subprocess `app.ml.train_job`: code.execute (rbac.EXECUTE_ROUTES, route dependency, token scope ml.run) and experiment CAN_EDIT"),
    "app.ml.feast_repo": ("code", "`feast apply` and the feature server: code.execute and catalog.write (rbac.EXECUTE_ROUTES, route dependency, token scope ml.run)"),
    "app.ml.guard": ("code", "runs inside the feature server and the scoring process children only: code.execute to start them (EXECUTE_ROUTES), sandbox.launch for serving"),
    "app.routers.features": ("code", "the feature store routes import Feast: code.execute and catalog.write on every route that changes definitions (rbac.EXECUTE_ROUTES, token scope ml.run)"),
    "app.git.ops": ("code", "git on Git folders: catalog.write at the coarse gate (rbac.MANAGE_PERMISSIONS /api/git), routers/git.py _writer, Git folder CAN_EDIT or CAN_MANAGE, token scope git.write; "
                            "clone URLs pass netsafe"),
    "app.mcp.client": ("code", "a stdio MCP server runs a configured command: engines.manage to register or change one (routers/mcp.py _stdio_permission), MCP server CAN_USE to call it"),
    "app.cloud.ssh": ("code", "commands on a remote host over SSH: engines.manage on every route (routers/remote.py, clouds.py, instances.py, serverless.py), host key pinned; job tasks that run there need code.execute"),
    "app.serverless.local": ("code", "the worker of a local pool, on this machine: engines.manage on every pool route, and code.execute (shell.execute for a shell) to run Python, dbt or a shell on it (routers/serverless.py _require_code)"),
    "app.serverless.worker.local_worker": ("code", "the worker process of a local pool: engines.manage to manage the pool, code.execute to run Python, dbt or a shell (routers/serverless.py _require_code)"),
    "app.serverless.worker.runner": ("code", "runs one task on a pool worker: engines.manage on the pool, code.execute for Python, dbt and shell runs; job tasks need code.execute at save"),
    "app.serverless.skypilot": ("code", "SkyPilot cloud pools: engines.manage on every pool route, code.execute to run Python, dbt or a shell on one"),
    "app.engines.spark_engine": ("service", 'Spark SQL session of the platform; what a statement may start in it (TRANSFORM ... USING, reflect(), ADD JAR, CREATE FUNCTION AS) needs code.execute: governance/codeguard.py in plan_statement, for every statement of every engine'),
    "app.engines.chdb_engine": ("service", 'embedded ClickHouse session of the platform; executable() needs code.execute (governance/codeguard.py in plan_statement), and people limited by table access cannot use the engine'),
    "app.ml.procs": ("service", "starts the MLflow tracking server and the model gateway processes with fixed argv, lazily or by code.execute routes (serving, training); no person's program"),
    "app.routers.serving": ("service", "one `ps` call with fixed argv to read a serving process's CPU and memory; starting an endpoint needs code.execute (rbac.EXECUTE_ROUTES, serving._runner) and CAN_MANAGE"),
    "app.ai.gateway": ("service", "the LiteLLM gateway process with fixed argv: admin.manage (rbac.MANAGE_PERMISSIONS /api/gateway, token scope admin.manage)"),
    "app.env.manager": ("service", "environment instances (uvicorn) with fixed argv: the control plane, admin.manage in the workspace and the account roles for environments"),
    "app.lake.uc_server": ("service", "the Unity Catalog server: engines.manage on /api/uc/install, start and stop (route dependency, token scope compute.manage); fixed argv"),
    "app.lakebase.backrest": ("service", "pgBackRest of a managed PostgreSQL instance with fixed argv: engines.manage on every /api/lakebase route that changes anything, token scope lakebase.manage"),
    "app.lakebase.dataapi": ("service", "the Data API (PostgREST) process of an instance with fixed argv: engines.manage, token scope lakebase.manage"),
    "app.lakebase.pooler": ("service", "the connection pooler of an instance with fixed argv: engines.manage, token scope lakebase.manage"),
    "app.lakebase.tools": ("service", "PostgreSQL client tools with fixed argv for credentials and TLS: engines.manage (and sql.execute for a person's own logins), token scope lakebase.manage"),
    "app.engines.postgres_engine": ("service", "pg_ctl and psql of the managed PostgreSQL with fixed argv: engines.manage on /api/engines; statements run as a role without file or program privileges"),
    "app.serverless.credentials": ("service", "writes cloud credentials for a SkyPilot call, fixed argv: engines.manage on every pool route"),
    "app.docintel.parse.workers": ("data", "parser worker subprocesses with fixed argv over an uploaded document: docintel.run (route dependency); the document is data"),
    "app.docintel.parse.ocr": ("data", "tesseract and version probes with fixed argv over an uploaded image: docintel.run; the image is data"),
    "app.vector.parse": ("data", "parse worker with fixed argv over an uploaded document for AI search: catalog.write (route dependency, token scope vector.manage); the document is data"),
    "app.agents.evals": ("service", "the evaluation recorder `app.agents.eval_worker` is a platform child with fixed argv: starting an evaluation needs code.execute (rbac.EXECUTE_ROUTES, route dependency ml_permissions.runner, token scope ai.manage), eval set CAN_RUN"),
    "app.aiprotect.provider_config": ("internal", "internal, no route reaches it with a name of its own: importlib loads provider modules from a fixed table"),
    "app.cloud.providers": ("internal", "internal, no route reaches it with a name of its own: importlib loads cloud provider modules from a fixed table"),
    "app.docintel.registry": ("internal", "internal, no route reaches it with a name of its own: importlib loads Document Intelligence plug-ins from a fixed table and entry points"),
    "app.onboarding.registry": ("internal", "internal, no route reaches it with a name of its own: importlib loads the setup companion's steps from a fixed table"),
    "app.lakebase.confd": ("internal", "internal, no route reaches it with a name of its own: importlib loads the extension handlers from a fixed table"),
    "app.main": ("internal", "internal, no route reaches it: importlib loads the router modules found in app/routers when the server starts"),
    "app.docintel.classify.local": ("internal", "internal, no route reaches it with a path: joblib loads only files the server wrote under the Document Intelligence classifiers directory (model_file refuses any other path)"),
    "app.docintel.sqlfuncs.duckdb_udfs": ("internal", "internal, no route reaches it with text of its own: eval builds a lambda from generated argument names only"),
    "app.routers.export": ("internal", "internal, no route reaches it with a file of its own: pickle reads back the batches this process wrote to its own unnamed temporary file"),
    "app.cloud.verify.aws_moto": ("internal", "internal, no route reaches it: a verification harness run by hand"),
    "app.cloud.verify.rest_do_hetzner": ("internal", "internal, no route reaches it: a verification harness run by hand"),
    "app.cloud.verify.ssh_check": ("internal", "internal, no route reaches it: a verification harness run by hand"),
    "app.cloud.verify.worker_check": ("internal", "internal, no route reaches it: a verification harness run by hand"),
    "app.serverless.verify.local_flow": ("internal", "internal, no route reaches it: a verification harness run by hand"),
}

# What starts, or reads output of, work on the server by route. (method, path, permission, how). `method` * means every method that changes something; a path ending in /** is every
# route under it. `permission` is what a person who may write but may not run code has to hold; `how` says where the gate lives, for the table in docs/security-guide.md:
# object level, sandbox, token scope.
class Gate(NamedTuple):
    method: str  # a method, `*` for every method that changes something, `any` for every method
    path: str  # a route template as the app lists it; a trailing /** is every route under it
    permission: str
    object_level: str = "-"
    sandbox: str = "-"
    token: bool = True  # False: the token scope of the route does not carry the permission by design (the route asks for it again and a token is capped by its scopes)


GATES: tuple[Gate, ...] = (
    # -- model serving (round one): coarse gate rbac.EXECUTE_ROUTES, route dependency serving._runner
    Gate("POST", "/api/serving", "code.execute", "serving endpoint: creator CAN_MANAGE", "serving sandbox (systemd unit on Linux, else the platform user)"),
    Gate("POST", "/api/serving/{name}/start", "code.execute", "serving endpoint CAN_MANAGE", "serving sandbox"),
    Gate("PATCH", "/api/serving/{name}", "code.execute", "serving endpoint CAN_MANAGE", "serving sandbox"),
    Gate("PUT", "/api/models/{name}/aliases/{alias}", "code.execute", "model CAN_MANAGE; a serving endpoint that follows the alias runs the new version", "serving sandbox", token=False),
    # -- notebooks, jobs, dbt
    Gate("POST", "/api/workspace/notebooks/{node_id}/run", "code.execute", "notebook CAN_RUN", "kernel sandbox (sandbox.launch); %sh also needs shell.execute"),
    Gate("POST", "/api/workspace/notebooks/run-child", "code.execute", "notebook CAN_RUN", "kernel sandbox"),
    Gate("POST", "/api/workspace/notebooks/{node_id}/kernel/interrupt", "code.execute", "notebook CAN_RUN", "kernel sandbox"),
    Gate("GET", "/api/workspace/notebooks/{node_id}/kernel/variables", "code.execute", "notebook CAN_RUN", "kernel sandbox"),
    Gate("POST", "/api/jobs", "code.execute", "-", "kernel sandbox for notebook and Python tasks; none for dbt and shell tasks"),
    Gate("PUT", "/api/jobs/{job_id}", "code.execute", "job CAN_MANAGE; the run-as identity must hold it too", "as POST /api/jobs"),
    Gate("POST", "/api/jobs/{job_id}/run-as", "code.execute", "job CAN_MANAGE; the new run-as identity must hold it", "as POST /api/jobs"),
    Gate("POST", "/api/jobs/{job_id}/run", "code.execute", "job CAN_MANAGE_RUN; the run-as identity must still hold it", "as POST /api/jobs"),
    Gate("POST", "/api/jobs/runs/{run_id}/retry", "code.execute", "job CAN_MANAGE_RUN", "as POST /api/jobs"),
    Gate("POST", "/api/2.1/jobs/create", "code.execute", "-", "as POST /api/jobs"),
    Gate("POST", "/api/2.1/jobs/update", "code.execute", "job CAN_MANAGE", "as POST /api/jobs"),
    Gate("POST", "/api/2.1/jobs/reset", "code.execute", "job CAN_MANAGE", "as POST /api/jobs"),
    Gate("POST", "/api/2.1/jobs/run-now", "code.execute", "job CAN_MANAGE_RUN", "as POST /api/jobs"),
    Gate("POST", "/api/2.1/jobs/runs/submit", "code.execute", "-", "as POST /api/jobs"),
    Gate("POST", "/api/2.1/jobs/runs/repair", "code.execute", "job CAN_MANAGE_RUN", "as POST /api/jobs"),
    Gate("POST", "/api/dbt/runs", "code.execute", "-", "none: dbt runs as the platform user"),
    Gate("POST", "/api/dbt/runs/{run_id}/cancel", "code.execute"),
    Gate("GET", "/api/dbt/runs/{run_id}", "code.execute", token=False),  # the log holds compiled SQL, errors and row values
    Gate("GET", "/api/dbt/runs/{run_id}/stream", "code.execute", token=False),
    Gate("POST", "/api/dbt/files", "code.execute", "-", "none: writes a model, macro, seed or test that dbt runs as the platform user"),
    Gate("PUT", "/api/dbt/files", "code.execute", "-", "as POST /api/dbt/files"),
    Gate("DELETE", "/api/dbt/files", "code.execute", "-", "as POST /api/dbt/files"),
    Gate("POST", "/api/dbt/files/validate", "code.execute", "-", "none: `dbt parse` and `dbt compile` of a scratch copy run the project's macros as the platform user"),
    Gate("POST", "/api/dbt/sources/render", "code.execute", "-", "none: builds YAML text for the editor, nothing is written"),
    Gate("POST", "/api/prep/export-dbt", "code.execute", "-", "none: writes dbt files", token=False),
    # -- skills, agents, evaluations
    Gate("POST", "/api/skills", "code.execute", "skill: creator CAN_MANAGE", "OS sandbox (sandbox-exec or bubblewrap), refuses to run without one"),
    Gate("POST", "/api/skills/import", "code.execute", "skill CAN_EDIT", "OS sandbox"),
    Gate("PUT", "/api/skills/{name}", "code.execute", "skill CAN_EDIT", "OS sandbox"),
    Gate("POST", "/api/skills/{name}/versions/{version}/restore", "code.execute", "skill CAN_EDIT", "OS sandbox"),
    Gate("POST", "/api/skills/{name}/tools/{tool}/call", "code.execute", "skill CAN_USE", "OS sandbox"),
    Gate("POST", "/api/agents/{name}/run", "code.execute", "agent CAN_RUN; Python skill tools are left out for a caller without it", "OS sandbox", token=False),
    Gate("POST", "/api/agents/{name}/invoke", "code.execute", "agent CAN_RUN; as run", "OS sandbox", token=False),
    Gate("POST", "/api/playground/conversations/{conv_id}/send", "code.execute", "conversation owner; skill tools need it", "OS sandbox", token=False),
    Gate("POST", "/api/evals/runs", "code.execute", "eval set CAN_RUN, agent CAN_RUN or model CAN_QUERY", "none: the MLflow recorder is a platform child"),
    # -- hosted apps (round one): route dependency apps._builder
    Gate("POST", "/api/apps", "apps.create", "-", "app sandbox (systemd unit on Linux, else the platform user)"),
    Gate("POST", "/api/apps/{app_id}/deploy", "apps.create", "app CAN_MANAGE", "app sandbox"),
    Gate("POST", "/api/apps/{app_id}/start", "apps.create", "app CAN_MANAGE", "app sandbox"),
    Gate("POST", "/api/apps/{app_id}/restart", "apps.create", "app CAN_MANAGE", "app sandbox"),
    Gate("PUT", "/api/apps/{app_id}/files/{rel}", "apps.create", "app CAN_MANAGE", "app sandbox"),
    Gate("DELETE", "/api/apps/{app_id}/files/{rel}", "apps.create", "app CAN_MANAGE", "app sandbox"),
    Gate("PUT", "/api/apps/{app_id}/env", "apps.create", "app CAN_MANAGE", "app sandbox"),
    # -- Git (round one): coarse gate rbac.MANAGE_PERMISSIONS, router dependency git._writer
    Gate("*", "/api/git/**", "catalog.write", "Git folder CAN_EDIT or CAN_MANAGE", "none: git runs as the platform user, clone URLs pass netsafe"),
    Gate("GET", "/api/git/**", "catalog.write", "Git folder CAN_VIEW", "none", token=False),
    # -- training and the feature store (round two): rbac.EXECUTE_ROUTES, ml_permissions.runner, scope ml.run
    Gate("POST", "/api/experiments/train", "code.execute", "experiment CAN_EDIT", "none: the training child is outside the sandbox's port range"),
    Gate("POST", "/api/features/entities", "code.execute", "feature view CAN_MANAGE", "none: the feature store child is outside the sandbox's port range"),
    Gate("DELETE", "/api/features/entities/{name}", "code.execute", "feature view CAN_MANAGE", "none"),
    Gate("POST", "/api/features/views", "code.execute", "feature view CAN_MANAGE", "none"),
    Gate("DELETE", "/api/features/views/{name}", "code.execute", "feature view CAN_MANAGE", "none"),
    Gate("POST", "/api/features/services", "code.execute", "feature view CAN_MANAGE", "none"),
    Gate("DELETE", "/api/features/services/{name}", "code.execute", "feature view CAN_MANAGE", "none"),
    Gate("POST", "/api/features/apply", "code.execute", "feature view CAN_MANAGE", "none"),
    Gate("POST", "/api/features/materialize", "code.execute", "feature view CAN_EDIT", "none"),
    Gate("POST", "/api/features/server/start", "code.execute", "-", "none"),
    # -- compute and platform services: engines.manage or admin.manage, never a person's program
    Gate("*", "/api/engines/**", "engines.manage", "-", "none: engines are the platform's own processes"),
    Gate("*", "/api/2.1/clusters/**", "engines.manage", "-", "none"),
    Gate("POST", "/api/uc/install", "engines.manage", "-", "none: the Unity Catalog server"),
    Gate("POST", "/api/uc/start", "engines.manage", "-", "none"),
    Gate("POST", "/api/uc/stop", "engines.manage", "-", "none"),
    Gate("*", "/api/clouds/**", "engines.manage", "-", "-"),
    Gate("*", "/api/instances/**", "engines.manage", "-", "-"),
    Gate("*", "/api/remote/**", "engines.manage", "-", "none: fixed commands over SSH on a host with a pinned key"),
    Gate("*", "/api/serverless/**", "engines.manage", "-", "none: the pool's worker runs on its host (this server, for a local pool)"),
    Gate("POST", "/api/serverless/pools/{pid}/run", "code.execute", "-", "none: runs on the pool's host; a shell also needs shell.execute", token=False),
    Gate("*", "/api/lakebase/{instance}/backups/**", "engines.manage", "-", "none: PostgreSQL tools with fixed argv"),
    Gate("*", "/api/lakebase/{instance}/connect/**", "engines.manage", "-", "none: the logins of a person's own (scope lakebase.credentials) also need sql.execute", token=False),
    Gate("POST", "/api/lakebase/{instance}/connect/enable", "engines.manage", "-", "none"),
    Gate("POST", "/api/lakebase/{instance}/connect/disable", "engines.manage", "-", "none"),
    Gate("POST", "/api/lakebase/{instance}/connect/exposure", "engines.manage", "-", "none"),
    Gate("PUT", "/api/lakebase/{instance}/connect/settings", "engines.manage", "-", "none"),
    Gate("POST", "/api/lakebase/{instance}/connect/tls/rotate", "engines.manage", "-", "none"),
    Gate("*", "/api/lakebase/{instance}/data-api/**", "engines.manage", "-", "none"),
    Gate("*", "/api/lakebase/{instance}/extensions/**", "engines.manage", "-", "none"),
    Gate("*", "/api/lakebase/{instance}/security/**", "engines.manage", "-", "none"),
    Gate("*", "/api/gateway/**", "admin.manage", "gateway endpoint CAN_QUERY may query (rbac.object_posts)", "none: the LiteLLM process", token=False),
    Gate("POST", "/api/gateway/models", "admin.manage", "-", "none"),
    Gate("POST", "/api/gateway/start", "admin.manage", "-", "none"),
    Gate("PUT", "/api/sandbox/packages", "admin.manage", "-", "package installer sandbox"),
    Gate("POST", "/api/sandbox/packages/wheels", "admin.manage", "-", "package installer sandbox"),
    Gate("DELETE", "/api/sandbox/packages/wheels/{name}", "admin.manage"),
    Gate("PUT", "/api/sandbox/settings", "admin.manage"),
    Gate("POST", "/api/mcp/servers", "engines.manage", "-", "none: only for a stdio server (a local command); http and sse servers need nothing more", token=False),
    Gate("PATCH", "/api/mcp/servers/{server_id}", "engines.manage", "MCP server CAN_MANAGE", "none: as above", token=False),
)

# Routes the call graph reaches a code-class sink from and that do not run a person's code or command, with why.
NOT_EXECUTING: tuple[tuple[str, str], ...] = (
    (r"^GET /api/(agents/catalog|ai-governance/tool-catalog|mcp/hosted|playground/models|skills(/[^/]+(/versions)?)?)$|^POST /api/playground/conversations$",
     "lists skill tools (a new Playground conversation validates its tool list): the first read imports each skill's Python once inside the OS sandbox and caches the answer by content; the code is what code.execute holders wrote"),
    (r"^(PUT /api/workspace/nodes/\{node_id\}/content|POST /api/workspace/nodes/\{node_id\}/versions/\{version_id\}/restore)$",
     "writes the saved notebook into its Git folder's working tree (a file write and git status, fixed argv): item CAN_EDIT; committing and pushing stay behind the git router's catalog.write"),
    (r"^(DELETE /api/apps/[^/]+|POST /api/apps/[^/]+/stop)$", "stops what runs and removes it: app CAN_MANAGE (route dependency _manage); no code starts"),
    (r"^GET /api/(compute/resources|jobs/meta|remote/.*|serverless/meta)$", "reads the state of hosts, pools and tunnels: engines.manage for /api/remote, the listing of pools and hosts for the rest; no command runs"),
    (r"^POST /api/onboarding/sample-content$", "saves one SQL job counting the sample table (the setup companion): onboarding.manage and the jobs router's checks"),
    (r"^POST /api/mcp/servers/\{server_id\}/(discover|call)$|^DELETE /api/mcp/servers/\{server_id\}$",
     "uses or drops the connection of a server somebody with engines.manage (stdio) or a URL that passed netsafe (http) registered: MCP server CAN_USE or CAN_MANAGE"),
    (r"^GET /api/features/(status|views(/\{name\})?)$|^POST /api/features/(online|historical)$",
     "reads the registry and stores the platform built: no Python of a person's is loaded (views are SQL sources, there are no on-demand UDFs); feature view CAN_READ"),
    (r"^POST /api/webhooks/git/\{provider\}/\{repo_id\}$",
     "public by design: authenticated by the repository's signature; it pulls the repository and starts the jobs bound to it, whose code.execute is checked for the run-as identity when they run"),
)

# Routes that return run output, logs, traces or results, and how they decide who may read them: resolver (the object level), permission, or own (the caller's own records).
READERS: tuple[tuple[str, str, str], ...] = (
    ("/api/jobs/runs", "resolver", "job CAN_VIEW through _may_see_run"),
    ("/api/jobs/runs/{run_id}", "resolver", "_visible_run"),
    ("/api/jobs/runs/{run_id}/tasks/{task_key}/log", "resolver", "_visible_run"),
    ("/api/jobs/runs/{run_id}/tasks/{task_key}/iterations", "resolver", "_visible_run"),
    ("/api/2.1/jobs/runs/get", "resolver", "_may_see_run"),
    ("/api/2.1/jobs/runs/get-output", "resolver", "require_operate"),
    ("/api/2.1/jobs/runs/list", "resolver", "_may_see_run"),
    ("/api/run-detail/{run_id}", "resolver", "rbac.visible"),
    ("/api/dbt/runs/{run_id}", "permission", "code.execute"),
    ("/api/dbt/runs/{run_id}/stream", "permission", "code.execute"),
    ("/api/dbt/resources/{unique_id}", "permission", "node messages only with code.execute"),
    ("/api/dbt/docs", "permission", "node messages only with code.execute"),
    ("/api/dbt/resources", "permission", "node messages only with code.execute"),
    ("/api/dbt/graph", "permission", "node messages only with code.execute"),
    ("/api/ingestion/runs/{run_id}", "resolver", "pipeline CAN_VIEW through _pipeline_or_404; log and error also need catalog.write"),
    ("/api/ingestion/pipelines/{pipeline_id}", "resolver", "pipeline CAN_VIEW through _pipeline_or_404; log and error also need catalog.write"),
    ("/api/ingestion/pipelines", "resolver", "only pipelines with CAN_VIEW; last error also needs catalog.write"),
    ("/api/ingestion/pipelines/{pipeline_id}/tables", "resolver", "pipeline CAN_VIEW through _pipeline_or_404; the error text of a table also needs catalog.write"),
    ("/api/apps/{app_id}/logs", "resolver", "app CAN_MANAGE or CAN_USE through _inspect"),
    ("/api/serving/{name}/logs", "resolver", "serving endpoint CAN_MANAGE"),
    ("/api/gateway/logs", "permission", "admin.manage"),
    ("/api/features/server/logs", "resolver", "feature view CAN_READ"),
    ("/api/git/repos/{rid}/log", "permission", "catalog.write and Git folder CAN_VIEW"),
    ("/api/agents/runs/{run_id}", "resolver", "agent CAN_VIEW or audit.read"),
    ("/api/agents/runs/{run_id}/export", "resolver", "agent CAN_VIEW"),
    ("/api/agents/{name}/runs", "resolver", "agent CAN_VIEW"),
    ("/api/agents/conversations/{cid}", "resolver", "the conversation's owner or audit.read"),
    ("/api/evals/runs", "resolver", "eval set CAN_VIEW"),
    ("/api/evals/runs/{run_id}", "resolver", "eval set CAN_VIEW"),
    ("/api/experiments/runs/{run_id}", "resolver", "experiment CAN_READ"),
    ("/api/experiments/runs/{run_id}/artifact", "resolver", "experiment CAN_READ"),
    ("/api/experiments/runs/{run_id}/artifacts", "resolver", "experiment CAN_READ"),
    ("/api/experiments/traces/{trace_id}", "resolver", "experiment CAN_READ"),
    ("/api/experiments/{experiment_id}/traces", "resolver", "experiment CAN_READ"),
    ("/api/serverless/runs/{rid}", "permission", "engines.manage or the person who started the run"),
    ("/api/serverless/runs/{rid}/artifacts/{name}", "permission", "engines.manage or the person who started the run"),
    ("/api/serverless/pools/{pid}/runs", "permission", "engines.manage or the person who started the run"),
    ("/api/remote/hosts/{connection_id}/bootstrap/{run_id}", "permission", "engines.manage"),
    ("/api/compute/resources/{kind}/{resource_id}/events", "permission", "engines.manage"),
    ("/api/lakebase/{instance}/backups/runs", "permission", "engines.manage"),
    ("/api/lakebase/{instance}/data-api/logs", "permission", "engines.manage"),
    ("/api/quality/runs/{run_id}", "resolver", "suite CAN_READ"),
    ("/api/profiling/{catalog}/{schema}/{table}/runs", "resolver", "table CAN_READ"),
    ("/api/maintenance/runs", "resolver", "table CAN_READ"),
    ("/api/docintel/runs/{run_id}", "resolver", "project access level"),
    ("/api/docintel/runs/{run_id}/events", "resolver", "project access level"),
    ("/api/history", "permission", "your own statements, everybody's with audit.read"),
    ("/api/history/{statement_id}", "permission", "your own statements, everybody's with audit.read"),
    ("/api/playground/conversations", "own", "the caller's own conversations"),
    ("/api/playground/conversations/{conv_id}", "own", "the caller's own conversations"),
    ("/api/export/jobs/{export_id}", "own", "the caller's own exports"),
    ("/api/vyx/conversations/{conv_id}", "resolver", "Vyx space CAN_VIEW"),
    ("/api/settings/audit/export", "permission", "audit.read"),
    ("/api/backups/{backup_id}/download", "permission", "admin.manage"),
)


# ------------------------------------------------------------------------------------------------------------------------------------------- the app

class Route(NamedTuple):
    method: str
    path: str
    endpoint: Any
    dependant: Any


def load_routes() -> list[Route]:
    """The route table of the real app, built in process on a throwaway home (nothing is started, nothing is written outside it)."""
    home = tempfile.mkdtemp(prefix="lh-gates-")
    for name in [k for k in os.environ if k.startswith("LAKEHOUSE_")]:
        os.environ.pop(name)
    os.environ["LAKEHOUSE_HOME"] = home
    os.environ["LAKEHOUSE_AUTH"] = "enabled"
    import atexit
    atexit.register(shutil.rmtree, home, True)
    from app.main import app
    return routes_of(app)


def routes_of(app: Any) -> list[Route]:
    from app.pagination_routes import _iter_routes
    out: list[Route] = []
    for route in _iter_routes(app.routes):
        if getattr(route, "endpoint", None) is None:
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            out.append(Route(method, route.path_format, route.endpoint, route.dependant))
    return out


def fid_of(endpoint: Any) -> str:
    fn = inspect.unwrap(endpoint)
    return f"{fn.__module__}:{fn.__qualname__.split('.<locals>')[0]}"


def concrete(path: str) -> str:
    """A path template as a request path (`/api/serving/{name}/start` -> `/api/serving/x/start`)."""
    return re.sub(r"\{[^}]*\}", "x", path)


def matches(method: str, path: str, route: Route) -> bool:
    if method != "any" and route.method != method and not (method == "*" and route.method not in ("GET", "HEAD", "OPTIONS")):
        return False
    return route.path.startswith(path[:-3]) if path.endswith("/**") else route.path == path


def dependency_callables(dep: Any) -> list[Any]:
    out: list[Any] = []
    for d in dep.dependencies:
        out.append(d.call)
        out += dependency_callables(d)
    return out


def permissions_of(fn: Any, known: set[str], depth: int = 2, seen: set[Any] | None = None) -> set[str]:
    """The permission names written in a dependency callable (its code, its closure) and in the helpers of its own module it calls: `require("code.execute")` builds a closure that
    holds the name, `_writer` has it in its code."""
    seen = seen if seen is not None else set()
    code = getattr(fn, "__code__", None)
    if code is None or fn in seen or depth < 0:
        return set()
    seen.add(fn)
    found: set[str] = set()

    def consts(c: types.CodeType) -> None:
        for k in c.co_consts:
            if isinstance(k, str) and k in known:
                found.add(k)
            elif isinstance(k, types.CodeType):
                consts(k)

    consts(code)
    for cell in fn.__closure__ or ():
        try:
            value = cell.cell_contents
        except ValueError:
            continue
        if isinstance(value, str) and value in known:
            found.add(value)
        elif isinstance(value, (tuple, list, set, frozenset)):
            found |= {x for x in value if isinstance(x, str) and x in known}
        elif isinstance(value, types.FunctionType):
            found |= permissions_of(value, known, depth - 1, seen)
    for name in code.co_names:
        helper = fn.__globals__.get(name)
        if isinstance(helper, types.FunctionType) and helper.__module__ == fn.__module__:
            found |= permissions_of(helper, known, depth - 1, seen)
    return found


def constants_of(graph: Graph, known: set[str]) -> dict[str, set[str]]:
    """Module level `NAME = "code.execute"` constants, and sets, tuples and dicts of such names, so a handler that writes `SKILL_PERMISSION` or reads `_CODE_KINDS` counts as naming them."""
    out: dict[str, set[str]] = {}
    for tree in graph.trees.values():
        for n in tree.body:
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                names = {c.value for c in ast.walk(n.value) if isinstance(c, ast.Constant) and isinstance(c.value, str) and c.value in known}
                if names:
                    out[n.targets[0].id] = names
    return out


def names_in_reach(graph: Graph, starts: list[str], known: set[str], constants: dict[str, set[str]], depth: int) -> set[str]:
    """Permission names written in the functions reachable from `starts` within `depth` calls (decorators and defaults included: `Depends(require("x"))` sits in the decorator)."""
    found: set[str] = set()
    for fid in graph.walk(starts, depth):
        for n in ast.walk(graph.funcs[fid][1]):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in known:
                found.add(n.value)
            elif isinstance(n, ast.Name) and n.id in constants:
                found |= constants[n.id]
            elif isinstance(n, ast.Attribute) and n.attr in constants:
                found |= constants[n.attr]
    return found


RESOLVER_CALLS = {"decide_object", "can_object", "visible", "has_permission", "has_any", "holds_privilege", "is_object_owner", "is_owner", "authorize_request", "effective_permissions",
                  "account_permissions", "access_of", "is_admin"}


def resolver_in_reach(graph: Graph, starts: list[str], depth: int) -> str | None:
    """The first call into the authorization resolver (`rbac.decide_object`, `rbac.has_permission` ...) found within `depth` calls of `starts`, or None."""
    for fid in graph.walk(starts, depth):
        if fid.endswith(":current_principal"):
            continue  # signing in is not authorizing
        for n in ast.walk(graph.funcs[fid][1]):
            if isinstance(n, ast.Call) and (name := dotted(n.func)) and name.split(".")[-1] in RESOLVER_CALLS:
                return name
    return None


def owns_in_reach(graph: Graph, starts: list[str], depth: int) -> bool:
    """Does a function within `depth` calls compare something with the caller's own id or user name (`p["id"]`, `p["username"]`)?"""
    for fid in graph.walk(starts, depth):
        for n in ast.walk(graph.funcs[fid][1]):
            if isinstance(n, ast.Subscript) and isinstance(n.slice, ast.Constant) and n.slice.value in ("id", "username"):
                return True
    return False


# ---------------------------------------------------------------------------------------------------------------------------------------------- checks

INTERNAL = "internal, no route reaches it"
PERSONAS: dict[str, frozenset[str]] = {
    "an Analyst (sql.execute, no catalog.write)": frozenset({"catalog.read", "sql.execute", "warehouses.use"}),
    "a writer without code.execute (catalog.write, sql.execute)": frozenset({"catalog.read", "catalog.write", "sql.execute", "warehouses.use"}),
    "a Viewer": frozenset({"catalog.read", "warehouses.use", "secrets.read", "docintel.read"}),
}
CLASSES = ("code", "service", "data", "internal")


def permission_names() -> set[str]:
    from app.auth import permissions
    return set(permissions.PERMISSIONS)


def classification_problems(found: dict[str, list[Sink]], table: dict[str, tuple[str, str]], sources: dict[str, str], known: set[str]) -> list[str]:
    """Sink modules missing from the table, entries that no longer have a sink, reasons that name nothing, and subprocess calls without a timeout."""
    problems: list[str] = []
    for module, sinks in sorted(found.items()):
        if module not in table:
            what = "; ".join(f"{s.what} (line {s.line})" for s in sinks[:3])
            problems.append(f"{module}: unclassified {sinks[0].kind} sink, {what}. Add it to SINK_MODULES with the permission, object level or sandbox that protects it "
                            f"(or `{INTERNAL}`), and, when a route can reach it, a row in GATES.")
    for module, (kind, reason) in sorted(table.items()):
        if module not in found:
            problems.append(f"SINK_MODULES lists {module}, which has no sink any more: remove the entry.")
        if kind not in CLASSES:
            problems.append(f"SINK_MODULES[{module}]: class {kind!r} is not one of {', '.join(CLASSES)}.")
        names = INTERNAL in reason or re.search(r"\bCAN_[A-Z_]+\b", reason) or any(re.search(rf"(?<![\w.]){re.escape(p)}(?![\w])", reason) for p in known)
        if not names:
            problems.append(f"SINK_MODULES[{module}]: the reason must name a permission, an object level (CAN_*) or say `{INTERNAL}`: {reason!r}")
        if kind == "internal" and INTERNAL not in reason:
            problems.append(f"SINK_MODULES[{module}]: an internal module's reason must say `{INTERNAL}`.")
    for module, text in sorted(sources.items()):
        if table.get(module, ("", ""))[0] != "internal":
            problems += [f"{module} line {line}: subprocess call without a timeout" for line in timeouts_missing(text)]
    return problems


class Evidence(NamedTuple):
    graph: Graph
    known: set[str]
    constants: dict[str, set[str]]


def route_permissions(route: Route, ev: Evidence, depth: int = 5) -> set[str]:
    """The permission names the route's own gate carries: its dependencies (including the router's), and the code its handler calls within `depth` calls."""
    deps = dependency_callables(route.dependant) if route.dependant is not None else []
    found: set[str] = set()
    for call in deps:
        found |= permissions_of(call, ev.known)
    starts = [fid_of(route.endpoint)] + [fid_of(c) for c in deps if getattr(c, "__code__", None) is not None]
    return found | names_in_reach(ev.graph, starts, ev.known, ev.constants, depth)


def token_problems(gate: Gate, method: str, path: str, known: set[str]) -> list[str]:
    from app.auth import scopes
    needs = scopes.route_needs(method, concrete(path))
    label = f"{method} {path}"
    if needs is None:
        return [f"{label}: no token scope covers this route, so scoped tokens are refused (fails closed) but the route is not in the scope map: add its rule in auth/scopes.py"]
    carried = False
    for sid in needs:
        scope = scopes.BY_ID.get(sid)
        if scope is not None and (gate.permission in scope.requires or (scope.executes_code and gate.permission in scope.grants)):
            carried = True
    if not carried and scopes.NEVER not in needs:
        return [f"{label}: its token scope ({', '.join(needs)}) does not require {gate.permission}: a token with that scope would not be held to it"]
    read_only = scopes.make_grant("t", "p", ["catalog.read"])
    if scopes.authorize_route(read_only, method, concrete(path)) is None:
        return [f"{label}: a token that only holds catalog.read is allowed through"]
    return []


def gate_problems(gate: Gate, routes: list[Route], ev: Evidence, tokens: bool = True) -> list[str]:
    from app.auth import rbac
    chosen = [r for r in routes if matches(gate.method, gate.path, r)]
    if not chosen:
        return [f"GATES lists {gate.method} {gate.path}, which is not a route of the app any more: update the entry."]
    if gate.permission not in ev.known:
        return [f"GATES[{gate.method} {gate.path}]: {gate.permission!r} is not a permission."]
    problems: list[str] = []
    for route in chosen:
        label = f"{route.method} {route.path}"
        lacking = [name for name, held in PERSONAS.items() if gate.permission not in held]
        open_to = [name for name in lacking if rbac.route_denial(set(PERSONAS[name]), route.method, concrete(route.path)) is None]
        if open_to and gate.permission not in route_permissions(route, ev):
            problems.append(f"{label}: {', '.join(open_to)} pass the coarse gate (rbac.route_denial) and nothing in the route names {gate.permission}. "
                            f"Add it to rbac.EXECUTE_ROUTES or give the route a dependency that asks for it.")
        if tokens and gate.token:
            problems += token_problems(gate, route.method, route.path, ev.known)
    return problems


def reader_problem(route: Route, kind: str, ev: Evidence) -> str | None:
    starts = [fid_of(route.endpoint)] + [fid_of(c) for c in (dependency_callables(route.dependant) if route.dependant is not None else []) if getattr(c, "__code__", None) is not None]
    label = f"{route.method} {route.path}"
    if kind == "own":
        return None if owns_in_reach(ev.graph, starts, 3) else f"{label}: it returns the caller's own records, but nothing compares them with the caller's id or user name."
    if resolver_in_reach(ev.graph, starts, 4) or route_permissions(route, ev, 4):
        return None
    return f"{label}: it returns run, log or output content and neither asks the resolver (rbac.decide_object, can_object, visible ...) nor requires a permission."


def reader_problems(readers: tuple[tuple[str, str, str], ...], routes: list[Route], ev: Evidence) -> list[str]:
    problems: list[str] = []
    for path, kind, _ in readers:
        chosen = [r for r in routes if r.method == "GET" and (r.path.startswith(path[:-3]) if path.endswith("/**") else r.path == path)]
        if not chosen:
            problems.append(f"READERS lists GET {path}, which is not a route of the app any more: update the entry.")
        problems += [p for r in chosen if (p := reader_problem(r, kind, ev))]
    return problems


def completeness_problems(routes: list[Route], found: dict[str, list[Sink]], table: dict[str, tuple[str, str]], graph: Graph, gates: tuple[Gate, ...],
                          not_executing: tuple[tuple[str, str], ...]) -> list[str]:
    """Routes that reach a code-class sink and are neither in GATES nor in NOT_EXECUTING."""
    goals = {f"{m}:{s.function}" for m, sinks in found.items() if table.get(m, ("", ""))[0] == "code" for s in sinks if s.function and f"{m}:{s.function}" in graph.funcs}
    hot = graph.reverse_reach(goals)
    patterns = [(re.compile(p), why) for p, why in not_executing]
    problems: list[str] = []
    used: set[str] = set()
    for route in routes:
        fid = fid_of(route.endpoint)
        if fid not in hot:
            continue
        label = f"{route.method} {route.path}"
        hits = [p for p, _ in patterns if p.search(label)]
        used.update(p.pattern for p in hits)
        if hits or any(matches(g.method, g.path, route) for g in gates):
            continue
        chain = graph.path(fid, goals)
        via = " -> ".join(c.replace("app.", "") for c in (chain if len(chain) <= 4 else [*chain[:2], "...", chain[-1]]))
        problems.append(f"{label}: reaches a code-class sink ({via}) and is in neither GATES nor NOT_EXECUTING. Gate it (rbac.EXECUTE_ROUTES, a route dependency, the scope map) "
                        "and list it in GATES, or say in NOT_EXECUTING why it runs nobody's code.")
    problems += [f"NOT_EXECUTING lists {p.pattern!r}, which no route needs: remove the entry." for p, _ in patterns if p.pattern not in used]
    return problems


SQL_REFUSED: tuple[tuple[str, str], ...] = (
    ("spark", "SELECT TRANSFORM(1) USING 'touch /tmp/x' AS (a STRING)"),
    ("spark", "SELECT reflect('java.lang.System', 'getProperty', 'user.name')"),
    ("spark", "SELECT java_method('java.lang.System', 'load', '/tmp/x.so')"),
    ("spark", "ADD JAR /tmp/x.jar"),
    ("spark", "CREATE TEMPORARY FUNCTION f AS 'java.lang.String' USING JAR '/tmp/x.jar'"),
    ("spark", "CREATE FUNCTION f(x INT) RETURNS INT LANGUAGE PYTHON AS $$return x$$"),
    ("duckdb", "INSTALL shellfs FROM community"),
    ("duckdb", "LOAD shellfs"),
    ("uc", "SELECT 1; LOAD x"),
    ("chdb", "SELECT * FROM executable('cat', TSV, 'a String')"),
)
SQL_ALLOWED: tuple[tuple[str, str], ...] = (
    ("spark", "SELECT transform(array(1, 2), x -> x + 1)"),
    ("spark", "SELECT * FROM a JOIN b USING (id)"),
    ("spark", "CREATE TABLE t (a INT) USING delta"),
    ("spark", "CREATE FUNCTION f(x INT) RETURNS INT RETURN x + 1"),
    ("duckdb", "SELECT 1 AS load, 2 AS install"),
    ("chdb", "SELECT 1"),
)


def sql_problems() -> list[str]:
    """The SQL guard refuses what starts a program or loads code on each engine, lets ordinary statements through, and is called for every statement."""
    from app.governance import codeguard
    problems = [f"codeguard lets through on {engine}: {sql}" for engine, sql in SQL_REFUSED if codeguard.refusal(sql, engine) is None]
    problems += [f"codeguard refuses on {engine}: {sql}" for engine, sql in SQL_ALLOWED if codeguard.refusal(sql, engine) is not None]
    hook = (APP / "governance" / "engine_hook.py").read_text(encoding="utf-8")
    plan = next(n for n in ast.walk(ast.parse(hook)) if isinstance(n, ast.FunctionDef) and n.name == "plan_statement")
    if not any(isinstance(n, ast.Call) and dotted(n.func) == "codeguard.check" for n in ast.walk(plan)):
        problems.append("governance/engine_hook.py plan_statement no longer calls codeguard.check: every engine statement must pass it")
    return problems


def run_checks(print_table: bool = False) -> list[str]:
    sources = read_sources(APP)
    found = scan_tree(sources)
    known = permission_names()
    problems = classification_problems(found, SINK_MODULES, sources, known)
    graph = Graph(sources)
    routes = load_routes()
    ev = Evidence(graph, known, constants_of(graph, known))
    for gate in GATES:
        problems += gate_problems(gate, routes, ev)
    problems += reader_problems(READERS, routes, ev)
    problems += completeness_problems(routes, found, SINK_MODULES, graph, GATES, NOT_EXECUTING)
    problems += sql_problems()
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--self-test", action="store_true", help="prove the check fails on a new sink, an ungated route and an unclassified route")
    parser.add_argument("--list-sinks", action="store_true", help="print every module with a sink, and what it does")
    args = parser.parse_args()
    if args.list_sinks:
        for module, sinks in scan_tree(read_sources(APP)).items():
            print(f"{module}: " + "; ".join(sorted({f'{s.kind} {s.what}' for s in sinks})))
        return 0
    if args.self_test:
        return self_test()
    problems = run_checks()
    for p in problems:
        print(f"FAIL  {p}")
    sinks = len(scan_tree(read_sources(APP)))
    print(f"\n{sinks} sink modules, {len(GATES)} gates, {len(READERS)} readers, {len(NOT_EXECUTING)} routes classified as not executing: " + ("FAILED" if problems else "all checks passed"))
    return 1 if problems else 0


def self_test() -> int:
    """Each failure the check exists to catch, made up in memory: a new sink, a stale entry, an ungated route, an unmapped token scope, an unclassified route. No files are written."""
    from fastapi import APIRouter, Depends, FastAPI
    outcomes: list[tuple[str, bool]] = []

    def expect(label: str, ok: bool) -> None:
        outcomes.append((label, ok))

    known = permission_names()
    # 1. sinks
    fake = "import subprocess as sp\nfrom pickle import loads\ndef run(x):\n    sp.run(x, timeout=5)\ndef parse(b):\n    return loads(b)\ndef literal():\n    return eval('1')\ndef dynamic(c):\n    return eval(c)\n"
    kinds = sorted((sink.kind, sink.function) for sink in scan_source(fake))
    expect("the scan sees an aliased subprocess call, pickle.loads and a dynamic eval, not eval of a literal",
           kinds == [("deserialize", "parse"), ("eval", "dynamic"), ("process", "run")])
    found = {"app.fake": scan_source(fake)}
    problems = classification_problems(found, {}, {"app.fake": fake}, known)
    expect("a module with a sink that is not in SINK_MODULES fails and is named", any("app.fake: unclassified" in p for p in problems))
    ok_table = {"app.fake": ("code", "needs code.execute")}
    expect("the same module classified with a permission passes", classification_problems(found, ok_table, {"app.fake": fake}, known) == [])
    expect("a reason that names nothing fails", any("must name" in p for p in classification_problems(found, {"app.fake": ("code", "it is fine")}, {"app.fake": fake}, known)))
    expect("an entry for a module without a sink fails", any("no sink any more" in p for p in classification_problems({}, ok_table, {}, known)))
    expect("a subprocess call without a timeout fails", any("without a timeout" in p for p in classification_problems({}, {}, {"app.slow": "import subprocess\nsubprocess.run(['ls'])\n"}, known)))

    # 2. routes
    def asks_for_code() -> None:
        if "code.execute" not in ("nothing",):
            raise RuntimeError

    gated, open_ = APIRouter(prefix="/api/fake"), APIRouter(prefix="/api/fake")

    @gated.post("/gated", dependencies=[Depends(asks_for_code)])
    def gated_route() -> None:
        return None

    @open_.post("/open")
    def open_route() -> None:
        return None

    fake_app = FastAPI()
    fake_app.include_router(gated)
    fake_app.include_router(open_)
    routes = routes_of(fake_app)
    graph = Graph({})
    ev = Evidence(graph, known, {})
    expect("a route without the permission in its gate fails", any("nothing in the route names code.execute" in p
                                                                     for p in gate_problems(Gate("POST", "/api/fake/open", "code.execute"), routes, ev, tokens=False)))
    expect("a route whose dependency names the permission passes", gate_problems(Gate("POST", "/api/fake/gated", "code.execute"), routes, ev, tokens=False) == [])
    expect("a gate for a route that is gone fails", any("not a route" in p for p in gate_problems(Gate("POST", "/api/fake/gone", "code.execute"), routes, ev, tokens=False)))
    expect("a route without a token scope rule is reported", any("no token scope" in p for p in token_problems(Gate("POST", "/api/fake/open", "code.execute"), "POST", "/api/fake/open", known)))
    expect("a scope that does not carry the permission is reported", any("does not require engines.manage" in p for p in token_problems(Gate("POST", "/api/jobs", "engines.manage"), "POST", "/api/jobs", known)))

    # 3. completeness, on an injected call graph
    sources = {"app.fakeexec": "import subprocess\ndef launch(x):\n    subprocess.run(x, timeout=5)\n",
               "app.fakeroute": "from app import fakeexec\ndef endpoint():\n    fakeexec.launch('x')\n"}
    table = {"app.fakeexec": ("code", "needs code.execute")}
    graph = Graph(sources)

    def endpoint() -> None:
        return None
    endpoint.__module__, endpoint.__qualname__ = "app.fakeroute", "endpoint"
    route = [Route("POST", "/api/fake/exec", endpoint, None)]
    found = scan_tree(sources)
    expect("a route that reaches a code-class sink and is listed nowhere fails and names the chain",
           any("fakeroute:endpoint" in p and "fakeexec:launch" in p for p in completeness_problems(route, found, table, graph, (), ())))
    expect("the same route passes when GATES lists it", completeness_problems(route, found, table, graph, (Gate("POST", "/api/fake/exec", "code.execute"),), ()) == [])
    expect("and when NOT_EXECUTING explains it", completeness_problems(route, found, table, graph, (), ((r"^POST /api/fake/exec$", "why"),)) == [])
    expect("a stale NOT_EXECUTING entry fails", any("no route needs" in p for p in completeness_problems(route, found, table, graph, (Gate("POST", "/api/fake/exec", "code.execute"),),
                                                                                                         ((r"^GET /nowhere$", "why"),))))

    # 4. SQL
    from app.governance import codeguard
    expect("the SQL guard refuses a Spark script transformation", codeguard.refusal("SELECT TRANSFORM(1) USING 'id'", "spark") is not None)
    for label, ok in outcomes:
        print(("ok    " if ok else "FAIL  ") + label)
    failed = [label for label, ok in outcomes if not ok]
    print(f"\n{len(outcomes) - len(failed)} of {len(outcomes)} self-test checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
