# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Dashboards store (SQLite, backend/data/dashboards.sqlite).

A dashboard has an editable `draft` definition and an immutable `published` snapshot. Two definition shapes are stored:
version 2 `{version: 2, datasets, pages: [{id, name, widgets}], global_filters, settings: {canvas_width, theme?}}` (see
frontend/src/components/dashboards/types.ts) and the legacy `{datasets, widgets}`, which the frontend upgrades on load.
Errors are plain builtins: LookupError (404), ValueError (400).
"""
import json
import math
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from app.engines.base import quote_string
from app.paths import data_file
from app.stores import settings as settings_store
from app.stores.workspace import PLACEHOLDER_OWNERS, SYSTEM_OWNER

DB_PATH = data_file("dashboards.sqlite")
MAX_DEFINITION_BYTES = 5_000_000
MAX_NAME = 200
WIDGET_TYPES = ("visualization", "text", "filter", "image")
PARAM_TYPES = ("string", "number", "date", "datetime", "boolean")
GRID_COLUMNS = 6
MAX_PAGES = 15  # Databricks dashboard limits: pages per dashboard, datasets per dashboard, widgets per page (docs.databricks.com/gcp/en/dashboards/limits)
MAX_DATASETS = 100
MAX_WIDGETS_PER_PAGE = 100
CHART_TYPES = ("bar", "line", "area", "combo", "scatter", "pie", "heatmap", "histogram", "funnel", "box", "treemap", "sankey",
               "cohort", "sunburst", "wordcloud", "map", "counter", "table", "pivot")
THEME_IDS = ("default", "light", "dark", "vibrant", "pastel", "mono", "colorblind", "custom")
MAX_THEME_COLORS = 12
_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")
CREDENTIALS = ("publisher", "viewer")
IN_TRASH = "Dashboard is in the Trash. Restore it from the workspace Trash first"
POPULAR_LIMIT = 10
SORTS = ("relevance", "name", "created_at", "updated_at", "owner")

_SCHEMA = """
create table if not exists dashboards (
    id text primary key,
    name text not null,
    owner text not null,
    draft text not null,
    published text,
    published_at integer,
    starred integer not null default 0,
    open_count integer not null default 0,
    opened_at integer,
    created_at integer not null,
    updated_at integer not null
);

