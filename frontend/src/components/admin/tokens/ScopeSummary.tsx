// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState } from "react";
import { Badge, Popover } from "@/components/shell";
import { RiskBadge } from "./RiskBadge";
import { scopeLabel, type ScopeCatalog, type ScopeDef, type Token } from "./scopes";

const SHOWN = 2;

/** What a token may do in a table cell: its preset or first permissions, the access level and a popover with the full list. */
export function ScopeSummary({ token, catalog, byId, onRotate }: { token: Token; catalog: ScopeCatalog | null; byId: Map<string, ScopeDef>; onRotate: () => void }) {
  const anchor = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);

  if (token.legacy) {
    return (
      <div className="space-y-1">
        <Badge tone="err">Legacy full access</Badge>
        <div className="text-xs text-[var(--muted)]">Can do everything its owner can. <button type="button" className="text-[var(--accent)] hover:underline" onClick={onRotate}>Rotate to a scoped token</button></div>
      </div>
    );
  }
  if (token.all_permissions) return <Badge tone="err">All permissions</Badge>;

  const preset = token.preset ? catalog?.presets.find((p) => p.id === token.preset) : undefined;
  const effective = token.effective_scopes;
  const labels = token.scopes.slice(0, SHOWN).map((id) => scopeLabel(id, byId));
  const more = preset ? effective.length : token.scopes.length - labels.length;

  return (
    <div className="flex flex-wrap items-center gap-1">
      <RiskBadge level={token.risk} />
      {preset ? <Badge tone="info">{preset.label}</Badge> : labels.map((l) => <Badge key={l}>{l}</Badge>)}
      {more > 0 && (
        <button ref={anchor} type="button" aria-expanded={open} aria-haspopup="dialog" onClick={() => setOpen((v) => !v)}
          className="rounded-[4px] px-1 text-xs text-[var(--accent)] hover:underline">
          {preset ? `${more} permissions` : `+${more} more`}
        </button>
      )}
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} role="dialog" label="All permissions of this token" className="w-[320px] p-3">
        <ul className="max-h-64 space-y-1 overflow-auto text-[13px]">
          {effective.map((id) => {
            const scope = byId.get(id);
            return (
              <li key={id} className="flex items-center gap-2">
                <span className="min-w-0 flex-1 truncate">{scope?.label ?? id}</span>
                {scope && <RiskBadge level={scope.level} />}
              </li>
            );
          })}
        </ul>
      </Popover>
    </div>
  );
}
