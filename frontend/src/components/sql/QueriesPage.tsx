// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { FileCode, Info, MoreVertical, Plus, Sparkles, Star } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { Button, Chip, EmptyState, IconButton, IconTile, Menu, PageHeader, SearchInput, Table, Tooltip, cx, toast, type Column } from "@/components/shell";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { ownerLabel } from "@/components/workspace/privacy";
import { CURRENT_USER, timeAgo, fullDate } from "./format";
import { CardSkeletons, CheckRow, ColumnMenu, FavoriteStar, FilterPanel, FilterSection, FilterToggle, ListLayout, ListToolbar, LoadError, OwnerCell, RadioRow, ROW_REVEAL, RowButton, SortMenu, TableMinWidth, TagBadges, ViewMenu, type SortDir, type ViewMode } from "./lists/ListParts";
import { ConfirmDialog, NameDialog, SummaryDialog, TagsDialog } from "./lists/Dialogs";
import { MultiSelect } from "./lists/MultiSelect";
import { QueryPanel, queryMenu } from "./lists/QueryPanel";
import type { ListedQuery, QueryListing } from "./lists/types";
import { usePersisted } from "./lists/usePersisted";

type Within = "" | "24h" | "7d" | "30d";
type SortKey = "relevance" | "name" | "modified" | "created";
type Dialog = { kind: "rename" | "clone" | "delete" | "tags" | "summary"; q: ListedQuery } | null;

const SORTS: { value: SortKey; label: string; fixedDirection?: boolean }[] = [
  { value: "relevance", label: "Relevance", fixedDirection: true },
  { value: "name", label: "Name" },
  { value: "modified", label: "Modified" },
  { value: "created", label: "Created at" },
];
const PICKABLE = [{ key: "owner", label: "Owner" }, { key: "engine", label: "Engine" }, { key: "modified", label: "Modified" }, { key: "created", label: "Created" }, { key: "tags", label: "Tags" }];
const DEFAULT_COLUMNS = ["owner", "modified", "tags"];
const WITHIN: { value: Exclude<Within, "">; label: string }[] = [{ value: "24h", label: "Within 24 hours" }, { value: "7d", label: "Within 7 days" }, { value: "30d", label: "Within 30 days" }];

/** Three ascending bars: how often the saved statement ran in the last 30 days. */
function UsageBars({ runs }: { runs: number }) {
  if (runs === 0) return null;
  const level = runs >= 20 ? 3 : runs >= 5 ? 2 : 1;
  return (
    <Tooltip label={`${runs} ${runs === 1 ? "run" : "runs"} in the last 30 days`} side="top">
      <svg role="img" aria-label={`${runs} runs in the last 30 days`} width="14" height="12" viewBox="0 0 14 12" className="inline-block shrink-0 align-middle">
        {[0, 1, 2].map((i) => <rect key={i} x={i * 5} y={10 - i * 4 - 2} width="3" height={i * 4 + 2} rx="0.5" className={i < level ? "fill-[var(--accent-3)]" : "fill-[var(--line-strong)]"} />)}
      </svg>
    </Tooltip>
  );
}

