// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronRight } from "lucide-react";
import dynamic from "next/dynamic";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import { th, td, rowCls } from "@/components/admin/ui";
import { Badge, Button, Spinner } from "@/components/shell";
import type { Meta } from "./types";

const CodeEditor = dynamic(() => import("@/components/apps/CodeEditor"), {
  ssr: false,
  loading: () => <div className="flex h-full items-center justify-center"><Spinner size={20} /></div>,
});

type Check = { state: "checking" } | { state: "ok"; statements: number } | { state: "error"; error: string };

const EXAMPLES: { title: string; note: string; text: string }[] = [
  {
    title: "Block warehouses above Small",
    note: "size_rank counts up from 2X-Small = 1, so Small is 3.",
    text: `@id("max-size-small")
@message("Warehouses larger than Small are not allowed.")
forbid (
  principal,
  action in [Action::"warehouse.create", Action::"warehouse.update", Action::"warehouse.start"],
  resource
)
when { resource.size_rank > 3 };
`,
  },
  {
    title: "Block anything estimated above 2.5 USD per hour",
    note: "est_cost_per_hour is a Cedar decimal, so compare it with greaterThan.",
    text: `@id("max-cost-2-5")
@message("Estimated cost above 2.5 USD per hour is not allowed.")
forbid (
  principal,
  action in [Action::"warehouse.create", Action::"warehouse.update", Action::"warehouse.start", Action::"instance.launch"],
  resource
)
when { resource.est_cost_per_hour.greaterThan(decimal("2.5")) };
`,
  },
];

function Reference({ meta, onInsert }: { meta: Meta; onInsert: (text: string) => void }) {
  const [open, setOpen] = useState(false);
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <div className="mt-4 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
      <button type="button" aria-expanded={open} aria-controls="cedar-reference" onClick={() => setOpen((o) => !o)}
        className="flex w-full cursor-pointer items-center gap-2 px-4 py-2.5 text-left font-semibold hover:bg-[var(--hover)]">
        <Chevron size={16} aria-hidden />Reference: attributes, actions and examples
      </button>
      {open && (
        <div id="cedar-reference" className="space-y-5 border-t border-[var(--divider)] p-4">
          <section>
            <h3 className="mb-1 text-[13px] font-semibold">Who a statement covers</h3>
            <p className="text-xs text-[var(--muted)]">
              Use <code>principal</code> for everyone, <code>principal in Group::&quot;name&quot;</code>, <code>principal in Role::&quot;name&quot;</code> or <code>principal == User::&quot;username&quot;</code>.
              Add an <code>@id(&quot;...&quot;)</code> and an <code>@message(&quot;...&quot;)</code> annotation so denials name the rule. Statements are separated by their closing semicolon.
            </p>
          </section>
          <section>
            <h3 className="mb-1 text-[13px] font-semibold">Resource attributes</h3>
            <p className="mb-2 text-xs text-[var(--muted)]">Read these as <code>resource.name</code>. An attribute the action does not describe has an empty value (empty string, 0 or an empty set).</p>
            <table className="w-full">
              <thead><tr><th className={th}>Attribute</th><th className={th}>Type</th><th className={th}>Meaning</th></tr></thead>
              <tbody>
                {meta.attributes.map((a) => (
                  <tr key={a.name} className={rowCls}>
                    <td className={td}><code>{a.name}</code></td>
                    <td className={td}>{a.type}</td>
                    <td className={`${td} text-[var(--muted)]`}>{a.help}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
          <section>
            <h3 className="mb-1 text-[13px] font-semibold">Actions</h3>
            <table className="w-full">
              <thead><tr><th className={th}>Action</th><th className={th}>Resource</th><th className={th}>Meaning</th></tr></thead>
              <tbody>
                {meta.actions.map((a) => (
                  <tr key={a.id} className={rowCls}>
                    <td className={td}><code>Action::&quot;{a.id}&quot;</code></td>
                    <td className={td}>{a.resource}</td>
                    <td className={`${td} text-[var(--muted)]`}>{a.label}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
          <section>
            <h3 className="mb-2 text-[13px] font-semibold">Examples</h3>
            <div className="space-y-4">
              {EXAMPLES.map((ex) => (
                <div key={ex.title}>
                  <div className="flex items-center gap-3">
                    <span className="text-[13px]">{ex.title}</span>
                    <Button size="sm" className="ml-auto" onClick={() => onInsert(ex.text)}>Add to policy</Button>
                  </div>
                  <p className="mb-1 text-xs text-[var(--muted)]">{ex.note}</p>
                  <pre className="overflow-auto rounded-lg border border-[var(--line)] bg-[var(--bg)] p-3 font-mono text-[12px] leading-5">{ex.text}</pre>
                </div>
              ))}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}

/** Cedar text mode: Monaco, live validation against the server, and a collapsible reference. */
export default function CedarEditor({ meta, value, onChange }: { meta: Meta; value: string; onChange: (v: string) => void }) {
  const [result, setResult] = useState<{ for: string; check: Check } | null>(null);

  useEffect(() => {
    let alive = true;
    const id = setTimeout(() => {
      api<{ ok: boolean; error: string | null; statements: number }>("/api/policies/compute/validate", { method: "POST", body: JSON.stringify({ cedar: value }), quiet: true })
        .then((r) => { if (alive) setResult({ for: value, check: r.ok ? { state: "ok", statements: r.statements } : { state: "error", error: r.error ?? "Invalid Cedar" } }); })
        .catch((e: Error) => { if (alive) setResult({ for: value, check: { state: "error", error: e.message } }); });
    }, 400);
    return () => { alive = false; clearTimeout(id); };
  }, [value]);

  const check: Check = result && result.for === value ? result.check : { state: "checking" };

  return (
    <div>
      <div className="h-[340px] overflow-hidden rounded-xl border border-[var(--control-border)]" aria-label="Cedar policy text">
        <CodeEditor path="compute-policy.cedar" value={value} onChange={onChange} onSave={() => undefined} />
      </div>
      <div className="mt-2 min-h-5 text-[13px]" role="status" aria-live="polite">
        {check.state === "checking" && <span className="inline-flex items-center gap-2 text-[var(--muted)]"><Spinner size={12} />Checking...</span>}
        {check.state === "ok" && (
          <span className="inline-flex items-center gap-2"><Badge tone="ok" dot>Valid</Badge>{check.statements} {check.statements === 1 ? "statement" : "statements"}</span>
        )}
        {check.state === "error" && <span className="inline-flex items-start gap-2"><Badge tone="err" dot>Invalid</Badge><span className="whitespace-pre-wrap text-[var(--err)]">{check.error}</span></span>}
      </div>
      <Reference meta={meta} onInsert={(text) => onChange(value.trim() ? `${value.replace(/\s*$/, "\n")}\n${text}` : text)} />
    </div>
  );
}
