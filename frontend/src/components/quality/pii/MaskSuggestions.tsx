// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ExternalLink } from "lucide-react";
import { Badge, Button } from "@/components/shell";
import { entityLabel, type Options, type ScanDetail } from "./types";

/** Column mask advice for the classified columns. Nothing is created here: the link opens the table's Policies tab where the mask is made. */
export default function MaskSuggestions({ scan, opts }: { scan: ScanDetail; opts: Options | null }) {
  const { masks, policies_link } = scan.suggestions;
  if (masks.length === 0) return <div className="text-[var(--muted)]">No classified columns, so there is nothing to mask.</div>;
  return (
    <div className="flex flex-col gap-3">
      <div className="text-[var(--muted)]">
        Masks are not created automatically. In the Policies tab choose a column mask for &quot;Every column with a tag&quot;, enter the tag key below and pick the mask kind;
        it then covers this table and every other table whose columns carry the tag. Apply the tags first.
      </div>
      <ul className="flex flex-col divide-y divide-[var(--divider)] rounded border border-[var(--divider)]">
        {masks.map((m) => (
          <li key={m.tag_key} className="flex flex-wrap items-center gap-3 px-3 py-2.5">
            <div className="min-w-[200px] flex-1">
              <div><span className="mono">{m.tag_key}</span> <span className="text-[var(--muted)]">({entityLabel(opts, m.entity)})</span></div>
              <div className="text-[12px] text-[var(--muted)]">{m.columns.join(", ")}</div>
            </div>
            <div className="min-w-[220px] flex-1 text-[12px] text-[var(--muted)]">Suggested mask <span className="mono text-[var(--text)]">{m.mask_kind}</span>. {m.why}</div>
            {m.existing
              ? <Badge tone={m.existing.enabled ? "ok" : "warn"}>{m.existing.enabled ? "Mask exists" : "Mask disabled"}: {m.existing.name}</Badge>
              : <Badge tone="warn">No mask yet</Badge>}
          </li>
        ))}
      </ul>
      <div><Button href={policies_link} icon={<ExternalLink />}>Open the Policies tab</Button></div>
    </div>
  );
}
