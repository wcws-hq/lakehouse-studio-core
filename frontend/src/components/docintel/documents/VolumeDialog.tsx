// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { ChevronRight, File as FileIcon, Folder } from "lucide-react";
import { Button, Dialog, EmptyState, Field, Input, Select, Skeleton, Table, type Column } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { cat, enc, type VolumeEntry } from "@/components/catalog/api";
import { LoadError, fmtBytes, whenShort } from "../ui";
import { nameOfPath, precheck, type UploadRules } from "./useUploads";

type Listing = { path: string; entries: VolumeEntry[] };
type Tree = { catalogs: { name: string; schemas: { name: string; volumes: { name: string }[] }[] }[] };

/** `catalog.schema.volume/rel/path` split into the volume and the path inside it. Null when the text is not a volume path. */
function splitPath(raw: string): { volume: string; rel: string } | null {
  const text = raw.trim().replace(/^\/+/, "");
  const slash = text.indexOf("/");
  const head = slash < 0 ? text : text.slice(0, slash);
  if (!/^[^./\s]+\.[^./\s]+\.[^./\s]+$/.test(head)) return null;
  return { volume: head, rel: slash < 0 ? "" : text.slice(slash + 1).replace(/\/+$/, "") };
}

/** A catalog call whose result is keyed by its path, so the previous answer is never shown for a new path. */
function useCatalog<T>(path: string | null, tick: number) {
  const [state, setState] = useState<{ path: string; data: T | null; error: string | null } | null>(null);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    cat<T>(path).then((data) => { if (alive) setState({ path, data, error: null }); }).catch((e: Error) => { if (alive) setState({ path, data: null, error: e.message }); });
    return () => { alive = false; };
  }, [path, tick]);
  const current = path && state?.path === path ? state : null;
  return { data: current?.data ?? null, error: current?.error ?? null, loading: !!path && !current };
}

/**
 * Browse the catalog volumes and pick the files to add as documents (`POST /documents/register`, kind volume). `initial` is a
 * `catalog.schema.volume/path` handed over by a deep link: a folder opens in the browser, a file is selected.
 */
