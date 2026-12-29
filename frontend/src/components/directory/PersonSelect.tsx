// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { X } from "lucide-react";
import { cx } from "@/components/shell";
import { DirectoryPicker, DirectoryName } from "./DirectoryPicker";
import { useDirectoryNames, type DirectoryEntry } from "./directory";

const CHIP = "inline-flex h-8 min-w-0 max-w-full items-center justify-between gap-2 rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-3 text-[13px]";

/**
 * Choose one person by username with a type-ahead: shows the chosen person (clearable) or, with nobody chosen, the search box. `emptyLabel` says what no
 * selection means ("Anyone", "Nobody in particular").
 */
export function PersonSelect({ value, onChange, label, emptyLabel, className, disabled }: {
  value: string; onChange: (username: string) => void; label: string; emptyLabel?: string; className?: string; disabled?: boolean;
}) {
  const nameOf = useDirectoryNames();
  if (value) {
    return (
      <span className={cx(CHIP, disabled && "opacity-50", className)}>
        <DirectoryName entry={{ kind: "user", name: nameOf(value) }} />
        <button type="button" aria-label={`Clear ${label}`} disabled={disabled} onClick={() => onChange("")} className="flex rounded text-[var(--muted)] hover:text-[var(--text)]"><X size={14} /></button>
      </span>
    );
  }
  return (
    <span className={cx("inline-flex min-w-0", className)}>
      <DirectoryPicker kinds={["user"]} label={label} disabled={disabled} placeholder={emptyLabel ? `${emptyLabel}. Type to find a person` : "Type to find a person"}
        onPick={(e) => onChange(e.username ?? "")} />
    </span>
  );
}

/** Choose one person and keep the whole directory entry (id and username), for actions that take an id. */
export function PersonPick({ value, onChange, label, className, disabled }: {
  value: DirectoryEntry | null; onChange: (person: DirectoryEntry | null) => void; label: string; className?: string; disabled?: boolean;
}) {
  if (value) {
    return (
      <span className={cx(CHIP, disabled && "opacity-50", className)}>
        <DirectoryName entry={value} />
        {value.username && value.username !== value.name && <span className="truncate text-[12px] text-[var(--muted)]">{value.username}</span>}
        <button type="button" aria-label={`Clear ${label}`} disabled={disabled} onClick={() => onChange(null)} className="flex rounded text-[var(--muted)] hover:text-[var(--text)]"><X size={14} /></button>
      </span>
    );
  }
  return (
    <span className={cx("inline-flex min-w-0", className)}>
      <DirectoryPicker kinds={["user"]} label={label} disabled={disabled} placeholder="Type to find a person" onPick={onChange} />
    </span>
  );
}
