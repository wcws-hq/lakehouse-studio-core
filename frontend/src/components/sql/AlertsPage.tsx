// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Bell, BellRing, CircleCheck, CircleHelp, Info, MoreVertical, Plus, Share2, Star, TriangleAlert } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useAuth, useCanChange } from "@/components/auth/session";
import { Button, Chip, EmptyState, IconButton, IconTile, Menu, PageHeader, SearchInput, Table, cx, hueColor, toast, type Column, type Hue } from "@/components/shell";
import { ownerLabel } from "@/components/workspace/privacy";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { ObjectAccessDialog } from "@/components/rbac/ObjectAccessDialog";
import { CURRENT_USER, describeCondition, fullDate, timeAgo } from "./format";
import { ConfirmDialog } from "./lists/Dialogs";
import { StateBadge, STATE_HUE, STATE_LABEL, scheduleText } from "./lists/AlertParts";
import { CheckRow, ColumnMenu, DetailsPanel, Fact, Facts, FavoriteStar, FilterPanel, FilterSection, FilterToggle, ListLayout, ListToolbar, LoadError, OwnerCell, PanelSection, RadioRow, ROW_REVEAL, RowButton, SortMenu, TableMinWidth, type SortDir } from "./lists/ListParts";
import type { Alert } from "./lists/types";
import { usePersisted } from "./lists/usePersisted";
import type { AlertState } from "./types";

const POLL_MS = 5000;
type Within = "" | "24h" | "7d" | "30d";
type SortKey = "name" | "created" | "modified";
const SORTS: { value: SortKey; label: string }[] = [{ value: "name", label: "Name" }, { value: "created", label: "Created at" }, { value: "modified", label: "Modified" }];
const PICKABLE = [{ key: "state", label: "State" }, { key: "schedule", label: "Schedule" }, { key: "created", label: "Created" }, { key: "owner", label: "Owner" }, { key: "condition", label: "Condition" }, { key: "query", label: "Query" }, { key: "evaluated", label: "Last evaluated" }];
const DEFAULT_COLUMNS = ["state", "schedule", "created", "owner"];
const STATES: AlertState[] = ["TRIGGERED", "ERROR", "OK", "UNKNOWN"];
const STATE_ICON: Record<AlertState, ReactNode> = { TRIGGERED: <BellRing />, ERROR: <TriangleAlert />, OK: <CircleCheck />, UNKNOWN: <CircleHelp /> };
const WITHIN: { value: Exclude<Within, "">; label: string }[] = [{ value: "24h", label: "Within 24 hours" }, { value: "7d", label: "Within 7 days" }, { value: "30d", label: "Within 30 days" }];

/** Counts per state; choosing one filters the list, choosing it again clears the filter. */
function StateTiles({ counts, value, onChange }: { counts: Record<AlertState, number>; value: AlertState | ""; onChange: (s: AlertState | "") => void }) {
  return (
    <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-4">
      {STATES.map((s) => {
        const hue: Hue = STATE_HUE[s];
        const on = value === s;
        return (
          <button key={s} type="button" aria-pressed={on} onClick={() => onChange(on ? "" : s)}
            className={cx("flex cursor-pointer items-center gap-3 rounded-xl border bg-[var(--panel)] px-4 py-3 text-left shadow-[var(--shadow-card)] hover:border-[var(--line-strong)] hover:bg-[var(--surface-3)]",
              on ? "border-[var(--accent-line)] bg-[var(--selected)]" : "border-[var(--line)]")}>
            <IconTile icon={STATE_ICON[s]} hue={hue} glow={on} />
            <span className="min-w-0">
              <span className="block text-[22px] font-semibold leading-7 tabular-nums" style={{ color: counts[s] > 0 ? hueColor(hue) : undefined }}>{counts[s]}</span>
              <span className="block text-[12px] text-[var(--muted)]">{STATE_LABEL[s]}</span>
            </span>
          </button>
        );
      })}
    </div>
  );
}

