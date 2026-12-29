# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Everything the CLI prints: tables, CSV, JSON, status lines. Data goes to stdout, messages to stderr, so pipes stay clean."""
from __future__ import annotations

import csv
import json
import sys
from collections.abc import Iterable, Sequence
from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text


def _console(stream: Any) -> Console:
    terminal = getattr(stream, "isatty", lambda: False)()
    return Console(file=stream, width=None if terminal else 10_000, highlight=False)  # a pipe gets natural column widths, never truncated


def out() -> Console:
    return _console(sys.stdout)


def err() -> Console:
    return Console(file=sys.stderr, highlight=False, soft_wrap=True)


def info(message: str) -> None:
    err().print(message, markup=False)


def cell(value: Any, null: str = "NULL") -> str:
    if value is None:
        return null
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str, ensure_ascii=False)
    return str(value)


def print_json(value: Any) -> None:
    sys.stdout.write(json.dumps(value, default=str, ensure_ascii=False, indent=2) + "\n")


def print_csv(columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> None:
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow(["" if v is None else json.dumps(v, default=str) if isinstance(v, (dict, list)) else v for v in row])


def print_table(columns: Sequence[str], rows: Iterable[Sequence[Any]], *, title: str | None = None, null: str = "NULL") -> None:
    """Cells are plain text, never rich markup: data such as '[1, 2]' or '[/x]' must print as it is."""
    table = Table(title=title, title_justify="left", header_style="bold")
    for c in columns:
        table.add_column(Text(c), overflow="fold")
    for row in rows:
        table.add_row(*(Text(cell(v, null)) for v in row))
    out().print(table)


def print_records(records: list[dict[str, Any]], columns: Sequence[str], *, as_json: bool, title: str | None = None) -> None:
    """A list of objects: the whole objects as JSON, or the chosen columns as a table."""
    if as_json:
        print_json(records)
    else:
        print_table(columns, ([r.get(c) for c in columns] for r in records), title=title, null="-")


def print_fields(pairs: Sequence[tuple[str, Any]]) -> None:
    """Aligned `name  value` lines for one object."""
    width = max((len(k) for k, _ in pairs), default=0)
    for k, v in pairs:
        sys.stdout.write(f"{k.ljust(width)}  {cell(v) if v is not None else '-'}\n")


def print_query(columns: list[str], rows: list[list[Any]], fmt: str) -> None:
    if fmt == "json":
        print_json([dict(zip(columns, r)) for r in rows])
    elif fmt == "csv":
        print_csv(columns, rows)
    else:
        print_table(columns, rows)
