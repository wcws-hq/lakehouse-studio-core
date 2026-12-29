// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowRight, BadgeCheck, ExternalLink, Flame, Lock, PanelRightClose, Route } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, type ReactNode } from "react";
import { api } from "@/app/lib";
import { Badge, Button, IconButton, Skeleton, Tabs, cx, hueColor } from "@/components/shell";
import { timeAgo } from "@/components/workspace/ui";
import ResultsOrigin from "@/components/docintel/ResultsOrigin";
import { styleOf } from "./kinds";
import type { ColumnInfo, GraphNode, NodeDetail, Related } from "./types";

type Props = {
  nodeId: string;
  onClose: () => void;
  onExplore: (id: string) => void;
  onImpact: (id: string, column?: string) => void;
  onPathFrom: (id: string) => void;
};

const SHOWN_PROPS: [string, string][] = [
  ["resource_type", "dbt resource"], ["materialized", "Materialized as"], ["cron", "Schedule"], ["state", "State"], ["model_name", "Model"], ["ref", "Version or alias"],
  ["status", "Status"], ["stage", "Stage"], ["documents", "Documents"], ["runs", "Runs"], ["entity", "Entity"],
];

function Row({ label, children }: { label: string; children: ReactNode }) {
  return <><dt className="text-[var(--muted)]">{label}</dt><dd className="min-w-0 break-words">{children}</dd></>;
}

function NodeLink({ n, onPick, extra }: { n: GraphNode; onPick: (id: string) => void; extra?: ReactNode }) {
  const { icon: Icon, hue } = styleOf(n.kind);
  return (
    <button type="button" onClick={() => onPick(n.id)} className="flex w-full cursor-pointer items-center gap-2 rounded px-1 py-1.5 text-left hover:bg-[var(--hover)]">
      <Icon size={15} className="shrink-0" style={{ color: hueColor(hue) }} />
      <span className="min-w-0 flex-1"><span className="block truncate text-[var(--link)]">{n.name}</span><span className="block truncate text-[11px] text-[var(--muted)]">{n.kind_label}</span></span>
      {extra && <span className="shrink-0 text-[11px] text-[var(--muted)]">{extra}</span>}
    </button>
  );
}

function RelatedLists({ related, onPick }: { related: Related; onPick: (id: string) => void }) {
  const groups: [string, GraphNode[], (n: GraphNode) => ReactNode | undefined][] = [
    ["Used by", related.used_by, () => undefined], ["Built from", related.built_from, () => undefined], ["Feeds", related.feeds, () => undefined],
    ["Often joined with", related.joined_with, (n) => `${(n as Related["joined_with"][number]).joins} statements`],
    ["Similar", related.similar, (n) => `${Math.round((n as Related["similar"][number]).score * 100)}%`],
    ["Most frequent readers", related.readers, (n) => `${(n as Related["readers"][number]).count} queries`],
  ];
  const shown = groups.filter(([, list]) => list.length > 0);
  if (shown.length === 0) return <div className="px-4 py-3 text-[var(--muted)]">Nothing related in the graph you can see yet.</div>;
  return <div className="px-3 py-2">{shown.map(([title, list, extra]) => (
    <section key={title} className="mb-3">
      <h4 className="px-1 pb-1 text-[12px] font-semibold text-[var(--muted)]">{title}</h4>
      {list.map((n) => <NodeLink key={n.id} n={n} onPick={onPick} extra={extra(n)} />)}
    </section>
  ))}</div>;
}

function Columns({ columns, onImpact }: { columns: ColumnInfo[]; onImpact: (column: string) => void }) {
  if (columns.length === 0) return <div className="px-4 py-3 text-[var(--muted)]">No columns you can see.</div>;
  return (
    <ul className="divide-y divide-[var(--divider)]">
      {columns.map((c) => (
        <li key={c.name} className="flex items-center gap-2 px-4 py-2">
          <span className="min-w-0 flex-1"><span className="block truncate font-medium">{c.name}</span><span className="block truncate text-[11px] text-[var(--muted)]">{c.type}{c.comment ? ` · ${c.comment}` : ""}</span></span>
          <IconButton label={`What breaks if ${c.name} is dropped`} size="sm" icon={<Flame />} onClick={() => onImpact(c.name)} />
        </li>
      ))}
    </ul>
  );
}

