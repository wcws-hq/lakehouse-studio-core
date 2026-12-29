# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Runs inside the restricted skill subprocess: `python -I -S skill_runner.py` with one JSON request on stdin, one JSON line on stdout.

Standard library only, no imports from the app. Modes: `introspect` lists the public functions of the module as tools; `call` runs one.
The guards (import allow-list, no `open`, resource limits) stop accidents and casual misuse. They are not a hard sandbox; the parent also
wraps this process in the macOS sandbox profile when it is available.
"""
import builtins
import contextlib
import inspect
import io
import json
import re
import sys
import traceback
import typing

ALLOWED = {"math", "cmath", "json", "re", "datetime", "time", "calendar", "statistics", "collections", "itertools", "functools", "operator", "decimal", "fractions",
           "string", "textwrap", "difflib", "unicodedata", "base64", "binascii", "hashlib", "hmac", "random", "uuid", "typing", "dataclasses", "enum", "copy", "heapq",
           "bisect", "array", "numbers", "abc", "csv", "io", "html", "urllib.parse", "zoneinfo", "__future__", "types"}
MODULE_NAME = "skill_module"
MAX_RESULT = 200_000
_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", list: "array", dict: "object"}


def _guard_imports() -> None:
    real = builtins.__import__

    def guarded(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
        if level == 0 and globals is not None and globals.get("__name__") == MODULE_NAME:
            root = name.split(".")[0]
            if name not in ALLOWED and (root not in ALLOWED or root == "urllib"):
                raise ImportError(f"import of '{name}' is not allowed in skills. Allowed modules: {', '.join(sorted(ALLOWED))}")
        return real(name, globals, locals, fromlist, level)

    builtins.__import__ = guarded

    def no_open(*a, **k):
        raise PermissionError("Skills cannot open files")

    builtins.open = no_open


def _limits() -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
    except (ImportError, ValueError, OSError):
        pass


def _schema_of(annotation) -> dict:
    if annotation is inspect.Parameter.empty:
        return {}
    origin = typing.get_origin(annotation)
    if origin is typing.Union or (sys.version_info >= (3, 10) and origin is getattr(__import__("types"), "UnionType", None)):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        return _schema_of(args[0]) if len(args) == 1 else {}
    if origin is typing.Literal:
        return {"enum": list(typing.get_args(annotation))}
    if origin in (list, tuple, set):
        inner = typing.get_args(annotation)
        return {"type": "array", **({"items": _schema_of(inner[0])} if inner else {})}
    if origin is dict:
        return {"type": "object"}
    return {"type": _JSON_TYPES[annotation]} if annotation in _JSON_TYPES else {}


def _arg_docs(doc: str) -> dict[str, str]:
    out: dict[str, str] = {}
    in_args = False
    for line in doc.splitlines():
        s = line.strip()
        if re.match(r"^(Args|Arguments|Parameters):$", s):
            in_args = True
            continue
        if in_args:
            m = re.match(r"^(\w+)(?: \([^)]*\))?:\s*(.+)$", s)
            if m:
                out[m.group(1)] = m.group(2)
            elif s and not line.startswith((" ", "\t")):
                in_args = False
    return out


def _tools(module) -> dict:
    tools = {}
    for name, fn in vars(module).items():
        if name.startswith("_") or not inspect.isfunction(fn) or fn.__module__ != MODULE_NAME:
            continue
        doc = inspect.getdoc(fn) or ""
        docs = _arg_docs(doc)
        props, required = {}, []
        for p in inspect.signature(fn).parameters.values():
            if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
                continue
            prop = _schema_of(p.annotation)
            if p.name in docs:
                prop["description"] = docs[p.name]
            props[p.name] = prop
            if p.default is inspect.Parameter.empty:
                required.append(p.name)
        tools[name] = {"name": name, "description": doc.split("\n\n")[0].strip() or name, "input_schema": {"type": "object", "properties": props, "required": required}, "fn": fn}
    return tools


def _load(code: str):
    module = type(sys)(MODULE_NAME)
    module.__dict__["__name__"] = MODULE_NAME
    exec(compile(code, "skill.py", "exec"), module.__dict__)  # noqa: S102 - the restricted subprocess exists to run this
    return module


def main() -> None:
    req = json.loads(sys.stdin.read())
    _limits()
    _guard_imports()
    out, buf = {}, io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            tools = _tools(_load(req["code"]))
            if req["mode"] == "introspect":
                out = {"ok": True, "tools": [{k: v for k, v in t.items() if k != "fn"} for t in tools.values()]}
            else:
                if req["tool"] not in tools:
                    raise KeyError(f"The skill has no tool named '{req['tool']}'")
                result = tools[req["tool"]]["fn"](**(req.get("args") or {}))
                text = json.dumps(result, default=str)
                out = {"ok": True, "result": json.loads(text) if len(text) <= MAX_RESULT else text[:MAX_RESULT] + "... (truncated)"}
    except BaseException as e:  # noqa: BLE001 - everything the skill raises is reported to the caller
        tb = traceback.extract_tb(e.__traceback__)
        frames = [f for f in tb if f.filename == "skill.py"]
        where = f" (line {frames[-1].lineno})" if frames else ""
        out = {"ok": False, "error": f"{type(e).__name__}: {e}{where}"}
    out["stdout"] = buf.getvalue()[-4000:]
    sys.__stdout__.write("\n" + json.dumps(out, default=str) + "\n")


if __name__ == "__main__":
    main()
