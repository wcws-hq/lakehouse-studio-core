# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Python notebook kernel: one process per notebook, JSON lines over stdin/stdout.

Request:  {"op": "python"|"sql"|"vars", "code": str, "credential": str|None, "context": str, "cpu_seconds": int, "widgets": [{name, type, default, choices, label, value}]}
          {"op": "interrupt"} while a cell runs raises KeyboardInterrupt in it (a signal cannot be sent into a sandbox unit, so the request travels on stdin)
Reply, one JSON object per line while the cell runs:
  {"event": "stdout"|"stderr", "text"}          output as it is produced
  {"event": "display", "item"}                  one display() output
  {"event": "done", "result": item|None, "error": {...}|None, "duration_ms", "widget_defs": [...], "widgets_removed": [...]}
where item is {"type": "text", "text"}, {"type": "table", "columns", "types", "rows", "truncated"}, {"type": "html", "html"}
or {"type": "image", "mime", "data"} (base64). `done` also carries "exit" when dbutils.notebook.exit ended the run, and "restart": true when dbutils.library.restartPython() ended the cell
(the platform then replaces this process with a fresh one that has the same installed libraries; see manager.py).
For op "sql" `code` is a SQL statement bound with the widget values; its result is also stored as `_sqldf`.
Namespace helpers: sql(statement) -> pandas.DataFrame (via the engine API), display(obj), displayHTML(html), pd, secrets.get("env/name"),
dbutils.widgets, dbutils.notebook.exit and run; `%sh` and `%run` cells reach the kernel as calls to __lakehouse_sh__ and __lakehouse_run__.
"""
import ast
import base64
import contextlib
import decimal
import http.client
import io
import importlib.util
import json
import math
import os
import queue
import resource
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import warnings

# Keep the protocol channel private: user prints and child processes write to /dev/null-backed fd 1; fd 2 goes to /dev/null as well, so nothing a
# library prints on stderr can reach the platform's log or fill a pipe nobody reads.
_proto = os.fdopen(os.dup(1), "w", buffering=1, encoding="utf-8")
os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
os.dup2(os.open(os.devnull, os.O_WRONLY), 2)
# Requests arrive on a private copy of stdin, so user code that closes it (exit(), sys.stdin.close()) cannot end the kernel.
_requests = os.fdopen(os.dup(0), "r", encoding="utf-8")
os.dup2(os.open(os.devnull, os.O_RDONLY), 0)



def _apply_limits(limits: dict) -> None:
    """Lower resource limits before any user code runs. Limits that the OS rejects (RLIMIT_AS on macOS) are skipped;
    the manager's wall-clock timeout and memory watchdog cover those cases."""
    def cap(which: int, value: int) -> None:
        _soft, hard = resource.getrlimit(which)
        value = value if hard == resource.RLIM_INFINITY else min(value, hard)
        try:
            resource.setrlimit(which, (value, value))
        except (ValueError, OSError):
            pass
    cap(resource.RLIMIT_CORE, 0)
    if "open_files" in limits:
        cap(resource.RLIMIT_NOFILE, limits["open_files"])
    if "processes" in limits:
        cap(resource.RLIMIT_NPROC, limits["processes"])
    if "file_bytes" in limits:
        cap(resource.RLIMIT_FSIZE, limits["file_bytes"])
    if "address_space" in limits:
        cap(resource.RLIMIT_AS, limits["address_space"])
    global CPU_HARD
    CPU_HARD = limits.get("cpu_hard", resource.RLIM_INFINITY)


CPU_HARD = resource.RLIM_INFINITY
_apply_limits(json.loads(sys.argv[1]) if len(sys.argv) > 1 else {})

import duckdb  # noqa: E402
import pandas as pd  # noqa: E402

# plt.show() is a no-op under the Agg backend; figures are shown when the cell ends, so its warning is noise.
warnings.filterwarnings("ignore", message="FigureCanvasAgg is non-interactive")

