// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState, type CSSProperties } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ChevronDown, ChevronRight, DatabaseZap, ListChecks, Search } from "lucide-react";
import { READ_ONLY_REASON, useHasPermission } from "@/components/auth/session";
import { Badge, Button, EmptyState, IconTile, Input, Page, PageHeader, Popover, Skeleton, cx, hueColor, hueLine } from "@/components/shell";
import { StatusBadge, fmtAgo, useFetch } from "@/components/jobs/ui";
import { SOURCES, type Source } from "./connectors";
import { KIND_ICON, KIND_HUE } from "./kinds";
import { KIND_LABEL, type Capabilities, type PipelineSummary } from "./types";

type Entry = Source & { unavailable?: string; badge?: string };

function Tile({ s }: { s: Entry }) {
  const file = s.group === "files";
  const style = { "--tile-hue": hueColor(s.hue), "--tile-line": hueLine(s.hue) } as CSSProperties;
  const body = file ? (
    <div style={style} className={cx("relative flex h-[132px] flex-col gap-3 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)] transition-[transform,border-color,box-shadow] duration-150",
      s.unavailable ? "opacity-60" : "group-hover:-translate-y-0.5 group-hover:border-[var(--tile-line)] group-hover:shadow-[0_14px_36px_-18px_var(--tile-hue)]")}>
      <span aria-hidden className="absolute inset-x-0 top-0 h-px bg-[linear-gradient(90deg,transparent,var(--tile-hue),transparent)] opacity-70" />
      <span className="flex items-center gap-3">
        <IconTile icon={<s.icon />} hue={s.hue} size="lg" glow />
        <span className="min-w-0 flex-1 text-[14px] font-semibold leading-5">{s.title}</span>
        {s.unavailable ? <Badge>{s.badge ?? "Not installed"}</Badge> : <ChevronRight size={16} className="shrink-0 text-[var(--faint)] transition-transform group-hover:translate-x-0.5 group-hover:text-[var(--text)]" />}
      </span>
      <span className="text-[12px] leading-4 text-[var(--muted)]">{s.text}</span>
    </div>
  ) : (
    <div style={style} className={cx("flex h-[68px] items-center gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] px-4 shadow-[var(--shadow-card)] transition-[transform,border-color,box-shadow] duration-150",
      s.unavailable ? "opacity-60" : "group-hover:-translate-y-0.5 group-hover:border-[var(--tile-line)] group-hover:shadow-[0_12px_28px_-18px_var(--tile-hue)]")}>
      <IconTile icon={<s.icon />} hue={s.hue} size="md" />
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium leading-5">{s.title}</span>
        <span className="block truncate text-[12px] leading-4 text-[var(--muted)]">{s.text}</span>
      </span>
      {s.unavailable && <Badge>{s.badge ?? "Not installed"}</Badge>}
    </div>
  );
  if (s.unavailable) return <div title={s.unavailable}>{body}</div>;
  return <Link href={s.href} className="group block rounded-xl outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)]">{body}</Link>;
}

function SourceSearch({ value, onChange, entries }: { value: string; onChange: (v: string) => void; entries: Entry[] }) {
  const router = useRouter();
  const box = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [cursor, setCursor] = useState(0);
  const go = (s: Entry) => { if (!s.unavailable) router.push(s.href); };
  return (
    <div ref={box} className="w-[440px] max-w-full">
      <Input role="combobox" aria-expanded={open} aria-controls="ingest-source-list" aria-label="Search data sources" placeholder="Search data sources" value={value} autoComplete="off"
        wrapperClassName="w-full" leading={<Search />} trailing={<ChevronDown size={16} />}
        onChange={(e) => { onChange(e.target.value); setOpen(true); setCursor(0); }}
        onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setCursor((c) => Math.min(entries.length - 1, c + 1)); }
          else if (e.key === "ArrowUp") { e.preventDefault(); setCursor((c) => Math.max(0, c - 1)); }
          else if (e.key === "Enter" && entries[cursor]) { e.preventDefault(); go(entries[cursor]); }
          else if (e.key === "Escape") { if (open) { e.stopPropagation(); setOpen(false); } else onChange(""); }
        }} />
      <Popover anchorRef={box} open={open && entries.length > 0} onClose={() => setOpen(false)} matchWidth ignore={[box]} className="max-h-[320px] overflow-auto p-1">
        <div id="ingest-source-list" role="listbox" aria-label="Data sources">
          {entries.map((s, i) => (
            <div key={s.id} role="option" aria-selected={i === cursor} aria-disabled={!!s.unavailable} onMouseDown={(e) => { e.preventDefault(); go(s); }} onMouseEnter={() => setCursor(i)}
              className={cx("flex h-9 cursor-pointer items-center gap-2 rounded-md px-2", i === cursor && "bg-[var(--hover)]", s.unavailable && "cursor-not-allowed opacity-50")}>
              <IconTile icon={<s.icon />} hue={s.hue} size="sm" /><span className="flex-1 truncate">{s.title}</span>
              <span className="text-[12px] text-[var(--muted)]">{s.group === "files" ? "Files" : "Connector"}</span>
            </div>
          ))}
        </div>
      </Popover>
    </div>
  );
}

