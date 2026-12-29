# Knowledge graph and lineage

Two pages show how your data connects. **Lineage** (navigation, Data Engineering group) follows one table or view up to its sources and down to everything that reads it. The **Knowledge Graph** (navigation, Data Engineering group, after Lineage) is a map of the whole workspace: tables, columns, dbt resources, queries, notebooks, dashboards, jobs, Vyx spaces, agents, models, people, domains, tags and glossary terms, with the relationships between them.

Both are built from data the workspace already holds, so there is nothing to instrument. Both respect what you are allowed to see.

## Lineage

Open **Lineage** and search for an asset, or open it from a table page's Lineage tab. The page shows the asset in the middle and its related assets as a graph or a list. The controls are:

* **Time range**: all time, or only relationships seen in the last 24 hours, 7 days, 30 days, 90 days or year.
* **Direction**: upstream (what it is built from), downstream (what depends on it) or both.
* **Depth**: 1 to 5 steps from the asset.
* **Asset type** filter (all assets, tables, views, notebooks, queries, dashboards or Vyx spaces) and a **Refresh** button. The model is cached for about 20 seconds: after that the page keeps showing the last model while a new one is built in the background, and Refresh rebuilds it right away. If a rebuild fails, the page keeps showing the earlier model with a warning that it may be out of date, and tries again at most every 5 seconds; only when no model exists yet is the failure itself shown.
* **Graph and List** views. In the graph each kind of asset has its own color (shown in the legend), the minimap in the corner shows where you are and jumps to the spot you click, and a plus handle on a card reveals neighbours hidden by the depth. A side panel shows details of the asset you click, with an **Explore from here** button, and for a table its columns, with a button to show the lineage of a single column.

Edges come from four places:

| Source | Meaning |
| --- | --- |
| dbt manifest | Model dependencies (see [dbt](/help/dbt)). |
| View definitions | Views read the tables in their `SELECT`. |
| SQL history | `CREATE TABLE ... AS SELECT` and `INSERT ... SELECT` statements that were run through the workspace. |
| Readers | Notebooks, saved queries, dashboards and Vyx spaces that read a table. |

Column lineage is computed from the same defining statements with sqlglot against the live column list, so `select *` expands correctly. Lineage only knows what ran through the workspace, so a table built by something outside it has no upstream edges.

## Knowledge Graph

Open **Knowledge Graph**. The page has three tabs: **Explorer**, **Glossary** and **Insights**.

### What is in the graph

Entities (kinds): table, view, column, dbt model, seed, source, snapshot and test, query, notebook, dashboard and its datasets, job, Vyx space, agent, ML model and model version, experiment, feature view, serving endpoint, search index, user, group, domain, tag and glossary term.

Relationships (edges) include *derives from*, *reads*, *writes*, *uses*, *trained on*, *served by*, *scheduled by*, *materializes*, *tests*, *joins with* (tables joined in statements of the SQL history), *owned by*, *member of*, *tagged with*, *in domain*, *certified by*, *mentions*, *similar to* and *documented by* (a glossary link). Some relationships mean one end **depends on** the other (a dashboard reads a table, so it breaks when the table does). Impact analysis follows only those. The other relationships are associations and never carry impact.

*Similar to* uses embeddings when an embedding model is configured in the AI Gateway (or a local Ollama model). Without one it compares shared column and name words. Each edge says which method produced it, so word overlap is never shown as semantic similarity.

### Explorer

Search assets by name with filters for kind, domain, tag and certification. Open an asset to see its neighbourhood: what it is built from, what uses it, usual joins, similar tables and linked terms. You can:

* explore the **neighbourhood** to a chosen depth (1 to 4) in either direction, optionally filtered by entity and relationship kind;
* find the shortest **paths** between two assets, up to five, preferring structural and data-flow links over loose associations;
* run an **impact analysis**: what breaks downstream if you change this asset, or what it depends on upstream. For a table column you can simulate dropping it, renaming it or changing its type and see which columns, tables, dashboards and jobs depend on it;
* see the **landscape**: the most important assets of the workspace with the edges between them, grouped into communities.

### Glossary