API = os.environ.get("LAKEHOUSE_API_URL", "http://127.0.0.1:8000").rstrip("/")
API_SOCKET = os.environ.get("LAKEHOUSE_API_SOCKET")  # set by the platform for a sandboxed kernel; then LAKEHOUSE_API_URL is not used
_API_URL = urllib.parse.urlsplit(API)
ROW_LIMIT = 10_000  # rows of a table result kept, as in Databricks (10,000 rows or 2 MB, whichever is lower)
MAX_TABLE = 2 * 1024 * 1024  # bytes of JSON for one table result
MAX_COLUMNS = 200
MAX_STREAM = 1_000_000  # characters kept per stdout / stderr stream
MAX_TEXT = 200_000  # characters kept per rendered result
MAX_CELL_VALUE = 10_000  # characters kept per table cell
MAX_DISPLAYS = 100
MAX_RESPONSE = 8 * 1024 * 1024  # bytes of JSON for one cell

_credential: str | None = None
_context = "notebook"


def _load_redactor():
    """The API's own masking code (stdlib only), loaded by path because this process cannot import `app`. The platform copies it next to this file."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "redaction.py")
    spec = importlib.util.spec_from_file_location("lakehouse_redaction", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Redactor()


_redactor = _load_redactor()


def _load_fsapi():
    """The governed file and table helpers (`dbutils.fs`, `open_volume`, `table`), loaded by path like the masking code: this process cannot import `app`."""
    spec = importlib.util.spec_from_file_location("lakehouse_fsapi", os.path.join(os.path.dirname(os.path.abspath(__file__)), "fsapi.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_fsapi = _load_fsapi()

_busy = False


def _on_sigint(_sig, _frame):
    if _busy:
        raise KeyboardInterrupt


signal.signal(signal.SIGINT, _on_sigint)


def _clip(text: str) -> str:
    return text if len(text) <= MAX_CELL_VALUE else text[:MAX_CELL_VALUE] + f"... [{len(text) - MAX_CELL_VALUE} more characters]"


def _jsonable(v):
    if isinstance(v, str):
        return _clip(v)
    if v is None or isinstance(v, (bool, int)):
        return v
    if isinstance(v, float):
        return None if math.isnan(v) or math.isinf(v) else v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if hasattr(v, "item") and callable(v.item):
        try:
            return _jsonable(v.item())
        except (ValueError, TypeError):
            pass
    if v is pd.NaT:
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return _clip(str(v))


def _kind(dtype) -> str:
    if pd.api.types.is_bool_dtype(dtype):
        return "BOOLEAN"
    if pd.api.types.is_integer_dtype(dtype):
        return "BIGINT"
    if pd.api.types.is_float_dtype(dtype):
        return "DOUBLE"
    if pd.api.types.is_datetime64_any_dtype(dtype):
        return "TIMESTAMP"
    return "STRING"


def _table(df: "pd.DataFrame") -> dict:
    total = len(df)
    shown = df.head(ROW_LIMIT)
    return {
        "type": "table",
        "columns": [str(c) for c in shown.columns[:MAX_COLUMNS]],
        "types": [_kind(t) for t in shown.dtypes[:MAX_COLUMNS]],
        "rows": [[_jsonable(v) for v in row[:MAX_COLUMNS]] for row in shown.itertuples(index=False, name=None)],
        "truncated": total > ROW_LIMIT or len(df.columns) > MAX_COLUMNS,
    }


def _png(obj) -> bytes | None:
    """PNG bytes of a matplotlib figure or of any object with a `_repr_png_`, else None."""
    if hasattr(obj, "savefig") and hasattr(obj, "axes"):
        buf = io.BytesIO()
        obj.savefig(buf, format="png", bbox_inches="tight")
        return buf.getvalue()
    repr_png = getattr(obj, "_repr_png_", None)
    if callable(repr_png) and not isinstance(obj, type):
        data = repr_png()
        return data[0] if isinstance(data, tuple) else data
    return None


def _image(png: bytes) -> dict:
    return {"type": "image", "mime": "image/png", "data": base64.b64encode(png).decode("ascii")}


def _rich(obj) -> dict | None:
    """An image or HTML item for objects that know how to draw themselves (figures, `_repr_png_`, `_repr_html_`)."""
    try:
        png = _png(obj)
        if png:
            return _image(png)
        repr_html = getattr(obj, "_repr_html_", None)
        if callable(repr_html) and not isinstance(obj, type):
            html = repr_html()
            if isinstance(html, str) and html:
                return {"type": "html", "html": html}
    except Exception:  # noqa: BLE001 - a broken repr falls back to plain text
        pass
    return None


def _render(obj):
    if isinstance(obj, pd.Series):
        obj = obj.to_frame()
    if isinstance(obj, pd.DataFrame):
        return _table(obj)
    rich = _rich(obj)
    if rich:
        return rich
    text = repr(obj)
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n... [output truncated, {len(text) - MAX_TEXT} more characters]"
    return {"type": "text", "text": text}


def _show_figures() -> None:
    """Like Jupyter's inline backend: figures still open when the cell ends are shown, then closed."""
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is None:
        return
    for num in plt.get_fignums():
        fig = plt.figure(num)
        try:
            _show(fig)
        finally:
            plt.close(fig)