function RecentPipelines() {
  const list = useFetch<{ items: PipelineSummary[] }>("/api/ingestion/pipelines", 5000);
  const items = useMemo(() => [...(list.data?.items ?? [])].sort((a, b) => b.created_at - a.created_at).slice(0, 4), [list.data]);
  if (list.data && items.length === 0) return null;
  return (
    <section className="mt-8" aria-label="Recent pipelines">
      <div className="mb-2 flex items-center justify-between">
        <h2 className="text-[13px] font-semibold leading-5">Recent pipelines</h2>
        <Link href="/ingestion/pipelines" className="text-[13px] text-[var(--link)] hover:underline">View all</Link>
      </div>
      <ul className="divide-y divide-[var(--divider)] overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
        {!list.data && Array.from({ length: 3 }, (_, i) => <li key={i} className="flex h-12 items-center gap-3 px-4"><Skeleton className="size-8 rounded-lg" /><Skeleton className="h-3 w-48" /></li>)}
        {items.map((p) => {
          const Icon = KIND_ICON[p.kind];
          return (
            <li key={p.id}>
              <Link href={`/ingestion/pipelines/${p.id}`} className="flex h-12 items-center gap-3 px-4 hover:bg-[var(--hover)]">
                <IconTile icon={<Icon />} hue={KIND_HUE[p.kind]} size="md" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium leading-5">{p.name}</span>
                  <span className="block truncate text-[12px] leading-4 text-[var(--muted)]">{KIND_LABEL[p.kind]} to <span className="mono">{p.schema_name}.{p.table ?? "*"}</span></span>
                </span>
                {p.running ? <StatusBadge status="running" /> : p.last_run ? <><StatusBadge status={p.last_run.status} /><span className="w-16 text-right text-[12px] text-[var(--muted)]">{fmtAgo(p.last_run.started_at)}</span></> : <span className="text-[12px] text-[var(--muted)]">Never run</span>}
              </Link>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export default function AddDataPage() {
  const caps = useFetch<Capabilities>("/api/ingestion/capabilities");
  const canLoad = useHasPermission("catalog.write"); // every load creates a pipeline and a table; the server answers 403 otherwise
  const [query, setQuery] = useState("");
  const entries: Entry[] = useMemo(() => SOURCES.map((s): Entry => {
    if (!canLoad) return { ...s, unavailable: READ_ONLY_REASON, badge: "Read only" };
    const d = s.dialect ? caps.data?.dialects.find((x) => x.value === s.dialect) : undefined;
    return d && !d.available ? { ...s, unavailable: d.hint } : s;
  }), [caps.data, canLoad]);
  const q = query.trim().toLowerCase();
  const shown = entries.filter((s) => !q || `${s.title} ${s.text}`.toLowerCase().includes(q));
  const files = shown.filter((s) => s.group === "files");
  const connectors = shown.filter((s) => s.group === "connectors");
  const grid = "grid grid-cols-[repeat(auto-fill,minmax(270px,1fr))] gap-4";

  return (
    <Page>
      <PageHeader icon={<DatabaseZap />} iconHue="emerald" title="Add data"
        description="Connect a data source or upload a file. Every load is saved as a pipeline you can schedule and run again."
        actions={<Button icon={<ListChecks />} href="/ingestion/pipelines">Ingestion pipelines</Button>} />
      <SourceSearch value={query} onChange={setQuery} entries={shown} />
      {caps.error && <p role="alert" className="mt-4 text-[var(--err)]">Could not check which connectors are installed: {caps.error}</p>}

      {shown.length === 0 && <EmptyState art="search" title="No data source matches" description={`Nothing in the list matches "${query.trim()}".`} action={<Button onClick={() => setQuery("")}>Clear search</Button>} />}
      {files.length > 0 && (
        <section className="mt-6">
          <h2 className="mb-2 text-[13px] font-semibold leading-5">Files</h2>
          <div className={grid}>{files.map((s) => <Tile key={s.id} s={s} />)}</div>
        </section>
      )}
      {connectors.length > 0 && (
        <section className="mt-6">
          <h2 className="mb-2 text-[13px] font-semibold leading-5">Connectors</h2>
          <div className={grid}>{connectors.map((s) => <Tile key={s.id} s={s} />)}</div>
        </section>
      )}
      {!q && <RecentPipelines />}
    </Page>
  );
}
