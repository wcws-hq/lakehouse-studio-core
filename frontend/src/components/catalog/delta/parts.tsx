// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRef, useState, type ReactNode } from "react";
import { CheckCircle2 } from "lucide-react";
import { toast } from "@/components/shell";
import { PanelCard } from "../kit";

export function Section({ title, description, children }: { title: string; description?: ReactNode; children: ReactNode }) {
  return (
    <PanelCard title={title}>
      <div className="flex flex-col gap-3 p-3">
        {description && <p className="text-[var(--muted)]">{description}</p>}
        {children}
      </div>
    </PanelCard>
  );
}

/** Runs an async action with busy and result state; a failure is shown as a toast. A second call while one runs does nothing and returns null. */
export function useRun<R>() {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<R | null>(null);
  const running = useRef(false);
  async function run(fn: () => Promise<R>): Promise<R | null> {
    if (running.current) return null;
    running.current = true;
    setBusy(true);
    try {
      const r = await fn();
      setResult(r);
      return r;
    } catch (e) {
      setResult(null);
      toast.error(e);
      return null;
    } finally {
      running.current = false;
      setBusy(false);
    }
  }
  return { busy, result, run };
}

export function ResultBox({ title, metrics }: { title: ReactNode; metrics?: Record<string, unknown> }) {
  const rows = Object.entries(metrics ?? {}).filter(([, v]) => typeof v === "number" || typeof v === "string");
  return (
    <div className="rounded-lg border border-[var(--accent-4-line)] bg-[var(--ok-bg)] p-3">
      <div className="mb-1 flex items-center gap-2 font-semibold text-[var(--ok)]"><CheckCircle2 size={16} />{title}</div>
      {rows.length > 0 && (
        <dl className="grid grid-cols-[repeat(auto-fill,minmax(240px,1fr))] gap-x-6 gap-y-1 text-[12px]">
          {rows.map(([k, v]) => <div key={k} className="flex justify-between gap-3"><dt className="truncate text-[var(--muted)]">{k}</dt><dd className="mono">{String(v)}</dd></div>)}
        </dl>
      )}
    </div>
  );
}