_emit_lock = threading.Lock()
_display_count = 0


def _emit(obj: dict) -> None:
    obj = _redactor.mask_obj(obj)  # a value `secrets.get` returned never leaves this process in clear text (output, errors, variables)
    with _emit_lock:
        _proto.write(json.dumps(obj) + "\n")


def _fit(item: dict) -> dict:
    """`item` itself when it fits the per-output size limit. A table loses rows (and is marked truncated) until it fits;
    anything else that is too large becomes a note."""
    size = len(json.dumps(item))
    cap = MAX_TABLE if item.get("type") == "table" else MAX_RESPONSE
    if size <= cap:
        return item
    if item.get("type") == "table":
        rows = item["rows"]
        while rows:
            rows = rows[: len(rows) // 2]
            item = {**item, "rows": rows, "truncated": True}
            if len(json.dumps(item)) <= cap:
                return item
    return {"type": "text", "text": f"[output of {size // 1024} KB is over the {MAX_RESPONSE // 1024} KB limit; show fewer rows or columns]"}


def _emit_item(item: dict) -> None:
    _emit({"event": "display", "item": _fit(item)})


def _show_item(item: dict) -> None:
    """Emits one output item, counting it against the per-cell display limit."""
    global _display_count
    if _display_count >= MAX_DISPLAYS:
        raise RuntimeError(f"a cell can show at most {MAX_DISPLAYS} display() outputs")
    _display_count += 1
    _emit_item(item)


def _show(obj) -> None:
    _show_item(_render(obj))


def display(*objs):
    for o in objs:
        _show(o)


def displayHTML(html):
    """Shows HTML in a sandboxed frame below the cell."""
    _show_item({"type": "html", "html": str(html)})


class _Stream(io.TextIOBase):
    """Forwards text to the API as it is written (batched every 50 ms), keeping at most `limit` characters per cell
    so a runaway print loop cannot flood the protocol or grow memory."""

    def __init__(self, event: str, limit: int) -> None:
        self.event, self.limit, self.size, self.dropped = event, limit, 0, 0
        self.buf: list[str] = []
        self.lock = threading.Lock()

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        with self.lock:
            room = self.limit - self.size
            if room > 0:
                self.buf.append(s[:room])
                self.size += min(len(s), room)
            self.dropped += max(0, len(s) - max(room, 0))
        return len(s)

    def flush(self) -> None:
        with self.lock:
            text, self.buf = "".join(self.buf), []
        if text:
            _emit({"event": self.event, "text": text})

    def close_out(self) -> None:
        self.flush()
        if self.dropped:
            _emit({"event": self.event, "text": f"\n... [output truncated, {self.dropped} more characters]"})


class _UnixConnection(http.client.HTTPConnection):
    """HTTP over the unix socket of the platform's API bridge: a sandboxed kernel has no loopback network, so this is its only way to the API."""

    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._socket_path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._socket_path)


