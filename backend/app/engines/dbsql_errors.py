# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""DuckDB's error text in the shape Databricks gives: `[ERROR_CLASS] message. SQLSTATE: xxxxx`.

A person who knows Databricks looks for the error class (`TABLE_OR_VIEW_NOT_FOUND`, `UNRESOLVED_COLUMN.WITH_SUGGESTION`, `PARSE_SYNTAX_ERROR`, `DIVIDE_BY_ZERO`, ...) and its fix
(`try_cast`, `try_divide`, qualify the table name). `shape` rewrites the errors DuckDB raises most often; any other message is returned as DuckDB wrote it. Messages keep the
words "does not exist" and "already exists" of DuckDB, which callers match on. Error classes and SQLSTATE values: https://docs.databricks.com/gcp/en/error-messages/error-classes.
"""
import re

_DUCK_TYPES = {"INT8": "TINYINT", "INT16": "SMALLINT", "INT32": "INT", "INT64": "BIGINT", "INT128": "HUGEINT", "VARCHAR": "STRING", "DOUBLE": "DOUBLE", "FLOAT": "FLOAT",
               "DATE": "DATE", "TIMESTAMP": "TIMESTAMP_NTZ", "TIMESTAMP WITH TIME ZONE": "TIMESTAMP", "BOOLEAN": "BOOLEAN", "BLOB": "BINARY"}
_CONTEXT = re.compile(r"\n\nLINE (\d+): (.*)\n( *)\^", re.S)


def _type(name: str) -> str:
    return _DUCK_TYPES.get(name.upper(), name.upper())


def _quoted(name: str) -> str:
    """`catalog`.`schema`.`table` from a name DuckDB printed (quotes optional)."""
    parts = re.findall(r'"([^"]+)"|([^.]+)', name.strip())
    return ".".join(f"`{a or b}`" for a, b in parts)


def _position(message: str) -> tuple[str, str]:
    """(text before DuckDB's LINE excerpt, the Databricks style excerpt with a position)."""
    m = _CONTEXT.search(message)
    if not m:
        return message, ""
    line, text, pad = m.group(1), m.group(2), m.group(3)
    column = len(pad) - len(f"LINE {line}: ")
    return message[:m.start()], f" (line {line}, pos {max(column, 0)})\n\n== SQL ==\n{text}\n{'-' * max(column, 0)}^^^"


def _candidates(message: str) -> list[str]:
    found = re.search(r"Candidate bindings:[ :]*(.*?)(?:\n\n|\nLINE|\Z)", message, re.S)
    return [c.group(1) for c in re.finditer(r'"([^"]+)"', found.group(1))] if found else []


def shape(message: str) -> str:
    """`message` as Databricks would say it, or unchanged when DuckDB's error has no Databricks counterpart this module knows."""
    if m := re.match(r"Invalid Input Error: (\[[A-Z_.]+\].*)", message, re.S):
        return m.group(1).strip()  # raised by the engine's own error(): already in the Databricks shape
    head, excerpt = _position(message)
    head = head.strip()
    if m := re.match(r'Parser Error: syntax error at or near "(.*)"$', head, re.S):
        return f"[PARSE_SYNTAX_ERROR] Syntax error at or near '{m.group(1)}'. SQLSTATE: 42601{excerpt}"
    if head.startswith("Parser Error: syntax error at end of input"):
        return f"[PARSE_SYNTAX_ERROR] Syntax error at end of input. SQLSTATE: 42601{excerpt}"
    if m := re.match(r"Parser Error: (.*)", head, re.S):
        return f"[PARSE_SYNTAX_ERROR] {m.group(1).strip()}. SQLSTATE: 42601{excerpt}"
    if m := re.match(r'Catalog Error: Table with name "?([^"\n]+?)"? does not exist because schema "([^"]+)" does not exist\.?', head):
        return f"[SCHEMA_NOT_FOUND] The schema `{m.group(2)}` cannot be found. Verify the spelling and correctness of the schema and catalog. SQLSTATE: 42704{excerpt}"
    if m := re.match(r'Catalog Error: (?:Table|View) with name "?([^"\n]+?)"? does not exist!?', head):
        return (f"[TABLE_OR_VIEW_NOT_FOUND] The table or view {_quoted(m.group(1))} cannot be found. Verify the spelling and correctness of the schema and catalog. "
                "If you did not qualify the name with a schema, verify the current_schema() output, or qualify the name with the correct schema and catalog. "
                f"To tolerate the error on drop use DROP VIEW IF EXISTS or DROP TABLE IF EXISTS. SQLSTATE: 42P01{excerpt}")
    if m := re.match(r'Catalog Error: Schema with name "?([^"\n]+?)"? does not exist!?', head):
        return f"[SCHEMA_NOT_FOUND] The schema `{m.group(1)}` cannot be found. Verify the spelling and correctness of the schema and catalog. SQLSTATE: 42704{excerpt}"
    if m := re.match(r'Binder Error: Catalog "([^"]+)" does not exist!?', head):
        return f"[CATALOG_NOT_FOUND] Catalog `{m.group(1)}` was not found. Please verify the catalog name and then retry the query or command again. SQLSTATE: 42P08{excerpt}"
    if m := re.match(r"Catalog Error: (?:Scalar |Aggregate |Table |Macro )?Function with name (\S+) does not exist!(?:\s*Did you mean \"([^\"]+)\"\?)?", head):
        hint = f" Did you mean `{m.group(2)}`?" if m.group(2) else ""
        return (f"[UNRESOLVED_ROUTINE] Cannot resolve routine `{m.group(1)}` on search path [`system`.`builtin`, `system`.`session`, `warehouse`.`main`]. "
                f"The function may not exist on this engine.{hint} SQLSTATE: 42883{excerpt}")
    if m := re.match(r'Binder Error: Referenced column "([^"]+)" (?:was not found because the FROM clause is missing|not found in FROM clause!)', head):
        names = _candidates(head)
        quote_hint = " A word in double quotes is a column name; write string values in single quotes." if " " in m.group(1) or not names else ""
        if names:
            return (f"[UNRESOLVED_COLUMN.WITH_SUGGESTION] A column, variable, or function parameter with name `{m.group(1)}` cannot be resolved. "
                    f"Did you mean one of the following? [{', '.join('`' + n + '`' for n in names)}].{quote_hint} SQLSTATE: 42703{excerpt}")
        return f"[UNRESOLVED_COLUMN.WITHOUT_SUGGESTION] A column, variable, or function parameter with name `{m.group(1)}` cannot be resolved.{quote_hint} SQLSTATE: 42703{excerpt}"
    if m := re.match(r'Binder Error: Table "([^"]+)" does not have a column named "([^"]+)"', head):
        names = _candidates(head)
        suggestion = f" Did you mean one of the following? [{', '.join('`' + m.group(1) + '`.`' + n + '`' for n in names)}]." if names else ""
        return f"[UNRESOLVED_COLUMN.WITH_SUGGESTION] A column, variable, or function parameter with name `{m.group(1)}`.`{m.group(2)}` cannot be resolved.{suggestion} SQLSTATE: 42703{excerpt}"
    if m := re.match(r'Binder Error: Ambiguous reference to column name "([^"]+)" \(use: (.*)\)', head):
        options = ", ".join(_quoted(o) for o in re.findall(r'"([^"]+)"', m.group(2)))
        return f"[AMBIGUOUS_REFERENCE] Reference `{m.group(1)}` is ambiguous, could be: [{options}]. SQLSTATE: 42704{excerpt}"
    if m := re.match(r'Binder Error: column "([^"]+)" must appear in the GROUP BY clause or must be part of an aggregate function', head):
        return (f"[MISSING_AGGREGATION] The non-aggregating expression \"{m.group(1)}\" is based on columns which are not participating in the GROUP BY clause. Add the columns or the "
                f"expression to the GROUP BY, aggregate the expression, or use `any_value({m.group(1)})` if you do not care which of the values within a group is returned. SQLSTATE: 42803{excerpt}")
    if m := re.match(r"Binder Error: (?:No function matches the given name and argument types|Could not choose a best candidate function for the function call) ['\"](.*?)['\"]", head, re.S):
        return f"[DATATYPE_MISMATCH.UNEXPECTED_INPUT_TYPE] Cannot resolve \"{m.group(1)}\" due to data type mismatch: the argument types do not match any signature. Add an explicit CAST. SQLSTATE: 42K09{excerpt}"
    if m := re.match(r"Binder Error: ORDER term out of range - should be between 1 and (\d+)", head):
        return f"[ORDER_BY_POS_OUT_OF_RANGE] ORDER BY position is not in select list (valid range is [1, {m.group(1)}]). SQLSTATE: 42805{excerpt}"
    if head.startswith("Binder Error: Set operations can only apply to expressions with the same number of result columns"):
        return f"[NUM_COLUMNS_MISMATCH] Set operations can only be performed on inputs with the same number of columns. SQLSTATE: 42826{excerpt}"
    if m := re.match(r"Binder Error: table (\S+) has (\d+) columns but (\d+) values were supplied", head):
        kind = "TOO_MANY_DATA_COLUMNS" if int(m.group(3)) > int(m.group(2)) else "NOT_ENOUGH_DATA_COLUMNS"
        return (f"[INSERT_COLUMN_ARITY_MISMATCH.{kind}] Cannot write to `{m.group(1)}`, the number of data columns {m.group(3)} does not match the number of target columns {m.group(2)}. "
                f"SQLSTATE: 21S01{excerpt}")
    if m := re.match(r'Catalog Error: Table with name "?([^"\n]+?)"? already exists!?', head):
        return (f"[TABLE_OR_VIEW_ALREADY_EXISTS] Cannot create table or view {_quoted(m.group(1))} because it already exists. Choose a different name, drop or replace the existing "
                f"object, or add the IF NOT EXISTS clause to tolerate pre-existing objects. SQLSTATE: 42P07{excerpt}")
    if m := re.match(r'Catalog Error: Schema with name "?([^"\n]+?)"? already exists!?', head):
        return (f"[SCHEMA_ALREADY_EXISTS] Cannot create schema `{m.group(1)}` because it already exists. Choose a different name, drop the existing schema, or add the "
                f"IF NOT EXISTS clause to tolerate pre-existing schema. SQLSTATE: 42P06{excerpt}")
    if m := re.match(r'Catalog Error: Column with name "?([^"\n]+?)"? already exists!?', head):
        return f"[COLUMN_ALREADY_EXISTS] The column `{m.group(1)}` already exists. Choose another name or rename the existing column. SQLSTATE: 42711{excerpt}"
    if m := re.match(r"Conversion Error: Could not convert string '(.*?)' to (\w+)", head, re.S):
        return (f"[CAST_INVALID_INPUT] The value '{m.group(1)}' of the type \"STRING\" cannot be cast to \"{_type(m.group(2))}\" because it is malformed. Correct the value as per the "
                f"syntax, or change its target type. Use `try_cast` to tolerate malformed input and return NULL instead. SQLSTATE: 22018{excerpt}")
    if m := re.match(r"Conversion Error: (?:date|timestamp|time) field value out of range: \"(.*?)\"", head):
        return (f"[CAST_INVALID_INPUT] The value '{m.group(1)}' of the type \"STRING\" cannot be cast to \"DATE\" because it is malformed. Use `try_cast` to tolerate malformed "
                f"input and return NULL instead. SQLSTATE: 22018{excerpt}")
    if m := re.match(r"Conversion Error: Type (\w+) with value (\S+) can't be cast because the value is out of range for the destination type (\w+)", head):
        return (f"[CAST_OVERFLOW] The value {m.group(2)} of the type \"{_type(m.group(1))}\" cannot be cast to \"{_type(m.group(3))}\" due to an overflow. Use `try_cast` to tolerate "
                f"overflow and return NULL instead. SQLSTATE: 22003{excerpt}")
    if m := re.match(r"Out of Range Error: Overflow in (addition|subtraction|multiplication) of", head):
        fn = {"addition": "try_add", "subtraction": "try_subtract", "multiplication": "try_multiply"}[m.group(1)]
        return f"[ARITHMETIC_OVERFLOW] integer overflow. Use `{fn}` to tolerate overflow and return NULL instead. SQLSTATE: 22003{excerpt}"
    if m := re.match(r'IO Error: No files found that match the pattern "(.*)"', head):
        return f"[PATH_NOT_FOUND] Path does not exist: {m.group(1)}. SQLSTATE: 42K03{excerpt}"
    return message
