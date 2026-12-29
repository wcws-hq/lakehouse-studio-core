// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, X } from "lucide-react";
import { Button, IconButton, Input } from "@/components/shell";
import { Select } from "./ui";

export type Row = { idp: string; target: string };
export const toRows = (m: Record<string, string>): Row[] => Object.entries(m).map(([idp, target]) => ({ idp, target }));
export const fromRows = (rows: Row[]) => Object.fromEntries(rows.filter((r) => r.idp.trim() && r.target).map((r) => [r.idp.trim(), r.target]));

/** Rows of "provider group gives Lakehouse role or group", shared by the OIDC and SAML single sign-on settings. */
export function MappingEditor({ title, hint, rows, onChange, targets, targetLabel, emptyHint, defaultTarget }: {
  title: string; hint: string; rows: Row[]; onChange: (r: Row[]) => void; targets: string[]; targetLabel: string; emptyHint: string;
  /** What a new row gives until the admin picks; pass the least privileged choice, not the first in the list. */
  defaultTarget?: string;
}) {
  return (
    <div>
      <div className="mb-1 font-medium">{title}</div>
      <div className="mb-2 text-[12px] text-[var(--muted)]">{hint}</div>
      {rows.length === 0 && <div className="mb-2 rounded-lg border border-dashed border-[var(--line)] px-3 py-2.5 text-[var(--muted)]">{emptyHint}</div>}
      {rows.map((r, i) => (
        <div key={i} className="mb-2 flex items-center gap-2">
          <Input aria-label="Provider group" placeholder="Group name from the provider" wrapperClassName="w-full max-w-xs" value={r.idp}
            onChange={(e) => onChange(rows.map((x, j) => (j === i ? { ...x, idp: e.target.value } : x)))} />
          <span className="text-[var(--muted)]">gives</span>
          <Select label={targetLabel} value={r.target} className="w-48" onChange={(v) => onChange(rows.map((x, j) => (j === i ? { ...x, target: v } : x)))}
            options={targets.map((t) => ({ value: t, label: t }))} />
          <IconButton label="Remove mapping" icon={<X />} onClick={() => onChange(rows.filter((_, j) => j !== i))} />
        </div>
      ))}
      <Button icon={<Plus />} disabled={targets.length === 0} onClick={() => onChange([...rows, { idp: "", target: defaultTarget ?? targets[0] ?? "" }])}>Add mapping</Button>
    </div>
  );
}
