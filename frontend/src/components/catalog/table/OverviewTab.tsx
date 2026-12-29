// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Check, Columns3, Sparkles, X, Zap } from "lucide-react";
import { Badge, Button, EmptyState, IconButton, Menu, SearchInput, Table, toast, type Column } from "@/components/shell";
import { ago, fmtBytes, fmtStamp, send, type Column as Col, type Overview } from "../api";
import { useCatalog } from "../context";
import { AsideRow, AsideSection, Description, InlineValue, TableCard, Tags, TextMissing, TwoColumn } from "../kit";
import RelatedAssets from "@/components/graph/RelatedAssets";
import { ErrorBox } from "../ui";

type Suggestion = { description?: string; columns: Record<string, string> };
const COLUMN_TOGGLES = ["Type", "Comment", "Tags"] as const;

export default function OverviewTab({ ov, reload, goto }: { ov: Overview; reload: () => void; goto: (tab: "Insights" | "Quality") => void }) {
  const { tree } = useCatalog();
  const [filter, setFilter] = useState("");
  const [hidden, setHidden] = useState<string[]>([]);
  const [generating, setGenerating] = useState<"description" | "columns" | null>(null);
  const [draft, setDraft] = useState<Suggestion>({ columns: {} });
  const f = filter.trim().toLowerCase();
  const cols = ov.columns.filter((c) => !f || c.name.toLowerCase().includes(f) || c.type.toLowerCase().includes(f) || (c.comment ?? "").toLowerCase().includes(f));
  const kindWord = ov.kind === "VIEW" ? "view" : "table";

  async function generate(what: "description" | "columns") {
    setGenerating(what);
    try {
      const r = await send<{ description?: string; columns?: Record<string, string> }>("POST", "/describe", { fqn: ov.fqn, columns: what === "columns" });
      setDraft((d) => (what === "description" ? { ...d, description: r.description } : { ...d, columns: r.columns ?? {} }));
    } catch (e) {
      toast.error(e);
    } finally {
      setGenerating(null);
    }
  }
  const saveComment = async (column: string | null, text: string) => {
    await send("PUT", "/comment", { fqn: ov.fqn, column, text });
    reload();
  };
  const acceptColumn = async (name: string) => {
    await saveComment(name, draft.columns[name]);
    setDraft((d) => ({ ...d, columns: Object.fromEntries(Object.entries(d.columns).filter(([k]) => k !== name)) }));
  };
  const acceptColumns = async (names: string[]) => {
    try {
      await Promise.all(names.map(acceptColumn));
      toast.success(names.length === 1 ? "Comment saved" : `Saved ${names.length} comments`);
    } catch (e) {
      toast.error(e);
    }
  };
  const acceptDescription = async () => {
    try {
      await saveComment(null, draft.description!);
      setDraft((d) => ({ ...d, description: undefined }));
      toast.success("Description saved");
    } catch (e) {
      toast.error(e);
    }
  };
  const rejectColumn = (name: string) => setDraft((d) => ({ ...d, columns: Object.fromEntries(Object.entries(d.columns).filter(([k]) => k !== name)) }));
  const show = (h: string) => !hidden.includes(h);
  const pending = Object.keys(draft.columns).length;

  const columns: Column<Col>[] = [
    { key: "name", header: "Column", width: "20%", className: "h-[41px]!", cell: (c) => c.name },
    ...(show("Type") ? [{ key: "type", header: "Type", width: "16%", className: "h-[41px]!", cell: (c: Col) => c.type.toLowerCase() }] : []),
    ...(show("Comment") ? [{
      key: "comment", header: "Comment", className: "h-[41px]! whitespace-normal", cell: (c: Col) => draft.columns[c.name] ? (
        <span className="flex items-start gap-2">
          <Sparkles size={14} className="mt-0.5 shrink-0 text-[var(--accent-text)]" />
          <span className="min-w-0 flex-1 whitespace-normal italic">{draft.columns[c.name]}</span>
          <IconButton size="sm" label={`Accept comment for ${c.name}`} icon={<Check />} onClick={() => void acceptColumns([c.name])} />
          <IconButton size="sm" label={`Discard suggestion for ${c.name}`} icon={<X />} onClick={() => rejectColumn(c.name)} />
        </span>
      ) : <InlineValue label={`comment for ${c.name}`} value={c.comment} onSave={(t) => saveComment(c.name, t)} />,
    }] : []),
    ...(show("Tags") ? [{
      key: "tags", header: "Tags", width: "20%", className: "h-[41px]! whitespace-normal",
      cell: (c: Col) => <Tags fqn={ov.fqn} column={c.name} tags={c.tags} keys={tree?.tag_keys ?? []} onChange={reload} compact />,
    }] : []),
    {
      key: "menu", width: "40px", header: (
        <Menu align="end" trigger={<IconButton size="sm" label="Show or hide columns" icon={<Columns3 />} />}
          items={COLUMN_TOGGLES.map((h) => ({ label: h, icon: show(h) ? <Check /> : <span className="size-4" />, onSelect: () => setHidden((x) => (x.includes(h) ? x.filter((y) => y !== h) : [...x, h])) }))} />
      ),
      cell: () => null,
    },
  ];

  return (
    <TwoColumn
      main={<>
        {ov.dbt_error && <div className="mb-4"><ErrorBox message={`dbt metadata is unavailable: ${ov.dbt_error}`} /></div>}
        {draft.description !== undefined && (
          <section className="mb-4 rounded-lg border border-[var(--accent-line)] bg-[var(--accent-bg)] p-4" aria-label="Vyx suggested description">
            <div className="mb-3 flex items-center gap-2 font-semibold"><Sparkles size={16} className="text-[var(--accent-text)]" />Description suggested by Vyx
              <IconButton size="sm" className="ml-auto" label="Dismiss suggestion" icon={<X />} onClick={() => setDraft((d) => ({ ...d, description: undefined }))} />
            </div>
            <p className="mb-3 whitespace-pre-wrap">{draft.description}</p>
            <div className="flex gap-2">
              <Button icon={<Check />} onClick={() => void acceptDescription()}>Accept</Button>
              <Button onClick={() => generate("description")} loading={generating === "description"}>Regenerate</Button>
            </div>
          </section>
        )}
        <Description label={`${kindWord} description`} value={ov.comment} onSave={(t) => saveComment(null, t)}
          onGenerate={() => generate("description")} generating={generating === "description"} />
        <TableCard toolbar={<>
          <SearchInput aria-label="Filter columns" placeholder="Filter columns..." value={filter} onValueChange={setFilter} wrapperClassName="w-[225px]" />
          {pending > 0 && <span className="text-[var(--muted)]">{pending} suggested comment{pending === 1 ? "" : "s"}</span>}
          {pending > 0 && <Button size="sm" onClick={() => void acceptColumns(Object.keys(draft.columns))}>Accept all</Button>}
          <Button className="ml-auto" icon={<Sparkles className="text-[var(--accent-text)]" />} loading={generating === "columns"} onClick={() => generate("columns")}>Generate comments with Vyx</Button>
        </>}>
          <Table columns={columns} rows={cols} rowKey={(c) => c.name} rowClassName={() => "group/row"}
            empty={<EmptyState compact title={ov.columns.length ? "No columns match the filter" : "No columns available"} />} />
        </TableCard>
      </>}
      aside={<>
        <AsideSection title={`About this ${kindWord}`}>
          <AsideRow label="Owner"><InlineValue label="owner" value={ov.owner} onSave={async (owner) => { await send("PUT", "/owner", { fqn: ov.fqn, owner }); reload(); }} /></AsideRow>
          <AsideRow label="Type"><Badge tone="ok" icon={<Zap />}>{ov.table_type}</Badge></AsideRow>
          <AsideRow label="Data source"><Badge tone="info">{ov.data_source}</Badge></AsideRow>
          <AsideRow label="Last updated">{ov.modified ? <span title={fmtStamp(ov.modified)}>{ago(ov.modified)}</span> : <TextMissing>Not tracked yet</TextMissing>}</AsideRow>
          <AsideRow label={ov.size_bytes === null ? "Columns" : "Size"}>{ov.size_bytes === null ? String(ov.columns.length) : fmtBytes(ov.size_bytes)}</AsideRow>
          {ov.dbt && <AsideRow label="dbt">{ov.dbt.resource_type}{ov.dbt.materialized ? ` (${ov.dbt.materialized})` : ""}</AsideRow>}
        </AsideSection>
        <AsideSection title="Quality">
          {ov.quality.available || ov.quality.ge_suites > 0 ? (
            <>
              {ov.quality.available && <div className="mb-2 flex flex-wrap items-center gap-1.5"><span className="text-[var(--muted)]">dbt tests</span><Badge tone="ok">{ov.quality.passing} passing</Badge><Badge tone={ov.quality.failing ? "err" : "neutral"}>{ov.quality.failing} failing</Badge><Badge>{ov.quality.not_run} not run</Badge></div>}
              {ov.quality.ge_suites > 0 && <div className="mb-2 flex flex-wrap items-center gap-1.5"><span className="text-[var(--muted)]">{ov.quality.ge_suites} suite{ov.quality.ge_suites === 1 ? "" : "s"}</span><Badge tone="ok">{ov.quality.ge_passing} passing</Badge><Badge tone={ov.quality.ge_failing ? "err" : "neutral"}>{ov.quality.ge_failing} failing</Badge></div>}
              <Button size="sm" onClick={() => goto("Quality")}>View checks</Button>
            </>
          ) : (
            <>
              <div className="mb-2"><TextMissing>No dbt tests or expectation suites are defined on this {kindWord}.</TextMissing></div>
              <Button size="sm" onClick={() => goto("Quality")}>Set up checks</Button>
            </>
          )}
        </AsideSection>
        <AsideSection title="Tags"><Tags fqn={ov.fqn} tags={ov.tags} keys={tree?.tag_keys ?? []} onChange={reload} /></AsideSection>
        <AsideSection title="Insights" last>
          <div className="mb-1">{ov.usage.views === 0 ? "Not opened in this workspace yet" : `Opened ${ov.usage.views} time${ov.usage.views === 1 ? "" : "s"}${ov.usage.last_viewed ? `, last ${ago(ov.usage.last_viewed)}` : ""}`}</div>
          <div className="mb-3">{ov.downstream_count === 0 ? "No downstream tables in the dbt project" : `${ov.downstream_count} downstream table${ov.downstream_count === 1 ? "" : "s"}`}</div>
          <Button size="sm" onClick={() => goto("Insights")}>Insights</Button>
        </AsideSection>
        <div className="mt-4"><RelatedAssets node={ov.fqn} /></div>
      </>} />
  );
}
