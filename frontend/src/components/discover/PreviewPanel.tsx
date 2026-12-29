// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BadgeCheck, ChevronLeft, ChevronRight, Copy, Search, Star, X } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "@/app/lib";
import { Badge, Button, Dialog, IconButton, Select, Skeleton, TextArea, copyText, cx, toast } from "@/components/shell";
import { ColumnTypeIcon } from "@/components/discover/lineage/TypeIcon";
import { errorMessage, formatDate, timeAgo } from "@/components/workspace/ui";
import ResultsOrigin from "@/components/docintel/ResultsOrigin";
import { AssetIcon, TYPE_SINGULAR, TypeTile } from "./bits";
import RelatedAssets from "@/components/graph/RelatedAssets";
import { Markdown } from "./Cards";
import TagsDialog from "./TagsDialog";
import type { AssetDetail, Domain } from "./types";

const COL_PAGE = 5;

function Block({ title, children, first }: { title: string; children: React.ReactNode; first?: boolean }) {
  return (
    <section className={cx("py-4", !first && "border-t border-[var(--divider)]")}>
      <h4 className="mb-2 text-[12px] font-semibold uppercase leading-5 tracking-wider text-[var(--muted)]">{title}</h4>
      {children}
    </section>
  );
}

/** Inline details for the selected search result: about, tags, columns, permissions, certification, domain and usage. */
export default function PreviewPanel({ assetId, domains, tagKeys, version, onClose, onChanged }: {
  assetId: string; domains: Domain[]; tagKeys: string[]; version: number; onClose: () => void; onChanged: () => void;
}) {
  const [detail, setDetail] = useState<AssetDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"certify" | "uncertify" | "tags" | null>(null);
  const [note, setNote] = useState("");
  const [colFilter, setColFilter] = useState("");
  const [colPage, setColPage] = useState(0);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    api<AssetDetail>(`/api/discover/asset?asset_id=${encodeURIComponent(assetId)}`).then((d) => { setDetail(d); setError(null); }).catch((e) => setError(errorMessage(e)));
  }, [assetId]);
  useEffect(() => { load(); }, [load, version]);

  const current = detail && detail.asset_id === assetId ? detail : null;
  const cols = useMemo(() => (current?.columns ?? []).filter((c) => c.name.toLowerCase().includes(colFilter.toLowerCase())), [current, colFilter]);
  const pages = Math.max(1, Math.ceil(cols.length / COL_PAGE));

  async function run(fn: () => Promise<unknown>, success: string) {
    setBusy(true);
    try { await fn(); toast.success(success); load(); onChanged(); } catch (e) { toast.error(e); } finally { setBusy(false); }
  }
  const put = (path: string, method: string, body: unknown) => api(path, { method, body: JSON.stringify(body) });
  const isTable = current?.type === "table" || current?.type === "view";
  const label = current ? TYPE_SINGULAR[current.type] ?? current.type : "Asset";

  return (
    <aside aria-label="Asset details" className="sticky top-0 z-20 h-fit max-h-[calc(100vh-240px)] w-[320px] shrink-0 self-start overflow-auto rounded-xl border border-[var(--line-strong)] bg-[var(--panel)] px-4 shadow-[var(--shadow-card)] max-xl:fixed max-xl:bottom-6 max-xl:right-6 max-xl:top-24 max-xl:h-auto max-xl:max-h-none max-xl:shadow-[var(--shadow-menu)]">
      <div className="flex items-center justify-between pt-4">
        <h4 className="flex items-center gap-2 text-[13px] font-semibold leading-6">{current && <TypeTile type={current.type} size="sm" />}{label} details</h4>
        <IconButton label="Close metadata panel" size="sm" icon={<X />} tooltip={false} onClick={onClose} />
      </div>
      {error && <div role="alert" className="mt-2 rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[12px]">{error}</div>}
      {!current && !error && <div role="status" aria-label="Loading" className="flex flex-col gap-3 py-6"><Skeleton className="h-5 w-3/4" /><Skeleton className="h-3 w-full" /><Skeleton className="h-3 w-5/6" /><Skeleton className="mt-3 h-20 w-full" /></div>}
      {current && (
        <>
          <div className="flex items-center gap-1 pb-1 pt-4">
            <Link href={current.href} className="min-w-0 break-words text-[18px] font-semibold leading-6 hover:text-[var(--accent-text)] hover:underline">{current.name}</Link>
            <IconButton label={current.favorite ? "Remove from favorites" : "Add to favorites"} size="sm" tooltip={false} disabled={busy} active={current.favorite}
              icon={<Star className={current.favorite ? "fill-current" : ""} />} onClick={() => void run(() => put("/api/discover/favorite", "PUT", { asset_id: current.asset_id, favorite: !current.favorite }), current.favorite ? "Removed from favorites" : "Added to favorites")} />
          </div>
          <button type="button" aria-label={`Copy ${current.fqn} to clipboard`} onClick={() => void copyText(current.fqn, "Name")}
            className="-mx-2 mb-4 flex w-[calc(100%+16px)] cursor-pointer items-start justify-between gap-2 rounded px-2 py-1 text-left text-[var(--muted)] hover:bg-[var(--hover)]">
            <span className="min-w-0 break-all text-[13px] leading-5">{current.fqn}</span><Copy size={14} className="mt-0.5 shrink-0" />
          </button>
          {current.description && <div className="pb-4"><Markdown text={current.description} className="text-[13px] leading-5 [&_p]:mb-1 [&_ul]:list-disc [&_ul]:pl-4" /></div>}

          <Block title="About" first>
            <dl className="grid grid-cols-[95px_1fr] gap-y-1 text-[13px] leading-6">
              <dt className="text-[var(--muted)]">Type</dt><dd className="flex items-center gap-1"><AssetIcon type={current.type} size={14} className="text-[var(--muted)]" />{label}</dd>
              <dt className="text-[var(--muted)]">Owner</dt><dd>{current.owner ?? "Unknown"}</dd>
              {current.updated_at != null && <><dt className="text-[var(--muted)]">Updated</dt><dd title={formatDate(current.updated_at)}>{timeAgo(current.updated_at)}</dd></>}
              {current.last_opened != null && <><dt className="text-[var(--muted)]">Viewed</dt><dd>{timeAgo(current.last_opened)}</dd></>}
              {current.type === "column" && current.parent && <><dt className="text-[var(--muted)]">Table</dt><dd className="break-all">{current.parent}</dd></>}
              <dt className="text-[var(--muted)]">Domain</dt>
              <dd title={current.edit_denied ?? undefined}><Select aria-label="Domain" value={current.domain?.id ?? "none"} disabled={!current.can_edit} className="h-6 min-w-0 px-2" onChange={(v) => void run(() => put("/api/discover/domain", "PUT", { asset_ids: [current.asset_id], domain_id: v === "none" ? null : v }), "Domain updated")}
                options={[{ value: "none", label: "None" }, ...domains.map((d) => ({ value: d.id, label: d.name }))]} /></dd>
              {current.type !== "column" && <>
                <dt className="text-[var(--muted)]">Status</dt>
                <dd className="flex flex-wrap items-center gap-2">
                  {current.certification ? <Badge tone="ok" icon={<BadgeCheck />} className="max-w-full" ><span title={current.certification.note || undefined} className="truncate">Certified by {current.certification.by}</span></Badge> : <span className="text-[var(--muted)]">Not certified</span>}
                  <Button size="sm" disabled={!current.can_edit} title={current.edit_denied ?? undefined} onClick={() => { setNote(""); setDialog(current.certification ? "uncertify" : "certify"); }}>{current.certification ? "Remove" : "Certify"}</Button>
                </dd></>}
            </dl>
          </Block>

          <Block title="Tags">
            <div className="flex flex-wrap items-center gap-1">
              {isTable && <ResultsOrigin fqn={current.fqn} />}
              {current.tags.map((t) => <Badge key={t} tone="violet" className="max-w-full"><span className="truncate">{t}</span></Badge>)}
              <Button size="sm" aria-label="Add tags" disabled={!current.can_edit} title={current.edit_denied ?? undefined} onClick={() => setDialog("tags")}>{current.extra_tags.length ? "Edit tags" : "Add tags"}</Button>
            </div>
          </Block>

          {isTable && current.columns && (
            <Block title="Columns">
              <div className="flex items-center gap-1">
                <span className="flex h-6 min-w-0 flex-1 items-center gap-2 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-2 focus-within:border-[var(--accent)] focus-within:shadow-[0_0_0_3px_var(--ring)]">
                  <Search size={14} className="shrink-0 text-[var(--muted)]" />
                  <input value={colFilter} onChange={(e) => { setColFilter(e.target.value); setColPage(0); }} placeholder={`Filter ${current.columns.length} columns...`} aria-label="Filter columns by name"
                    className="h-full min-w-0 flex-1 bg-transparent text-[13px] outline-none placeholder:text-[var(--faint)]" />
                </span>
                <IconButton label="Previous page" size="sm" icon={<ChevronLeft />} disabled={colPage === 0} tooltip={false} onClick={() => setColPage((p) => p - 1)} />
                <IconButton label="Next page" size="sm" icon={<ChevronRight />} disabled={colPage >= pages - 1} tooltip={false} onClick={() => setColPage((p) => p + 1)} />
              </div>
              <ul className="mt-2">
                {cols.slice(colPage * COL_PAGE, colPage * COL_PAGE + COL_PAGE).map((c) => (
                  <li key={c.asset_id} className="flex items-center gap-2 border-b border-[var(--divider)] py-2 text-[13px] leading-[18px] last:border-b-0">
                    <span className="text-[var(--muted)]"><ColumnTypeIcon type={String(c.extra.data_type ?? "")} /></span><span className="min-w-0 truncate">{c.name}</span>
                  </li>
                ))}
                {cols.length === 0 && <li className="py-2 text-[var(--muted)]">No columns match</li>}
              </ul>
            </Block>
          )}

          {isTable && (
            <Block title="Permissions">
              {current.grants && current.grants.length > 0
                ? <ul className="mb-2">{current.grants.slice(0, 5).map((g) => <li key={`${g.principal}${g.privilege}`} className="text-[13px] leading-5"><span>{g.principal}</span> <span className="text-[var(--muted)]">{g.privilege}</span></li>)}</ul>
                : <p className="mb-2 text-[var(--muted)]">No permissions found</p>}
              <Link href={`${current.href}${current.href.includes("?") ? "&" : "?"}tab=permissions`} className="text-[var(--link)] hover:underline">Manage</Link>
            </Block>
          )}

          <Block title="Usage">
            <dl className="grid grid-cols-[95px_1fr] gap-y-1 text-[13px] leading-6">
              <dt className="text-[var(--muted)]">Queries, 30 days</dt><dd>{current.usage.queries_30d}</dd>
              <dt className="text-[var(--muted)]">Users</dt><dd>{current.usage.users}</dd>
              <dt className="text-[var(--muted)]">Last queried</dt><dd>{current.usage.last_queried ? timeAgo(current.usage.last_queried) : "Never"}</dd>
            </dl>
          </Block>

          {current.related.length > 0 && (
            <Block title="Related assets">
              <ul>{current.related.slice(0, 5).map((r) => (
                <li key={r.asset_id}><Link href={r.href} className="flex items-center gap-2 py-1 text-[13px] hover:underline"><AssetIcon type={r.type} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{r.name}</span></Link></li>
              ))}</ul>
            </Block>
          )}
          {isTable && <div className="pb-4"><Link href={`/lineage?node=${encodeURIComponent(current.fqn)}`} className="text-[var(--link)] hover:underline">See lineage graph</Link></div>}
          <div className="pb-4"><RelatedAssets node={isTable ? current.fqn : current.asset_id} /></div>
          <div className="h-2" />

          {dialog === "tags" && <TagsDialog asset={current} knownKeys={tagKeys} onClose={() => setDialog(null)} onSaved={() => { setDialog(null); load(); onChanged(); }} />}
          {(dialog === "certify" || dialog === "uncertify") && (
            <Dialog title={dialog === "certify" ? `Certify ${current.name}` : `Remove certification from ${current.name}`} onClose={() => setDialog(null)} width={480}
              footer={<><Button onClick={() => setDialog(null)}>Cancel</Button>
                <Button variant="primary" loading={busy} onClick={() => { const d = dialog; setDialog(null); void run(() => put(d === "certify" ? "/api/discover/certify" : "/api/discover/uncertify", "POST", { asset_id: current.asset_id, note }), d === "certify" ? `Certified ${current.name}` : "Certification removed"); }}>{dialog === "certify" ? "Certify" : "Remove certification"}</Button></>}>
              <div className="flex flex-col gap-2">
                <p className="text-[var(--muted)]">{dialog === "certify" ? "Certified assets are ranked higher and shown in the Certified section." : "The asset stays in the catalog and loses its certified status."}</p>
                <TextArea rows={3} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Note (optional)" aria-label="Note" />
              </div>
            </Dialog>
          )}
        </>
      )}
    </aside>
  );
}
