# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""`secret(scope, key)` at run time: the lookup behind the SQL function (the statement checks are `secretgate.py`).

Both callers of the function (the DuckDB engine in the API process, and the dbt callback endpoint) hand a vector of rows of constant arguments to `Lookup.run`, which

* checks that every row asks for the same secret (the statement gate already required two string literals; a column or an expression that varies per row is refused here too),
* looks the value up for the person the statement acts as, with the same check as `{{secrets/...}}` and `secrets.get()` (`secrets_manager.use`: CAN_USE, an administrator holds every
  level, a token needs the `secrets.use` scope), which writes a `secret.use` audit row with the name, version and context and never the value,
* answers a missing secret and a secret the person may not use with the same message, so a refusal does not tell which secrets exist,
* counts every lookup against a per-person limit (`secrets_manager.ratelimit`), including refused ones,
* adds the value to the statement's `Redactor`, with which the governed engine masks the result and the errors of the statement before anything leaves it.

A `Lookup` keeps what it resolved, so a statement (or a dbt run) that calls a secret for millions of rows looks it up, audits it and counts it once.
"""
import logging
import re
import threading
from typing import Any

from app.docintel.sqlfuncs import secretgate
from app.docintel.sqlfuncs.duckdb_udfs import SECRET
from app.engines.statement import FunctionError
from app.secrets_manager import ResolutionError, use
from app.secrets_manager.ratelimit import SlidingWindow

log = logging.getLogger("uvicorn.error")

LOOKUP_LIMIT = 120  # lookups per person per window; a statement counts each distinct secret once
LOOKUP_WINDOW_SECONDS = 60
_lookups = SlidingWindow(LOOKUP_LIMIT, LOOKUP_WINDOW_SECONDS)

_SCOPES = ("workspace", "env", "user")
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}")


def _failed(who: str, scope: str | None, key: str | None) -> FunctionError:
    """One message for a secret that does not exist, a name that cannot exist and a secret the person may not use. Names are echoed only when they are well formed."""
    what = f"scope `{scope}` and key `{key}`" if scope is not None and key is not None else "that scope and key"
    return FunctionError(secretgate.message("INVALID_SECRET_LOOKUP.SECRET_FUNCTION_LOOKUP_FAILED",
                                            f"The `secret` function failed to find a secret with {what}, or {who} is not allowed to use it."))


class Lookup:
    """The secrets one statement (or one dbt run) resolved, for the person it acts as. Thread safe: DuckDB calls the function from its own threads."""

    def __init__(self, principal: dict[str, Any], context: str, redactor: Any, resolved: dict[tuple[str, str], str] | None = None) -> None:
        self._principal = principal
        self._context = context
        self._redactor = redactor
        self._resolved: dict[tuple[str, str], str] = resolved if resolved is not None else {}
        self._lock = threading.Lock()

    @classmethod
    def for_current(cls, statement: Any) -> "Lookup":
        """For the statement running in this context: the person it acts as (`governance`), and the statement's redactor."""
        from app.governance import context as governance  # local: governance imports the engines

        return cls(governance.current_principal(), "SQL statement", statement.redactor)

    def run(self, function: str, columns: list[list[Any]]) -> list[str | None]:
        if len(columns) != 2 or len({len(c) for c in columns}) != 1:
            raise FunctionError(secretgate.message("WRONG_NUM_ARGS.WITHOUT_SUGGESTION", f"The `secret` requires 2 parameters but the actual number is {len(columns)}.", "SQLSTATE: 42605"))
        scopes, keys = columns
        if not scopes:
            return []
        if len(set(scopes)) != 1 or not isinstance(scopes[0], str):
            raise FunctionError(secretgate.not_constant("scope"))
        if len(set(keys)) != 1 or not isinstance(keys[0], str):
            raise FunctionError(secretgate.not_constant("key"))
        if function == SECRET and secretgate.writes_now():
            raise FunctionError(secretgate.WRITE_REFUSAL)
        value = self._value(scopes[0], keys[0])
        return [value] * len(scopes)

    def _value(self, scope: str, key: str) -> str:
        who = self._principal.get("username") or "anonymous"
        pair = (scope.lower(), key.lower())
        with self._lock:
            hit = self._resolved.get(pair)
        if hit is not None:
            return hit
        pid = self._principal.get("id") or who
        wait = _lookups.hit(f"sql-secret:{pid}")
        if wait:
            raise FunctionError(f"Too many secret lookups from {who}. Try again in {wait} seconds.")
        if scope not in _SCOPES or not _KEY.fullmatch(key):
            raise _failed(who, None, None)
        try:
            value = use(scope, key, self._principal, self._context)
        except ResolutionError:
            raise _failed(who, scope, key) from None
        except Exception:  # noqa: BLE001 - the store failed: say so without its message, which may name a path
            log.exception("secret() could not read the secret store")
            raise FunctionError("The `secret` function could not reach the secret store. Try again, and ask an administrator if it keeps failing.") from None
        self._redactor.add(value)
        with self._lock:
            self._resolved[pair] = value
        return value
