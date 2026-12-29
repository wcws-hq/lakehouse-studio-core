// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AppWindow, Check, ChevronDown, ExternalLink, MoreVertical, Play, Plus, RefreshCw, Square, Star, Trash2, X } from "lucide-react";
import { api, API } from "@/app/lib";
import { Button, Chip, Dialog, EmptyState, IconButton, Menu, Page, PageHeader, Popover, SearchInput, Table, buttonClass, cx, toast, type Column, type SortState } from "@/components/shell";
import { OwnerChip } from "@/components/workspace/BrowserShared";
import { ErrorBanner, formatDate } from "@/components/workspace/ui";
import { BUILD_APPS_REASON, useCanBuildApps, usePolled } from "./hooks";
import { BuildNotice, ComputeStatus, FrameworkTile } from "./parts";
import { COMPUTE_STATE, KIND_LABEL, isActive, type AppInfo, type AppStatus } from "./types";

type Option = { value: string; label: ReactNode; text?: string };

const STATUS_OPTIONS: Option[] = [
  { value: "any", label: "Any" },
  ...(["running", "starting", "stopped", "crashed"] as const).map((s) => ({ value: s, label: COMPUTE_STATE[s].label })),
];
const UPDATED_OPTIONS: Option[] = [
  { value: "any", label: "Any" }, { value: "day", label: "Last day" }, { value: "week", label: "Last week" },
  { value: "month", label: "Last month" }, { value: "year", label: "Last year" },
];
const ACTION_PROGRESS: Record<string, string> = { start: "Starting", stop: "Stopping", restart: "Restarting" };
const WINDOW_MS: Record<string, number> = { day: 864e5, week: 7 * 864e5, month: 30 * 864e5, year: 365 * 864e5 };

/** Outlined filter button that opens a single-choice list; optionally with a search box and a clear button. */
function FilterSelect({ label, value, options, onChange, searchable, clearable }:
  { label: string; value: string; options: Option[]; onChange: (v: string) => void; searchable?: boolean; clearable?: boolean }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const anchor = useRef<HTMLButtonElement>(null);
  const selected = options.find((o) => o.value === value);
  const active = value !== "any";
  const shown = searchable && q ? options.filter((o) => o.value === "any" || `${o.value} ${o.text ?? ""}`.toLowerCase().includes(q.toLowerCase())) : options;
  const text = active ? <>{label}: {selected?.text ?? selected?.label ?? value}</> : label;
  return (
    <>
      <button ref={anchor} type="button" aria-haspopup="listbox" aria-expanded={open} onClick={() => { setOpen((o) => !o); setQ(""); }}
        className={cx(buttonClass("default", "md", "gap-1.5 pr-2"), (open || active) && "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]")}>
        <span className="inline-flex items-center gap-1">{text}</span>
        {clearable && active && (
          <span role="button" tabIndex={0} aria-label={`Clear ${label} filter`} className="flex text-[var(--muted)] hover:text-[var(--text)]"
            onClick={(e) => { e.stopPropagation(); onChange("any"); setOpen(false); }}
            onKeyDown={(e) => { if (e.key === "Enter") { e.stopPropagation(); onChange("any"); } }}><X size={14} /></span>
        )}
        <ChevronDown size={16} className={cx("text-[var(--muted)] transition-transform", open && "rotate-180")} />
      </button>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} ignore={[anchor]} style={{ minWidth: 240 }} className="py-1">
        {searchable && (
          <div className="px-3 pb-2 pt-2">
            <SearchInput value={q} onValueChange={setQ} placeholder="Search" autoFocus wrapperClassName="w-full" aria-label={`Search ${label}`} />
          </div>
        )}
        <div role="listbox" aria-label={label}>
          {shown.map((o) => (
            <div key={o.value} role="option" aria-selected={o.value === value} tabIndex={0}
              onClick={() => { onChange(o.value); setOpen(false); }}
              onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onChange(o.value); setOpen(false); } }}
              className={cx("flex h-8 cursor-pointer items-center gap-2 px-3 outline-none hover:bg-[var(--hover)] focus:bg-[var(--hover)]", o.value === value && "bg-[var(--nav-active)]")}>
              <span className="flex size-4 shrink-0 items-center">{o.value === value && <Check size={16} className="text-[var(--accent-text)]" />}</span>
              <span className="min-w-0 flex-1 truncate">{o.label}</span>
            </div>
          ))}
          {shown.length === 0 && <div className="px-3 py-2 text-[var(--muted)]">No matches</div>}
        </div>
      </Popover>
    </>
  );
}

