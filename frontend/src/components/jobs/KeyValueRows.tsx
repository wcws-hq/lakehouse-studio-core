// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Plus, Trash2 } from "lucide-react";
import { Button, IconButton, Input, Select } from "@/components/shell";
import { SecretReferencePicker } from "@/components/secrets/SecretReferencePicker";

export type KV = { key: string; value: string };

/** Key/value rows with a delete button each. `keyOptions` turns the key into a choice; `fixedKeys` shows the keys as plain text. */
export function KeyValueRows({ rows, onChange, keyOptions, fixedKeys, addLabel = "Add", keyPlaceholder = "Key", valuePlaceholder = "Value", secrets }: {
  rows: KV[]; onChange: (rows: KV[]) => void; keyOptions?: { value: string; label: string }[]; fixedKeys?: boolean;
  addLabel?: string; keyPlaceholder?: string; valuePlaceholder?: string;
  /** Offer the key button that inserts a `{{secrets/...}}` reference into a value. */
  secrets?: boolean;
}) {
  const set = (i: number, patch: Partial<KV>) => onChange(rows.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  const free = keyOptions?.filter((o) => !rows.some((r) => r.key === o.value));
  return (
    <div className="space-y-2">
      {rows.map((r, i) => (
        <div key={i} className="flex items-center gap-2">
          {keyOptions ? (
            <Select<string> className="w-[240px]" value={r.key || null} placeholder={keyPlaceholder} onChange={(key) => set(i, { key })}
              options={keyOptions.filter((o) => o.value === r.key || !rows.some((x) => x.key === o.value))} />
          ) : fixedKeys ? (
            <span className="mono w-[240px] shrink-0 truncate text-[12px]" title={r.key}>{r.key}</span>
          ) : (
            <Input aria-label="Key" wrapperClassName="w-[240px]" value={r.key} placeholder={keyPlaceholder} onChange={(e) => set(i, { key: e.target.value })} />
          )}
          <Input aria-label={`Value of ${r.key || "parameter"}`} wrapperClassName="min-w-0 flex-1" value={r.value} placeholder={valuePlaceholder} onChange={(e) => set(i, { value: e.target.value })}
            trailing={secrets ? <SecretReferencePicker onPick={(ref) => set(i, { value: r.value + ref })} /> : undefined} />
          {!fixedKeys && <IconButton label="Remove" icon={<Trash2 />} onClick={() => onChange(rows.filter((_, j) => j !== i))} />}
        </div>
      ))}
      {!fixedKeys && (!free || free.length > 0) && (
        <Button icon={<Plus />} onClick={() => onChange([...rows, { key: "", value: "" }])}>{addLabel}</Button>
      )}
    </div>
  );
}
