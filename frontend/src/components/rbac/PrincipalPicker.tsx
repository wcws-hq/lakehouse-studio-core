// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Bot, ChevronDown, User, UsersRound } from "lucide-react";
import { useCallback, useId, useRef, useState } from "react";
import { Popover, SearchInput, cx } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import type { PrincipalKind } from "./types";
import { usePrincipals, type PrincipalOption } from "./useRbac";

export const KIND_TEXT: Record<PrincipalKind, string> = { user: "User", service_principal: "Service principal", group: "Group" };

export function KindIcon({ kind, size = 14 }: { kind: PrincipalKind; size?: number }) {
  const Icon = kind === "user" ? User : kind === "group" ? UsersRound : Bot;
  return <Icon size={size} aria-hidden className="shrink-0 text-[var(--muted)]" />;
}

type Props = {
  value: string[];
  onChange: (ids: string[]) => void;
  multiple?: boolean;
  /** Limit the choice to these kinds. */
  kinds?: PrincipalKind[];
  disabled?: boolean;
  label?: string;
  placeholder?: string;
};

/** Searchable picker over users, service principals and groups. */
export function PrincipalPicker({ value, onChange, multiple, kinds, disabled, label = "Principal", placeholder }: Props) {
  const { options, loading, error, denied } = usePrincipals();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const btn = useRef<HTMLButtonElement>(null);
  const listId = useId();
  const close = useCallback(() => setOpen(false), []);
  const pool = kinds ? options.filter((o) => kinds.includes(o.kind)) : options;
  const chosen = value.map((id) => options.find((o) => o.id === id)).filter((o): o is PrincipalOption => !!o);
  const needle = q.trim().toLowerCase();
  const shown = pool.filter((o) => !needle || `${o.name} ${o.display}`.toLowerCase().includes(needle)).slice(0, 200);

  const toggle = (o: PrincipalOption) => {
    if (!multiple) { onChange([o.id]); close(); btn.current?.focus(); return; }
    onChange(value.includes(o.id) ? value.filter((v) => v !== o.id) : [...value, o.id]);
  };

  return (
    <>
      <button ref={btn} type="button" role="combobox" aria-expanded={open} aria-controls={listId} aria-label={label} disabled={disabled || loading || denied}
        onClick={() => setOpen((o) => !o)} onKeyDown={(e) => { if (e.key === "ArrowDown" && !open) { e.preventDefault(); setOpen(true); } }}
        className={cx("inline-flex min-h-8 w-full cursor-pointer items-center gap-2 rounded border bg-[var(--surface-2)] px-3 py-1 text-left text-[13px] disabled:cursor-not-allowed disabled:opacity-50",
          open ? "border-[var(--accent)] shadow-[0_0_0_3px_var(--ring)]" : "border-[var(--control-border)] hover:border-[var(--muted)]")}>
        <span className="flex min-w-0 flex-1 flex-wrap gap-x-3 gap-y-0.5">
          {chosen.length === 0 && <span className="text-[var(--muted)]">{denied ? "You cannot see the list of people" : error ? "Could not load people" : loading ? "Loading" : placeholder ?? (multiple ? "Select people and groups" : "Select a person or group")}</span>}
          {chosen.length > 3
            ? <span>{chosen.length} selected</span>
            : chosen.map((o) => <span key={o.id} className="inline-flex items-center gap-1.5"><KindIcon kind={o.kind} />{o.display}</span>)}
        </span>
        <ChevronDown size={16} aria-hidden className="shrink-0 text-[var(--muted)]" />
      </button>
      <Popover anchorRef={btn} open={open} onClose={close} matchWidth className="max-h-[360px] overflow-hidden" style={{ minWidth: 300 }}>
        <div className="border-b border-[var(--divider)] p-2">
          <SearchInput autoFocus value={q} onValueChange={setQ} placeholder="Search by name or email" aria-label="Search people and groups" wrapperClassName="w-full" />
        </div>
        <ul id={listId} role="listbox" aria-multiselectable={multiple || undefined} aria-label={label} className="max-h-[290px] overflow-auto p-1">
          {shown.length === 0 && <li className="px-3 py-4 text-center text-[var(--muted)]">Nobody matches</li>}
          {shown.map((o) => (
            <li key={o.id} role="option" aria-selected={value.includes(o.id)} tabIndex={0} onClick={() => toggle(o)}
              onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(o); } }}
              className={cx("flex cursor-pointer items-center gap-2.5 rounded-md px-2.5 py-1.5 hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:outline-none", value.includes(o.id) && "text-[var(--accent-text)]")}>
              {multiple && <span onClick={(e) => e.stopPropagation()}><Check checked={value.includes(o.id)} onChange={() => toggle(o)}><span className="sr-only">{o.display}</span></Check></span>}
              <KindIcon kind={o.kind} />
              <span className="min-w-0 flex-1 truncate">{o.display}{o.display !== o.name && <span className="ml-2 text-[12px] text-[var(--muted)]">{o.name}</span>}</span>
              <span className="text-[11px] text-[var(--muted)]">{KIND_TEXT[o.kind]}</span>
            </li>
          ))}
        </ul>
      </Popover>
    </>
  );
}