export default function AlertsPage() {
  const router = useRouter();
  const params = useSearchParams();
  const { status } = useAuth();
  const canChange = useCanChange();
  const newQueryId = params.get("new");
  const createRequested = params.get("create") === "1";
  const [alerts, setAlerts] = useState<Alert[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [mineOnly, setMineOnly] = useState(false);
  const [favorited, setFavorited] = useState(false);
  const [within, setWithin] = useState<Within>("");
  const [state, setState] = useState<AlertState | "">("");
  const [panelOpen, setPanelOpen] = useState(false);
  const [sort, setSort] = useState<SortKey>("created");
  const [dir, setDir] = useState<SortDir>("desc");
  const [columns, setColumns] = usePersisted<string[]>("ls-alerts-columns", DEFAULT_COLUMNS);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Alert | null>(null);
  const [sharing, setSharing] = useState<Alert | null>(null);
  const [reload, setReload] = useState(0);

  // Alerts created before owners were recorded say "me"; with sign-in off that is the same person as the signed-in workspace owner.
  const meNames = status.mode === "disabled" ? [status.user?.username ?? CURRENT_USER, CURRENT_USER] : [status.user?.username ?? CURRENT_USER];

  // Entry points that used to open a dialog: ?new=<queryId> (from the SQL editor) and ?create=1 (New menu).
  useEffect(() => {
    if (newQueryId !== null) router.replace(`/alerts/edit?query=${encodeURIComponent(newQueryId)}`);
    else if (createRequested) router.replace("/alerts/edit");
  }, [newQueryId, createRequested, router]);

  useEffect(() => {
    let cancelled = false;
    const load = () => {
      const sp = new URLSearchParams();
      if (search.trim()) sp.set("search", search.trim());
      if (favorited) sp.set("favorite", "true");
      if (within === "24h") sp.set("modified_within_days", "1");
      if (within === "7d") sp.set("modified_within_days", "7");
      if (within === "30d") sp.set("modified_within_days", "30");
      api<Alert[]>(`/api/alerts?${sp}`)
        .then((a) => { if (!cancelled) { setAlerts(a); setError(null); } })
        .catch((e: Error) => { if (!cancelled) setError(e.message); });
    };
    const first = setTimeout(load, 200);
    const poll = setInterval(load, POLL_MS);
    return () => { cancelled = true; clearTimeout(first); clearInterval(poll); };
  }, [search, favorited, within, reload]);

  const refresh = useCallback(() => setReload((n) => n + 1), []);
  const activeFilters = (mineOnly ? 1 : 0) + (favorited ? 1 : 0) + (within !== "" ? 1 : 0) + (state !== "" ? 1 : 0);
  const filtered = search.trim() !== "" || activeFilters > 0;
  const clearFilters = () => { setSearch(""); setMineOnly(false); setFavorited(false); setWithin(""); setState(""); };

  const base = alerts?.filter((a) => !mineOnly || meNames.includes(a.owner));
  const counts = { UNKNOWN: 0, OK: 0, TRIGGERED: 0, ERROR: 0 } satisfies Record<AlertState, number>;
  base?.forEach((a) => { counts[a.state] += 1; });
  const sorted = base && base.filter((a) => state === "" || a.state === state).sort((a, b) => {
    const cmp = sort === "name" ? a.name.localeCompare(b.name) : sort === "created" ? a.created_at.localeCompare(b.created_at) : a.updated_at.localeCompare(b.updated_at);
    return dir === "asc" ? cmp : -cmp;
  });
  const selected = alerts?.find((a) => a.id === selectedId) ?? null;

  async function toggleFavorite(a: Alert) {
    try {
      await api(`/api/alerts/${a.id}`, { method: "PATCH", body: JSON.stringify({ favorite: !a.favorite }) });
      refresh();
    } catch (e) { toast.error(e); }
  }

  const cols: Column<Alert>[] = [
    {
      key: "name", header: "Name", sortable: true,
      cell: (a) => (
        <span className="flex min-w-0 items-center gap-2.5">
          <IconTile icon={<Bell />} hue={STATE_HUE[a.state]} size="sm" />
          <Link href={`/alerts/detail?id=${a.id}`} onClick={(e) => e.stopPropagation()} title={a.name} className="min-w-0 truncate font-medium hover:text-[var(--link)] hover:underline">{a.name || "Untitled alert"}</Link>
        </span>
      ),
    },
    ...(columns.includes("state") ? [{ key: "state", header: "State", width: "120px", cell: (a: Alert) => <StateBadge state={a.state} /> }] : []),
    ...(columns.includes("schedule") ? [{ key: "schedule", header: "Schedule", width: "190px", cell: (a: Alert) => <span className={a.schedule_cron === null ? "text-[var(--faint)]" : undefined}>{scheduleText(a.schedule_cron, a.schedule_timezone, a.paused)}</span> }] : []),
    ...(columns.includes("condition") ? [{ key: "condition", header: "Condition", width: "210px", cell: (a: Alert) => <span className="mono text-[12px]">{describeCondition(a)}</span> }] : []),
    ...(columns.includes("query") ? [{ key: "query", header: "Query", width: "200px", cell: (a: Alert) => (a.query_name === null ? <span className="text-[var(--err)]">Deleted query</span> : <Link href={`/sql?saved=${a.query_id}`} onClick={(e) => e.stopPropagation()} className="hover:text-[var(--link)] hover:underline">{a.query_name}</Link>) }] : []),
    ...(columns.includes("created") ? [{ key: "created", header: "Created", width: "130px", sortable: true, cell: (a: Alert) => <span className="text-[var(--muted)]" title={fullDate(a.created_at)}>{timeAgo(a.created_at)}</span> }] : []),
    ...(columns.includes("evaluated") ? [{ key: "evaluated", header: "Last evaluated", width: "150px", cell: (a: Alert) => <span className="text-[var(--muted)]" title={a.last_evaluated_at ? fullDate(a.last_evaluated_at) : undefined}>{timeAgo(a.last_evaluated_at)}</span> }] : []),
    ...(columns.includes("owner") ? [{ key: "owner", header: "Owner", width: "170px", cell: (a: Alert) => <OwnerCell owner={a.owner} /> }] : []),
    {
      key: "actions", width: "108px", align: "right",
      header: <ColumnMenu columns={PICKABLE} visible={columns} onChange={setColumns} />,
      cell: (a) => (
        <span className="inline-flex items-center justify-end">
          <RowButton label={a.favorite ? "Remove from favorites" : "Favorite"} pinned={a.favorite} onClick={() => void toggleFavorite(a)} icon={<FavoriteStar on={a.favorite} />} />
          <RowButton label="Preview" icon={<Info />} onClick={() => setSelectedId(a.id)} />
          <span onClick={(e) => e.stopPropagation()}>
            <Menu align="end" items={[{ label: "Open", href: `/alerts/detail?id=${a.id}` }, ...(a.my_level === "CAN_MANAGE" ? [{ label: "Edit", href: `/alerts/edit?id=${a.id}` }] : []), { label: "Share", icon: <Share2 />, onSelect: () => setSharing(a) }, ...(a.my_level === "CAN_MANAGE" ? [{ type: "separator" as const }, { label: "Move to trash", danger: true, onSelect: () => setDeleting(a) }] : [])]}
              trigger={<IconButton label="More actions" icon={<MoreVertical />} size="sm" tooltip={false} className={ROW_REVEAL} />} />
          </span>
        </span>
      ),
    },
  ];

  const empty = error ? null : (
    filtered
      ? <EmptyState art="search" title="No alerts match" description="Try a different keyword or clear the filters." action={<Button onClick={clearFilters}>Clear filters</Button>} />
      : <EmptyState art="list" title="No alerts yet" description="An alert runs a saved query on a schedule and tells you when a value crosses a line." action={canChange ? <Button variant="primary" icon={<Plus />} href="/alerts/edit">Create alert</Button> : undefined} />
  );

  return (
    <ListLayout panel={selected && <AlertPanel a={selected} onClose={() => setSelectedId(null)} onFavorite={() => void toggleFavorite(selected)} onShare={() => setSharing(selected)} onDelete={() => setDeleting(selected)} />}>
      <PageHeader icon={<Bell />} iconHue="amber" title="Alerts" description="Watch a value in a saved query and get told when it crosses a line."
        actions={<><FeedbackLink area="Alerts" /><Button variant="primary" icon={<Plus />} href="/alerts/edit" disabled={!canChange} title={canChange ? undefined : READ_ONLY_REASON}>Create alert</Button></>} />

      <StateTiles counts={counts} value={state} onChange={setState} />

      <ListToolbar
        filters={(
          <>
            <SearchInput value={search} onValueChange={setSearch} placeholder="Search alerts" aria-label="Search alerts" wrapperClassName="w-[280px]" />
            <FilterToggle open={panelOpen} count={activeFilters} onToggle={() => setPanelOpen(!panelOpen)} />
            <Chip selected={mineOnly} onClick={() => setMineOnly(!mineOnly)}>Owned by me</Chip>
            <Chip selected={within === "7d"} onClick={() => setWithin(within === "7d" ? "" : "7d")}>Modified this week</Chip>
            <Chip selected={favorited} icon={<Star className={cx(favorited && "fill-current")} />} onClick={() => setFavorited(!favorited)}>Favorited</Chip>
          </>
        )}
        controls={(
          <>
            {sorted && <span className="mr-1 text-[var(--muted)]">{sorted.length} {sorted.length === 1 ? "alert" : "alerts"}</span>}
            <SortMenu options={SORTS} value={sort} dir={dir} onChange={(v, d) => { setSort(v); setDir(d); }} />
          </>
        )} />

      {error && <LoadError message={error} onRetry={() => { setError(null); refresh(); }} />}

      <div className="flex items-start gap-4">
        {panelOpen && (
          <FilterPanel onClear={filtered ? clearFilters : undefined}>
            <FilterSection title="Owner" first>
              <CheckRow checked={mineOnly} onChange={setMineOnly}>Me ({status.user?.username ?? CURRENT_USER})</CheckRow>
            </FilterSection>
            <FilterSection title="Status">
              <CheckRow checked={favorited} onChange={setFavorited}><Star />Favorited</CheckRow>
              {STATES.map((s) => <CheckRow key={s} checked={state === s} onChange={(v) => setState(v ? s : "")}>{STATE_LABEL[s]}</CheckRow>)}
            </FilterSection>
            <FilterSection title="Last modified">
              {WITHIN.map((w) => <RadioRow key={w.value} checked={within === w.value} onChange={() => setWithin(within === w.value ? "" : w.value)}>{w.label}</RadioRow>)}
            </FilterSection>
          </FilterPanel>
        )}
        <div className="min-w-0 flex-1">
          <TableMinWidth columns={cols} min={220}>
            <Table columns={cols} rows={sorted ?? []} rowKey={(a) => a.id} loading={!sorted && !error} empty={empty} selectedKey={selectedId}
              onRowClick={(a) => setSelectedId(a.id)} sort={{ key: sort, dir }}
              onSort={(s) => { if (s.key === sort) setDir(s.dir); else { setSort(s.key as SortKey); setDir(s.key === "name" ? "asc" : "desc"); } }} />
          </TableMinWidth>
        </div>
      </div>

      {deleting && (
        <ConfirmDialog title="Move alert to trash" confirmLabel="Move to trash" onClose={() => setDeleting(null)}
          onConfirm={async () => {
            await api(`/api/alerts/${deleting.id}`, { method: "DELETE" });
            toast.success("Alert moved to trash");
            if (selectedId === deleting.id) setSelectedId(null);
            refresh();
          }}>
          Move <strong>{deleting.name}</strong> to the trash? It stops running. You can restore it from Trash in the workspace.
        </ConfirmDialog>
      )}
      {sharing && <ObjectAccessDialog open kind="alert" objectId={sharing.id} title={sharing.name} canEdit={sharing.my_level === "CAN_MANAGE"} onChanged={refresh} onClose={() => setSharing(null)} />}
    </ListLayout>
  );
}

function AlertPanel({ a, onClose, onFavorite, onShare, onDelete }: { a: Alert; onClose: () => void; onFavorite: () => void; onShare: () => void; onDelete: () => void }) {
  return (
    <DetailsPanel label="Alert details" heading="Alert details" onClose={onClose}>
      <div className="mt-3 flex items-start gap-3">
        <IconTile icon={<Bell />} hue={STATE_HUE[a.state]} size="lg" glow />
        <div className="min-w-0 flex-1 text-[16px] font-semibold leading-6 [overflow-wrap:anywhere]">
          {a.name || "Untitled alert"}
          <button type="button" aria-label={a.favorite ? "Remove from favorites" : "Add to favorites"} onClick={onFavorite} className="ml-2 inline-flex cursor-pointer align-middle text-[var(--muted)] hover:text-[var(--text)]">
            <FavoriteStar on={a.favorite} />
          </button>
        </div>
      </div>
      <PanelSection title="About this alert">
        <Facts>
          <Fact label="State"><StateBadge state={a.state} /></Fact>
          <Fact label="Condition"><span className="mono text-[12px]">{describeCondition(a)}</span></Fact>
          <Fact label="Query">{a.query_name ?? <span className="text-[var(--err)]">Deleted query</span>}</Fact>
          <Fact label="Schedule">{scheduleText(a.schedule_cron, a.schedule_timezone, a.paused)}</Fact>
          <Fact label="Notifies">{a.destination_count === 0 ? <span className="text-[var(--muted)]">Nobody yet</span> : `${a.destination_count} ${a.destination_count === 1 ? "destination" : "destinations"}`}</Fact>
          <Fact label="Owner">{ownerLabel(a.owner)}</Fact>
          <Fact label="Created">{fullDate(a.created_at)}</Fact>
        </Facts>
      </PanelSection>
      <div className="mt-5 flex gap-2">
        <Button variant="primary" href={`/alerts/detail?id=${a.id}`} className="flex-1">Open</Button>
        <Button icon={<Share2 />} onClick={onShare}>Share</Button>
        {a.my_level === "CAN_MANAGE" && <Button variant="danger" onClick={onDelete}>Move to trash</Button>}
      </div>
    </DetailsPanel>
  );
}
