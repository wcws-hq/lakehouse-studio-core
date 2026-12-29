// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { Badge, Skeleton } from "@/components/shell";
import type { Invite } from "./types";

function toDate(value: number | string): Date | null {
  const d = typeof value === "number" ? new Date(value < 1e12 ? value * 1000 : value) : new Date(value);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "Oct 22, 2026 (in 6 days)". `now` is passed in so the render stays pure. */
function expiry(value: number | string, now: number): string {
  const date = toDate(value);
  if (!date) return "Unknown";
  const text = date.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
  const days = Math.ceil((date.getTime() - now) / 86_400_000);
  if (days <= 0) return `${text} (today)`;
  return `${text} (in ${days} ${days === 1 ? "day" : "days"})`;
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 border-b border-[var(--divider)] py-2.5 last:border-b-0">
      <dt className="shrink-0 text-[var(--muted)]">{label}</dt>
      <dd className="min-w-0 text-right font-medium [overflow-wrap:anywhere]">{children}</dd>
    </div>
  );
}

/** Who invited you, the roles you get and when the invitation runs out. */
export function InviteDetails({ invite, now }: { invite: Invite; now: number }) {
  return (
    <dl className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-4">
      <Row label="Invited by">{invite.invited_by || "An administrator"}</Row>
      <Row label="Your access">
        {invite.roles.length > 0
          ? <span className="inline-flex flex-wrap justify-end gap-1.5">{invite.roles.map((r) => <Badge key={r} tone="info">{r}</Badge>)}</span>
          : <span className="font-normal text-[var(--muted)]">Standard access</span>}
      </Row>
      <Row label="Expires">{expiry(invite.expires_at, now)}</Row>
    </dl>
  );
}

/** Same footprint as the loaded page so nothing jumps when the invitation arrives. */
export function InviteSkeleton() {
  return (
    <div role="status" aria-label="Loading your invitation" className="flex flex-col gap-4">
      <Skeleton className="h-[116px] w-full rounded-lg" />
      <Skeleton className="h-11 w-full rounded-lg" />
      <Skeleton className="h-11 w-full rounded-lg" />
      <Skeleton className="h-11 w-full rounded-lg" />
    </div>
  );
}