def _connection(timeout: float) -> http.client.HTTPConnection:
    if API_SOCKET:
        return _UnixConnection(API_SOCKET, timeout)
    cls = http.client.HTTPSConnection if _API_URL.scheme == "https" else http.client.HTTPConnection
    return cls(_API_URL.hostname, _API_URL.port, timeout=timeout)


def _post_json(path: str, payload: dict, timeout: float) -> dict:
    """POST to the Lakehouse Studio API as the person who ran the cell (the cell's credential, when sign-in is on). Through the bridge socket when the
    platform set LAKEHOUSE_API_SOCKET (sandboxed kernel), else straight to LAKEHOUSE_API_URL."""
    headers = {"content-type": "application/json", "connection": "close"}
    if _credential:
        headers["x-lakehouse-kernel"] = _credential
    conn = _connection(timeout)
    try:
        conn.request("POST", ("" if API_SOCKET else _API_URL.path.rstrip("/")) + path, body=json.dumps(payload).encode(), headers=headers)
        response = conn.getresponse()
        data = response.read()
    except (OSError, http.client.HTTPException) as e:
        raise RuntimeError(f"cannot reach the Lakehouse Studio API at {API_SOCKET or API}: {getattr(e, 'strerror', None) or e}") from None
    finally:
        conn.close()
    if response.status >= 400:
        try:
            detail = json.loads(data or b"{}").get("detail", response.reason)
        except (ValueError, AttributeError):
            detail = response.reason
        error = RuntimeError(str(detail))
        error.status = response.status  # the file helpers turn 404, 403 and 409 into FileNotFoundError, PermissionError and FileExistsError
        raise error
    return json.loads(data)


_fsapi.configure(_post_json)


def _post_sql(statement: str, row_limit: int, params: dict | None = None) -> dict:
    payload = {"statement": statement, "row_limit": row_limit}
    if params:
        payload["params"] = {k: {"type": "text", "value": str(v)} for k, v in params.items()}
    words = _context.split()
    if len(words) > 1 and words[0] == "notebook":  # the lineage the statement writes names this notebook (the API checks the caller may see it)
        payload["notebook_id"] = words[1][:64]
    return _post_json("/api/sql/execute", payload, 300)


def sql(statement: str, row_limit: int = 100_000) -> "pd.DataFrame":
    """Runs SQL on the workspace warehouse and returns a pandas DataFrame. Widget values bind to :name markers."""
    data = _post_sql(statement, row_limit, {n: _widget_value(n) for n in _widget_defs})
    return pd.DataFrame(data["rows"], columns=[c["name"] for c in data["columns"]])


# ---------------------------------------------------------------- dbutils.widgets

_widget_values: dict[str, str] = {}  # current values from the notebook's widget bar
_widget_defs: dict[str, dict] = {}  # widgets known to this kernel (defined by the notebook or by code)
_widgets_created: list[str] = []
_widgets_removed: list[str] = []


def _widget_value(name: str) -> str:
    if name in _widget_values:
        return _widget_values[name]
    if name in _widget_defs:
        return _widget_defs[name]["default"]
    raise Exception(f"No such widget: {name}")


def _define(name: str, kind: str, default: str, choices: list | None, label: str | None) -> None:
    if kind in ("dropdown", "multiselect") and default not in (choices or []):
        raise ValueError(f"The default value of widget '{name}' must be one of its choices")
    _widget_defs[name] = {"name": name, "type": kind, "default": str(default), "choices": [str(c) for c in choices] if choices else None,
                          "label": label or None}
    if name in _widgets_removed:
        _widgets_removed.remove(name)
    if name not in _widgets_created:
        _widgets_created.append(name)
    _widget_values.setdefault(name, str(default))


