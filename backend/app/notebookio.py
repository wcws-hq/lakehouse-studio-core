# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Notebook import and export.

Workspace notebook content is {"language": "python"|"sql", "cells": [{"id", "language": python|sql|markdown, "source",
"output": {...}|None}]}. Formats:

  ipynb       nbformat 4.5 (nbformat). Outputs are kept; tables also carry a lossless
              application/vnd.lakehouse.table+json mime bundle.
  py          jupytext percent format (the installed jupytext library writes and reads it)
  sql         percent format with `-- %%` markers, mirroring jupytext's conventions for SQL
  databricks  Databricks source format: .py (`# Databricks notebook source`) or .sql (`-- Databricks notebook source`),
              cells separated by `COMMAND ----------`, non-default languages as `MAGIC %sql`, `MAGIC %md`, `MAGIC %python`

A cell whose language differs from the file's base language is written as a cell magic (`%%sql`, `%%python`,
`# MAGIC %sql`, `-- %% language="python"`), and read back the same way.
"""
import re
import time
import uuid
from typing import Any

import jupytext
import nbformat
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

LANGS = ("python", "sql")
CELL_LANGS = ("python", "sql", "markdown")
TABLE_MIME = "application/vnd.lakehouse.table+json"
_ID_OK = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
MAX_IMPORT_BYTES = 10_000_000  # source files, as in Databricks (DBC, HTML and source up to 10 MB)
MAX_IPYNB_BYTES = 100_000_000  # .ipynb up to 100 MB

FORMATS: dict[str, tuple[str, str]] = {  # format -> (mime type, extension for a python notebook)
    "ipynb": ("application/x-ipynb+json", "ipynb"),
    "py": ("text/x-python", "py"),
    "sql": ("application/sql", "sql"),
    "databricks": ("text/plain", "py"),
}


class NotebookFormatError(ValueError):
    """The file could not be read as a notebook."""


def _cell_id(raw: Any, seen: set[str]) -> str:
    cid = raw if isinstance(raw, str) and _ID_OK.match(raw) and raw not in seen else uuid.uuid4().hex[:8]
    seen.add(cid)
    return cid


def _cells(content: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in content.get("cells", []) if isinstance(c, dict)]


def _lang(cell: dict[str, Any], default: str) -> str:
    lang = cell.get("language", default)
    return lang if lang in CELL_LANGS else default


def _source(cell: dict[str, Any]) -> str:
    s = cell.get("source", "")
    return s if isinstance(s, str) else "".join(s)


# ---------------------------------------------------------------- outputs <-> nbformat

def _html_table(t: dict[str, Any]) -> str:
    esc = lambda v: ("" if v is None else str(v)).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    head = "".join(f"<th>{esc(c)}</th>" for c in t["columns"])
    body = "".join("<tr>" + "".join(f"<td>{esc(v)}</td>" for v in row) + "</tr>" for row in t["rows"])
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _text_table(t: dict[str, Any]) -> str:
    rows = [[("" if v is None else str(v)) for v in r] for r in t["rows"]]
    cols = [str(c) for c in t["columns"]]
    widths = [max([len(c)] + [len(r[i]) for r in rows]) for i, c in enumerate(cols)]
    lines = ["  ".join(c.ljust(w) for c, w in zip(cols, widths))] + ["  ".join(v.ljust(w) for v, w in zip(r, widths)) for r in rows]
    return "\n".join(lines)


def _outputs_to_nb(out: dict[str, Any] | None) -> list[Any]:
    if not out:
        return []
    res: list[Any] = []
    for name in ("stdout", "stderr"):
        if out.get(name):
            res.append(nbformat.v4.new_output("stream", name=name, text=out[name]))
    for item in out.get("items") or []:
        kind = item.get("type")
        if kind == "table":
            data = {"text/plain": _text_table(item), "text/html": _html_table(item), TABLE_MIME: item}
        elif kind == "image":
            data = {"image/png": item.get("data", ""), "text/plain": "<image>"}
        elif kind == "html":
            data = {"text/html": item.get("html", ""), "text/plain": "<HTML output>"}
        else:
            data = {"text/plain": item.get("text", "")}
        res.append(nbformat.v4.new_output("display_data", data=data))
    err = out.get("error")
    if err:
        res.append(nbformat.v4.new_output("error", ename=err.get("ename", "Error"), evalue=err.get("evalue", ""),
                                          traceback=str(err.get("traceback", "")).split("\n")))
    return res


def _text(v: Any) -> str:
    return v if isinstance(v, str) else "".join(v)


def _outputs_from_nb(outputs: list[Any], meta: dict[str, Any], notes: set[str]) -> dict[str, Any] | None:
    if not outputs:
        return None
    stdout, stderr, items, error = "", "", [], None
    for o in outputs:
        kind = o.get("output_type")
        if kind == "stream":
            if o.get("name") == "stderr":
                stderr += _text(o.get("text", ""))
            else:
                stdout += _text(o.get("text", ""))
        elif kind in ("display_data", "execute_result"):
            data = o.get("data", {})
            if isinstance(data.get(TABLE_MIME), dict):
                t = data[TABLE_MIME]
                table = {"type": "table", "columns": [str(c) for c in t.get("columns", [])], "rows": t.get("rows", []),
                         "truncated": bool(t.get("truncated", False))}
                if isinstance(t.get("types"), list):
                    table["types"] = [str(x) for x in t["types"]]
                items.append(table)
            elif isinstance(data.get("image/png"), (str, list)):
                items.append({"type": "image", "mime": "image/png", "data": _text(data["image/png"]).replace("\n", "")})
            elif "text/html" in data:
                items.append({"type": "html", "html": _text(data["text/html"])})
            elif "text/plain" in data:
                items.append({"type": "text", "text": _text(data["text/plain"])})
            else:
                notes.add("outputs that are neither text, images nor HTML were dropped")
        elif kind == "error":
            error = {"ename": o.get("ename", "Error"), "evalue": o.get("evalue", ""),
                     "traceback": _ANSI.sub("", "\n".join(o.get("traceback", [])))}
    lh = meta.get("lakehouse", {}) if isinstance(meta, dict) else {}
    return {"ran_at": int(lh.get("ran_at") or time.time() * 1000), "duration_ms": int(lh.get("duration_ms") or 0),
            "stdout": stdout, "stderr": stderr, "items": items, "error": error}


# ---------------------------------------------------------------- nbformat

def to_nbformat(content: dict[str, Any], base: str, with_outputs: bool) -> nbformat.NotebookNode:
    """Notebook content to nbformat. `base` is the language of plain code cells in the target file. With outputs the
    editor-only state (cell titles, skip flags, visualizations, parameters) travels in the `lakehouse` metadata too."""
    cells = []
    seen: set[str] = set()
    for c in _cells(content):
        lang = _lang(c, base)
        src = _source(c)
        extras = _cell_extras(c) if with_outputs else {}
        if lang == "markdown":
            cell = new_markdown_cell(src)
            if extras:
                cell.metadata["lakehouse"] = extras
        else:
            cell = new_code_cell(f"%%{lang}\n{src}" if lang != base else src)
            out = c.get("output")
            if with_outputs and out:
                cell.outputs = _outputs_to_nb(out)
                extras = {**extras, "ran_at": out.get("ran_at"), "duration_ms": out.get("duration_ms")}
            if extras:
                cell.metadata["lakehouse"] = extras
        cell["id"] = _cell_id(c.get("id"), seen)
        cells.append(cell)
    kernel = {"python": ("python3", "Python 3"), "sql": ("sql", "SQL")}[base]
    lakehouse: dict[str, Any] = {"language": content.get("language", base)}
    widgets = _clean_widgets(content.get("widgets")) if with_outputs else []
    if widgets:
        lakehouse["widgets"] = widgets
    nb = new_notebook(cells=cells, metadata={
        "kernelspec": {"name": kernel[0], "display_name": kernel[1], "language": base},
        "language_info": {"name": base},
        "lakehouse": lakehouse,
    })
    nbformat.validate(nb)
    return nb


_MAGIC_CELL = re.compile(r"^%%(\w+)[ \t]*\n?", re.A)
_CELL_MAGIC_LANG = {"python": "python", "py": "python", "sql": "sql", "md": "markdown", "markdown": "markdown"}
_RUNNABLE_MAGICS = ("%sh", "%run", "%matplotlib", "%skip", "%fs", "%pip")  # line magics a Python cell keeps as its own source


def _code_cell(src: str, base: str, notes: set[str]) -> tuple[str, str]:
    """Split a code cell's cell magic off. Returns (language, source)."""
    m = _MAGIC_CELL.match(src)
    if m:
        name = m.group(1).lower()
        if name in _CELL_MAGIC_LANG:
            return _CELL_MAGIC_LANG[name], src[m.end():]
        if name in ("sh", "bash"):
            return "python", "%sh\n" + src[m.end():]
        notes.add(f"cells using %%{name} were kept as Python and will not run")
    elif re.match(r"^%\w+", src) and not src.startswith(_RUNNABLE_MAGICS):
        notes.add("cells starting with a line magic were kept as Python and will not run")
    return base, src


