# REST conventions: paging lists

Every list in the REST API pages the same way, and the way follows the Databricks REST API: you ask for a page with `page_size`, the answer carries a `next_page_token`, and you send that token back as `page_token` to get the next page. This page is the contract. The command line and the Python SDK do it for you (see the end).

## The short version

```bash
curl -s -H "Authorization: Bearer $LAKEHOUSE_TOKEN" "$URL/api/settings/audit?page_size=50"
# {"items": [... 50 rows ...], "next_page_token": "1.eyJlIjox...", ...}

curl -s -H "Authorization: Bearer $LAKEHOUSE_TOKEN" "$URL/api/settings/audit?page_size=50&page_token=1.eyJlIjox..."
```

Keep going until an answer has no `next_page_token`. That is the only sign that the list has ended: a page can be shorter than you asked for, or even empty, while a token is still present.

## Rules

| Rule | What it means |
|---|---|
| `page_size` | A whole number from 1. Anything else (0, a negative number, text, a number with more than 18 digits) is a 400. A number above the route's maximum is lowered to the maximum. Without it, you get the route's default size. |
| `page_token` | The `next_page_token` of the previous page, passed back unchanged. It is opaque: never build, edit or cache one. A tampered, expired, or foreign token is a 400. |
| `next_page_token` | In the JSON answer when there is more. Absent on the last page. |
| Bare arrays | A route that answers a plain JSON array keeps that shape. Its next token travels in the response header `X-Next-Page-Token` (absent on the last page). |
| Order | Every list has one stable order with a unique tiebreaker, so two calls give the same order and a row is never repeated or skipped because another row has the same time or name. |
| Filters | Send the same filters (every other query parameter) with every page. A token only works with the filters it was issued for. |
| Counts | A list that reports `total` reports the number of rows you may see. Rows you cannot see are neither listed nor counted, and a page is never short because rows were hidden from you. |
| Maximum | A paged list never answers more than 1000 items in one response, whatever is asked. A route with a smaller maximum says so in its OpenAPI `page_size` parameter. A collection that is not paged is bounded by design (a fixed catalogue, or a cap that its own parameter enforces) and says why in the OpenAPI document (`x-bounded`). |

### Defaults and maximums of the busiest lists

Every route states its own `default` and maximum in its OpenAPI `page_size` parameter (and `x-paged` extension). Lists that existed with their own default keep it. The rest answer 1000 by default and at most 1000.

| List | Default | Maximum | How the page is cut |
|---|---|---|---|
| `GET /api/settings/audit` | 50 | 500 | keyset on the row id, newest first |
| `GET /api/history` (query history) | 100 | 500 | keyset on (start time, statement id), newest first |
| `GET /api/jobs/runs` (a bare array) | 100 | 500 | keyset on (start time, run id), newest first |
| `GET /api/notifications` | 30 | 200 | keyset on the id, newest first |
| `GET /api/diagnostics/activity`, `/issues` | 50 | 200 | keyset |
| `GET /api/docintel/projects/{id}/documents`, `/runs`, `/results` | 50 | 499 | keyset, or an offset inside the token for results |
| `GET /api/experiments/{id}/runs`, `/traces` | 100, 50 | 1000, 200 | the MLflow token inside a signed one |
| Everything else that builds a list | 1000 | 1000 | the handler returns its filtered list, the server cuts the page |

### Lists that grow while you page

An offset skips a number of rows, so a row that is inserted before it between two pages makes the next page repeat a row (or, when one is removed, skip one). Lists with a unique, ever growing key therefore page by key: the token holds the key of the last row you saw and the next page starts strictly after it. The token format, the response fields, the defaults and the maximums are unchanged, and `limit` and `offset` (`skip` for the git log) still work as before when you send no `page_size` or `page_token`.

| List | Key (newest first unless noted) |
|---|---|
| `GET /api/dbt/runs` (a bare array) | run id |
| `GET /api/git/repos/{rid}/log` | the commit tip the first page resolved, plus the last commit shown: later pages continue after that commit in the same history, so new commits and branch moves do not shift a page |
| `GET /api/git/repos/{rid}/deliveries` | delivery id |
| `GET /api/serverless/pools/{pid}/events`, `/runs` (bare arrays) | row id |
| `GET /api/quality/suites/{suite_id}/runs` | (start time, row id) |
| `GET /api/profiling/{catalog}/{schema}/{table}/runs`, `GET /api/pii/scans`, `GET /api/maintenance/runs` (a bare array), `GET /api/contracts/{contract_id}/checks` | row id |
| `GET /api/jobs/runs/{run_id}/tasks/{task_key}/iterations` | iteration number, oldest first (a status filter moves rows in and out of the list, which an offset cannot follow) |
| `GET /api/ai-governance/templates/{template_id}/versions` | version number |
| `GET /api/lakebase/{instance}/backups/runs`, `/backups/operations` | row id |
| `GET /api/lakebase/{instance}/backups/restores` | (start time, row id) |
| `GET /api/lakebase/{instance}/data-api/objects` | (kind, name, signature) |
| `GET /api/lakebase/{instance}/extensions/vector/columns`, `/extensions/vector/indexes` | (schema, table, column), (schema, name) |
| `GET /api/apps/{app_id}/deployments` | already a `slice` list: the token anchors on the id of the last deployment shown, and no deployment is ever deleted, so it needs no change |

These routes keep an offset inside the token, because the list is derived, ranked or computed and has no stable key a new row could be placed against:

