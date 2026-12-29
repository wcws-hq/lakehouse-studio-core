// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { Database, Trash2 } from "lucide-react";
import { api } from "@/app/lib";
import { Badge } from "@/components/shell/Badge";
import { Button } from "@/components/shell/Button";
import { IconTile } from "@/components/shell/IconTile";
import { toast } from "@/components/shell/toast";
import { cx } from "@/components/shell/cx";
import { useOnboarding } from "./OnboardingProvider";
import type { SampleAnswer } from "./types";

/**
 * One click loads a demo catalog, a starter query, dashboard, notebook, glossary terms and a job, all tagged as sample, so a new workspace is
 * never empty. One click removes exactly what was loaded. Both are safe to press twice: the second press changes nothing.
 */
export function SampleContentCard({ compact }: { compact?: boolean }) {
  const { state, reload } = useOnboarding();
  const [busy, setBusy] = useState<"load" | "remove" | null>(null);
  const [skipped, setSkipped] = useState<NonNullable<SampleAnswer["skipped"]>>([]);
  if (!state) return null;
  const { loaded, items } = state.sample;
  const canManage = state.can_manage && !state.read_only;

  const run = async (kind: "load" | "remove") => {
    if (busy) return;
    setBusy(kind);
    try {
      const answer = await api<SampleAnswer>("/api/onboarding/sample-content", { method: kind === "load" ? "POST" : "DELETE" });
      setSkipped(answer.skipped ?? []);
      if (!answer.changed) toast.info(kind === "load" ? "The sample content was already loaded." : "There was no sample content to remove.");
      else toast.success(kind === "load" ? `Loaded ${answer.created?.length ?? 0} sample items` : `Removed ${answer.removed?.length ?? 0} sample items`);
      await reload();
    } catch { /* api() has shown the reason */ } finally { setBusy(null); }
  };

  return (
    <section aria-label="Sample content" className={cx("rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4", compact && "bg-[var(--surface-2)] p-3.5")}>
      <div className="flex flex-wrap items-start gap-3">
        <IconTile icon={<Database />} hue="emerald" size="lg" />
        <div className="min-w-0 flex-1 basis-56">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-[14px] font-semibold">Sample data and starter content</h3>
            {loaded ? <Badge tone="ok" dot>Loaded</Badge> : <Badge>Not loaded</Badge>}
          </div>
          <p className="mt-0.5 text-[13px] leading-5 text-[var(--muted)]">
            A demo catalog with tables, plus a query, a dashboard, a notebook, glossary terms and a job. Everything is tagged as sample and named so it never clashes with your own work.
          </p>
        </div>
        {canManage ? (
          loaded
            ? <Button icon={<Trash2 />} loading={busy === "remove"} disabled={busy !== null} onClick={() => run("remove")}>Remove sample content</Button>
            : <Button variant="primary" loading={busy === "load"} disabled={busy !== null} onClick={() => run("load")}>Load sample data and starter content</Button>
        ) : (
          <span className="text-[12px] text-[var(--muted)]">{state.read_only ? "Read-only environment" : "An owner or admin can load this"}</span>
        )}
      </div>
      {loaded && items.length > 0 && !compact && (
        <ul className="mt-3 flex flex-wrap gap-1.5">
          {items.slice(0, 12).map((i) => (
            <li key={`${i.kind}:${i.name}`}>
              <Link href={i.href} className="inline-flex max-w-[260px] items-center gap-1.5 truncate rounded-md border border-[var(--line)] bg-[var(--surface-2)] px-2 py-0.5 text-[12px] hover:border-[var(--accent-line)]">
                <span className="text-[var(--faint)]">{i.kind}</span><span className="truncate">{i.name}</span>
              </Link>
            </li>
          ))}
          {items.length > 12 && <li className="px-1 py-0.5 text-[12px] text-[var(--muted)]">and {items.length - 12} more</li>}
        </ul>
      )}
      {skipped.length > 0 && (
        <ul className="mt-3 space-y-0.5 text-[12px] text-[var(--warn)]">{skipped.map((s) => <li key={`${s.kind}:${s.name}`}>Skipped {s.kind} {s.name}: {s.reason}</li>)}</ul>
      )}
    </section>
  );
}
