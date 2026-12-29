// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { X } from "lucide-react";
import { Badge, Select } from "@/components/shell";
import type { Condition, PrincipalOption, Principals } from "./api";

export const EMPTY_CONDITION: Condition = { mode: "apply_to", groups: [], roles: [], users: [], admins_exempt: true };

function NamePicker({ label, options, value, onChange }: { label: string; options: PrincipalOption[]; value: string[]; onChange: (v: string[]) => void }) {
  const free = options.filter((o) => !value.includes(o.name));
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span className="w-14 shrink-0 text-[var(--muted)]">{label}</span>
      {value.map((v) => (
        <Badge key={v}>{v}<button type="button" aria-label={`Remove ${v}`} onClick={() => onChange(value.filter((x) => x !== v))}><X size={12} /></button></Badge>
      ))}
      <Select<string> aria-label={`Add ${label.toLowerCase()}`} value={null} placeholder={free.length ? "Add..." : "None left"} disabled={free.length === 0} className="min-w-[140px]"
        options={free.map((o) => ({ value: o.name, label: o.name, description: o.detail }))} onChange={(v) => onChange([...value, v])} />
    </div>
  );
}

/** Who a policy restricts: only the listed principals, or everyone except them, with an admin exemption switch. */
export default function ConditionEditor({ value, onChange, principals }: { value: Condition; onChange: (c: Condition) => void; principals: Principals }) {
  const set = (patch: Partial<Condition>) => onChange({ ...value, ...patch });
  return (
    <div className="flex flex-col gap-3 rounded border border-[var(--border)] p-3">
      <div className="flex items-center gap-3">
        <span className="font-semibold">Applies to</span>
        <Select<Condition["mode"]> aria-label="Applies to" value={value.mode} onChange={(mode) => set({ mode })} className="w-[260px]"
          options={[{ value: "apply_to", label: "Only the principals below" }, { value: "exempt", label: "Everyone except the principals below" }]} />
      </div>
      <NamePicker label="Groups" options={principals.groups} value={value.groups} onChange={(groups) => set({ groups })} />
      <NamePicker label="Roles" options={principals.roles} value={value.roles} onChange={(roles) => set({ roles })} />
      <NamePicker label="Users" options={principals.users.map((u) => ({ ...u, name: u.username ?? u.name }))} value={value.users} onChange={(users) => set({ users })} />
      <label className="flex items-center gap-2">
        <input type="checkbox" className="size-4 accent-[var(--accent)]" checked={value.admins_exempt} onChange={(e) => set({ admins_exempt: e.target.checked })} />
        <span>Workspace administrators are exempt</span>
      </label>
    </div>
  );
}
