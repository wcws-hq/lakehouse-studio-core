// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Copy, Database, Pencil, Tag } from "lucide-react";
import { api } from "@/app/lib";
import { Badge, IconButton, copyText, cx } from "@/components/shell";
import { SAFE_MARKDOWN } from "@/components/ai/Markdown";

type Crumb = { label: ReactNode; href?: string };

export type Version = {
  name: string; version: string; stage: string; status: string; status_message: string | null; description: string; source: string;
  run_id: string | null; model_id: string | null; aliases: string[]; tags: Record<string, string>; creation_time: number; last_updated_time: number;
  user_id: string; created_by: string | null; created_by_name: string | null; active_endpoints: string[];
};
export type Model = {
  name: string; short_name: string; catalog: string | null; schema: string | null; location: string | null; description: string;
  tags: Record<string, string>; aliases: Record<string, string>; creation_time: number; last_updated_time: number;
  version_count: number; latest_version: string | null; stages: Record<string, string>; served?: boolean;
  owner: string | null; owner_name: string | null; certification: "certified" | "deprecated" | null;
};
export type ModelList = { items: Model[]; stages: string[]; me: { username: string; name: string } };
export type ModelDetailData = Omit<Model, "stages"> & { versions: Version[]; endpoints: string[]; stages: string[]; can_manage: boolean };
export type SigCol = { name?: string; type: string; required?: boolean; "tensor-spec"?: { dtype: string; shape: number[] } };
type Signature = { inputs: SigCol[] | null; outputs: SigCol[] | null };
type RunLink = {
  run_id: string; name: string | null; experiment_id: string; experiment_name: string | null; status: string;
  start_time: number | null; end_time: number | null; metrics: Record<string, number>; params: Record<string, string>;
};
type DatasetRef = { name: string; digest: string | null; source_type: string | null; table: string | null; context: string | null };
type Downstream = { name: string; desired_state: string; ref_type: string; ref: string };
export type VersionDetailData = Version & {
  run: RunLink | null; datasets: DatasetRef[]; downstream: Downstream[]; endpoints: string[]; size_bytes: number | null;
  signature: Signature | null; flavors: string[]; mlflow_version: string | null; python_version: string | null; input_example: unknown;
};
export type LineageRow = {
  version: string; run: Pick<RunLink, "run_id" | "name" | "experiment_id" | "experiment_name" | "status" | "end_time"> | null;
  datasets: DatasetRef[]; endpoints: { name: string; desired_state: string }[];
};

export const enc = encodeURIComponent;
export const modelPath = (name: string) => `/api/models/${enc(name)}`;
export const versionPath = (name: string, v: string) => `${modelPath(name)}/versions/${enc(v)}`;
export const modelHref = (name: string) => `/models/${enc(name)}`;
export const versionHref = (name: string, v: string) => `${modelHref(name)}/versions/${enc(v)}`;
export const endpointHref = (name: string) => `/serving/${enc(name)}`;
export const serveHref = (model: string, ref: { version?: string; alias?: string }) =>
  `/serving/new?model=${enc(model)}${ref.version ? `&version=${enc(ref.version)}` : ""}${ref.alias ? `&alias=${enc(ref.alias)}` : ""}`;
export const runHref = (experimentId: string, runId: string) => `/experiments/${enc(experimentId)}/runs/${enc(runId)}`;
export const catalogHref = (...parts: string[]) => `/catalog?obj=${enc(parts.join("/"))}`;

export const ALIAS_RE = /^[a-z0-9_-]+$/i;
const PART = "[A-Za-z0-9_][A-Za-z0-9_-]*";
const UC_NAME = new RegExp(`^${PART}\\.${PART}\\.${PART}$`);
const PLAIN_NAME = /^[^/\\:%.\s][^/\\:%.]*$/;
export const NAME_RULES = "Use catalog.schema.model (letters, digits, underscores and hyphens in each part) or a plain name without periods, slashes, colons or percent signs.";
export const validModelName = (name: string) => name.length <= 256 && (UC_NAME.test(name) || PLAIN_NAME.test(name));
export const isUcName = (name: string) => UC_NAME.test(name);

