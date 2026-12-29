// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { EllipsisVertical, ExternalLink, Star, X } from "lucide-react";
import { Badge, Button, IconButton, Menu, type MenuEntry } from "@/components/shell";
import { formatBytes, formatDate } from "./ui";
import { KIND_LABEL, KIND_TONE, KindTile, OwnerChip, ROOT_ID, type BrowserNode } from "./BrowserShared";

/** Side panel with the facts the workspace knows about one item. */
export function BrowserDetails({ node, href, menuFor, onClose, onToggleStar }: { node: BrowserNode; href: string; menuFor: (n: BrowserNode) => MenuEntry[]; onClose: () => void; onToggleStar?: (n: BrowserNode) => void }) {
  const menu = menuFor(node);
  const kind = KIND_LABEL[node.kind].toLowerCase();
  const rows: [string, React.ReactNode][] = [["Owner", <OwnerChip key="o" name={node.owner} />], ["Created", formatDate(node.created_at)], ["Last modified", formatDate(node.updated_at)]];
  if (node.kind === "file") rows.push(["Size", formatBytes(node.size ?? 0)], ["Type", node.mime ?? ""], ["SHA-256", <span key="sha" className="mono break-all text-[12px]" title={node.sha256 ?? ""}>{(node.sha256 ?? "").slice(0, 16)}</span>]);
  return (
    <aside aria-label={`${KIND_LABEL[node.kind]} details`} className="flex w-[320px] shrink-0 flex-col overflow-auto border-l border-[var(--line)] bg-[var(--surface-1)] px-4 pt-3">
      <div className="flex items-center justify-between">
        <h2 className="font-semibold">{KIND_LABEL[node.kind]} details</h2>
        <div className="flex items-center">
          {menu.length > 0 && <Menu align="end" items={menu} trigger={<IconButton label="More actions" icon={<EllipsisVertical />} size="sm" />} />}
          <IconButton label="Close details" icon={<X />} size="sm" onClick={onClose} />
        </div>
      </div>
      <div className="mt-4 flex items-start gap-3">
        <KindTile kind={node.kind} size="lg" glow />
        <div className="min-w-0 flex-1">
          <h3 className="break-words text-[18px] font-semibold leading-6">{node.name}</h3>
          <div className="mt-1"><Badge tone={KIND_TONE[node.kind]}>{KIND_LABEL[node.kind]}</Badge></div>
        </div>
        {onToggleStar && node.id !== ROOT_ID && (
          <IconButton label={node.starred ? "Remove from favorites" : "Add to favorites"} icon={<Star className={node.starred ? "fill-[var(--warn)] text-[var(--warn)]" : ""} />}
            size="sm" onClick={() => onToggleStar(node)} />
        )}
      </div>
      <Button className="mt-4 self-start" size="sm" href={href} icon={<ExternalLink />}>Open {kind}</Button>
      <p className="mt-4 break-all rounded-md bg-[var(--surface-2)] px-2.5 py-2 font-mono text-[12px] text-[var(--muted)]">{node.path}</p>
      <div className="my-4 h-px bg-[var(--divider)]" />
      <h4 className="font-semibold">About this {kind}</h4>
      <dl className="mt-3 grid grid-cols-[94px_minmax(0,1fr)] items-center gap-x-2 gap-y-2.5">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-[var(--muted)]">{k}</dt>
            <dd className="min-w-0">{v}</dd>
          </div>
        ))}
      </dl>
    </aside>
  );
}