class _Widgets:
    def text(self, name, defaultValue="", label=None):
        _define(name, "text", defaultValue, None, label)

    def dropdown(self, name, defaultValue, choices, label=None):
        _define(name, "dropdown", defaultValue, list(choices), label)

    def combobox(self, name, defaultValue, choices, label=None):
        _define(name, "combobox", defaultValue, list(choices), label)

    def multiselect(self, name, defaultValue, choices, label=None):
        _define(name, "multiselect", defaultValue, list(choices), label)

    def get(self, name):
        return _widget_value(name)

    def getAll(self):
        return {n: _widget_value(n) for n in _widget_defs}

    def remove(self, name):
        _widget_defs.pop(name, None)
        _widget_values.pop(name, None)
        if name in _widgets_created:
            _widgets_created.remove(name)
        if name not in _widgets_removed:
            _widgets_removed.append(name)

    def removeAll(self):
        for n in list(_widget_defs):
            self.remove(n)


class _Exit(BaseException):
    """Raised by dbutils.notebook.exit to end the run; carries the value handed back to the caller."""

    def __init__(self, value: str) -> None:
        super().__init__(value)
        self.value = value


class _Restart(BaseException):
    """Raised by dbutils.library.restartPython to end the cell; the platform starts a new Python process (state is lost, installed libraries stay)."""


class _Library:
    def restartPython(self):
        """Restart Python as in Databricks: this process ends after the cell and a fresh one takes over, so variables and imports are gone."""
        raise _Restart()


class _Notebook:
    def exit(self, value=""):
        raise _Exit(str(value))

    def run(self, path, timeout_seconds=0, arguments=None):
        """Runs the notebook at `path` (absolute, or relative to this notebook's folder) to its end and returns what it passed to exit() ("" if nothing)."""
        args = {str(k): str(v) for k, v in (arguments or {}).items()}
        wait = int(timeout_seconds) + 30 if int(timeout_seconds) > 0 else 3600
        return _post_json("/api/workspace/notebooks/run-child", {"path": str(path), "timeout_seconds": int(timeout_seconds), "arguments": args, "context": _context}, wait)["exit"]


class _Secrets:
    """`secrets.get("env/db_password")` returns the value of a secret you may use (scopes: workspace, env, user). The API audits each call with this
    notebook as the context, and every value this kernel receives is masked as [REDACTED] in all of its output."""

    def get(self, ref):
        data = _post_json("/api/secrets/use", {"ref": str(ref), "context": _context}, 60)
        _redactor.add(data["value"])
        return data["value"]


class _DbSecrets:
    """`dbutils.secrets.get(scope, key)` as in Databricks: `scope` is one of this workspace's secret scopes (workspace, env, user), so it reads `scope/key`."""

    def get(self, scope, key):
        return _Secrets().get(f"{scope}/{key}")


class _DbUtils:
    widgets = _Widgets()
    notebook = _Notebook()
    secrets = _DbSecrets()
    fs = _fsapi.fs
    library = _Library()


_ns: dict = {"__name__": "__main__", "sql": sql, "display": display, "displayHTML": displayHTML, "pd": pd, "duckdb": duckdb, "dbutils": _DbUtils(),
             "secrets": _Secrets(), "table": _fsapi.table, "volumes": _fsapi.volumes, "read_volume": _fsapi.read_volume, "write_volume": _fsapi.write_volume,
             "open_volume": _fsapi.open_volume}


def _error(e: BaseException) -> dict:
    frames = [f for f in traceback.extract_tb(e.__traceback__) if f.filename not in (__file__, ast.__file__, _fsapi.__file__)]
    hint = _fsapi.hint(e)
    return {
        "ename": type(e).__name__,
        "evalue": str(e) + (f"\n{hint}" if hint else ""),
        "traceback": ("Traceback (most recent call last):\n" + "".join(traceback.format_list(frames)) if frames else "")
        + "".join(traceback.format_exception_only(type(e), e)),
    }