_WIDGET_TYPES = ("text", "dropdown", "combobox", "multiselect")


def _cell_extras(cell: dict[str, Any]) -> dict[str, Any]:
    """The editor-only cell fields (title, skip, collapsed, visualizations) as nbformat cell metadata."""
    extras: dict[str, Any] = {}
    if isinstance(cell.get("title"), str) and cell["title"]:
        extras["title"] = cell["title"]
    for flag in ("skip", "collapsed"):
        if cell.get(flag) is True:
            extras[flag] = True
    if isinstance(cell.get("views"), list) and cell["views"]:
        extras["views"] = cell["views"]
    return extras


def _with_extras(cell: dict[str, Any], extras: Any) -> dict[str, Any]:
    if not isinstance(extras, dict):
        return cell
    if isinstance(extras.get("title"), str) and extras["title"]:
        cell["title"] = extras["title"]
    for flag in ("skip", "collapsed"):
        if extras.get(flag) is True:
            cell[flag] = True
    if isinstance(extras.get("views"), list) and cell.get("output"):
        cell["views"] = [v for v in extras["views"] if isinstance(v, dict)]
    return cell


def _clean_widgets(raw: Any) -> list[dict[str, Any]]:
    """Notebook parameters read from a file's metadata; entries that are not well-formed widgets are dropped."""
    out: list[dict[str, Any]] = []
    for w in raw if isinstance(raw, list) else []:
        if not (isinstance(w, dict) and isinstance(w.get("name"), str) and re.match(r"^[A-Za-z_]\w*$", w["name"]) and w.get("type") in _WIDGET_TYPES):
            continue
        choices = [str(c) for c in w["choices"]] if isinstance(w.get("choices"), list) else None
        default = str(w.get("default", ""))
        out.append({"name": w["name"], "type": w["type"], "default": default, "choices": choices,
                    "label": w["label"] if isinstance(w.get("label"), str) and w["label"] else None, "value": str(w.get("value", default))})
    return out