/** Details of the selected asset: metadata, owners, usage, glossary terms, columns, related assets, and shortcuts into the path and impact modes. */
export default function SidePanel({ nodeId, onClose, onExplore, onImpact, onPathFrom }: Props) {
  const [loaded, setLoaded] = useState<{ id: string; detail: NodeDetail | null } | null>(null);
  const [tab, setTab] = useState<"overview" | "columns" | "related">("overview");
  useEffect(() => {
    let live = true;
    api<NodeDetail>(`/api/graph/node?id=${encodeURIComponent(nodeId)}`, { quiet: true })
      .then((d) => { if (live) setLoaded({ id: nodeId, detail: d }); })
      .catch(() => { if (live) setLoaded({ id: nodeId, detail: null }); });
    return () => { live = false; };
  }, [nodeId]);
  const detail = loaded?.id === nodeId ? loaded.detail : null;
  const loading = loaded?.id !== nodeId;
  const n = detail?.node;
  const columns = (n?.props.columns as ColumnInfo[] | undefined) ?? [];
  const related = (detail?.related ?? {}) as Partial<Related>;
  const isTable = n?.kind === "table" || n?.kind === "view";
  const spaces = n?.kind === "vyx" ? [n] : (related.used_by ?? []).filter((x) => x.kind === "vyx");
  const question = n ? `What does ${n.fqn ?? n.name} contain, and what can I learn from it?` : "";
  const { icon: Icon, hue } = styleOf(n?.kind ?? "table");
  const tags = (n?.props.tags as string[] | undefined) ?? [];
  const facts = SHOWN_PROPS.filter(([k]) => n && n.props[k] !== undefined && n.props[k] !== null && n.props[k] !== "" && typeof n.props[k] !== "object");

  return (
    <aside aria-label="Asset details" className="flex h-full w-[380px] shrink-0 flex-col overflow-hidden border-l border-[var(--divider)] bg-[var(--bg)]">
      <div className="flex items-start gap-2 px-4 pb-2 pt-3">
        <span className="mt-0.5 grid size-8 shrink-0 place-items-center rounded-md" style={{ color: hueColor(hue), background: `color-mix(in srgb, ${hueColor(hue)} 14%, transparent)` }}><Icon size={16} /></span>
        <div className="min-w-0 flex-1">
          {n ? <h2 className="break-words text-[16px] font-semibold leading-5">{n.name}</h2> : <Skeleton className="h-5 w-40" />}
          <div className="mt-0.5 truncate text-[12px] text-[var(--muted)]">{n ? `${n.kind_label}${n.fqn ? ` · ${n.fqn}` : ""}` : "Loading"}</div>
        </div>
        <IconButton label="Close details" size="sm" icon={<PanelRightClose />} onClick={onClose} />
      </div>
      {loading && <div className="space-y-2 px-4 py-2"><Skeleton className="h-4 w-full" /><Skeleton className="h-4 w-2/3" /></div>}
      {!loading && !n && <div className="px-4 py-2 text-[var(--muted)]">This asset is no longer in the graph, or you may not see it.</div>}
      {n && (
        <>
          <div className="flex flex-wrap items-center gap-1.5 px-4 pb-3">
            <Button size="sm" icon={<ArrowRight />} onClick={() => onExplore(n.id)}>Explore here</Button>
            <Button size="sm" icon={<Flame />} onClick={() => onImpact(n.id)}>Impact</Button>
            <Button size="sm" icon={<Route />} onClick={() => onPathFrom(n.id)}>Path from here</Button>
            {n.href && <Button size="sm" variant="ghost" icon={<ExternalLink />} href={n.href}>Open</Button>}
          </div>
          <div className="px-4"><Tabs value={tab} onChange={setTab} tabs={[{ value: "overview", label: "Overview" }, ...(isTable ? [{ value: "columns" as const, label: "Columns", count: columns.length }] : []), { value: "related", label: "Related" }]} /></div>
          <div className="min-h-0 flex-1 overflow-auto">
            {tab === "overview" && (
              <div className="space-y-4 px-4 py-3">
                <dl className="grid grid-cols-[110px_1fr] gap-x-2 gap-y-2 text-[13px] leading-5">
                  {n.owner && <Row label="Owner">{n.owner}</Row>}
                  {typeof n.props.domain === "string" && <Row label="Domain">{n.props.domain}</Row>}
                  {n.updated_at && <Row label="Updated">{timeAgo(n.updated_at)}</Row>}
                  <Row label="Lineage">{detail.counts.upstream} upstream, {detail.counts.downstream} downstream</Row>
                  {facts.map(([k, label]) => <Row key={k} label={label}>{String(n.props[k])}</Row>)}
                  {n.description && <Row label="Description">{n.description}</Row>}
                </dl>
                <div className="flex flex-wrap gap-1.5">
                  {n.props.certified === true && <Badge tone="ok" icon={<BadgeCheck size={12} />}>Certified</Badge>}
                  {n.props.restricted === true && <Badge icon={<Lock size={12} />}>A data policy applies to you; masked columns are hidden</Badge>}
                  {isTable && n.fqn && <ResultsOrigin fqn={n.fqn} />}
                  {tags.map((t) => <Badge key={t}>{t}</Badge>)}
                </div>
                {detail.usage && detail.usage.queries_total > 0 && (
                  <section>
                    <h4 className="pb-1 text-[12px] font-semibold text-[var(--muted)]">Usage</h4>
                    <div className="grid grid-cols-3 gap-2 text-center">
                      {([["Queries, 30 days", detail.usage.queries_30d], ["Queries, all time", detail.usage.queries_total], ["People", detail.usage.users]] as [string, number][]).map(([label, v]) => (
                        <div key={label} className="rounded border border-[var(--divider)] px-2 py-1.5"><div className="text-[16px] font-semibold">{v}</div><div className="text-[11px] text-[var(--muted)]">{label}</div></div>
                      ))}
                    </div>
                  </section>
                )}
                {detail.terms.length > 0 && (
                  <section>
                    <h4 className="pb-1 text-[12px] font-semibold text-[var(--muted)]">Glossary terms</h4>
                    {detail.terms.map((t) => (
                      <div key={t.id} className="mb-2 rounded border border-[var(--divider)] px-2.5 py-2">
                        <Link href={`/graph?tab=glossary&term=${t.id}`} className="font-medium text-[var(--link)] hover:underline">{t.name}</Link>
                        <Badge tone={t.status === "approved" ? "ok" : "neutral"} className="ml-2">{t.status}</Badge>
                        {t.definition && <p className="mt-1 text-[12px] text-[var(--muted)]">{t.definition}</p>}
                      </div>
                    ))}
                  </section>
                )}
                <section>
                  <h4 className="pb-1 text-[12px] font-semibold text-[var(--muted)]">Ask Vyx about this</h4>
                  {spaces.length === 0
                    ? <p className={cx("text-[12px] text-[var(--muted)]")}>{isTable ? "No Vyx space covers this table yet. Add it to a space to ask questions about it." : "Vyx answers questions about tables. Select a table to ask about it."}</p>
                    : spaces.map((s) => <Link key={s.id} href={`/vyx/${s.id.split(":")[1]}?q=${encodeURIComponent(question)}`} className="mb-1 flex items-center gap-2 text-[var(--link)] hover:underline"><ArrowRight size={14} />Ask in {s.name}</Link>)}
                </section>
              </div>
            )}
            {tab === "columns" && <Columns columns={columns} onImpact={(c) => onImpact(n.id, c)} />}
            {tab === "related" && <RelatedLists related={related as Related} onPick={onExplore} />}
          </div>
        </>
      )}
    </aside>
  );
}