/** Existing catalogs, schemas and tables ("catalog", "catalog.schema", "catalog.schema.table" keys) of the workspace catalog, for linking. */
export function useCatalogLocations(): Set<string> {
  const [set, setSet] = useState<Set<string>>(new Set());
  useEffect(() => {
    let alive = true;
    api<{ catalogs: { name: string; schemas: { name: string; tables: { name: string }[] }[] }[] }>("/api/catalog/tree")
      .then((t) => {
        if (alive) setSet(new Set(t.catalogs.flatMap((c) => [c.name, ...c.schemas.flatMap((s) => [`${c.name}.${s.name}`, ...s.tables.map((x) => `${c.name}.${s.name}.${x.name}`)])])));
      })
      .catch(() => undefined);
    return () => { alive = false; };
  }, []);
  return set;
}

/** catalog.schema text that links to the schema in the catalog explorer when it exists there. */
export function Location({ model, known, className }: { model: Pick<Model, "catalog" | "schema" | "location">; known: Set<string>; className?: string }) {
  if (!model.location || !model.catalog || !model.schema) return <span className={cx("inline-flex items-center gap-2 text-[var(--muted)]", className)}>Workspace registry</span>;
  const inner = <><Database size={16} className="shrink-0 text-[var(--accent-3)]" /><span className="truncate">{model.location}</span></>;
  return known.has(model.location)
    ? <Link href={catalogHref(model.catalog, model.schema)} className={cx("inline-flex min-w-0 items-center gap-2 hover:underline", className)} onClick={(e) => e.stopPropagation()}>{inner}</Link>
    : <span className={cx("inline-flex min-w-0 items-center gap-2", className)}>{inner}</span>;
}

export function sizeText(n: number | null | undefined): string {
  if (n == null) return "Unknown";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 / 1024).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

