# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The engine registry: one table per kind of engine, filled by built-ins, by installed plugins and by modules named in configuration.

    registry.register("parser", MyParser())            # an object that satisfies app.docintel.interfaces.Parser
    registry.get("ocr", "tesseract")
    registry.all("extractor")

Kinds: parser, ocr, extractor, classifier, decision, model_adapter, action (one `ActionHandler` per action type, keyed by its `type`).
Plugins are discovered in three places, in this order, and each only ever adds or replaces entries:
  1. the built-ins (`app.docintel.builtin.register_all`),
  2. Python entry points in the group `lakehouse.docintel` (each entry point is a module or a callable `register(registry)`),
  3. modules named in the environment variable `LAKEHOUSE_DOCINTEL_PLUGINS` (comma separated import paths; each module exposes `register(registry)`).
A plugin that fails to import is logged and skipped; it never prevents the others or the built-ins from loading.
"""
import importlib
import logging
import os
import threading
from typing import Any

from app.docintel.errors import DocIntelError

log = logging.getLogger("uvicorn.error")

KINDS = ("parser", "ocr", "extractor", "classifier", "decision", "model_adapter", "action")
_ENTRY_GROUP = "lakehouse.docintel"
_TABLES: dict[str, dict[str, Any]] = {k: {} for k in KINDS}
_lock = threading.RLock()
_loaded = False


def _key(kind: str, obj: Any) -> str:
    return getattr(obj, "type" if kind == "action" else "id")


def register(kind: str, obj: Any, *, replace: bool = False) -> None:
    """Adds an engine. A duplicate id raises unless `replace` is true (so two plugins cannot silently shadow each other)."""
    if kind not in _TABLES:
        raise ValueError(f"unknown engine kind '{kind}'. Kinds: {', '.join(KINDS)}")
    key = _key(kind, obj)
    with _lock:
        if key in _TABLES[kind] and not replace:
            raise ValueError(f"{kind} '{key}' is already registered")
        _TABLES[kind][key] = obj


def load() -> None:
    """Loads built-ins and plugins once."""
    global _loaded
    with _lock:
        if _loaded:
            return
        _loaded = True
        from app.docintel import builtin

        builtin.register_all(sys_registry())
        try:
            from importlib.metadata import entry_points

            for ep in entry_points(group=_ENTRY_GROUP):
                _run_plugin(ep.name, ep.load)
        except Exception:  # noqa: BLE001
            log.warning("docintel: entry point discovery failed", exc_info=True)
        for mod in [m.strip() for m in os.environ.get("LAKEHOUSE_DOCINTEL_PLUGINS", "").split(",") if m.strip()]:
            _run_plugin(mod, lambda m=mod: importlib.import_module(m))


def _run_plugin(name: str, loader: Any) -> None:
    try:
        target = loader()
        fn = target if callable(target) else getattr(target, "register", None)
        if fn is None:
            raise AttributeError("a plugin must be a callable or a module with register(registry)")
        fn(sys_registry())
    except Exception:  # noqa: BLE001
        log.warning("docintel: plugin %s could not be loaded and was skipped", name, exc_info=True)


def sys_registry() -> Any:
    import sys

    return sys.modules[__name__]


def get(kind: str, ident: str) -> Any:
    load()
    try:
        return _TABLES[kind][ident]
    except KeyError:
        raise DocIntelError("invalid_input", f"No {kind} named '{ident}' is registered. Available: {', '.join(sorted(_TABLES.get(kind, {}))) or 'none'}") from None


def find(kind: str, ident: str) -> Any | None:
    load()
    return _TABLES.get(kind, {}).get(ident)


def all(kind: str) -> list[Any]:  # noqa: A001 - the registry's public name
    load()
    return list(_TABLES[kind].values())


def ids(kind: str) -> list[str]:
    load()
    return sorted(_TABLES[kind])


def describe() -> dict[str, list[dict[str, Any]]]:
    """For the API and the UI: every registered engine with id, label and version."""
    load()
    out: dict[str, list[dict[str, Any]]] = {}
    for kind in KINDS:
        rows = []
        for key, obj in sorted(_TABLES[kind].items()):
            row = {"id": key, "label": getattr(obj, "label", key), "version": getattr(obj, "version", "")}
            if kind == "ocr":
                try:
                    row["available"] = bool(obj.available())
                except Exception:  # noqa: BLE001
                    row["available"] = False
            rows.append(row)
        out[kind] = rows
    return out
