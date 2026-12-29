// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import UsageBar, { UsageSkeleton } from "./UsageBar";
import { fmtReset, type MyKind, type MyUsage } from "./types";

const SOURCE: Record<MyKind["user"]["source"], string> = { override: "A limit set for you", default: "The default limit for everyone", none: "No limit for you" };

/** What the signed-in person may use and has used today, so a refusal can be understood. */
export default function MyUsageTab() {
  const me = useFetch<MyUsage>("/api/quotas/me", 30000);
  if (me.error) return <ErrorBanner>{me.error}</ErrorBanner>;
  if (!me.data) return <UsageSkeleton label="Loading your usage" />;

  return (
    <div>
      <p className="mb-5 max-w-[760px] leading-5 text-[var(--muted)]">
        Limits that apply to you, {me.data.username}, and what you have used on UTC day {me.data.day}. Daily limits reset in {fmtReset(me.data.resets_at)}.
        A request that goes over a limit is refused with a message that names it.
      </p>
      <div className="grid gap-4 md:grid-cols-2">
        {me.data.kinds.map((k) => {
          const personal = k.user.limit !== null;
          const shared = k.workspace.limit !== null;
          return (
            <section key={k.kind} aria-label={k.label} className="min-w-0 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
              <h3 className="font-semibold">{k.label}</h3>
              <p className="mb-3 text-[12px] leading-4 text-[var(--muted)]">{k.description}</p>
              <div className="grid gap-4">
                {personal && <UsageBar label="You" unit={k.unit} used={k.user.used} limit={k.user.limit} note={`${SOURCE[k.user.source]}.`} />}
                {shared && <UsageBar label="Whole workspace" unit={k.unit} used={k.workspace.used} limit={k.workspace.limit} note="Counts everyone together, administrators included." />}
                {!personal && !shared && <UsageBar label={k.unit === "count" ? "Running now" : "Used"} unit={k.unit} used={k.user.used ?? k.workspace.used} limit={null} />}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}