def from_nbformat(nb: Any, base: str | None = None) -> tuple[dict[str, Any], list[str]]:
    notes: set[str] = set()
    meta = nb.get("metadata", {})
    declared = (meta.get("lakehouse") or {}).get("language")
    info = (meta.get("language_info") or {}).get("name") or (meta.get("kernelspec") or {}).get("language")
    file_base = base or (info if info in LANGS else "python")
    if info and info not in LANGS and base is None:
        notes.add(f"the notebook language is {info}; cells were imported as Python")
    language = declared if declared in LANGS else file_base
    cells: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in nb.get("cells", []):
        src = _text(c.get("source", ""))
        cid = _cell_id(c.get("id"), seen)
        extras = (c.get("metadata", {}) or {}).get("lakehouse") or {}
        if c.get("cell_type") == "markdown":
            cells.append(_with_extras({"id": cid, "language": "markdown", "source": src, "output": None}, extras))
        elif c.get("cell_type") == "code":
            lang, body = _code_cell(src, file_base, notes)
            out = _outputs_from_nb(c.get("outputs", []), c.get("metadata", {}), notes)
            cells.append(_with_extras({"id": cid, "language": lang, "source": body, "output": out}, extras))
        else:
            notes.add("raw cells were skipped")
    result: dict[str, Any] = {"language": language, "cells": cells or [_blank(language)]}
    widgets = _clean_widgets((meta.get("lakehouse") or {}).get("widgets"))
    if widgets:
        result["widgets"] = widgets
    return result, sorted(notes)


def _blank(language: str) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex[:8], "language": language, "source": "", "output": None}


# ---------------------------------------------------------------- SQL percent format

_PCT = re.compile(r'^-- %%(?: \[(markdown|md)\])?(?: language="(\w+)")?[ \t]*$')


def _comment(text: str) -> str:
    return "\n".join(("-- " + ln) if ln else "--" for ln in text.split("\n"))


def _uncomment(lines: list[str]) -> str:
    out = []
    for ln in lines:
        out.append(ln[3:] if ln.startswith("-- ") else ("" if ln.rstrip() == "--" else ln))
    return "\n".join(out)


