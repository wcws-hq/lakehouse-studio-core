// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ArrowUpCircle, Download, Search, Trash2 } from "lucide-react";
import { api, ApiError } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { Badge, Button, EmptyState, Field, Input, Select, Table, toast, type BadgeTone, type Column } from "@/components/shell";
import Notice from "@/components/compute/Notice";
import { CopyField, Panel } from "@/components/compute/ui";
import FetchNotice from "../FetchNotice";
import { NEEDS_MANAGE, useInstance } from "../context";
import TypedConfirm from "../TypedConfirm";
import type { SearchColumn, SearchColumns, SearchEnableResult, SearchPreview, SearchState, SearchStatus } from "./types";

const COLUMN_LIMIT = 500; // the most the server returns in one answer
const PREVIEW_ROWS = 10;
const DEFAULT_CONFIG = "tokenizer_chinese";
const MODES = [
  { value: "plain", label: "Every word must match" },
  { value: "operators", label: "Use & | ! and parentheses" },
];
const STATE_BADGE: Record<SearchState, { tone: BadgeTone; label: string }> = {
  enabled: { tone: "ok", label: "Enabled" },
  upgrade_available: { tone: "info", label: "Update available" },
  not_enabled: { tone: "neutral", label: "Not enabled" },
};

const quoted = (name: string) => `"${name.replace(/"/g, '""')}"`;

/** The statements that make one column searchable: a generated tsvector column kept up to date by PostgreSQL, a GIN index on it, and a query that uses both. */
function snippet(schema: string, c: SearchColumn, config: string): string {
  const table = `${quoted(schema)}.${quoted(c.table)}`;
  const search = quoted(`${c.column}_search`);
  const index = quoted(`${c.table}_${c.column}_search_idx`.toLowerCase().replace(/[^a-z0-9_]/g, "_").slice(0, 63));
  return [
    "-- A column PostgreSQL keeps up to date from the text (adding it rewrites the table once)",
    `ALTER TABLE ${table}`,
    `  ADD COLUMN ${search} tsvector`,
    `  GENERATED ALWAYS AS (lakebase_tokenizer.to_tsvector_cjk('${config}', ${quoted(c.column)})) STORED;`,
    "",
    "-- An index on it, so a search does not read every row",
    `CREATE INDEX ${index} ON ${table} USING gin (${search});`,
    "",
    "-- Search",
    `SELECT * FROM ${table}`,
    `WHERE ${search} @@ lakebase_tokenizer.plainto_tsquery_cjk('${config}', 'your search words');`,
  ].join("\n");
}

/**
 * Chinese, Japanese and Korean full-text search for one database: switch the `lakebase_tokenizer` functions on or off, try a search on a real text column as the
 * SQL role, and copy the statements that add a generated column and a GIN index. It is character-pair segmentation, and the panel says so.
 */