| List | Why |
|---|---|
| `GET /api/discover/search`, `GET /api/graph/search`, `GET /api/lineage/search` | ranked searches over derived indexes: the order is a relevance score that depends on the query and changes when the index or graph is rebuilt |
| `GET /api/lakebase/{instance}/extensions` | the server's fixed extension catalogue in a curated order; no row arrives while you page, and the order is not a unique key |
| `GET /api/lakebase/{instance}/extensions/pg_stat_statements/top` | ordered by a live counter (calls, total time) that changes between two pages |
| `GET /api/lakebase/{instance}/search/columns` | the text columns of the live catalogue ordered by schema, table and position: a new table or column lands anywhere in that order |
| `GET /api/ai-governance/templates` | built-in templates first, then custom ones by name: a new template lands in the middle of the order |
| `GET /api/ai-governance/assignments` | ordered by scope kind and scope name: a new assignment lands anywhere in the order |
| `GET /api/diagnostics/users` | ordered by a computed aggregate (last activity, errors or requests) that changes with every request |
| `GET /api/ingestion/pipelines/{pipeline_id}/tables` | a pass's fixed list of tables in configured order, optionally filtered by a status that changes while a run is going |

For these, rows that change while you page can still repeat or skip a row at the page border. Read them with the largest `page_size` the route allows, or filter them to a narrow list, when an exact walk matters. `backend/scripts/check_pagination.py` lists them (`KEEP_OFFSET`) and fails when another route starts cutting pages by offset without a stated reason, and its "rows arrive while paging" case walks every switched route while rows are added.

### What a token is bound to

A token is signed with a key derived from the installation's signing secret. It is only valid:

* for the person (or token owner) who received it;
* on the route (and path) it came from;
* with the same query parameters other than `page_size` and `page_token`;
* for one hour (`LAKEHOUSE_PAGE_TOKEN_TTL_SECONDS` changes it, from 1 second to 7 days).

Anything else is a `400` with a message that says to start again without the token. The token is signed, not encrypted: it contains a position in the list (an offset or the sort key of the last row you saw), never data from other rows.

### Lists that existed before

Nothing that worked before changes. `limit`, `offset` and `cursor` keep their meaning on the routes that have them; the web app, the SDK and your scripts need no change. `page_size` and `page_token` are additions:

* A route that had no paging parameters now returns at most its default page (1000 items unless the OpenAPI document says otherwise) when you send none, and includes a `next_page_token` if there was more, so nothing is lost without a sign.
* A route with `limit` and `offset` keeps them. Do not combine `offset` with `page_size` or `page_token` (400).
* A route that had a `cursor` keeps it. Do not combine it with `page_size` or `page_token` (400).

### Routes that keep their own paging

These mirror an external contract and are not changed: the Jobs 2.1 and Clusters 2.1 lists (`limit` or `page_size`, `page_token`, `next_page_token`, `prev_page_token`, `has_more`, as in the Databricks documentation), SCIM (`startIndex` and `count`, RFC 7644), the MLflow REST mirror (`max_results`, `page_token`), the Unity Catalog proxy and the Delta Sharing protocol server.

## How the server does it (for contributors)

The helper is `backend/app/pagination.py`; the route marker and the middleware are `backend/app/pagination_routes.py`.

* A list route says what it is on its decorator: `@router.get("", **paged("items"))` for `{"items": [...]}`, `paged(None)` for a bare array, or `**bounded("why")` when the answer cannot grow (a fixed catalogue, a hard cap that is enforced in code). The marker also puts `page_size`, `page_token` and an `x-paged` or `x-bounded` extension in the OpenAPI document.
* `PageMiddleware` answers the paging parameters of marked routes. Four modes:
  * `slice` (default): the handler builds its whole filtered list, the middleware cuts one page. The token carries the offset and the identity of the last item, so rows added or removed in between do not repeat or skip items.
  * `offset`: the handler already takes `limit` and `offset`; the middleware turns `page_size` and `page_token` into them (offset inside the token). Only for lists with no stable key; see "Lists that grow while you page" for the routes that still use it and why.
  * `cursor`: the handler already takes `cursor` and `limit` and answers `next_cursor`; the cursor travels inside the signed token.
  * `native`: the handler pages itself with the helpers, for logs and other lists that grow while someone pages through them: `keyset_slice` (sort by a key that ends in a unique value), `sql_after` and `keyset_finish` (a keyset `where (started_at, id) < (?, ?)` and `limit size + 1`), `offset_of` and `offset_finish` for stores that can only skip rows.
* Filtering and permission checks happen before the page is cut. In `slice` mode the handler returns the list the caller may see, so nothing a caller may not see is paged or counted. Native handlers filter in SQL before `limit`.
* A new GET route that returns a list and has neither `paged(...)` nor `bounded(...)` fails `backend/scripts/check_pagination.py`.
* `backend/scripts/pagination_inventory.py` prints every collection route, how it paged before and how it pages now.

## SDK and command line

`Client.page(path, ...)` returns one page and its token, `Client.paginate(path, ...)` is an iterator over every item (pages are fetched lazily), and `Client.list_all(path, ...)` collects it. They follow `next_page_token` and `X-Next-Page-Token` by themselves:

```python
from lakehouse_sdk import Client

lh = Client.from_config()
for entry in lh.paginate("/api/settings/audit", params={"action": "token.create"}, page_size=200):
    print(entry["ts"], entry["actor"])
everyone = lh.list_all("/api/settings/users")
```

The helpers that list things (`jobs_list`, `tokens_list`, the role helpers of `lh.rbac`) already use them, and so do the `lakehouse` commands built on those helpers.
