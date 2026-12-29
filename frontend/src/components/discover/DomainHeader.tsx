// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { MoreVertical, Pencil, Trash2 } from "lucide-react";
import { Badge, Breadcrumb, IconButton, Menu } from "@/components/shell";
import { DomainTile } from "./bits";
import { Markdown } from "./Cards";
import type { Domain } from "./types";

/** Header above the assets of a real domain: icon, name, description, contacts and edit/delete. */
export default function DomainHeader({ domain, onEdit, onDelete }: { domain: Domain; onEdit?: () => void; onDelete?: () => void }) {
  const hasContacts = domain.technical_contacts.length > 0 || domain.business_contacts.length > 0;
  return (
    <div className="relative mb-4 overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--panel)] p-5 shadow-[var(--shadow-card)]">
      <span aria-hidden className="pointer-events-none absolute inset-x-0 top-0 h-px" style={{ background: `linear-gradient(90deg, transparent, ${domain.color}, transparent)` }} />
      <Breadcrumb items={[{ label: "Discover", href: "/discover" }, { label: "Domains", href: "/discover/domains" }, { label: domain.name }]} className="mb-3" />
      <div className="flex items-center gap-3">
        <DomainTile icon={domain.icon} color={domain.color} size={44} />
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-[22px] font-semibold leading-7 tracking-[-0.02em]" title={domain.name}>{domain.name}</h2>
          <div className="mt-0.5 text-[12px] text-[var(--muted)]">{domain.asset_count} {domain.asset_count === 1 ? "asset" : "assets"}</div>
        </div>
        {onEdit && onDelete && <Menu align="end" items={[{ label: "Edit domain", icon: <Pencil />, onSelect: onEdit }, { type: "separator" }, { label: "Delete domain", icon: <Trash2 />, danger: true, onSelect: onDelete }]}
          trigger={<IconButton label="Domain actions" icon={<MoreVertical />} />} />}
      </div>
      {domain.subtitle && <p className="mt-3 break-words text-[13px] text-[var(--muted)]">{domain.subtitle}</p>}
      {domain.description && <Markdown text={domain.description} className="mt-2 break-words text-[13px] leading-5 [&_ol]:list-decimal [&_ol]:pl-5 [&_ul]:list-disc [&_ul]:pl-5" />}
      {hasContacts && (
        <dl className="mt-4 grid grid-cols-[140px_1fr] items-center gap-y-2 text-[13px]">
          {domain.technical_contacts.length > 0 && <><dt className="text-[var(--muted)]">Technical contacts</dt><dd className="flex flex-wrap gap-1.5">{domain.technical_contacts.map((c) => <Badge key={c} tone="info" className="max-w-full"><span className="truncate">{c}</span></Badge>)}</dd></>}
          {domain.business_contacts.length > 0 && <><dt className="text-[var(--muted)]">Business contacts</dt><dd className="flex flex-wrap gap-1.5">{domain.business_contacts.map((c) => <Badge key={c} tone="violet" className="max-w-full"><span className="truncate">{c}</span></Badge>)}</dd></>}
        </dl>
      )}
    </div>
  );
}