export default function SearchPanel({ database }: { database: string }) {
  const lb = useInstance();
  const status = useFetch<SearchStatus>(`/api/lakebase/${lb.ref}/search?database=${encodeURIComponent(database)}`);
  const enabled = status.data != null && status.data.state !== "not_enabled";
  const cols = useFetch<SearchColumns>(enabled ? `/api/lakebase/${lb.ref}/search/columns?database=${encodeURIComponent(database)}&limit=${COLUMN_LIMIT}` : null);
  const [busy, setBusy] = useState(false);
  const [confirmDisable, setConfirmDisable] = useState(false);
  const [pick, setPick] = useState<string | null>(null);
  const [config, setConfig] = useState(DEFAULT_CONFIG);
  const [mode, setMode] = useState("plain");
  const [query, setQuery] = useState("");
  const [result, setResult] = useState<SearchPreview | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [searching, setSearching] = useState(false);

  const columns = cols.data?.columns ?? [];
  const column = pick !== null ? columns[Number(pick)] : undefined;
  const configs = status.data?.configs ?? [];
  const configText = configs.find((c) => c.name === config)?.description;
  const refresh = () => { status.reload(); cols.reload(); };

  const enable = async () => {
    setBusy(true);
    try {
      const out = await api<SearchEnableResult>(`/api/lakebase/${lb.ref}/search/enable`, { method: "POST", body: JSON.stringify({ database }) });
      toast.success(out.action === "upgraded" ? `Updated to version ${out.installed_version}` : out.action === "installed" ? `Search enabled in ${database}` : "Search is already up to date");
      if (out.note) toast.info(out.note);
      refresh();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  };

  const run = async () => {
    if (!column || !query.trim() || searching) return;
    setSearching(true);
    setFailure(null);
    try {
      setResult(await api<SearchPreview>(`/api/lakebase/${lb.ref}/search/preview`, {
        method: "POST", quiet: true,
        body: JSON.stringify({ database, schema: column.schema, table: column.table, column: column.column, query, config, mode, limit: PREVIEW_ROWS }),
      }));
    } catch (e) {
      setResult(null);
      setFailure(e instanceof ApiError ? e.message : "The search could not run.");
    } finally {
      setSearching(false);
    }
  };

  const rowColumns: Column<SearchPreview["rows"][number]>[] = [
    { key: "rank", header: "Rank", width: "90px", align: "right", cell: (r) => <span className="tnum">{r.rank.toFixed(4)}</span> },
    { key: "text", header: "Text", cell: (r) => <span className="block max-w-[720px] truncate" title={r.text}>{r.text}</span> },
  ];

  const badge = status.data ? STATE_BADGE[status.data.state] : null;
  return (
    <Panel title="Chinese, Japanese and Korean search"
      description={status.data?.installed_version ? `lakebase_tokenizer ${status.data.installed_version} in ${database}` : "PostgreSQL's own full-text search cannot split text that has no spaces. This adds functions that can."}
      actions={<div className="flex flex-wrap items-center gap-2">
        {badge && <Badge tone={badge.tone} dot>{badge.label}</Badge>}
        {status.data?.state === "not_enabled" && <Button icon={<Download />} loading={busy} disabled={!lb.canManage || status.data.blocked !== null} title={lb.canManage ? status.data.blocked ?? undefined : NEEDS_MANAGE} onClick={() => void enable()}>Enable</Button>}
        {status.data?.state === "upgrade_available" && <Button icon={<ArrowUpCircle />} loading={busy} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => void enable()}>Update to {status.data.available_version}</Button>}
        {enabled && <Button variant="danger" icon={<Trash2 />} disabled={!lb.canManage} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => setConfirmDisable(true)}>Disable</Button>}
      </div>}>
      <div className="flex flex-col gap-4">
        <FetchNotice error={status.error} stale={status.data != null} what="the search status" onRetry={status.reload} />
        {status.data?.blocked && <Notice tone="warn">{status.data.blocked}</Notice>}
        <Notice tone="info">
          This cuts text into single characters and neighbouring pairs of characters. A search for two or more characters finds every row that contains them next to each other, in order, so few matches are missed.
          It does not know where words start and end, so it can also match inside a longer word, which a dictionary-based tokenizer would not. The index is larger than a word index. Traditional and Simplified forms count as different text.
          Other scripts are split at spaces and punctuation, without stemming.
        </Notice>

        {enabled && (
          <>
            <div>
              <h4 className="mb-2 text-[13px] font-semibold">Try it</h4>
              <p className="mb-3 text-[12px] text-[var(--muted)]">Reads the column as the SQL role, so a table that role may not read is refused. At most {PREVIEW_ROWS} rows come back, best first.</p>
              <FetchNotice error={cols.error} stale={cols.data != null} what="the text columns" onRetry={cols.reload} />
              <div className="grid grid-cols-[repeat(auto-fit,minmax(220px,1fr))] gap-3">
                <Field label="Column">
                  <Select aria-label="Column" value={pick} onChange={setPick} placeholder={cols.data ? "Choose a text column" : "Loading"}
                    options={columns.map((c, i) => ({ value: String(i), label: `${c.schema}.${c.table}.${c.column}`, description: c.estimated_rows > 0 ? `about ${c.estimated_rows.toLocaleString()} rows` : undefined }))} />
                </Field>
                <Field label="Language" hint={configText}>
                  <Select aria-label="Language" value={config} onChange={setConfig} options={configs.map((c) => ({ value: c.name, label: c.name }))} />
                </Field>
                <Field label="How to read the search">
                  <Select aria-label="How to read the search" value={mode} onChange={setMode} options={MODES} />
                </Field>
              </div>
              <div className="mt-3 flex flex-wrap items-end gap-2">
                <Field label="Search for" className="min-w-[260px] flex-1">
                  <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="For example 分布式文件" autoComplete="off" spellCheck={false}
                    onKeyDown={(e) => { if (e.key === "Enter") void run(); }} />
                </Field>
                <Button variant="primary" icon={<Search />} loading={searching} disabled={!lb.canManage || !column || !query.trim()} title={lb.canManage ? undefined : NEEDS_MANAGE} onClick={() => void run()}>Search</Button>
              </div>
              {(cols.data?.total ?? 0) > COLUMN_LIMIT && <p className="mt-2 text-[12px] text-[var(--muted)]">Showing the first {COLUMN_LIMIT} text columns.</p>}
            </div>
            {failure && <Notice>{failure}</Notice>}
            {result && (
              <div className="flex flex-col gap-2">
                <p className="text-[12px] text-[var(--muted)]">Searched as <span className="mono">{result.tsquery || "an empty query"}</span>{result.truncated ? `. More rows match than the ${PREVIEW_ROWS} shown.` : "."}</p>
                <Table columns={rowColumns} rows={result.rows} rowKey={(r) => `${r.rank}:${r.text}`} minWidth={560}
                  empty={<EmptyState compact art="search" title="No rows match" description="Check the language, or search for fewer characters." />} />
              </div>
            )}
            {column && (
              <div className="flex flex-col gap-2">
                <h4 className="text-[13px] font-semibold">Make it fast on {column.schema}.{column.table}.{column.column}</h4>
                <p className="text-[12px] text-[var(--muted)]">Run these in the SQL editor as the owner of the table. The functions are immutable, so PostgreSQL accepts them in a generated column or an index.</p>
                <CopyField noun="SQL" value={snippet(column.schema, column, config)} multiline />
              </div>
            )}
          </>
        )}
      </div>
      {confirmDisable && (
        <TypedConfirm title="Disable search" expected={status.data?.schema ?? "lakebase_tokenizer"} confirmLabel="Disable search" onClose={() => setConfirmDisable(false)}
          onConfirm={async (typed) => {
            await api(`/api/lakebase/${lb.ref}/search/disable`, { method: "POST", body: JSON.stringify({ database, confirm: typed }) });
            toast.success(`Search is disabled in ${database}`);
            setResult(null);
            setPick(null);
            refresh();
          }}>
          Removes the tokenizer functions from {database}. It is refused while a generated column or an index uses them, and the message lists which. Tables and their data are not touched.
        </TypedConfirm>
      )}
    </Panel>
  );
}
