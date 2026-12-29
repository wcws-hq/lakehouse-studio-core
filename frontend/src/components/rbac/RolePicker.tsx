// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown } from "lucide-react";
import { useCallback, useId, useMemo, useRef, useState } from "react";
import { Popover, SearchInput, cx } from "@/components/shell";
import { Check } from "@/components/admin/ui";
import { KIND_LABEL, RoleBadge } from "./RoleBadge";
import { RiskBadge } from "./RiskBadge";
import type { RbacRole, ScopeType } from "./types";
import { useRegistry, useRoles } from "./useRbac";

export type RolePickerProps = {
  /** Selected role ids. */
  value: string[];
  onChange: (ids: string[]) => void;
  multiple?: boolean;
  /** At workspace scope, roles made only of account permissions are disabled (they would grant nothing there). */
  scope?: ScopeType;
  disabled?: boolean;
  /** Role ids that cannot be chosen. */
  exclude?: string[];
};

/** Searchable role dropdown: one role, or several with checkboxes. Loads roles itself. */
export function RolePicker({ value, onChange, multiple, scope, disabled, exclude }: RolePickerProps) {
  const roles = useRoles();
  const registry = useRegistry();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const btn = useRef<HTMLButtonElement>(null);
  const listId = useId();
  const close = useCallback(() => setOpen(false), []);
  const accountOnly = useMemo(() => {
    const account = new Set((registry.data?.permissions ?? []).filter((p) => p.account).map((p) => p.key));
    return (r: RbacRole) => r.permissions.length > 0 && r.permissions.every((p) => account.has(p));
  }, [registry.data]);

  const all = roles.data ?? [];
  const chosen = all.filter((r) => value.includes(r.id));
  const shown = all.filter((r) => !exclude?.includes(r.id) && `${r.name} ${r.description}`.toLowerCase().includes(q.toLowerCase()));
  const blocked = (r: RbacRole) => scope === "workspace" && accountOnly(r);

  const toggle = (r: RbacRole) => {
    if (blocked(r)) return;
    if (!multiple) { onChange([r.id]); close(); btn.current?.focus(); return; }
    onChange(value.includes(r.id) ? value.filter((v) => v !== r.id) : [...value, r.id]);
  };

  return (
    <>
      <button ref={btn} type="button" role="combobox" aria-expanded={open} aria-controls={listId} aria-label={multiple ? "Roles" : "Role"} disabled={disabled || !roles.data}
        onClick={() => setOpen((o) => !o)}
        onKeyDown={(e) => { if (e.key === "ArrowDown" && !open) { e.preventDefault(); setOpen(true); } }}
        className={cx("inline-flex min-h-8 w-full cursor-pointer items-center gap-2 rounded border bg-[var(--surface-2)] px-3 py-1 text-left text-[13px] disabled:cursor-not-allowed disabled:opacity-50",
          open ? "border-[var(--accent)] shadow-[0_0_0_3px_var(--ring)]" : "border-[var(--control-border)] hover:border-[var(--muted)]")}>
        <span className="flex min-w-0 flex-1 flex-wrap gap-1">
          {chosen.length === 0 && <span className="text-[var(--muted)]">{roles.error ? "Could not load roles" : roles.data ? (multiple ? "Select roles" : "Select a role") : "Loading roles"}</span>}
          {chosen.map((r) => <RoleBadge key={r.id} role={r} />)}
        </span>
        <ChevronDown size={16} aria-hidden className="shrink-0 text-[var(--muted)]" />
      </button>
      <Popover anchorRef={btn} open={open} onClose={close} matchWidth className="max-h-[360px] overflow-hidden" style={{ minWidth: 320 }}>
        <div className="border-b border-[var(--divider)] p-2">
          <SearchInput autoFocus value={q} onValueChange={setQ} placeholder="Search roles" aria-label="Search roles" wrapperClassName="w-full" />
        </div>
        <ul id={listId} role="listbox" aria-multiselectable={multiple || undefined} aria-label="Roles" className="max-h-[290px] overflow-auto p-1">
          {shown.length === 0 && <li className="px-3 py-4 text-center text-[var(--muted)]">No role matches</li>}
          {shown.map((r) => {
            const off = blocked(r);
            return (
              <li key={r.id} role="option" aria-selected={value.includes(r.id)} aria-disabled={off || undefined} tabIndex={0}
                onClick={() => toggle(r)} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(r); } }}
                className={cx("flex cursor-pointer items-start gap-2.5 rounded-md px-2.5 py-1.5 hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:outline-none", off && "cursor-not-allowed opacity-45")}>
                {multiple && <span className="mt-0.5" onClick={(e) => e.stopPropagation()}><Check checked={value.includes(r.id)} disabled={off} onChange={() => toggle(r)}><span className="sr-only">{r.name}</span></Check></span>}
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-2"><span className="font-medium">{r.name}</span><span className="text-[11px] text-[var(--muted)]">{KIND_LABEL[r.kind]}</span><RiskBadge risk={r.risk} short /></span>
                  <span className="block truncate text-[12px] text-[var(--muted)]">{off ? "Account permissions only. Assign it at account scope." : r.description || `${r.permissions.length} permissions`}</span>
                </span>
              </li>
            );
          })}
        </ul>
      </Popover>
    </>
  );
}