export function VolumeDialog({ rules, canRun, initial, onClose, onAdd }: {
  rules: UploadRules;
  canRun: boolean;
  initial: string | null;
  onClose: () => void;
  onAdd: (paths: string[]) => void;
}) {
  const start = useMemo(() => (initial ? splitPath(initial) : null), [initial]);
  const [tick, setTick] = useState(0);
  const tree = useCatalog<Tree>("/tree", tick);
  const volumes = useMemo(() => (tree.data?.catalogs ?? []).flatMap((c) => c.schemas.flatMap((s) => s.volumes.map((v) => `${c.name}.${s.name}.${v.name}`))), [tree.data]);
  const [chosen, setChosen] = useState<string | null>(start?.volume ?? null);
  const [dir, setDir] = useState(start?.rel ?? "");
  const [ready, setReady] = useState(!start?.rel);
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [typed, setTyped] = useState("");
  const [typedError, setTypedError] = useState<string | null>(null);
  const volume = chosen ?? volumes[0] ?? null;

  // A deep link may name a file instead of a folder: show its folder and select it.
  useEffect(() => {
    if (!start || !start.rel) return;
    let alive = true;
    cat<Listing>(`/volumes/${enc(start.volume.split(".")[0])}/${enc(start.volume.split(".")[1])}/${enc(start.volume.split(".")[2])}/files?path=${enc(start.rel)}`, { quiet: true })
      .then(() => { if (alive) setReady(true); })
      .catch((e: Error) => {
        if (!alive) return;
        if (e.message.includes("is a file")) {
          const parts = start.rel.split("/");
          setDir(parts.slice(0, -1).join("/"));
          setSelected(new Set([`${start.volume}/${start.rel}`]));
        } else setDir("");
        setReady(true);
      });
    return () => { alive = false; };
  }, [start]);

  const [c, s, v] = (volume ?? "..").split(".");
  const listing = useCatalog<Listing>(volume && ready ? `/volumes/${enc(c)}/${enc(s)}/${enc(v)}/files?path=${enc(dir)}` : null, tick);
  const entries = useMemo(() => listing.data?.entries ?? [], [listing.data]);
  const full = (e: VolumeEntry) => `${volume}/${[dir, e.name].filter(Boolean).join("/")}`;
  const usable = (e: VolumeEntry) => !e.is_dir && precheck(e.name, e.size, rules) === null;
  const files = entries.filter(usable);
  const allHere = files.length > 0 && files.every((e) => selected.has(full(e)));

  const toggle = (path: string) => setSelected((cur) => { const next = new Set(cur); if (!next.delete(path)) next.add(path); return next; });
  const toggleHere = () => setSelected((cur) => {
    const next = new Set(cur);
    for (const e of files) { if (allHere) next.delete(full(e)); else next.add(full(e)); }
    return next;
  });
  const addTyped = () => {
    const parts = splitPath(typed);
    const problem = !parts || !parts.rel ? "Write the path as catalog.schema.volume/folder/file.pdf" : precheck(nameOfPath(parts.rel), null, rules);
    if (problem || !parts) { setTypedError(problem); return; }
    setTypedError(null);
    setSelected((cur) => new Set(cur).add(`${parts.volume}/${parts.rel}`));
    setTyped("");
  };
  const submit = () => {
    onAdd([...selected]);
    onClose();
  };

  const crumbs = dir.split("/").filter(Boolean);
  const columns: Column<VolumeEntry>[] = [
    { key: "pick", header: <span className="sr-only">Select</span>, width: "36px", cell: (e) => (e.is_dir ? null : (
      <Check checked={selected.has(full(e))} disabled={!usable(e)} onChange={() => toggle(full(e))}><span className="sr-only">Select {e.name}</span></Check>
    )) },
    { key: "name", header: "Name", cell: (e) => (e.is_dir ? (
      <button type="button" title={e.name} className="flex min-w-0 items-center gap-2 text-[var(--link)] hover:underline" onClick={() => setDir([dir, e.name].filter(Boolean).join("/"))}>
        <Folder size={16} className="shrink-0 text-[var(--accent-5)]" /><span className="truncate">{e.name}</span>
      </button>
    ) : (
      <span title={usable(e) ? e.name : `${e.name}: ${precheck(e.name, e.size, rules)}`} className={usable(e) ? "flex min-w-0 items-center gap-2" : "flex min-w-0 items-center gap-2 text-[var(--faint)]"}>
        <FileIcon size={16} className="shrink-0" /><span className="truncate">{e.name}</span>
      </span>
    )) },
    { key: "size", header: "Size", width: "84px", cell: (e) => (e.size === null ? "" : fmtBytes(e.size)) },
    { key: "modified", header: "Modified", width: "130px", cell: (e) => whenShort(e.modified) },
  ];

  return (
    <Dialog title="Add from a volume" width={680} onClose={onClose}
      description="Pick files in a catalog volume. They are registered as documents; the files stay where they are."
      footer={(
        <>
          <span className="mr-auto self-center text-[var(--muted)]" role="status">{selected.size} selected</span>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" disabled={selected.size === 0 || !canRun} title={canRun ? undefined : "Your role cannot add documents"} onClick={submit}>
            Add {selected.size || ""} {selected.size === 1 ? "file" : "files"}
          </Button>
        </>
      )}>
      <div className="flex flex-col gap-3">
        {tree.error ? <LoadError compact title="The volumes could not be loaded" message={tree.error} onRetry={() => setTick((t) => t + 1)} />
          : tree.loading ? <Skeleton className="h-8 w-full" />
          : volumes.length === 0 ? (
            <EmptyState compact art="folder" title="No volumes yet" description="Create a volume in the catalog and upload files to it, then add them here." />
          ) : (
            <>
              <Field label="Volume">
                <Select value={volume} onChange={(next) => { setChosen(next); setDir(""); setReady(true); }} options={volumes.map((x) => ({ value: x, label: x }))} aria-label="Volume" className="w-full" />
              </Field>
              <nav aria-label="Folder" className="flex min-w-0 flex-wrap items-center gap-1 text-[13px]">
                <button type="button" className="max-w-[220px] truncate text-[var(--link)] hover:underline" onClick={() => setDir("")}>{v}</button>
                {crumbs.map((p, i) => (
                  <span key={`${i}-${p}`} className="flex min-w-0 items-center gap-1">
                    <ChevronRight size={14} className="shrink-0 text-[var(--muted)]" />
                    <button type="button" title={p} className={i === crumbs.length - 1 ? "max-w-[220px] truncate" : "max-w-[220px] truncate text-[var(--link)] hover:underline"} onClick={() => setDir(crumbs.slice(0, i + 1).join("/"))}>{p}</button>
                  </span>
                ))}
                <span className="flex-1" />
                {files.length > 0 && <Check checked={allHere} onChange={toggleHere}>Select all {files.length} supported {files.length === 1 ? "file" : "files"} here</Check>}
              </nav>
              <div className="overflow-hidden rounded-lg border border-[var(--line)]">
                {listing.error ? <LoadError compact title="This folder could not be read" message={listing.error} onRetry={() => setTick((t) => t + 1)} />
                  : (
                    <Table columns={columns} rows={entries} rowKey={(e) => e.name} loading={listing.loading || !ready} density="dense" maxHeight={300} minWidth={460}
                      empty={<EmptyState compact art="folder" title={dir ? "This folder is empty" : "This volume has no files"} />} />
                  )}
              </div>
            </>
          )}
        <Field label="Or write a path" error={typedError} hint="catalog.schema.volume/folder/file.pdf">
          <div className="flex gap-2">
            <Input value={typed} onChange={(e) => { setTyped(e.target.value); setTypedError(null); }} placeholder="main.default.documents/invoices/inv-001.pdf" wrapperClassName="flex-1" invalid={!!typedError}
              onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); addTyped(); } }} />
            <Button disabled={!typed.trim()} onClick={addTyped}>Add path</Button>
          </div>
        </Field>
      </div>
    </Dialog>
  );
}