export function dateTime(ms: number | null | undefined): string {
  if (!ms) return "-";
  return new Date(ms).toLocaleString("en-US", { month: "short", day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

/** Key and value tag chip with the key emphasised. */
export function TagChip({ k, v, max = 220 }: { k: string; v?: string; max?: number }) {
  return (
    <span style={{ maxWidth: max }} title={v ? `${k}: ${v}` : k} className="inline-flex items-center gap-1 rounded-md bg-[var(--tag-bg)] px-2 py-0.5 text-[12px] leading-5 shadow-[inset_0_0_0_1px_var(--line)]">
      <Tag size={12} className="shrink-0 text-[var(--accent-2)]" />
      <span className="truncate"><b className="font-semibold">{k}</b>{v ? <> : {v}</> : null}</span>
    </span>
  );
}

export function AliasChip({ alias, version }: { alias: string; version?: string }) {
  return (
    <span title={version ? `@${alias} points to version ${version}` : `@${alias}`} className="inline-flex">
      <Badge tone="violet">@{alias}</Badge>
    </span>
  );
}

/** Pencil button used next to editable sidebar values. */
export function EditPencil({ label, onClick, disabled }: { label: string; onClick: () => void; disabled?: boolean }) {
  return <IconButton label={label} icon={<Pencil />} size="sm" disabled={disabled} onClick={onClick} />;
}

export function CopyButton({ text, label, what }: { text: string; label: string; what: string }) {
  return <IconButton label={label} icon={<Copy />} size="sm" onClick={() => { void copyText(text, what); }} />;
}

/** Markdown description with a collapsed preview and Show more. */
export function Description({ text, empty }: { text: string; empty: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [overflow, setOverflow] = useState(false);
  useEffect(() => { if (ref.current) setOverflow(ref.current.scrollHeight > 140); }, [text]);
  if (!text.trim()) return <div className="text-[var(--muted)]">{empty}</div>;
  return (
    <div>
      <div ref={ref} style={!open ? { maxHeight: 140 } : undefined} className={cx("relative overflow-hidden break-words", !open && overflow && "[mask-image:linear-gradient(to_bottom,black_65%,transparent)]")}>
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={{
          ...SAFE_MARKDOWN,
          a: ({ href, children }) => <a href={href} target="_blank" rel="noopener noreferrer" className="text-[var(--link)] hover:underline">{children}</a>,
          h1: ({ children }) => <h1 className="mb-2 mt-1 text-[28px] font-semibold leading-9">{children}</h1>,
          h2: ({ children }) => <h2 className="mb-2 mt-3 text-[18px] font-semibold">{children}</h2>,
          h3: ({ children }) => <h3 className="mb-1 mt-3 text-[15px] font-semibold">{children}</h3>,
          p: ({ children }) => <p className="mb-2 leading-5">{children}</p>,
          ul: ({ children }) => <ul className="mb-2 list-disc pl-5">{children}</ul>,
          ol: ({ children }) => <ol className="mb-2 list-decimal pl-5">{children}</ol>,
          code: ({ children }) => <code className="mono rounded bg-[var(--tag-bg)] px-1 text-[12px]">{children}</code>,
          pre: ({ children }) => <pre className="mono mb-2 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 text-[12px]">{children}</pre>,
          table: ({ children }) => <table className="mb-2 border-collapse">{children}</table>,
          th: ({ children }) => <th className="border border-[var(--line)] bg-[var(--raised)] px-2 py-1 text-left font-semibold">{children}</th>,
          td: ({ children }) => <td className="border border-[var(--line)] px-2 py-1">{children}</td>,
        }}>{text}</ReactMarkdown>
      </div>
      {overflow && <button type="button" onClick={() => setOpen(!open)} className="mt-1 cursor-pointer text-[var(--link)] hover:underline">{open ? "Show less" : "Show more"}</button>}
    </div>
  );
}

export function SideSection({ title, children, action }: { title: ReactNode; children: ReactNode; action?: ReactNode }) {
  return (
    <section className="border-b border-[var(--divider)] py-4 first:pt-0 last:border-b-0">
      <div className="mb-2 flex min-h-6 items-center justify-between gap-2"><h3 className="text-[12px] font-semibold uppercase leading-5 tracking-wider text-[var(--muted)]">{title}</h3>{action}</div>
      {children}
    </section>
  );
}

export function SideRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[96px_minmax(0,1fr)] items-start gap-x-3 leading-6">
      <span className="text-[var(--muted)]">{label}</span>
      <span className="min-w-0 break-words">{children}</span>
    </div>
  );
}

/** "21 hours ago" style relative time. */
export function ago(ms: number | null | undefined): string {
  if (!ms) return "-";
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  const units: [number, string][] = [[60, "second"], [3600, "minute"], [86400, "hour"], [86400 * 30, "day"], [86400 * 365, "month"]];
  if (s < 5) return "just now";
  let div = 1;
  for (const [limit, unit] of units) {
    if (s < limit) { const n = Math.floor(s / div); return `${n} ${unit}${n === 1 ? "" : "s"} ago`; }
    div = limit;
  }
  const y = Math.floor(s / div);
  return `${y} year${y === 1 ? "" : "s"} ago`;
}

/**
 * Models > catalog > schema > model (> version) trail for the page header; catalog and schema link into the catalog explorer when they exist there.
 * `version` adds a last, plain "Version N" item and turns the model into a link.
 */
export function modelCrumbs(model: Pick<Model, "name" | "short_name" | "catalog" | "schema">, known: Set<string>, version?: string): Crumb[] {
  const items: Crumb[] = [{ label: "Models", href: "/models" }];
  if (model.catalog && model.schema) {
    items.push({ label: model.catalog, href: known.has(model.catalog) ? catalogHref(model.catalog) : undefined });
    items.push({ label: model.schema, href: known.has(`${model.catalog}.${model.schema}`) ? catalogHref(model.catalog, model.schema) : undefined });
  }
  items.push({ label: model.short_name, href: version ? modelHref(model.name) : undefined });
  if (version) items.push({ label: `Version ${version}` });
  return items;
}

const STAGE_TONE: Record<string, "warn" | "ok"> = { Staging: "warn", Production: "ok" };

/** Registry stage as a tinted badge; "None" stays plain text. */
export function StageBadge({ stage }: { stage: string }) {
  return stage === "None" ? <span className="text-[var(--muted)]">None</span> : <Badge tone={STAGE_TONE[stage] ?? "neutral"}>{stage}</Badge>;
}