The business glossary holds **terms** with a definition, synonyms, an owner, a status (draft or approved) and an optional parent term. A term is linked to the assets it describes, and a table or column shows the terms linked to it. The page suggests assets that look like they belong to a term, and you can accept or dismiss each suggestion. Reading the glossary needs `catalog.read`. Creating, changing and linking terms needs `catalog.write`.

### Insights

Rankings and checks over the graph:

* **Important** assets, by how much of the workspace depends on them.
* **Orphans**: assets that are not connected to any lineage, reader or consumer.
* **Stale** assets: data assets last changed more than a number of days ago (7 to 3,650, default 90) that nobody has used in that time.
* **Duplicates**: pairs of tables that look like copies, because their column lists overlap heavily or their words match closely.
* **Communities**: groups of assets that are densely connected.

### Refreshing the graph

The graph is stored and rebuilt, not computed on each page view. A build runs on a worker thread, one at a time per environment, and writes only what changed. Press **Refresh** (needs `catalog.write`) to build now, and watch the status and the list of recent builds. An administrator sets the **refresh interval** (`admin.manage`), and a scheduled build starts when the graph is older than that interval. A source that cannot be read keeps what the last build found and the build reports the error. When a build finishes, the `graph.refreshed` notification event is emitted.

## Who sees what

Everything a person reads from the graph is projected through their own permissions:

* Reading needs `catalog.read`. Without it the graph is empty.
* Notebooks, saved queries, dashboards, jobs, Vyx spaces, agents, models, experiments, feature views, serving endpoints, AI Search indexes and Document Intelligence objects follow the same rules as everywhere else (the creator, administrators, access lists, and the workspace items setting), at the weakest level (view or read). Dashboard datasets and model versions follow their parent. The owner name a node shows never grants access.
* Search, node detail, neighbours, subgraph, paths, impact, insights, counts, the glossary's linked assets and suggestions, and the size of the last build are all computed from what you may see. A grant or revoke shows at once, not when a cache expires.
* A table that a data policy restricts for you keeps its place, but loses the column names that your masks cover. Their column nodes and edges are removed.
* An edge is visible only when both ends are, so a hidden dashboard never shows up as *used by* on a table.

Builds run as the workspace owner, and every read is filtered for the person asking.

The **Lineage** page and **Discover** apply the same rules to what they list, search and open (they need `catalog.read` too): a dashboard or Vyx space you may not see is not listed, counted, matched by a search, opened, certified or tagged, and answers *not found* like an object that does not exist; a column that one of your masks hides is left out of lineage and out of Discover's column results and table details. Task configuration of jobs stays out of Discover's search text, because only a job's owner and administrators may read it. Lineage and Discover indexes are shared and built as the workspace owner; each reader's view is applied when they read.

## The graph for models

The graph is also available to AI as read-only tools: `graph_search`, `graph_neighbors`, `graph_path`, `graph_impact` and `glossary_lookup`. Vyx prompts get a short block of graph hints instead: the approved glossary definitions that apply to the space's tables or to words in the question, and how those tables relate. Vyx builds it for the person who asks, so it holds only what that person sees.

The tools are served by this workspace's own MCP endpoint (`/mcp`). A client authenticates with an API token that has the `graph.read` scope, and the tools show it what the token's owner sees and nothing else. To give an agent or the Playground the tools, open **AI Gateway**, then the **MCP servers** tab, and register the workspace's own endpoint (the *Use this workspace as an MCP server* panel shows its URL) with such a token as a bearer secret. In the server's tools, allow the graph tools the agent should have, then add the server to the agent or pick its tools in the Playground. Everyone who may use the server then reads the graph as the token's owner, so use the token of someone who sees no more than those people should, and give the server an access list when it should be narrower. On a local install the endpoint is a loopback address, so an administrator must list its host in `LAKEHOUSE_FETCH_ALLOW_HOSTS` first.

## Availability

The Knowledge Graph and its API (`/api/graph/...`) are new. Lineage is older and has a separate API (`/api/lineage/...`). The Lineage page keeps reading it directly, and the Knowledge Graph uses the same lineage model as one of its sources.
