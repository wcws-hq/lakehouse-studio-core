// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Crosshair } from "lucide-react";
import { Badge, Button, Popover } from "@/components/shell";
import { ConfidenceBar, fmtPct } from "../ui";
import type { Citation } from "../types";
import { citationSourceLabel } from "./model";

const PARTS: Record<string, { label: string; hint: string }> = {
  model: { label: "Model", hint: "How sure the model was of its own answer." },
  grounding: { label: "Grounding", hint: "Whether the quoted text was found in the document." },
  validator: { label: "Validators", hint: "Whether the value passed the checks of the schema." },
  agreement: { label: "Agreement", hint: "Whether independent passes gave the same value." },
};

/** The confidence of a field as a number that opens a panel with the parts it is made of (model, grounding, validators, agreement). */
export function ConfidenceBreakdown({ value, components, label }: { value: number; components: Record<string, number | null>; label: string }) {
  const btn = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const entries = Object.entries(components);
  return (
    <>
      <button ref={btn} type="button" aria-haspopup="dialog" aria-expanded={open} aria-label={`${label}: confidence ${Math.round(value * 100)} percent. Show what it is made of`} onClick={() => setOpen((o) => !o)}
        className="cursor-pointer rounded px-1 py-0.5 hover:bg-[var(--hover)]">
        <ConfidenceBar value={value} compact />
      </button>
      <Popover anchorRef={btn} open={open} onClose={() => setOpen(false)} ignore={[btn]} align="end" role="dialog" label={`How the confidence of ${label} is made up`} className="w-[300px] p-3">
        <h3 className="text-[13px] font-semibold">Confidence of {label}</h3>
        <p className="mb-2 text-[12px] text-[var(--muted)]">The calibrated result of the parts below.</p>
        <div className="mb-3"><ConfidenceBar value={value} label="Calibrated confidence" /></div>
        {entries.length === 0 ? (
          <p className="text-[12px] text-[var(--muted)]">This value carries no breakdown.</p>
        ) : (
          <dl className="flex flex-col gap-2.5">
            {entries.map(([key, v]) => {
              const part = PARTS[key] ?? { label: key.replace(/_/g, " "), hint: "" };
              return (
                <div key={key}>
                  <div className="flex items-center justify-between gap-3">
                    <dt className="text-[13px] font-medium">{part.label}</dt>
                    <dd className="m-0">{v == null ? <span className="text-[12px] text-[var(--faint)]">Not used</span> : <ConfidenceBar value={v} label={part.label} />}</dd>
                  </div>
                  {part.hint && <p className="text-[12px] text-[var(--muted)]">{part.hint}</p>}
                </div>
              );
            })}
          </dl>
        )}
      </Popover>
    </>
  );
}

/** Where a value came from: the quoted text, its page, how it was found and whether the quote was matched in the document. `onShow` marks one on the page. */
export function CitationList({ citations, onShow }: { citations: Citation[]; onShow?: (index: number) => void }) {
  if (citations.length === 0) return <p className="text-[12px] text-[var(--muted)]">No source location was recorded for this value.</p>;
  return (
    <ul className="m-0 flex list-none flex-col gap-2 p-0">
      {citations.map((c, i) => (
        <li key={i} className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-2.5">
          {c.quote ? <blockquote className="m-0 break-words border-l-2 border-[var(--accent)] pl-2 text-[13px] leading-5">{c.quote}</blockquote> : <p className="text-[12px] text-[var(--muted)]">No quote was kept.</p>}
          <div className="mt-2 flex flex-wrap items-center gap-1.5">
            {c.page != null && <Badge>Page {c.page}</Badge>}
            <Badge tone="info">{citationSourceLabel(c.source)}</Badge>
            <Badge tone={c.grounded ? "ok" : "warn"} dot>{c.grounded ? "Grounded" : "Not grounded"}</Badge>
            <span className="text-[12px] text-[var(--muted)]">Match {fmtPct(c.match_score)}</span>
            {onShow && c.bbox && c.page != null && <Button size="sm" variant="ghost" icon={<Crosshair />} className="ml-auto" onClick={() => onShow(i)}>Show on page</Button>}
          </div>
        </li>
      ))}
    </ul>
  );
}
