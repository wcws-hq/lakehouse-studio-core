// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { Check, CircleSlash, FlaskConical, Play, X } from "lucide-react";
import { api } from "@/app/lib";
import { Badge } from "@/components/shell/Badge";
import { Button } from "@/components/shell/Button";
import { IconTile } from "@/components/shell/IconTile";
import { Skeleton } from "@/components/shell/Skeleton";
import { cx } from "@/components/shell/cx";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import { useOnboarding } from "./OnboardingProvider";
import { probeLabel, type Probe, type ReadinessFull, type SelfTest } from "./types";

function ProbeRow({ p }: { p: Probe }) {
  const tone = p.skipped ? "neutral" : p.ok ? "ok" : "err";
  const Icon = p.skipped ? CircleSlash : p.ok ? Check : X;
  return (
    <li className="flex items-start gap-3 px-3.5 py-2.5">
      <span aria-hidden className={cx("mt-0.5 grid size-5 shrink-0 place-items-center rounded-full border",
        tone === "ok" ? "border-[var(--accent-4-line)] bg-[var(--ok-bg)] text-[var(--ok)]" : tone === "err" ? "border-[var(--accent-6-line)] bg-[var(--err-bg)] text-[var(--err)]" : "border-[var(--line-strong)] text-[var(--muted)]")}>
        <Icon size={12} strokeWidth={3} />
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{p.label}</span>
          <Badge tone={tone}>{probeLabel(p)}</Badge>
          {!p.skipped && <span className="text-[12px] tabular-nums text-[var(--faint)]">{p.ms} ms</span>}
        </div>
        <p className="text-[12px] leading-4 text-[var(--muted)]">{p.detail}</p>
      </div>
    </li>
  );
}

/**
 * Runs the real end to end probes (a SQL query, a catalog read, a job, the AI gateway, an in-app notification, a backup) and shows each result.
 * The last result is read from the server, so it is there on every device. A probe that cannot run here says so; it is never shown as passed.
 */
export function SelfTestCard() {
  const { reload } = useOnboarding();
  const [last, setLast] = useState<SelfTest | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [nonce, setNonce] = useState(0);

  useEffect(() => {
    let live = true;
    api<ReadinessFull>("/api/onboarding/readiness")
      .then((r) => { if (live) { setLast(r.selftest); setError(null); } })
      .catch((e) => { if (live) setError(errorMessage(e)); });
    return () => { live = false; };
  }, [nonce]);

  const run = async () => {
    if (running) return;
    setRunning(true);
    setError(null);
    try {
      setLast(await api<SelfTest>("/api/onboarding/selftest", { method: "POST", quiet: true }));
      void reload();
    } catch (e) { setError(errorMessage(e)); } finally { setRunning(false); }
  };

  return (
    <section aria-label="Self-test" className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
      <div className="flex flex-wrap items-start gap-3 p-4">
        <IconTile icon={<FlaskConical />} hue="violet" size="lg" />
        <div className="min-w-0 flex-1 basis-56">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-[14px] font-semibold">Self-test</h3>
            {last && <Badge tone={last.failed === 0 && last.skipped === 0 ? "ok" : last.failed > 0 ? "err" : "warn"} dot>{last.passed} passed{last.failed ? `, ${last.failed} failed` : ""}{last.skipped ? `, ${last.skipped} skipped` : ""}</Badge>}
          </div>
          <p className="mt-0.5 text-[13px] leading-5 text-[var(--muted)]">Runs the platform end to end: a SQL query, a catalog read, a job, the AI gateway, an in-app notification and a backup check. It only creates and removes its own throwaway objects.</p>
        </div>
        <Button variant="primary" icon={<Play />} loading={running} onClick={run}>{last ? "Run again" : "Run self-test"}</Button>
      </div>
      <div aria-live="polite">
        {error && <div className="px-4 pb-4"><ErrorBanner message={error} onRetry={last === undefined ? () => setNonce((n) => n + 1) : run} /></div>}
        {last === undefined && !error && <div className="px-4 pb-4"><Skeleton className="h-10 w-full rounded-lg" /></div>}
        {running && <p role="status" className="px-4 pb-4 text-[13px] text-[var(--muted)]">Running the probes. This can take up to a minute.</p>}
        {last && !running && (
          <>
            <ul className="divide-y divide-[var(--divider)] border-t border-[var(--divider)]">{last.probes.map((p) => <ProbeRow key={p.id} p={p} />)}</ul>
            <p className="border-t border-[var(--divider)] px-4 py-2 text-[12px] text-[var(--faint)]">Last run {new Date(last.ran_at).toLocaleString()}</p>
          </>
        )}
        {last === null && !running && !error && <p className="border-t border-[var(--divider)] px-4 py-3 text-[13px] text-[var(--muted)]">The self-test has not been run yet.</p>}
      </div>
    </section>
  );
}
