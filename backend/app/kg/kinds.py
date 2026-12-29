# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The vocabulary of the knowledge graph: entity kinds, relationship kinds and how a relationship carries dependence.

A relationship is stored as `source --kind--> target`. Some kinds also say that one end depends on the other (a dashboard `reads` a table, so it
breaks when the table does). `DEPENDS` records which end that is; impact analysis follows exactly those edges, in the direction data flows
(from the thing depended on to the thing that depends on it). Associative kinds (`owned_by`, `joins_with`, `similar_to` ...) never carry impact.
"""
from typing import Any

SRC = "source"  # the source end depends on the target end
TGT = "target"  # the target end depends on the source end

KINDS: dict[str, str] = {
    "table": "Table", "view": "View", "column": "Column",
    "dbt_model": "dbt model", "dbt_seed": "dbt seed", "dbt_source": "dbt source", "dbt_snapshot": "dbt snapshot", "dbt_test": "dbt test",
    "query": "Query", "notebook": "Notebook", "dashboard": "Dashboard", "dataset": "Dashboard dataset", "job": "Job", "vyx": "Vyx space", "agent": "Agent",
    "model": "ML model", "model_version": "Model version", "experiment": "Experiment", "feature_view": "Feature view", "endpoint": "Serving endpoint",
    "vector_index": "Search index", "docintel_project": "Document project", "docintel_schema": "Extraction schema", "docintel_taxonomy": "Taxonomy",
    "docintel_policy": "Decision policy", "docintel_document": "Document", "user": "User", "group": "Group", "domain": "Domain", "tag": "Tag", "term": "Glossary term",
}

# Kinds that hold or describe data; "stale" and "orphan" detection and duplicate suggestions look at these.
DATA_KINDS = ("table", "view", "dbt_model", "dbt_seed", "dbt_source", "dbt_snapshot")
# Kinds that are people or labels rather than assets: left out of rankings and orphan checks.
META_KINDS = ("user", "group", "domain", "tag", "term", "column")

EDGES: dict[str, dict[str, Any]] = {
    "derives_from": {"label": "Derives from", "depends": SRC, "help": "A table or column is built from another (dbt, views, CREATE TABLE AS in the SQL history)."},
    "reads": {"label": "Reads", "depends": SRC, "help": "A query, notebook, dataset, space, job or agent reads a table."},
    "writes": {"label": "Writes", "depends": TGT, "help": "A job or user statement writes a table."},
    "uses": {"label": "Uses", "depends": SRC, "help": "A dashboard uses a dataset; an agent uses a Vyx space or search index."},
    "trained_on": {"label": "Trained on", "depends": SRC, "help": "A model, version or experiment was trained on a table."},
    "served_by": {"label": "Served by", "depends": TGT, "help": "A model is served by an endpoint."},
    "scheduled_by": {"label": "Scheduled by", "depends": SRC, "help": "A job refreshes or runs an asset on a schedule."},
    "materializes": {"label": "Materializes", "depends": TGT, "help": "A dbt resource builds a warehouse table."},
    "tests": {"label": "Tests", "depends": SRC, "help": "A dbt test checks a table or column."},
    "version_of": {"label": "Version of", "depends": SRC, "help": "A model version belongs to a model."},
    "indexes": {"label": "Indexes", "depends": SRC, "help": "A search index is built from a table."},
    "joins_with": {"label": "Joins with", "depends": None, "help": "Tables joined together in statements of the SQL history (weight is the number of statements)."},
    "part_of": {"label": "Part of", "depends": None, "help": "A document, extraction schema, taxonomy or decision policy belongs to a Document Intelligence project."},
    "owned_by": {"label": "Owned by", "depends": None, "help": "The user who owns the asset."},
    "member_of": {"label": "Member of", "depends": None, "help": "A user belongs to a group."},
    "tagged_with": {"label": "Tagged with", "depends": None, "help": "A catalog or Discover tag."},
    "in_domain": {"label": "In domain", "depends": None, "help": "The Discover domain the asset is assigned to."},
    "certified": {"label": "Certified by", "depends": None, "help": "Certified in Discover by this user."},
    "mentions": {"label": "Mentions", "depends": None, "help": "A notebook or query names the table in its text without reading it in SQL."},
    "similar_to": {"label": "Similar to", "depends": None, "help": "Close in meaning: embedding similarity when an embedding model is configured, otherwise shared column and name words."},
    "documented_by": {"label": "Documented by", "depends": None, "help": "The asset is linked to a business glossary term."},
    "child_of": {"label": "Child of", "depends": None, "help": "A glossary term sits under a broader term."},
    "has_column": {"label": "Has column", "depends": None, "help": "A table and a column of it that takes part in lineage, tags or terms."},
}

# Preference when finding a path between two assets without a direction: structural and data-flow links first, loose associations last.
PATH_COST: dict[str, float] = {k: 1.0 for k in EDGES} | {"joins_with": 2.0, "similar_to": 3.0, "mentions": 2.5, "owned_by": 4.0, "member_of": 4.0, "tagged_with": 4.0,
                                                         "in_domain": 4.0, "certified": 4.0, "documented_by": 3.0, "child_of": 3.0}

def table_id(fqn: str) -> str:
    return f"table:{fqn}"


def column_id(fqn: str, column: str) -> str:
    return f"column:{fqn}.{column}"


def split_column_id(node_id: str) -> tuple[str, str] | None:
    """(table fqn, column) of a `column:catalog.schema.table.column` id."""
    if not node_id.startswith("column:"):
        return None
    fqn, _, col = node_id[7:].rpartition(".")
    return (fqn, col) if fqn.count(".") == 2 else None