export default function AppsPage() {
  const router = useRouter();
  const apps = usePolled<{ items: AppInfo[] }>("/api/apps", 3000);
  const canBuild = useCanBuildApps();
  const me = usePolled<{ username: string }>("/api/auth/me", 3_600_000).data?.username ?? null;
  const [text, setText] = useState("");
  const [creator, setCreator] = useState<string | null>("me"); // "me" until the user is known, null is Any
  const [status, setStatus] = useState("any");
  const [updated, setUpdated] = useState("any");
  const [since, setSince] = useState(0); // cutoff in epoch ms, taken when the window is picked
  const [favorites, setFavorites] = useState(false);
  const [sort, setSort] = useState<SortState>({ key: "name", dir: "asc" });
  const [deleting, setDeleting] = useState<AppInfo | null>(null);
  const [pending, setPending] = useState<Record<string, boolean>>({});
  const busy = useRef(new Set<string>()); // state is stale within one event tick, so a double click on an app needs its own guard
  const [refreshing, setRefreshing] = useState(false);

  // Apps made before creators were recorded carry the creator "me"; they belong to the signed-in user.
  const isMine = (c: string) => c === "me" || c === me;
  const all = apps.data?.items;
  const creators = useMemo(() => [...new Set([...(me ? [me] : []), ...(all ?? []).map((a) => (isMine(a.created_by) && me ? me : a.created_by))])], [all, me]);  // eslint-disable-line react-hooks/exhaustive-deps
  const creatorOptions: Option[] = [{ value: "any", label: "Any" }, ...creators.map((c) => ({ value: c, text: c === me ? "Me" : c, label: <OwnerChip name={c === me ? "Me" : c} /> }))];
  const creatorValue = creator === null ? "any" : creator === "me" && me ? me : creator;

  const items = useMemo(() => {
    const q = text.trim().toLowerCase();
    const cutoff = since;
    const rows = (all ?? []).filter((a) => {
      if (creatorValue !== "any" && !(creatorValue === a.created_by || (isMine(a.created_by) && creatorValue === me))) return false;
      if (status !== "any" && a.status !== (status as AppStatus)) return false;
      if (cutoff && a.updated_at < cutoff) return false;
      if (favorites && !a.starred) return false;
      return !q || a.name.toLowerCase().includes(q) || a.description.toLowerCase().includes(q) || a.created_by.toLowerCase().includes(q);
    });
    const dir = sort.dir === "asc" ? 1 : -1;
    const key = (a: AppInfo): string | number => (sort.key === "updated" ? a.updated_at : sort.key === "creator" ? a.created_by : sort.key === "compute" ? a.status : a.name.toLowerCase());
    return rows.sort((a, b) => (key(a) < key(b) ? -dir : key(a) > key(b) ? dir : 0));
  }, [all, creatorValue, status, since, favorites, text, sort, me]);  // eslint-disable-line react-hooks/exhaustive-deps

  async function run(app: AppInfo, fn: () => Promise<unknown>, done: string) {
    if (busy.current.has(app.id)) return;
    busy.current.add(app.id);
    setPending((p) => ({ ...p, [app.id]: true }));
    try { await fn(); apps.reload(); toast.success(done); } catch (e) { toast.error(e); } finally { busy.current.delete(app.id); setPending((p) => ({ ...p, [app.id]: false })); }
  }
  const post = (app: AppInfo, action: string) => run(app, () => api(`/api/apps/${app.id}/${action}`, { method: "POST" }), `${ACTION_PROGRESS[action]} ${app.name}`);
  const toggleStar = (app: AppInfo) => run(app, () => api(`/api/apps/${app.id}`, { method: "PATCH", body: JSON.stringify({ starred: !app.starred }) }), app.starred ? `Removed ${app.name} from favorites` : `Added ${app.name} to favorites`);

  async function confirmDelete() {
    const app = deleting;
    if (!app) return;
    setDeleting(null);
    await run(app, () => api(`/api/apps/${app.id}`, { method: "DELETE" }), `Deleted ${app.name}`);
  }

  function refresh() {
    setRefreshing(true);
    apps.reload();
    setTimeout(() => setRefreshing(false), 600);
  }

  const noneYet = all !== undefined && all.length === 0;
  function clearFilters() {
    setText(""); setCreator(null); setStatus("any"); setUpdated("any"); setSince(0); setFavorites(false);
  }

  const columns: Column<AppInfo>[] = [
    {
      key: "star", header: <span className="sr-only">Favorite</span>, width: "52px", cell: (a) => (
        <span onClick={(e) => e.stopPropagation()}>
          <IconButton size="sm" label={a.starred ? "Remove from favorites" : "Add to favorites"} icon={<Star className={a.starred ? "fill-[var(--warn)] text-[var(--warn)]" : undefined} />}
            onClick={() => toggleStar(a)} disabled={pending[a.id]} />
        </span>
      ),
    },
    {
      key: "name", header: "Name", sortable: true, cell: (a) => (
        <div className="flex min-w-0 items-center gap-2.5 py-0.5">
          <FrameworkTile kind={a.kind} size="sm" />
          <div className="min-w-0">
            <Link href={`/apps/${a.id}`} className="block truncate font-medium text-[var(--link)] hover:underline" title={`${a.name} (${KIND_LABEL[a.kind]})`} onClick={(e) => e.stopPropagation()}>{a.name}</Link>
            {a.description && <div className="truncate text-[12px] leading-4 text-[var(--muted)]" title={a.description}>{a.description}</div>}
          </div>
        </div>
      ),
    },
    { key: "compute", header: "Status", width: "112px", sortable: true, cell: (a) => <ComputeStatus status={a.status} /> },
    { key: "creator", header: "Creator", width: "16%", sortable: true, cell: (a) => <OwnerChip name={isMine(a.created_by) && me ? me : a.created_by} /> },
    { key: "updated", header: "Last update", width: "172px", sortable: true, cell: (a) => <span className="text-[var(--muted)]">{formatDate(a.updated_at)}</span> },
    {
      key: "actions", header: "Actions", width: "120px", cell: (a) => (
        <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          {!a.can_manage ? null : isActive(a)
            ? <IconButton size="sm" label="Stop" icon={<Square />} onClick={() => post(a, "stop")} disabled={pending[a.id]} className="hover:text-[var(--err)]" />
            : <IconButton size="sm" label={canBuild ? "Start" : BUILD_APPS_REASON} icon={<Play />} onClick={() => post(a, "start")} disabled={pending[a.id] || !canBuild} className="hover:text-[var(--ok)]" />}
          {a.status === "running"
            ? <a href={`${API}${a.proxy_path}`} target="_blank" rel="noreferrer" aria-label={`Open ${a.name}`} title="Open app"
                className="inline-flex size-6 items-center justify-center rounded text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]"><ExternalLink size={16} /></a>
            : <span title="Start the app to open it" className="inline-flex size-6 items-center justify-center text-[var(--muted)] opacity-45"><ExternalLink size={16} /></span>}
          {a.can_manage && <Menu align="end" trigger={<IconButton size="sm" label={`More actions for ${a.name}`} icon={<MoreVertical />} />}
            items={[
              { label: "Deploy", icon: <Play />, onSelect: () => router.push(`/apps/${a.id}?deploy=1`), disabled: !canBuild, description: canBuild ? undefined : "Needs apps.create" },
              { label: "Restart", icon: <RefreshCw />, onSelect: () => post(a, "restart"), disabled: !canBuild, description: canBuild ? undefined : "Needs apps.create" },
              { type: "separator" },
              { label: "Delete", icon: <Trash2 />, danger: true, onSelect: () => setDeleting(a) },
            ]} />}
        </div>
      ),
    },
  ];

  return (
    <Page>
      <PageHeader icon={<AppWindow />} iconHue="emerald" title="Apps"
        description="Streamlit, FastAPI and Flask apps that run next to your data."
        actions={(
          <>
            <IconButton label="Refresh" icon={<RefreshCw className={cx(refreshing && "animate-spin")} />} onClick={refresh} />
            <Button variant="primary" icon={<Plus />} href="/apps/create" disabled={!canBuild} title={canBuild ? undefined : BUILD_APPS_REASON}>Create app</Button>
          </>
        )} />
      {!canBuild && <BuildNotice className="mb-3" />}

      <div className="flex flex-wrap items-center gap-2">
        <SearchInput value={text} onValueChange={setText} placeholder="Filter by keyword" wrapperClassName="w-[300px]" aria-label="Filter by keyword" />
        <FilterSelect label="Creator" value={creatorValue} options={creatorOptions} onChange={(v) => setCreator(v === "any" ? null : v)} searchable clearable />
        <FilterSelect label="Status" value={status} options={STATUS_OPTIONS} onChange={setStatus} />
        <FilterSelect label="Last updated" value={updated} options={UPDATED_OPTIONS} onChange={(v) => { setUpdated(v); setSince(v === "any" ? 0 : Date.now() - WINDOW_MS[v]); }} />
        <Chip selected={favorites} icon={<Star />} onClick={() => setFavorites((v) => !v)}>Favorites</Chip>
      </div>

      <div className="mt-4 flex h-6 items-center gap-4 text-[var(--muted)]">
        <span>Showing {items.length} of {all?.length ?? 0} apps</span>
        <Button variant="link" onClick={clearFilters}>Clear filters</Button>
      </div>

      {all && apps.error && <div className="mt-3"><ErrorBanner message={apps.error} /></div>}

      <Table columns={columns} rows={items} rowKey={(a) => a.id} sort={sort} onSort={setSort} loading={!all && !apps.error} error={!all ? apps.error : null}
        onRowClick={(a) => router.push(`/apps/${a.id}`)} className="mt-3"
        empty={!noneYet ? (
          <EmptyState art="search" title="No apps match your filters" description="Try another keyword or clear the filters."
            action={<Button onClick={clearFilters}>Clear filters</Button>} />
        ) : (
          <EmptyState art="list" title="No apps yet" description="Create a Streamlit, FastAPI or Flask app from a template or from your own Git repository. It runs on this machine next to your data."
            action={<Button variant="primary" icon={<Plus />} href="/apps/create" disabled={!canBuild} title={canBuild ? undefined : BUILD_APPS_REASON}>Create app</Button>} />
        )} />

      {deleting && (
        <Dialog title="Delete app" onClose={() => setDeleting(null)} footer={(
          <>
            <Button onClick={() => setDeleting(null)}>Cancel</Button>
            <Button variant="danger" onClick={confirmDelete}>Delete</Button>
          </>
        )}>
          <p>Delete <strong>{deleting.name}</strong>? The process is stopped and its source files, logs and environment variables are removed. This cannot be undone.</p>
        </Dialog>
      )}
    </Page>
  );
}
