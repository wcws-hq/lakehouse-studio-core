# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0
"""Fails when application code calls a route handler directly without passing its `Depends(...)` parameters.

A handler such as `recents_list(engine=None, p=Depends(current_principal))` only receives a principal when FastAPI calls it. Called as
`catalog_router.recents_list()` the parameter keeps the `Depends` object itself, and the first attribute access raises a TypeError (a 500 on the home page
in production). The check resolves `from app.routers import x as alias` imports and reports every `alias.handler(...)` call that leaves a dependency
parameter out.
"""
import ast
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
ROUTERS = APP / "routers"
HTTP_VERBS = {"get", "post", "put", "patch", "delete"}


def dependency_params(path: Path) -> dict[str, tuple[list[str], list[str]]]:
    """Handler name -> (its positional parameter names in order, the names of its parameters whose default is Depends(...))."""
    out: dict[str, tuple[list[str], list[str]]] = {}
    for node in ast.parse(path.read_text("utf-8")).body:
        if not isinstance(node, ast.FunctionDef):
            continue
        if not any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") in HTTP_VERBS for d in node.decorator_list):
            continue
        args = node.args
        positional = [a.arg for a in args.args]
        names = positional[len(positional) - len(args.defaults):]
        deps = [n for n, d in zip(names, args.defaults) if isinstance(d, ast.Call) and getattr(d.func, "id", "") == "Depends"]
        deps += [a.arg for a, d in zip(args.kwonlyargs, args.kw_defaults) if isinstance(d, ast.Call) and getattr(d.func, "id", "") == "Depends"]
        if deps:
            out[node.name] = (positional, deps)
    return out


def main() -> int:
    handlers = {p.stem: dependency_params(p) for p in ROUTERS.glob("*.py")}
    problems: list[str] = []
    for path in APP.rglob("*.py"):
        tree = ast.parse(path.read_text("utf-8"))
        aliases = {
            (a.asname or a.name): a.name
            for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "app.routers"
            for a in n.names
        }
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            f = call.func
            if not (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in aliases):
                continue
            found = handlers.get(aliases[f.value.id], {}).get(f.attr)
            if not found:
                continue
            positional, deps = found
            given = {k.arg for k in call.keywords} | set(positional[:len(call.args)])
            missing = [d for d in deps if d not in given]
            if missing:
                problems.append(f"{path.relative_to(APP.parent)}:{call.lineno} calls {aliases[f.value.id]}.{f.attr}() without {', '.join(missing)}")
    for p in problems:
        print("FAIL", p)
    print(f"{len(problems)} problem(s)" if problems else "all direct route calls pass their dependencies")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