def _sql_cell(statement: str) -> dict | None:
    """Runs a SQL cell, keeps the frame as `_sqldf`, and returns the table to show."""
    data = _post_sql(statement, 100_000, {n: _widget_value(n) for n in _widget_defs})
    if not data["columns"]:
        return {"type": "text", "text": "Statement executed successfully"}
    df = pd.DataFrame(data["rows"], columns=[c["name"] for c in data["columns"]])
    _ns["_sqldf"] = df
    total = len(data["rows"])
    shown = data["rows"][:ROW_LIMIT]
    return {
        "type": "table",
        "columns": [c["name"] for c in data["columns"][:MAX_COLUMNS]],
        "types": [c["type"] for c in data["columns"][:MAX_COLUMNS]],
        "rows": [[_jsonable(v) for v in row[:MAX_COLUMNS]] for row in shown],
        "truncated": data.get("truncated", False) or total > ROW_LIMIT or len(data["columns"]) > MAX_COLUMNS,
    }


def _exec_python(code: str, filename: str = "<cell>"):
    """Runs `code` in the notebook namespace and returns the value of a final expression, else None."""
    tree = ast.parse(code, filename, "exec")
    last = None
    if tree.body and isinstance(tree.body[-1], ast.Expr):
        last = ast.Expression(tree.body.pop().value)
    exec(compile(tree, filename, "exec"), _ns)
    return eval(compile(last, filename, "eval"), _ns) if last is not None else None


def _sh(script: str, strict: bool = False) -> None:
    """`%sh`: runs a shell script, streaming its output into the cell. As in Databricks a non-zero exit status fails the cell only with `%sh -e` (`strict`)."""
    proc = subprocess.Popen(["/bin/sh", "-c", script], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, errors="replace")
    pumps = [threading.Thread(target=lambda src=src, dst=dst: [dst.write(line) for line in src], daemon=True)
             for src, dst in ((proc.stdout, sys.stdout), (proc.stderr, sys.stderr))]
    for t in pumps:
        t.start()
    try:
        code = proc.wait()
    except BaseException:
        proc.kill()
        raise
    finally:
        for t in pumps:
            t.join(2)
    if code and strict:
        raise RuntimeError(f"Command exited with non-zero status {code}")


def _run_cells(cells: list[dict]) -> None:
    """`%run`: runs another notebook's cells in this namespace, showing what each cell displays."""
    for i, cell in enumerate(cells, 1):
        if cell["op"] == "sql":
            item = _sql_cell(cell["code"])
            if item is not None:
                _show_item(item)
            continue
        value = _exec_python(cell["code"], f"<{cell['name']} cell {i}>")
        if value is not None:
            _show(value)


_ns["__lakehouse_sh__"] = _sh
_ns["__lakehouse_run__"] = _run_cells


_HIDDEN = {"sql", "display", "displayHTML", "pd", "duckdb", "dbutils", "secrets", "table", "volumes", "read_volume", "write_volume", "open_volume"}


def _variables() -> list[dict]:
    """User-defined names in the namespace, for the notebook's Variables panel."""
    out = []
    for name, value in list(_ns.items()):
        if name in _HIDDEN or (name.startswith("__") and name.endswith("__")):
            continue
        if isinstance(value, (type(os), type(sys))) or callable(value) and getattr(value, "__module__", None) == "builtins":
            continue
        if isinstance(value, pd.DataFrame):
            shown = f"DataFrame [{value.shape}]"
        else:
            try:
                shown = repr(value)
            except Exception:  # noqa: BLE001 - a broken __repr__ must not break the panel
                shown = f"<{type(value).__name__}>"
        out.append({"name": name, "type": type(value).__name__, "value": shown if len(shown) <= 200 else shown[:200] + "..."})
    return sorted(out, key=lambda v: v["name"])