def to_sql_percent(content: dict[str, Any]) -> str:
    parts = []
    for c in _cells(content):
        lang, src = _lang(c, "sql"), _source(c)
        if lang == "markdown":
            parts.append("-- %% [markdown]\n" + _comment(src))
        elif lang == "sql":
            parts.append("-- %%\n" + src)
        else:
            parts.append(f'-- %% language="{lang}"\n' + _comment(src))
    return "\n\n".join(parts) + "\n"


def from_sql_percent(text: str) -> dict[str, Any]:
    chunks: list[tuple[str, list[str]]] = []
    for ln in text.split("\n"):
        m = _PCT.match(ln)
        if m:
            chunks.append(("markdown" if m.group(1) else (m.group(2) or "sql"), []))
        elif chunks:
            chunks[-1][1].append(ln)
        else:
            chunks.append(("sql", [ln]))
    cells: list[dict[str, Any]] = []
    for lang, lines in chunks:
        while lines and not lines[-1].strip():
            lines.pop()
        while lines and not lines[0].strip():
            lines.pop(0)
        if lang not in CELL_LANGS:
            lang = "python"
        src = "\n".join(lines) if lang == "sql" else _uncomment(lines)
        cells.append({"id": uuid.uuid4().hex[:8], "language": lang, "source": src, "output": None})
    cells = [c for c in cells if c["source"].strip() or len(chunks) == 1]
    return {"language": "sql", "cells": cells or [_blank("sql")]}


# ---------------------------------------------------------------- Databricks source format

_DB = {"python": ("# Databricks notebook source", "# COMMAND ----------", "# MAGIC"),
       "sql": ("-- Databricks notebook source", "-- COMMAND ----------", "-- MAGIC")}
_DB_MAGIC_LANG = {"%python": "python", "%sql": "sql", "%md": "markdown", "%md-sandbox": "markdown"}
_DB_MAGIC_NAME = {"python": "%python", "sql": "%sql", "markdown": "%md"}


def to_databricks(content: dict[str, Any], base: str) -> str:
    header, sep, magic = _DB[base]
    comment = magic.split()[0]
    out = []
    for c in _cells(content):
        lang, src = _lang(c, base), _source(c)
        lines = src.split("\n")
        if lang != base:
            lines = [_DB_MAGIC_NAME[lang], *lines]
        elif not src.startswith(_RUNNABLE_MAGICS):
            lines = []  # a plain cell of the notebook's own language is written as is
        body = "\n".join(f"{magic} {ln}".rstrip() for ln in lines) if lines else src
        if isinstance(c.get("title"), str) and c["title"].strip():
            body = f"{comment} DBTITLE 1,{c['title'].strip()}\n{body}"
        out.append(body)
    return header + "\n" + f"\n\n{sep}\n\n".join(out) + "\n"


def from_databricks(text: str, base: str) -> tuple[dict[str, Any], list[str]]:
    header, sep, magic = _DB[base]
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[0].strip() == header:
        lines = lines[1:]
    chunks: list[list[str]] = [[]]
    for ln in lines:
        if ln.strip() == sep:
            chunks.append([])
        else:
            chunks[-1].append(ln)
    notes: set[str] = set()
    cells = []
    dbtitle = re.compile(r"^" + re.escape(magic.split()[0]) + r" DBTITLE \d+,(.*)$")
    for ch in chunks:
        while ch and not ch[0].strip():
            ch.pop(0)
        while ch and not ch[-1].strip():
            ch.pop()
        if not ch:
            continue
        title_match = dbtitle.match(ch[0])
        body = ch[1:] if title_match else ch
        lang, src = base, "\n".join(body)
        if body and all(ln.startswith(magic) for ln in body):
            stripped = [ln[len(magic) + 1:] if ln.startswith(magic + " ") else ln[len(magic):] for ln in body]
            tag = stripped[0].strip().split(None, 1)[0] if stripped[0].strip() else ""
            if tag in _DB_MAGIC_LANG:
                lang, src = _DB_MAGIC_LANG[tag], "\n".join([stripped[0].strip()[len(tag):].strip(), *stripped[1:]]).strip("\n")
            elif tag.startswith(_RUNNABLE_MAGICS):
                lang, src = "python", "\n".join(stripped).strip("\n")
            elif tag.startswith("%"):
                notes.add(f"cells using {tag} were kept as comments and will not run")
        cell: dict[str, Any] = {"id": uuid.uuid4().hex[:8], "language": lang, "source": src, "output": None}
        if title_match and title_match.group(1).strip():
            cell["title"] = title_match.group(1).strip()
        cells.append(cell)
    return {"language": base, "cells": cells or [_blank(base)]}, sorted(notes)