-- What each person keeps about a dashboard: their favorite flag and when they last opened it (Recents). open_count stays one workspace-wide total (Popular).
create table if not exists dashboard_user (
    username text not null,
    dashboard_id text not null,
    starred integer not null default 0,
    opened_at integer,
    primary key (username, dashboard_id)
);
"""

# Columns added after the first release: (column, ddl).
_MIGRATIONS = (
    ("credentials", "text not null default 'publisher'"),
    ("notify", "integer not null default 0"),
    ("refreshed_at", "integer"),
    ("refresh_summary", "text"),
    ("publisher_id", "text"),
    ("draft_rev", "integer not null default 0"),
    ("trashed_at", "integer"),  # set while the dashboard is in the workspace Trash (milliseconds)
    ("trashed_by", "text"),
    ("trash_paused", "text"),  # JSON list of the schedule job ids the trash paused, so a restore resumes exactly those
)

_init_lock = threading.Lock()
_initialized = False


def _now() -> int:
    return int(time.time() * 1000)


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    global _initialized
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if not _initialized:
            with _init_lock:
                if not _initialized:
                    fresh = conn.execute("select 1 from sqlite_master where type = 'table' and name = 'dashboard_user'").fetchone() is None
                    conn.execute("pragma journal_mode=wal")  # readers do not wait for a commit (see stores/workspace.py)
                    conn.executescript(_SCHEMA)
                    have = {r[1] for r in conn.execute("pragma table_info(dashboards)")}
                    for column, ddl in _MIGRATIONS:
                        if column not in have:
                            conn.execute(f"alter table dashboards add column {column} {ddl}")
                    if fresh:
                        _migrate_stars(conn)
                    conn.commit()
                    _initialized = True
        yield conn
        conn.commit()
    finally:
        conn.close()


def _row(conn: sqlite3.Connection, dash_id: str, *, trashed: bool = False) -> sqlite3.Row:
    """The dashboard row. A dashboard in the Trash answers LookupError (404) unless `trashed` says a trashed one is wanted too."""
    row = conn.execute("select * from dashboards where id = ?", (dash_id,)).fetchone()
    if row is None:
        raise LookupError("dashboard not found")
    if row["trashed_at"] is not None and not trashed:
        raise LookupError(IN_TRASH)
    return row


def _migrate_stars(conn: sqlite3.Connection) -> None:
    """Stars used to be one flag on the dashboard, shared by everyone. The creator keeps the star (a star on a dashboard no person created is dropped); the flag is then cleared."""
    marks = ",".join("?" * len(PLACEHOLDER_OWNERS))
    conn.execute(f"insert or ignore into dashboard_user (username, dashboard_id, starred) select owner, id, 1 from dashboards where starred = 1 and owner not in ({marks})",
                 tuple(PLACEHOLDER_OWNERS))
    conn.execute("update dashboards set starred = 0 where starred = 1")


def _states(conn: sqlite3.Connection, user: str | None) -> dict[str, tuple[bool, int | None]]:
    """What `user` starred and when they last opened each dashboard: dashboard id -> (starred, opened_at). Empty without a user."""
    if user is None:
        return {}
    return {r["dashboard_id"]: (bool(r["starred"]), r["opened_at"])
            for r in conn.execute("select dashboard_id, starred, opened_at from dashboard_user where username = ?", (user,))}


def _summary(row: sqlite3.Row, state: tuple[bool, int | None] = (False, None)) -> dict[str, Any]:
    """`state` is the asking person's (starred, opened_at); favorites and Recents are per person."""
    return {
        "id": row["id"], "name": row["name"], "owner": row["owner"], "starred": state[0],
        "published": row["published"] is not None, "published_at": row["published_at"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "opened_at": state[1], "open_count": row["open_count"], "credentials": row["credentials"],
        "trashed_at": row["trashed_at"], "trashed_by": row["trashed_by"],
    }


def _clean_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise ValueError("name is required")
    if len(name) > MAX_NAME:
        raise ValueError(f"name must be at most {MAX_NAME} characters")
    return name


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _validate_datasets(datasets: Any, v2: bool) -> None:
    if not isinstance(datasets, list):
        raise ValueError("definition needs a datasets list")
    if len(datasets) > MAX_DATASETS:
        raise ValueError(f"a dashboard can have at most {MAX_DATASETS} datasets")
    ids: set[str] = set()
    for ds in datasets:
        if not isinstance(ds, dict) or not isinstance(ds.get("id"), str) or not isinstance(ds.get("name"), str) or not isinstance(ds.get("sql"), str):
            raise ValueError("each dataset needs string id, name and sql")
        if ds["id"] in ids:
            raise ValueError("duplicate dataset id")
        ids.add(ds["id"])
        if not v2:
            continue
        for key in ("catalog", "schema"):
            if key in ds and not isinstance(ds[key], str):
                raise ValueError(f"dataset {key} must be a string")
        params = ds.get("params", [])
        if not isinstance(params, list):
            raise ValueError("dataset params must be a list")
        names: set[str] = set()
        for p in params:
            if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not _IDENT.fullmatch(p["name"]):
                raise ValueError("each dataset parameter needs an identifier name")
            if p["name"] in names:
                raise ValueError(f"duplicate parameter {p['name']} in dataset {ds['name']}")
            names.add(p["name"])
            if p.get("type", "string") not in PARAM_TYPES:
                raise ValueError("parameter type must be one of " + ", ".join(PARAM_TYPES))
            if not isinstance(p.get("default", ""), str):
                raise ValueError("parameter default must be a string")
            if not isinstance(p.get("multiple", False), bool):
                raise ValueError("parameter multiple must be true or false")


def _validate_widget(w: Any, seen: set[str], v2: bool) -> None:
    if not isinstance(w, dict) or not isinstance(w.get("id"), str) or w.get("type") not in WIDGET_TYPES:
        raise ValueError("each widget needs an id and a type of " + ", ".join(WIDGET_TYPES))
    if w["id"] in seen:
        raise ValueError("duplicate widget id")
    seen.add(w["id"])
    if not all(_is_int(w.get(k)) and w[k] >= 0 for k in ("x", "y", "w", "h")):
        raise ValueError("widget needs integer x, y, w, h")
    if v2 and w["x"] + w["w"] > GRID_COLUMNS:
        raise ValueError(f"widget extends past the {GRID_COLUMNS} column grid (x + w must be at most {GRID_COLUMNS})")
    viz = w.get("viz")
    if v2 and w["type"] == "visualization" and isinstance(viz, dict) and "chart" in viz and viz["chart"] not in CHART_TYPES:
        raise ValueError("chart must be one of " + ", ".join(CHART_TYPES))


def _validate_theme(theme: Any) -> None:
    """settings.theme is optional: {id, colors?} (colors only for "custom"), or the plain string "default" older drafts hold."""
    if theme is None or theme == "default":
        return
    if not isinstance(theme, dict) or theme.get("id") not in THEME_IDS:
        raise ValueError("theme id must be one of " + ", ".join(THEME_IDS))
    colors = theme.get("colors")
    if theme["id"] == "custom":
        if not isinstance(colors, list) or not 1 <= len(colors) <= MAX_THEME_COLORS \
                or not all(isinstance(c, str) and _HEX_COLOR.fullmatch(c) for c in colors):
            raise ValueError(f"a custom theme needs 1 to {MAX_THEME_COLORS} colors like #1a2b3c")
    elif colors is not None:
        raise ValueError("only a custom theme has colors")


def validate_definition(d: Any) -> dict[str, Any]:
    if not isinstance(d, dict):
        raise ValueError("definition must be an object")
    seen: set[str] = set()
    if d.get("version") == 2 or "pages" in d:
        if d.get("version") != 2:
            raise ValueError("a definition with pages must have version 2")
        _validate_datasets(d.get("datasets"), True)
        if not isinstance(d.get("pages"), list):
            raise ValueError("definition needs a pages list")
        if len(d["pages"]) > MAX_PAGES:
            raise ValueError(f"a dashboard can have at most {MAX_PAGES} pages")
        page_ids: set[str] = set()
        for page in d["pages"]:
            if not isinstance(page, dict) or not isinstance(page.get("id"), str) or not isinstance(page.get("name"), str) or not isinstance(page.get("widgets"), list):
                raise ValueError("each page needs a string id, a string name and a widgets list")
            if len(page["widgets"]) > MAX_WIDGETS_PER_PAGE:
                raise ValueError(f"a page can have at most {MAX_WIDGETS_PER_PAGE} widgets")
            if len(page["name"]) > MAX_NAME:
                raise ValueError(f"a page name must be at most {MAX_NAME} characters")
            if page["id"] in page_ids:
                raise ValueError("duplicate page id")
            page_ids.add(page["id"])
            for w in page["widgets"]:
                _validate_widget(w, seen, True)
        if not isinstance(d.get("global_filters"), list):
            raise ValueError("definition needs a global_filters list")
        for w in d["global_filters"]:
            _validate_widget(w, seen, True)
            if w["type"] != "filter":
                raise ValueError("global_filters may only hold filter widgets")
        if not isinstance(d.get("settings"), dict):
            raise ValueError("definition needs a settings object")
        _validate_theme(d["settings"].get("theme"))
    else:
        if not isinstance(d.get("widgets"), list):
            raise ValueError("definition needs datasets and widgets lists")
        _validate_datasets(d.get("datasets"), False)
        for w in d["widgets"]:
            _validate_widget(w, seen, False)
    if len(json.dumps(d)) > MAX_DEFINITION_BYTES:
        raise ValueError("definition too large")
    return d


def empty_definition() -> dict[str, Any]:
    return {"version": 2, "datasets": [], "pages": [{"id": "page-1", "name": "Page 1", "widgets": []}],
            "global_filters": [], "settings": {"canvas_width": "fluid"}}


def _search_text(raw: str | None) -> list[str]:
    """What a dashboard can be found by besides its own name (Databricks: page names, widget titles and descriptions, dataset names), lower case."""
    if raw is None:
        return []
    d = json.loads(raw)
    widgets = [*d.get("widgets", []), *d.get("global_filters", []), *(w for page in d.get("pages", []) for w in page.get("widgets", []))]
    found = [*(ds.get("name") for ds in d.get("datasets", [])), *(page.get("name") for page in d.get("pages", []))]
    for w in widgets:
        found += [w.get("title"), w.get("description")]
    return [s.lower() for s in found if isinstance(s, str)]


def list_dashboards(*, q: str = "", favorites: bool = False, published: bool = False, modified_since: int | None = None,
                    owner: str = "", popular: bool = False, sort: str = "updated_at", order: str = "desc",
                    keep: Callable[[str], bool] | None = None, user: str | None = None) -> list[dict[str, Any]]:
    """Plain summaries. `popular` keeps the POPULAR_LIMIT most opened dashboards that were opened at least once.
    `relevance` sorts by open count then recency (order=asc reverses it). `keep` says which ids the caller may see: it is applied
    before the popular cut, so hidden dashboards never take one of the places. With `user`, starred and opened_at are that person's (the `favorites` filter needs one)."""
    direction = "asc" if order == "asc" else "desc"
    cols = {"name": f"lower(name) {direction}", "created_at": f"created_at {direction}", "updated_at": f"updated_at {direction}",
            "owner": f"lower(owner) {direction}, updated_at desc",
            "relevance": f"open_count {direction}, updated_at {direction}"}
    if sort not in cols:
        raise ValueError(f"unknown sort: {sort}")
    where, args = ["trashed_at is null"], []  # what is in the Trash is listed by `list_trashed`
    needle = q.strip().lower()
    if owner.strip():
        where.append("owner = ?")
        args.append(owner.strip())
    if favorites:
        if user is None:
            raise ValueError("favorites need a person")
        where.append("id in (select dashboard_id from dashboard_user where username = ? and starred = 1)")
        args.append(user)
    if published:
        where.append("published is not null")
    if modified_since is not None:
        where.append("updated_at >= ?")
        args.append(modified_since)
    with _connect() as c:
        if popular:
            ranked = [r["id"] for r in c.execute("select id from dashboards where open_count > 0 and trashed_at is null order by open_count desc, updated_at desc")]
            top = [i for i in ranked if keep is None or keep(i)][:POPULAR_LIMIT]
            where.append(f"id in ({','.join('?' * len(top))})")
            args.extend(top)
        rows = c.execute(f"select * from dashboards where {' and '.join(where)} order by {cols[sort]}, id", args).fetchall()
        states = _states(c, user)
        if needle:
            rows = [r for r in rows if needle in r["name"].lower() or any(needle in s for raw in (r["draft"], r["published"]) for s in _search_text(raw))]
        return [_summary(r, states.get(r["id"], (False, None))) for r in rows if keep is None or keep(r["id"])]


def create(name: str, draft: Any = None, *, owner: str) -> dict[str, Any]:
    """`owner` is the username of the person creating the dashboard: the creator always manages it (see `auth/rbac.py`)."""
    name = _clean_name(name)
    if draft is None:
        draft = empty_definition()
    else:
        validate_definition(draft)
    with _connect() as c:
        dash_id, now = uuid.uuid4().hex[:12], _now()
        c.execute("insert into dashboards (id, name, owner, draft, created_at, updated_at) values (?,?,?,?,?,?)",
                  (dash_id, name, owner, json.dumps(draft), now, now))
        return _summary(_row(c, dash_id))


def summary(dash_id: str, user: str | None = None, *, trashed: bool = False) -> dict[str, Any]:
    """The summary of a live dashboard; with `trashed`, of one in the Trash too."""
    with _connect() as c:
        return _summary(_row(c, dash_id, trashed=trashed), _states(c, user).get(dash_id, (False, None)))


def get(dash_id: str, *, user: str | None = None, open_: bool = False) -> dict[str, Any]:
    """`open_` counts as opening it for `user`: the workspace-wide open count (Popular) and that person's last opened time (Recents)."""
    with _connect() as c:
        row = _row(c, dash_id)
        if open_:
            c.execute("update dashboards set open_count = open_count + 1 where id = ?", (dash_id,))
            if user is not None:
                c.execute("insert into dashboard_user (username, dashboard_id, opened_at) values (?,?,?) on conflict(username, dashboard_id) do update set opened_at = excluded.opened_at",
                          (user, dash_id, _now()))
            row = _row(c, dash_id)
        return {**_summary(row, _states(c, user).get(dash_id, (False, None))), "draft": json.loads(row["draft"]), "draft_rev": row["draft_rev"],
                "published_definition": json.loads(row["published"]) if row["published"] else None,
                "refreshed_at": row["refreshed_at"],
                "refresh": json.loads(row["refresh_summary"]) if row["refresh_summary"] else None}


def definition(dash_id: str, version: str) -> dict[str, Any]:
    with _connect() as c:
        row = _row(c, dash_id)
        if version == "published":
            if row["published"] is None:
                raise LookupError("dashboard is not published")
            return json.loads(row["published"])
        if version == "draft":
            return json.loads(row["draft"])
        raise ValueError("version must be draft or published")


def update(dash_id: str, *, name: str | None = None, starred: bool | None = None, user: str | None = None) -> dict[str, Any]:
    """`starred` is `user`'s own favorite flag; the name is shared."""
    if starred is not None and user is None:
        raise ValueError("a favorite belongs to a person")
    with _connect() as c:
        row = _row(c, dash_id)
        if name is not None:
            c.execute("update dashboards set name = ?, updated_at = ? where id = ?", (_clean_name(name), _now(), dash_id))
        if starred is not None and user is not None:
            c.execute("insert into dashboard_user (username, dashboard_id, starred) values (?,?,?) on conflict(username, dashboard_id) do update set starred = excluded.starred",
                      (user, dash_id, int(starred)))
        return _summary(_row(c, row["id"]), _states(c, user).get(dash_id, (False, None)))


def save_draft(dash_id: str, draft: Any, base_rev: int | None = None) -> dict[str, Any]:
    """`base_rev` is the draft revision the caller last saw: when someone else saved since, nothing is written (FileExistsError, 409). Returns the new revision."""
    validate_definition(draft)
    with _connect() as c:
        row = _row(c, dash_id)
        if base_rev is not None and row["draft_rev"] != base_rev:
            raise FileExistsError("Someone else changed this draft since you opened it. Load their version or keep yours.")
        now = _now()
        c.execute("update dashboards set draft = ?, updated_at = ?, draft_rev = draft_rev + 1 where id = ?", (json.dumps(draft), now, dash_id))
        return {"updated_at": now, "draft_rev": row["draft_rev"] + 1}


def publish(dash_id: str, credentials: str = "publisher", notify: bool = False, publisher_id: str | None = None, base_rev: int | None = None) -> dict[str, Any]:
    """`base_rev` is the draft revision the publisher saw: a draft someone else changed since is not published (FileExistsError, 409)."""
    if credentials not in CREDENTIALS:
        raise ValueError("credentials must be publisher or viewer")
    with _connect() as c:
        row = _row(c, dash_id)
        if base_rev is not None and row["draft_rev"] != base_rev:
            raise FileExistsError("Someone else changed this draft since you opened it, so it was not published. Load their version or keep yours, then publish again.")
        c.execute("update dashboards set published = ?, published_at = ?, credentials = ?, notify = ?, publisher_id = ? where id = ?",
                  (row["draft"], _now(), credentials, int(notify), publisher_id, dash_id))
        return {**_summary(_row(c, dash_id)), "notify": notify}


def publisher_id(dash_id: str) -> str | None:
    """The principal id that last published the dashboard; None for dashboards published before this was recorded."""
    with _connect() as c:
        return _row(c, dash_id)["publisher_id"]


def unpublish(dash_id: str) -> dict[str, Any]:
    with _connect() as c:
        _row(c, dash_id)
        c.execute("update dashboards set published = null, published_at = null where id = ?", (dash_id,))
        return _summary(_row(c, dash_id))


def duplicate(dash_id: str, *, owner: str, version: str = "draft") -> dict[str, Any]:
    """Copies the draft (or, with version `published`, the published snapshot, which is what a viewer may copy): the copy is unpublished, has no schedules and belongs to `owner`, the person who made the copy."""
    if version not in ("draft", "published"):
        raise ValueError("version must be draft or published")
    with _connect() as c:
        row = _row(c, dash_id)
        source = row[version]
        if source is None:
            raise LookupError("dashboard is not published")
        new_id, now = uuid.uuid4().hex[:12], _now()
        c.execute("insert into dashboards (id, name, owner, draft, created_at, updated_at) values (?,?,?,?,?,?)",
                  (new_id, f"{row['name']} (copy)", owner, source, now, now))
        return _summary(_row(c, new_id))


def record_refresh(dash_id: str, results: list[dict[str, Any]]) -> int:
    """Stores the per-dataset outcome of a refresh and returns the refresh time."""
    now = _now()
    with _connect() as c:
        _row(c, dash_id)
        c.execute("update dashboards set refreshed_at = ?, refresh_summary = ? where id = ?", (now, json.dumps(results), dash_id))
    return now


def delete(dash_id: str) -> None:
    """Removes the dashboard row for good, in the Trash or not. Its schedules, viewers and access list are `dashboard_lifecycle.purge`'s to remove."""
    with _connect() as c:
        _row(c, dash_id, trashed=True)
        c.execute("delete from dashboards where id = ?", (dash_id,))
        c.execute("delete from dashboard_user where dashboard_id = ?", (dash_id,))


def trash(dash_id: str, by: str, paused: list[int]) -> dict[str, Any]:
    """Moves a live dashboard to the Trash. `paused` are the ids of the schedules that were running and are about to be paused: a restore resumes exactly those.
    One already in the Trash answers LookupError, like a second delete of a query (404)."""
    with _connect() as c:
        _row(c, dash_id)
        moved = c.execute("update dashboards set trashed_at = ?, trashed_by = ?, trash_paused = ? where id = ? and trashed_at is null", (_now(), by, json.dumps(paused), dash_id)).rowcount
        if not moved:
            raise LookupError(IN_TRASH)  # another request trashed it between the check and the write
        return _summary(_row(c, dash_id, trashed=True))


def restore(dash_id: str) -> tuple[dict[str, Any], list[int]]:
    """Takes a dashboard out of the Trash. Returns it with the ids of the schedules the trash paused (to resume). One that is not in the Trash answers LookupError."""
    with _connect() as c:
        row = _row(c, dash_id, trashed=True)
        moved = c.execute("update dashboards set trashed_at = null, trashed_by = null, trash_paused = null where id = ? and trashed_at is not null", (dash_id,)).rowcount
        if not moved:
            raise LookupError("dashboard is not in the Trash")
        return _summary(_row(c, dash_id)), json.loads(row["trash_paused"] or "[]")


def is_trashed(dash_id: str) -> bool:
    with _connect() as c:
        row = c.execute("select trashed_at from dashboards where id = ?", (dash_id,)).fetchone()
        return row is not None and row["trashed_at"] is not None


def list_trashed() -> list[dict[str, Any]]:
    """Every dashboard in the Trash, most recently trashed first."""
    with _connect() as c:
        return [_summary(r) for r in c.execute("select * from dashboards where trashed_at is not null order by trashed_at desc")]


def counts() -> dict[str, int]:
    with _connect() as c:
        r = c.execute("select count(*) as total, coalesce(sum(published is not null), 0) as published from dashboards where trashed_at is null").fetchone()
        return {"total": r["total"], "published": r["published"]}


def owner_of(dash_id: str) -> str | None:
    """The username recorded as the creator (a placeholder for a dashboard nobody's creation was recorded for); None when there is no such dashboard."""
    with _connect() as c:
        row = c.execute("select owner from dashboards where id = ?", (dash_id,)).fetchone()
        return row["owner"] if row else None


def owner_index() -> dict[str, str]:
    """Every dashboard id with its recorded creator, in one query (the resolver's bulk mode)."""
    with _connect() as c:
        return {r["id"]: r["owner"] for r in c.execute("select id, owner from dashboards")}


def owner_counts() -> dict[str, int]:
    """{total, placeholder}: dashboards, and those whose recorded creator is not a person."""
    with _connect() as c:
        marks = ",".join("?" * len(PLACEHOLDER_OWNERS))
        r = c.execute(f"select count(*) as total, coalesce(sum(owner in ({marks})), 0) as placeholder from dashboards", tuple(PLACEHOLDER_OWNERS)).fetchone()
        return {"total": r["total"], "placeholder": r["placeholder"]}


def fix_owners() -> None:
    """Dashboards made before creators were recorded carry the placeholder `me`. Where a person published one, that person is the best record left (they could change it
    already), so they become its owner; the rest take the workspace placeholder and are for administrators only while workspace items are private. Idempotent."""
    with _connect() as c:
        rows = c.execute("select id, owner, publisher_id from dashboards where owner = 'me'").fetchall()
        for r in rows:
            name = SYSTEM_OWNER
            if r["publisher_id"]:
                try:
                    name = settings_store.get_principal(r["publisher_id"])["username"]
                except settings_store.StoreError:
                    pass
            c.execute("update dashboards set owner = ? where id = ?", (name, r["id"]))


def resources(order: str, limit: int, starred_only: bool = False, user: str | None = None) -> list[dict[str, Any]]:
    """Summaries for Home and Recents (never what is in the Trash). With `user`, starred and opened_at (what `recent` orders by, falling back to the modified time) are that person's; `starred_only` needs one."""
    orders = {"recent": "coalesce(du.opened_at, d.updated_at) desc", "modified": "d.updated_at desc", "popular": "d.open_count desc, d.updated_at desc"}
    if order not in orders:
        raise ValueError(f"unknown order: {order}")
    if starred_only and user is None:
        raise ValueError("favorites need a person")
    cond = ["d.trashed_at is null"]
    if starred_only:
        cond.append("coalesce(du.starred, 0) = 1")
    if order == "popular":
        cond.append("d.open_count > 0")
    with _connect() as c:
        rows = c.execute(f"select d.*, du.starred as u_starred, du.opened_at as u_opened from dashboards d "
                         f"left join dashboard_user du on du.dashboard_id = d.id and du.username = ? where {' and '.join(cond)} order by {orders[order]} limit ?", (user or "", limit)).fetchall()
        return [_summary(r, (bool(r["u_starred"]), r["u_opened"])) for r in rows]


_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _scalar(name: str, value: Any, engine: str | None) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            raise ValueError(f"parameter :{name} must be a finite number")
        return repr(value)
    if isinstance(value, str):
        return quote_string(value, engine)
    raise ValueError(f"parameter :{name} must be a string, number, boolean, null or a list of those")


def _literal(name: str, value: Any, engine: str | None) -> str:
    """A list renders as a comma separated literal list for IN (:p); an empty list renders NULL."""
    if isinstance(value, list):
        return ", ".join(_scalar(name, v, engine) for v in value) if value else "NULL"
    return _scalar(name, value, engine)


def _coerce(ptype: str, value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if ptype == "number":
        for cast in (int, float):
            try:
                return cast(value.strip())
            except ValueError:
                pass
        return value
    if ptype == "boolean" and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return value


def _default_value(p: dict[str, Any]) -> Any:
    ptype, text = p.get("type", "string"), p.get("default", "")
    if not p.get("multiple", False):
        return _coerce(ptype, text)
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    items = parsed if isinstance(parsed, list) else [text]
    return [_coerce(ptype, i) for i in items]


def merge_params(declared: list[dict[str, Any]] | None, params: dict[str, Any]) -> dict[str, Any]:
    """Declared parameter defaults first, then request values (typed by their declaration) on top."""
    types = {p["name"]: p.get("type", "string") for p in declared or []}
    merged = {p["name"]: _default_value(p) for p in declared or []}
    for name, value in params.items():
        ptype = types.get(name, "string")
        merged[name] = [_coerce(ptype, v) for v in value] if isinstance(value, list) else _coerce(ptype, value)
    return merged


def render_sql(sql: str, params: dict[str, Any], engine: str | None) -> str:
    """Substitutes :name parameters with SQL literals in the dialect of `engine`, skipping strings, quoted identifiers, comments and :: casts."""
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            j = i + 1
            while j < n:
                if sql[j] == ch:
                    if j + 1 < n and sql[j + 1] == ch:
                        j += 2
                        continue
                    break
                j += 1
            out.append(sql[i:j + 1])
            i = j + 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            out.append(sql[i:j])
            i = j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(sql[i:j])
            i = j
        elif sql.startswith("::", i):
            out.append("::")
            i += 2
        elif ch == ":" and (m := _IDENT.match(sql, i + 1)):
            name = m.group(0)
            if name not in params:
                raise ValueError(f"parameter :{name} has no value")
            out.append(_literal(name, params[name], engine))
            i = m.end()
        else:
            out.append(ch)
            i += 1
    return "".join(out)
