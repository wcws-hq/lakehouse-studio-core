// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ArrowRight, Lock, Star } from "lucide-react";
import { envColorVar } from "@/components/env/envColor";
import { Badge, Button, Spinner, cx } from "@/components/shell";
import { relativeTime } from "@/components/notify/format";
import { RoleBadge } from "@/components/rbac/RoleBadge";
import type { PickerWorkspace } from "./types";

/** Whether a workspace can be opened right now, and the reason when it cannot. */
export function blockedReason(w: PickerWorkspace): string | null {
  if (w.suspended) return "This workspace is suspended. Ask an account admin to resume it.";
  return null;
}

/**
 * One selectable workspace. The card body is a radio-like button (Enter or Space opens it); "Make default" is a sibling button so no
 * interactive element is nested inside another.
 */
export default function WorkspaceCard({ workspace: w, busy, locked, onOpen, onMakeDefault }: {
  workspace: PickerWorkspace; busy: boolean; locked: boolean; onOpen: () => void; onMakeDefault: () => void;
}) {
  const blocked = blockedReason(w);
  const color = envColorVar(w.color);
  const visited = w.last_visited_at ? relativeTime(new Date(w.last_visited_at).getTime()) : null;
  return (
    <li className={cx("relative overflow-hidden rounded-xl border bg-[var(--panel)] transition-[border-color,box-shadow,transform] motion-reduce:transition-none",
      blocked ? "border-[var(--line)] opacity-75" : "border-[var(--line)] focus-within:border-[var(--accent)] hover:border-[var(--line-strong)] hover:shadow-[var(--panel-glow)]")}>
      <span aria-hidden className="absolute inset-y-0 left-0 w-1" style={{ background: color }} />
      <button type="button" disabled={!!blocked || locked} onClick={onOpen} aria-describedby={blocked ? `${w.slug}-why` : undefined}
        className="flex min-h-[88px] w-full cursor-pointer items-start gap-3 py-4 pl-5 pr-4 text-left outline-none focus-visible:shadow-[inset_0_0_0_2px_var(--accent)] disabled:cursor-not-allowed">
        <span aria-hidden className="mt-1.5 inline-block size-2.5 shrink-0 rounded-full" style={{ background: color, boxShadow: `0 0 10px -1px ${color}` }} />
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="truncate text-[15px] font-semibold leading-6 tracking-tight text-[var(--text)]">{w.name}</span>
            {w.is_default && <Badge tone="info" icon={<Star />}>Default</Badge>}
            {w.is_current && <Badge tone="ok" dot>Current</Badge>}
            {w.suspended ? <Badge tone="err" dot>Suspended</Badge> : w.status === "starting" ? <Badge tone="warn" dot>Starting</Badge> : null}
            {w.protected && <Badge tone="warn" icon={<Lock />}>Protected</Badge>}
          </span>
          {w.description && <span className="mt-0.5 line-clamp-2 block text-[13px] leading-5 text-[var(--muted)]">{w.description}</span>}
          <span className="mt-2 flex flex-wrap items-center gap-1.5">
            {w.roles.length === 0 ? <span className="text-[12px] text-[var(--muted)]">No role assigned</span> : w.roles.map((r) => <RoleBadge key={r} role={{ id: r, name: r }} />)}
            <span className="text-[12px] text-[var(--muted)]">{visited ? `Last visited ${visited}` : "Never visited"}</span>
          </span>
          {blocked && <span id={`${w.slug}-why`} className="mt-2 block text-[12px] text-[var(--err)]">{blocked}</span>}
        </span>
        <span aria-hidden className="mt-1 flex size-6 shrink-0 items-center justify-center text-[var(--muted)]">
          {busy ? <Spinner size={16} /> : <ArrowRight size={16} />}
        </span>
        {busy && <span className="sr-only" role="status">Opening {w.name}</span>}
      </button>
      {!w.is_default && !blocked && (
        <div className="flex justify-end border-t border-[var(--divider)] px-3 py-1.5">
          <Button size="sm" variant="ghost" icon={<Star />} disabled={locked} onClick={onMakeDefault} aria-label={`Make default workspace: ${w.name}`}>Make default</Button>
        </div>
      )}
    </li>
  );
}
