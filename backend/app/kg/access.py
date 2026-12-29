# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What one person may see of the graph.

The persisted graph holds everything. `view_for(principal)` projects it for the caller and caches the result per person and graph generation:

* Needs `catalog.read`; without it the view is empty.
* Notebooks, saved queries, dashboards, jobs, Vyx spaces, agents, registered models, experiments, feature views, serving endpoints, AI Search indexes and Document
  Intelligence objects follow their access lists and governance rules (decided by `auth/rbac.py`, creators included) at the weakest level (view or read), as in their
  own lists. Dashboard datasets and model versions follow their parent. A node's stated owner is text, never a right: the resolver decides who created it.
* A table a data policy restricts for the caller keeps its place in the graph but loses the column names its masks cover: the columns are removed from
  the table, their column nodes and edges are dropped, and the column names a reader mentions are filtered.
* An edge is visible only when both ends are, so a hidden dashboard never shows up as "used by" on a table.
* The people domain (user and group nodes, memberships and owner links) is a copy of the directory: only identity.read, identity.manage and admin.manage holders see it.

`Gate` holds the same rules for one person and answers them on live data; the lineage page and Discover use it, so every surface hides the same assets
and the same masked column names.
"""
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from app.auth import data_access, permissions, rbac, workspace_visibility
from app.governance.context import identity_of
from app.governance.rewrite import Index
from app.kg.kinds import EDGES, SRC
from app.stores import kg as store
from app.stores import ml, workspace
from app.stores import policies as policy_store

TTL_SECONDS = 15
_lock = threading.Lock()
_views: dict[str, tuple[float, tuple[Any, ...], "View"]] = {}  # person -> (when, (graph generation, grants, roles, item visibility, access lists, workspace tree), view)


@dataclass
class View:
    nodes: dict[str, dict[str, Any]]
    edges: list[dict[str, Any]]
    generation: int
    hidden_columns: dict[str, set[str]] = field(default_factory=dict)  # table fqn -> column names hidden from this person
    restricted: set[str] = field(default_factory=set)  # table node ids a row filter or mask applies to
    _cache: dict[str, Any] = field(default_factory=dict)


class Gate:
    """One person's visibility rules, usable on live data: what `_project` applies to the persisted graph, shared with lineage and Discover so no
    surface shows an asset or a masked column name another one hides. Build one per request."""

    def __init__(self, principal: dict[str, Any]) -> None:
        pid = principal.get("id")
        self.principal = principal
        self.readable = bool(pid) and rbac.has_permission(pid, "catalog.read")
        self.admin = self.readable and rbac.has_permission(pid, "admin.manage")
        self.masked: dict[str, set[str]] = {}  # lower-cased table fqn -> lower-cased names of the columns a mask hides from this person
        self.restricted: set[str] = set()  # lower-cased fqns a row filter or mask applies to
        self._memo: dict[tuple[str, str], bool] = {}
        if self.readable:
            index = Index(identity_of(principal), policy_store.snapshot())
            self.restricted = index.restricted()
            self.masked = {fqn: names for fqn in self.restricted if (names := set(index.masks_for(fqn)))}

    def sees(self, acl: dict[str, str]) -> bool:
        """Whether the person may see an object with this access list ({"kind", "id"}) at the weakest level (view or read). The creator is decided by the resolver, never by the
        owner a node or asset states: that text can be edited by people who do not own the object."""
        if not self.readable:
            return False
        key = (acl["kind"], acl["id"])
        if key not in self._memo:
            self._memo[key] = self.admin or rbac.can_object(self.principal["id"], acl["kind"], acl["id"], permissions.LEVELS[acl["kind"]][0])
        return self._memo[key]

    def sees_asset(self, asset_id: str) -> bool:
        """`sees` for an asset id of the form `<kind>:<id>` (`dashboard:<id>`, `vyx:<id>`, `table:<fqn>`, `column:<fqn>.<name>`, `notebook:<id>`). A table, a view
        and a column follow the table's grants; kinds without an access list are open to everyone who reads the catalog."""
        kind, _, ident = asset_id.partition(":")
        if kind in ("table", "view"):
            return self.sees_table(ident)
        if kind == "column":
            return self.sees_table(ident.rpartition(".")[0])
        acl = acl_for(kind, ident)
        return self.readable and (acl is None or self.sees(acl))

    def sees_table(self, fqn: str | None) -> bool:
        """Whether the person may browse to the table or view `fqn`: BROWSE or more, decided by the resolver in `auth/rbac.py` from the grants, the owners and the
        workspace's table access mode. Something that is not a `catalog.schema.table` name is not limited."""
        if not self.readable:
            return False
        if self.admin or not fqn or fqn.count(".") != 2:
            return True
        key = ("table", fqn.lower())
        if key not in self._memo:
            self._memo[key] = rbac.can_object(self.principal["id"], "table", fqn, "CAN_VIEW")
        return self._memo[key]

    def hidden_columns(self, fqn: str) -> set[str]:
        return self.masked.get(fqn.lower(), set())


# Asset or graph node kind (the prefix of `<kind>:<id>`) -> access list kind, for assets read from live data (lineage, Discover) and for graph nodes whose stored properties
# carry no access list (a graph stored before the kind had one): the id decides, never the stored properties alone, so a stale stored graph cannot show a private item.
ASSET_ACL = {"notebook": "notebook", "query": "query", "dashboard": "dashboard", "dataset": "dashboard", "job": "job", "vyx": "vyx-space", "agent": "agent", "model": "registered-model",
             "model_version": "registered-model", "experiment": "experiment", "feature_view": "feature-view", "endpoint": "serving-endpoint", "vector_index": "vector-index",
             "docintel_project": "docintel-project", "docintel_schema": "docintel-schema", "docintel_taxonomy": "docintel-taxonomy", "docintel_policy": "docintel-policy"}


