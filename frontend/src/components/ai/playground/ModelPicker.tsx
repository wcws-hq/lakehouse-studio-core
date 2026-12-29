// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo, useRef, useState } from "react";
import Link from "next/link";
import { Check, CheckCircle2, ChevronDown, ExternalLink, Wrench } from "lucide-react";
import { Button, Dialog, IconTile, SearchInput, Select, cx } from "@/components/shell";
import type { ModelCatalog, ModelEntry } from "./types";

const ALL = "__all__";

function ToolsBadge() {
  return <span title="This model can call tools" className="inline-flex"><IconTile icon={<Wrench />} hue="violet" size="xs" /></span>;
}

function perMillion(v: number | null) {
  return v === null ? "Not set" : `$${v < 0.01 ? v.toPrecision(2) : v.toFixed(2)}`;
}

/** "Select an endpoint" dialog: a searchable list of the gateway's chat models with a detail card for the highlighted one. */
export default function ModelPicker({ catalog, current, onPick, onClose }: { catalog: ModelCatalog; current: string; onPick: (alias: string) => void; onClose: () => void }) {
  const [query, setQuery] = useState("");
  const [type, setType] = useState(ALL);
  const [picked, setPicked] = useState(current);
  const list = useRef<HTMLDivElement>(null);
  const types = useMemo(() => [...new Set(catalog.items.map((m) => m.provider_label))].sort(), [catalog.items]);
  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return catalog.items.filter((m) => (type === ALL || m.provider_label === type) && (!q || `${m.alias} ${m.upstream} ${m.provider} ${m.provider_label}`.toLowerCase().includes(q)));
  }, [catalog.items, query, type]);
  const detail: ModelEntry | undefined = catalog.items.find((m) => m.alias === picked);

  function onKey(e: React.KeyboardEvent) {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const i = rows.findIndex((m) => m.alias === picked);
    const next = rows[Math.max(0, Math.min(rows.length - 1, i + (e.key === "ArrowDown" ? 1 : -1)))];
    if (next) setPicked(next.alias);
  }

  return (
    <Dialog title="Select an endpoint" description="Choose the AI Gateway model this panel talks to." onClose={onClose} width={1100} className="h-[760px] max-h-[calc(100vh-48px)]"
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={!detail} onClick={() => { if (detail) { onPick(detail.alias); onClose(); } }}>Use model</Button></>}>
      <div className="flex h-full min-h-0 gap-4" onKeyDown={onKey}>
        <div className="flex min-w-0 flex-[1.6] flex-col gap-4">
          <div className="flex gap-2">
            <SearchInput value={query} onValueChange={setQuery} placeholder="Search" aria-label="Search models" autoFocus wrapperClassName="flex-1" />
            <Select<string> value={type} onChange={setType} aria-label="Model type" className="w-[200px]" placeholder="Model type"
              options={[{ value: ALL, label: "All model types" }, ...types.map((t) => ({ value: t, label: t }))]} />
          </div>
          <div ref={list} className="min-h-0 flex-1 overflow-auto">
            <div className="sticky top-0 z-10 flex h-8 items-center border-b border-[var(--divider)] bg-[var(--panel)] font-semibold">
              <span className="w-8 shrink-0" /><span className="min-w-0 flex-1">Name</span><span className="w-[180px] shrink-0">Type</span>
            </div>
            {rows.map((m) => (
              <button key={m.alias} type="button" onClick={() => setPicked(m.alias)} onDoubleClick={() => { onPick(m.alias); onClose(); }}
                className={cx("flex h-12 w-full items-center border-b border-[var(--divider)] text-left", m.alias === picked ? "bg-[var(--selected)]" : "hover:bg-[var(--hover)]")}>
                <span className="flex w-8 shrink-0 justify-center">{m.alias === current && <Check size={16} />}</span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate leading-5">{m.alias}</span>
                  <span className="block truncate text-[12px] leading-4 text-[var(--muted)]">{m.provider} / {m.upstream}</span>
                </span>
                <span className="flex w-[180px] shrink-0 items-center gap-1.5">{m.tools && <ToolsBadge />}<span>{m.provider_label}</span></span>
              </button>
            ))}
            {rows.length === 0 && (
              <div className="px-2 py-6 text-center text-[var(--muted)]">
                {catalog.items.length === 0 ? "The AI Gateway has no chat models yet. Add a connection and enable a model there." : "No models match your search."}
              </div>
            )}
          </div>
        </div>
        <div className="min-w-0 flex-1 overflow-auto rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-4">
          {detail ? (
            <div className="flex flex-col gap-3">
              <h3 className="break-words text-[18px] font-semibold leading-6">{detail.alias}</h3>
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[var(--muted)]">
                <span className="inline-flex items-center gap-1 text-[var(--ok)]"><CheckCircle2 size={14} />Ready</span>
                <span>&middot;</span>
                {detail.tools ? <span className="inline-flex items-center gap-1 text-[var(--text)]"><ToolsBadge />Tools enabled</span> : <span>No tool calling</span>}
                <span>&middot;</span>
                <span className="text-[var(--text)]">{detail.provider_label}</span>
              </div>
              <p className="leading-5 text-[var(--muted)]">
                Served by the connection <b className="text-[var(--text)]">{detail.provider}</b> as <code className="mono text-[var(--text)]">{detail.upstream}</code>.
                {detail.tools ? " This model accepts tool definitions, so the Tools menu is available." : " This model does not report tool support, so the Tools menu is hidden for it."}
              </p>
              <div>
                <div>Price per 1M tokens</div>
                <div className="text-[18px] font-semibold leading-6">Input: {perMillion(detail.input_cost_per_million)}</div>
                <div className="text-[18px] font-semibold leading-6">Output: {perMillion(detail.output_cost_per_million)}</div>
              </div>
              <Link href="/ai-gateway" className="inline-flex items-center gap-1 text-[var(--link)] hover:underline">View in AI Gateway<ExternalLink size={14} /></Link>
            </div>
          ) : <div className="text-[var(--muted)]">Select a model to see its details.</div>}
        </div>
      </div>
    </Dialog>
  );
}

export function ModelButtonLabel({ alias, onClick }: { alias: string; onClick: () => void }) {
  return (
    <button type="button" onClick={onClick} aria-label={`Model: ${alias}`} title={alias}
      className="inline-flex h-7 min-w-0 max-w-full cursor-pointer items-center gap-1 rounded-md border border-[var(--line)] bg-[var(--surface-2)] px-2.5 text-[13px] font-semibold hover:border-[var(--control-border)] hover:bg-[var(--surface-3)]">
      <span className="min-w-0 truncate">{alias}</span><ChevronDown size={16} className="shrink-0" />
    </button>
  );
}
