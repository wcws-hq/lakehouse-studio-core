# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The YAML of a dbt source, built from a form and merged into an existing sources file without disturbing it.

A round trip through ruamel.yaml keeps the comments, the order, the quoting and the flow style of everything already in the file; only the new source or the new
tables are added. Nothing is written here: the caller gets the text, shows it, and saves it through the same checked path as any other project file.
"""
import io
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError

from app.dbtfiles import IDENTIFIER, FileProblem

_RELATION = r"^[A-Za-z_][A-Za-z0-9_$ -]{0,127}$"  # a warehouse table or column as it is named there, spaces included


class SourceColumn(BaseModel):
    name: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f]+$")
    description: str | None = Field(default=None, max_length=2000)


class Period(BaseModel):
    count: int = Field(ge=1, le=100000)
    period: Literal["minute", "hour", "day"]


class Freshness(BaseModel):
    warn_after: Period | None = None
    error_after: Period | None = None


class SourceTable(BaseModel):
    name: str = Field(pattern=_RELATION)
    identifier: str | None = Field(default=None, pattern=_RELATION, description="The table's name in the warehouse when it differs from `name`")
    description: str | None = Field(default=None, max_length=2000)
    loaded_at_field: str | None = Field(default=None, max_length=128, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    freshness: Freshness | None = None
    columns: list[SourceColumn] = Field(default_factory=list, max_length=2000)

    @model_validator(mode="after")
    def _freshness_needs_a_timestamp(self) -> "SourceTable":
        if self.freshness and (self.freshness.warn_after or self.freshness.error_after) and not self.loaded_at_field:
            raise ValueError(f"table {self.name}: freshness needs loaded_at_field, the column that holds when each row was loaded")
        return self


class SourceSpec(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str = Field(pattern=IDENTIFIER.pattern, description="The source's name, used in {{ source('name', 'table') }}")
    schema_name: str | None = Field(default=None, alias="schema", pattern=_RELATION, description="The schema that holds the tables; the source name when empty")
    description: str | None = Field(default=None, max_length=2000)
    tables: list[SourceTable] = Field(min_length=1, max_length=500)
    file: str | None = Field(default=None, max_length=200, description="The YAML file to put the source in; default models/sources/<name>.yml, or the file that already declares this source")

    @model_validator(mode="after")
    def _unique_tables(self) -> "SourceSpec":
        names = [t.name.lower() for t in self.tables]
        if len(set(names)) != len(names):
            raise ValueError("a table is listed twice")
        return self


def _yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    y.width = 4096  # a description stays on one line instead of being folded at 80 characters
    return y


def _period(p: Period) -> CommentedMap:
    m = CommentedMap([("count", p.count), ("period", p.period)])
    m.fa.set_flow_style()
    return m


def _table(t: SourceTable) -> CommentedMap:
    m = CommentedMap([("name", t.name)])
    if t.identifier and t.identifier != t.name:
        m["identifier"] = t.identifier
    if t.description:
        m["description"] = t.description
    if t.loaded_at_field:
        m["loaded_at_field"] = t.loaded_at_field
    if t.freshness and (t.freshness.warn_after or t.freshness.error_after):
        f = CommentedMap()
        if t.freshness.warn_after:
            f["warn_after"] = _period(t.freshness.warn_after)
        if t.freshness.error_after:
            f["error_after"] = _period(t.freshness.error_after)
        m["freshness"] = f
    if t.columns:
        cols = CommentedSeq()
        for c in t.columns:
            col = CommentedMap([("name", c.name)])
            if c.description:
                col["description"] = c.description
            cols.append(col)
        m["columns"] = cols
    return m


def render(spec: SourceSpec, existing: str | None, path: str) -> tuple[str, list[str]]:
    """The file's new text and the names of the tables it added. `existing` is the current text of `path` (None for a new file). A source of this name in the
    file gets the new tables appended; a table that is already declared, or a different schema for the same source, is refused (422) rather than overwritten."""
    y = _yaml()
    if existing is None or not existing.strip():
        doc: Any = CommentedMap([("version", 2), ("sources", CommentedSeq())])
    else:
        try:
            doc = y.load(existing)
        except YAMLError as e:
            mark = getattr(e, "problem_mark", None)
            where = f" near line {mark.line + 1}" if mark else ""
            raise FileProblem(422, f"{path} is not valid YAML{where}, so a source cannot be added to it. Fix it in the YAML tab first.") from None
        if not isinstance(doc, CommentedMap):
            raise FileProblem(422, f"{path} is not a dbt properties file (it does not start with a mapping such as 'version: 2').")
        if "sources" not in doc or doc["sources"] is None:
            doc["sources"] = CommentedSeq()
        if not isinstance(doc["sources"], CommentedSeq):
            raise FileProblem(422, f"'sources' in {path} is not a list.")
    sources: CommentedSeq = doc["sources"]
    schema = spec.schema_name or spec.name
    found = next((s for s in sources if isinstance(s, CommentedMap) and str(s.get("name")) == spec.name), None)
    added = [t.name for t in spec.tables]
    if found is None:
        entry = CommentedMap([("name", spec.name), ("schema", schema)])
        if spec.description:
            entry["description"] = spec.description
        entry["tables"] = CommentedSeq(_table(t) for t in spec.tables)
        sources.append(entry)
    else:
        if str(found.get("schema") or found.get("name")) != schema:
            raise FileProblem(422, f"Source '{spec.name}' in {path} reads schema '{found.get('schema') or found.get('name')}'. Tables of schema '{schema}' need a source with another name.")
        tables = found.get("tables")
        if tables is None:
            found["tables"] = tables = CommentedSeq()
        taken = {str(t.get("name")).lower() for t in tables if isinstance(t, CommentedMap)}
        for t in spec.tables:
            if t.name.lower() in taken:
                raise FileProblem(422, f"Source '{spec.name}' already declares the table '{t.name}'. Edit it in the YAML tab.")
            tables.append(_table(t))
    out = io.StringIO()
    y.dump(doc, out)
    return out.getvalue(), added