# ---------------------------------------------------------------- jupytext percent (.py)

def to_py_percent(content: dict[str, Any]) -> str:
    return jupytext.writes(to_nbformat(content, "python", with_outputs=False), fmt="py:percent")


_PY_PERCENT = re.compile(r"^# %%", re.M)


def from_py(text: str) -> tuple[dict[str, Any], list[str]]:
    if not (_PY_PERCENT.search(text) or text.startswith("# ---")):
        return {"language": "python", "cells": [{"id": uuid.uuid4().hex[:8], "language": "python", "source": text.strip("\n"), "output": None}]}, []
    try:
        nb = jupytext.reads(text, fmt="py:percent")
    except Exception as e:  # noqa: BLE001 - jupytext raises assorted errors for malformed headers
        raise NotebookFormatError(f"not a valid percent-format Python file: {e}") from e
    return from_nbformat(nb, base="python")


# ---------------------------------------------------------------- entry points

def export(content: dict[str, Any], fmt: str) -> tuple[str, str, str]:
    """Returns (text, mime type, file extension)."""
    if fmt not in FORMATS:
        raise NotebookFormatError(f"format must be one of {', '.join(FORMATS)}")
    base: str = content["language"] if content.get("language") in LANGS else "python"
    if fmt == "ipynb":
        return nbformat.writes(to_nbformat(content, base, with_outputs=True)) + "\n", FORMATS[fmt][0], "ipynb"
    if fmt == "py":
        return to_py_percent(content), FORMATS[fmt][0], "py"
    if fmt == "sql":
        return to_sql_percent(content), FORMATS[fmt][0], "sql"
    return to_databricks(content, base), FORMATS[fmt][0], "py" if base == "python" else "sql"


def detect(text: str, filename: str, fmt: str | None) -> str:
    if fmt and fmt != "auto":
        if fmt not in FORMATS:
            raise NotebookFormatError(f"format must be one of auto, {', '.join(FORMATS)}")
        return fmt
    first = text.lstrip().split("\n", 1)[0].strip()
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == "ipynb" or (first.startswith("{") and '"cells"' in text[:2000000]):
        return "ipynb"
    if first in ("# Databricks notebook source", "-- Databricks notebook source"):
        return "databricks"
    if ext == "sql":
        return "sql"
    if ext in ("py", ""):
        return "py"
    raise NotebookFormatError(f"cannot tell the format of .{ext} files; use .ipynb, .py or .sql")


def parse(text: str, filename: str, fmt: str | None = None) -> tuple[dict[str, Any], list[str], str]:
    """Returns (notebook content, warnings, detected format)."""
    kind = detect(text, filename, fmt)
    size = len(text.encode("utf-8", "ignore"))
    if size > (MAX_IPYNB_BYTES if kind == "ipynb" else MAX_IMPORT_BYTES):
        raise NotebookFormatError(f"file is too large to import: {'.ipynb files' if kind == 'ipynb' else 'source files'} can be up to {(MAX_IPYNB_BYTES if kind == 'ipynb' else MAX_IMPORT_BYTES) // 1_000_000} MB")
    if kind == "ipynb":
        try:
            nb = nbformat.reads(text, as_version=4)
        except Exception as e:  # noqa: BLE001 - nbformat raises ValueError, JSONDecodeError and validation errors
            raise NotebookFormatError(f"not a valid Jupyter notebook: {e}") from e
        content, notes = from_nbformat(nb)
    elif kind == "databricks":
        first = text.lstrip().split("\n", 1)[0].strip()
        if first not in ("# Databricks notebook source", "-- Databricks notebook source"):
            raise NotebookFormatError("a Databricks source file must start with '# Databricks notebook source' or '-- Databricks notebook source'")
        content, notes = from_databricks(text, "python" if first.startswith("#") else "sql")
    elif kind == "sql":
        content, notes = from_sql_percent(text.replace("\r\n", "\n")), []
    else:
        content, notes = from_py(text.replace("\r\n", "\n"))
    return content, notes, kind


def stem(filename: str) -> str:
    base = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"\.(ipynb|py|sql)$", "", base, flags=re.I).strip()
    return name or "Imported notebook"