export default function QueriesPage() {
  const canChange = useCanChange();
  const [search, setSearch] = useState("");
  const [owners, setOwners] = useState<string[]>([]);
  const [favorited, setFavorited] = useState(false);
  const [within, setWithin] = useState<Within>("");
  const [tags, setTags] = useState<string[]>([]);
  const [panelOpen, setPanelOpen] = useState(false);
  const [ownerSearch, setOwnerSearch] = useState("");
  const [sort, setSort] = useState<SortKey>("relevance");
  const [dir, setDir] = useState<SortDir>("desc");
  const [view, setView] = usePersisted<ViewMode>("ls-queries-view", "list");
  const [columns, setColumns] = usePersisted<string[]>("ls-queries-columns", DEFAULT_COLUMNS);
  const [data, setData] = useState<QueryListing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [dialog, setDialog] = useState<Dialog>(null);

  useEffect(() => {
    let cancelled = false;
    const sp = new URLSearchParams({ sort, direction: dir });
    if (search.trim()) sp.set("search", search.trim());
    owners.forEach((o) => sp.append("owner", o));
    tags.forEach((t) => sp.append("tag", t));
    if (within === "24h") sp.set("modified_within_hours", "24");
    if (within === "7d") sp.set("modified_within_days", "7");
    if (within === "30d") sp.set("modified_within_days", "30");
    if (favorited) sp.set("favorite", "true");
    const timer = setTimeout(() => {
      api<QueryListing>(`/api/queries?${sp}`)
        .then((d) => { if (!cancelled) { setData(d); setError(null); } })
        .catch((e: Error) => { if (!cancelled) setError(e.message); });
    }, 200);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [search, owners, tags, within, favorited, sort, dir, reload]);

  const refresh = useCallback(() => setReload((n) => n + 1), []);
  const items = data?.items;
  const selected = items?.find((q) => q.id === selectedId) ?? null;
  const activeFilters = (owners.length > 0 ? 1 : 0) + (tags.length > 0 ? 1 : 0) + (within !== "" ? 1 : 0) + (favorited ? 1 : 0);
  const filtered = search.trim() !== "" || activeFilters > 0;
  const mine = owners.length === 1 && owners[0] === CURRENT_USER;
  const clearFilters = () => { setSearch(""); setOwners([]); setTags([]); setWithin(""); setFavorited(false); };

  async function patch(q: ListedQuery, body: object, done?: string) {
    await api(`/api/queries/${q.id}`, { method: "PATCH", body: JSON.stringify(body) });
    if (done) toast.success(done);
    refresh();
  }
  const toggleFavorite = (q: ListedQuery) => patch(q, { favorite: !q.favorite }).catch((e) => toast.error(e));

  const menuFor = (q: ListedQuery) => queryMenu(q, {
    rename: () => setDialog({ kind: "rename", q }), clone: () => setDialog({ kind: "clone", q }), tags: () => setDialog({ kind: "tags", q }),
    favorite: () => toggleFavorite(q), remove: () => setDialog({ kind: "delete", q }),
  });

  const cols: Column<ListedQuery>[] = [
    {
      key: "name", header: "Name", sortable: true,
      cell: (q) => (
        <span className="flex min-w-0 items-center gap-2.5">
          <IconTile icon={<FileCode />} hue="cyan" size="sm" />
          <Link href={`/sql?saved=${q.id}`} onClick={(e) => e.stopPropagation()} title={q.name} className="min-w-0 truncate font-medium hover:text-[var(--link)] hover:underline">{q.name}</Link>
          <UsageBars runs={q.usage} />
        </span>
      ),
    },
    ...(columns.includes("owner") ? [{ key: "owner", header: "Owner", width: "150px", cell: (q: ListedQuery) => <OwnerCell owner={q.owner} /> }] : []),
    ...(columns.includes("engine") ? [{ key: "engine", header: "Engine", width: "110px", cell: (q: ListedQuery) => <span>{q.engine ?? "duckdb"}</span> }] : []),
    ...(columns.includes("modified") ? [{ key: "modified", header: "Modified", width: "130px", sortable: true, cell: (q: ListedQuery) => <span className="text-[var(--muted)]" title={fullDate(q.updated_at)}>{timeAgo(q.updated_at)}</span> }] : []),
    ...(columns.includes("created") ? [{ key: "created", header: "Created", width: "130px", sortable: true, cell: (q: ListedQuery) => <span className="text-[var(--muted)]" title={fullDate(q.created_at)}>{timeAgo(q.created_at)}</span> }] : []),
    ...(columns.includes("tags") ? [{ key: "tags", header: "Tags", width: "200px", cell: (q: ListedQuery) => <TagBadges tags={q.tags} /> }] : []),
    {
      key: "actions", width: "124px", align: "right",
      header: <ColumnMenu columns={PICKABLE} visible={columns} onChange={setColumns} />,
      cell: (q) => (
        <span className="inline-flex items-center justify-end">
          <RowButton label={q.favorite ? "Remove from favorites" : "Favorite"} pinned={q.favorite} onClick={() => void toggleFavorite(q)} icon={<FavoriteStar on={q.favorite} />} />
          <RowButton label="Preview" icon={<Info />} onClick={() => setSelectedId(q.id)} />
          <RowButton label="Summarize" icon={<Sparkles className="text-[var(--accent-2)]" />} onClick={() => setDialog({ kind: "summary", q })} />
          <span onClick={(e) => e.stopPropagation()}>
            <Menu align="end" items={menuFor(q)} trigger={<IconButton label="More actions" icon={<MoreVertical />} size="sm" tooltip={false} className={ROW_REVEAL} />} />
          </span>
        </span>
      ),
    },
  ];

  const panel = selected && (
    <QueryPanel q={selected} items={menuFor(selected)} onClose={() => setSelectedId(null)} onFavorite={() => void toggleFavorite(selected)}
      onTags={() => setDialog({ kind: "tags", q: selected })} onSummarize={() => setDialog({ kind: "summary", q: selected })} />
  );

  const ownerOptions = (data?.owners ?? [CURRENT_USER]).filter((o) => o.toLowerCase().includes(ownerSearch.trim().toLowerCase()));
  const loading = !items && !error;
  const empty = error ? null : (
    filtered
      ? <EmptyState art="search" title="No queries match" description="Try a different keyword or clear the filters." action={<Button onClick={clearFilters}>Clear filters</Button>} />
      : <EmptyState art="list" title="No saved queries yet" description="Save a statement from the SQL editor and it will show up here." action={canChange ? <Button variant="primary" icon={<Plus />} href="/sql?new=1">Create query</Button> : undefined} />
  );

  return (
    <ListLayout panel={panel}>
      <PageHeader icon={<FileCode />} iconHue="cyan" title="Queries" description="Saved SQL statements. Open one in the editor, tag it, or watch it with an alert."
        actions={<><FeedbackLink area="Queries" /><Button variant="primary" icon={<Plus />} href="/sql?new=1" disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON}>Create query</Button></>} />

      <ListToolbar
        filters={(
          <>
            <SearchInput value={search} onValueChange={setSearch} placeholder="Search queries" aria-label="Search queries" wrapperClassName="w-[280px]" />
            <FilterToggle open={panelOpen} count={activeFilters} onToggle={() => setPanelOpen(!panelOpen)} />
            <Chip selected={mine} onClick={() => setOwners(mine ? [] : [CURRENT_USER])}>Owned by me</Chip>
            <Chip selected={within === "7d"} onClick={() => setWithin(within === "7d" ? "" : "7d")}>Modified this week</Chip>
            <Chip selected={favorited} icon={<Star className={cx(favorited && "fill-current")} />} onClick={() => setFavorited(!favorited)}>Favorited</Chip>
          </>
        )}
        controls={(
          <>
            {items && <span className="mr-1 text-[var(--muted)]">{items.length} {items.length === 1 ? "query" : "queries"}</span>}
            <SortMenu options={SORTS} value={sort} dir={dir} onChange={(v, d) => { setSort(v); setDir(d); }} />
            <ViewMenu value={view} onChange={setView} />
          </>
        )} />

      {error && <LoadError message={error} onRetry={() => { setError(null); refresh(); }} />}

      <div className="flex items-start gap-4">
        {panelOpen && (
          <FilterPanel onClear={filtered ? clearFilters : undefined}>
            <FilterSection title="Owner" first>
              <SearchInput value={ownerSearch} onValueChange={setOwnerSearch} placeholder="Search users" aria-label="Search users" wrapperClassName="w-full" />
              {ownerOptions.map((o) => (
                <CheckRow key={o} checked={owners.includes(o)} onChange={(v) => setOwners(v ? [...owners, o] : owners.filter((x) => x !== o))}>
                  {o === CURRENT_USER ? <>Me ({o})</> : ownerLabel(o)}
                </CheckRow>
              ))}
            </FilterSection>
            <FilterSection title="Status">
              <CheckRow checked={favorited} onChange={setFavorited}><Star />Favorited</CheckRow>
            </FilterSection>
            <FilterSection title="Last modified">
              {WITHIN.map((w) => <RadioRow key={w.value} checked={within === w.value} onChange={() => setWithin(within === w.value ? "" : w.value)}>{w.label}</RadioRow>)}
            </FilterSection>
            <FilterSection title="Tags">
              <MultiSelect variant="field" label="Tags" placeholder="Search tags" ariaLabel="Filter by tags" value={tags} onChange={setTags}
                options={(data?.tags ?? []).map((t) => ({ value: t, label: t }))} emptyText="No tags yet. Add tags from a query's row menu." />
            </FilterSection>
          </FilterPanel>
        )}

        <div className="min-w-0 flex-1">
          {view === "list" && (
            <TableMinWidth columns={cols} min={240}>
              <Table columns={cols} rows={items ?? []} rowKey={(q) => q.id} loading={loading} empty={empty} selectedKey={selectedId}
                onRowClick={(q) => setSelectedId(q.id)} sort={sort === "relevance" ? null : { key: sort, dir }}
                onSort={(s) => { if (s.key === sort) setDir(s.dir); else { setSort(s.key as SortKey); setDir(s.key === "name" ? "asc" : "desc"); } }} />
            </TableMinWidth>
          )}
          {view === "detail" && (
            loading ? <CardSkeletons /> : (
              <div className="grid gap-3 2xl:grid-cols-2">
                {(items ?? []).map((q) => (
                  <div key={q.id} onClick={() => setSelectedId(q.id)}
                    className={cx("cursor-pointer rounded-xl border bg-[var(--panel)] p-4 shadow-[var(--shadow-card)] hover:border-[var(--line-strong)] hover:bg-[var(--surface-3)]",
                      selectedId === q.id ? "border-[var(--accent-line)] bg-[var(--selected)]" : "border-[var(--line)]")}>
                    <div className="flex items-center gap-2.5">
                      <IconTile icon={<FileCode />} hue="cyan" size="sm" />
                      <Link href={`/sql?saved=${q.id}`} onClick={(e) => e.stopPropagation()} className="min-w-0 truncate font-semibold hover:text-[var(--link)] hover:underline">{q.name}</Link>
                      <UsageBars runs={q.usage} />
                      {q.favorite && <Star size={14} className="shrink-0 fill-[var(--warn)] text-[var(--warn)]" aria-label="Favorite" />}
                    </div>
                    <div className="mono mt-2 line-clamp-2 rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] px-3 py-2 text-[12px] leading-[18px] text-[var(--muted)] [overflow-wrap:anywhere]">{q.statement.replace(/\s+/g, " ") || "Empty statement"}</div>
                    <div className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[var(--muted)]">
                      <OwnerCell owner={q.owner} />
                      <span title={fullDate(q.updated_at)}>Modified {timeAgo(q.updated_at)}</span>
                      <TagBadges tags={q.tags} max={q.tags.length} wrap />
                    </div>
                  </div>
                ))}
                {items && items.length === 0 && <div className="2xl:col-span-2">{empty}</div>}
              </div>
            )
          )}
        </div>
      </div>

      {dialog?.kind === "rename" && (
        <NameDialog title="Rename query" label="Name" initial={dialog.q.name} confirmLabel="Rename" onClose={() => setDialog(null)} onConfirm={(name) => patch(dialog.q, { name }, "Query renamed")} />
      )}
      {dialog?.kind === "clone" && (
        <NameDialog title="Clone query" label="Name of the copy" initial={`${dialog.q.name} (copy)`.slice(0, 200)} confirmLabel="Clone" onClose={() => setDialog(null)}
          onConfirm={async (name) => {
            const { q } = dialog;
            await api(`/api/workspace/items/query/${q.id}/clone`, { method: "POST", body: JSON.stringify({ name }) });
            toast.success("Query cloned");
            refresh();
          }} />
      )}
      {dialog?.kind === "tags" && (
        <TagsDialog name={dialog.q.name} initial={dialog.q.tags} suggestions={data?.tags ?? []} onClose={() => setDialog(null)} onSave={(t) => patch(dialog.q, { tags: t }, "Tags saved")} />
      )}
      {dialog?.kind === "delete" && (
        <ConfirmDialog title="Move query to trash" confirmLabel="Move to trash" onClose={() => setDialog(null)}
          onConfirm={async () => {
            await api(`/api/queries/${dialog.q.id}`, { method: "DELETE" });
            toast.success("Query moved to trash");
            if (selectedId === dialog.q.id) setSelectedId(null);
            refresh();
          }}>
          Move <strong>{dialog.q.name}</strong> to the workspace Trash? You can restore it from there. Alerts based on it report an error while it is in the trash.
        </ConfirmDialog>
      )}
      {dialog?.kind === "summary" && <SummaryDialog queryId={dialog.q.id} name={dialog.q.name} onClose={() => setDialog(null)} />}
    </ListLayout>
  );
}