def _run(req: dict) -> None:
    global _busy, _display_count
    out, err = _Stream("stdout", MAX_STREAM), _Stream("stderr", MAX_STREAM)
    result, error, exited, restart = None, None, None, False
    _display_count = 0
    importlib.invalidate_caches()  # a workspace file the platform added to the read-only import folders since the last cell can be imported now
    _widget_values.clear()
    _widget_defs.clear()
    for w in req.get("widgets") or []:  # the notebook's widget bar is the source of truth at the start of every cell
        _widget_defs[w["name"]] = {"name": w["name"], "type": w["type"], "default": str(w["default"]), "choices": w.get("choices"), "label": w.get("label")}
        _widget_values[w["name"]] = str(w.get("value", w["default"]))
    _widgets_created.clear()
    _widgets_removed.clear()
    stop = threading.Event()

    def pump() -> None:
        while not stop.wait(0.05):
            out.flush()
            err.flush()

    threading.Thread(target=pump, daemon=True).start()
    start = time.monotonic()
    cpu_seconds = req.get("cpu_seconds")
    if cpu_seconds:
        used = resource.getrusage(resource.RUSAGE_SELF)
        soft = int(used.ru_utime + used.ru_stime) + cpu_seconds
        resource.setrlimit(resource.RLIMIT_CPU, (soft if CPU_HARD == resource.RLIM_INFINITY else min(soft, CPU_HARD), CPU_HARD))
    _busy = True
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if req.get("op") == "sql":
                result = _sql_cell(req["code"])
            else:
                value = _exec_python(req["code"])
                if value is not None:
                    result = _render(value)
                _show_figures()
    except _Exit as e:
        exited = e.value
        result = {"type": "text", "text": f"Notebook exited: {e.value}"}
    except _Restart:
        restart = True
    except BaseException as e:  # noqa: BLE001 - user code may raise anything, including KeyboardInterrupt/SystemExit
        error = _error(e)
    finally:
        _busy = False
        stop.set()
    out.close_out()
    err.close_out()
    done = {"event": "done", "result": result, "error": error, "duration_ms": int((time.monotonic() - start) * 1000),
            "widget_defs": [_widget_defs[n] for n in _widgets_created if n in _widget_defs], "widgets_removed": list(_widgets_removed)}
    if exited is not None:
        done["exit"] = exited
    if restart:
        done["restart"] = True
    if result is not None:
        done["result"] = _fit(result)
    _emit(done)


def _read_requests(requests: "queue.Queue[str | None]") -> None:
    """Reads requests on a thread of their own, so an `interrupt` that arrives while a cell runs is acted on at once. Every other request waits in
    the queue for the main thread; None marks the end of input (the platform closed the pipe)."""
    for line in _requests:
        if not line.strip():
            continue
        try:
            interrupt = json.loads(line).get("op") == "interrupt"
        except ValueError:
            interrupt = False  # the main thread reports a request it cannot parse
        if not interrupt:
            requests.put(line)
        elif _busy:
            os.kill(os.getpid(), signal.SIGINT)  # to this process only, as a terminal's Ctrl-C would; the handler raises KeyboardInterrupt in the cell
    requests.put(None)


def main() -> None:
    global _credential, _context
    _emit({"ready": True})
    requests: "queue.Queue[str | None]" = queue.Queue()
    threading.Thread(target=_read_requests, args=(requests,), daemon=True, name="requests").start()
    while (line := requests.get()) is not None:
        req = json.loads(line)
        if req.get("op") == "vars":
            _emit({"event": "done", "variables": _variables(), "result": None, "error": None, "duration_ms": 0, "widget_defs": [], "widgets_removed": []})
            continue
        _credential = req.get("credential")
        _context = req.get("context") or "notebook"
        _run(req)


if __name__ == "__main__":
    main()