def acl_for(kind: str, ident: str) -> dict[str, str] | None:
    """The access list of the object an asset id `<kind>:<ident>` names, or None for a kind that has none (tables and columns follow their grants)."""
    acl_kind = ASSET_ACL.get(kind)
    if acl_kind is None:
        return None
    if kind == "dataset":  # dataset ids are `<dashboard>/<dataset>`
        ident = ident.split("/")[0]
    elif kind == "model_version":  # `<model>/<version>`
        ident = ident.rsplit("/", 1)[0]
    return {"kind": acl_kind, "id": ident}


def _acl_of(n: dict[str, Any]) -> dict[str, str] | None:
    """The access list a node answers to: the stored one, else the one its kind and id name."""
    return n["props"].get("acl") or acl_for(n["kind"], n["id"].partition(":")[2])


def _project(principal: dict[str, Any], nodes: list[dict[str, Any]], edges: list[dict[str, Any]], generation: int) -> View:
    with rbac.bulk():  # one resolver pass for every notebook, query and dashboard node
        return _project_nodes(principal, nodes, edges, generation)


def _project_nodes(principal: dict[str, Any], nodes: list[dict[str, Any]], edges: list[dict[str, Any]], generation: int) -> View:
    gate = Gate(principal)
    if not gate.readable:
        return View({}, [], generation)
    people = rbac.has_any(principal["id"], "identity.read", "identity.manage", "admin.manage")  # the people domain mirrors the directory
    hidden_columns: dict[str, set[str]] = {}
    restricted: set[str] = set()
    visible: dict[str, dict[str, Any]] = {}
    gone: set[str] = set()  # tables and views the person may not browse to, and their columns
    for n in nodes:
        if n["kind"] in ("user", "group") and not people:
            continue
        acl = _acl_of(n)
        if acl and not gate.sees(acl):
            continue
        if n["kind"] in ("table", "view") and not gate.sees_table(n["fqn"]):
            gone.add(n["id"])
            continue
        if n["kind"] in ("table", "view") and n["fqn"].lower() in gate.restricted:
            masked = gate.hidden_columns(n["fqn"])
            restricted.add(n["id"])
            if masked:
                hidden_columns[n["fqn"]] = masked
                cols = [c for c in n["props"].get("columns", []) if c["name"].lower() not in masked]
                n = {**n, "props": {**n["props"], "columns": cols, "column_count": len(cols), "restricted": True}}
            else:
                n = {**n, "props": {**n["props"], "restricted": True}}
        visible[n["id"]] = n
    gone |= {i for i, n in visible.items() if n["kind"] == "column" and n["props"].get("table") in gone}
    for fqn, cols in hidden_columns.items():
        for cid in [i for i, n in visible.items() if n["kind"] == "column" and n["props"].get("table") == f"table:{fqn}" and n["name"].lower() in cols]:
            del visible[cid]
    for e in edges:  # a dbt resource or test that stands for a hidden table or column goes with it
        if e["kind"] in ("materializes", "tests") and e["target"] in gone and visible.get(e["source"], {}).get("kind", "").startswith("dbt_"):
            del visible[e["source"]]
    for i in gone:
        visible.pop(i, None)
    out = []
    for e in edges:
        if e["source"] not in visible or e["target"] not in visible:
            continue
        cols = e["props"].get("columns")
        if cols and e["kind"] == "reads" and hidden_columns.get(visible[e["target"]]["fqn"] or ""):
            hide = {c.lower() for c in hidden_columns[visible[e["target"]]["fqn"]]}
            e = {**e, "props": {**e["props"], "columns": [c for c in cols if c.lower() not in hide]}}
        out.append(e)
    tagged: dict[str, int] = {}
    for e in out:
        if e["kind"] == "tagged_with":
            tagged[e["target"]] = tagged.get(e["target"], 0) + 1
    for i in [i for i, n in visible.items() if n["kind"] == "tag"]:  # a tag only hidden assets carry is not listed, and counts cover what the person sees
        if i in tagged:
            visible[i] = {**visible[i], "props": {**visible[i]["props"], "count": tagged[i]}}
        else:
            del visible[i]
    return View(visible, out, generation, hidden_columns, restricted)


def view_for(principal: dict[str, Any]) -> View:
    gen = store.generation()
    # a grant, a role change, a creator record, a move between folders, a change of table access mode or of item visibility shows at once, not when the cached view expires
    token = (gen, data_access.snapshot().gen, workspace_visibility.mode(), ml.ACL_GEN, rbac.snapshot().gen, workspace.signature())
    key = principal["id"]
    now = time.monotonic()
    with _lock:
        hit = _views.get(key)
        if hit and hit[1] == token and now - hit[0] < TTL_SECONDS:
            return hit[2]
    view = _project(principal, store.all_nodes(), store.all_edges(), gen)
    with _lock:
        _views[key] = (now, token, view)
        if len(_views) > 64:
            for k in sorted(_views, key=lambda k: _views[k][0])[:16]:
                del _views[k]
    return view


def flow(edge: dict[str, Any]) -> tuple[str, str]:
    """(from, to) in the direction dependence flows: from what is depended on to what depends on it. Associations keep their stored order."""
    return (edge["target"], edge["source"]) if EDGES[edge["kind"]]["depends"] == SRC else (edge["source"], edge["target"])
