// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { AlertTriangle, RefreshCw } from "lucide-react";
import { Badge, Button, IconTile, Spinner, cx, type BadgeTone, type Hue } from "@/components/shell";

const RUN_TONE: Record<string, { tone: BadgeTone; label: string }> = {
  FINISHED: { tone: "ok", label: "Finished" },
  RUNNING: { tone: "info", label: "Running" },
  FAILED: { tone: "err", label: "Failed" },
  KILLED: { tone: "err", label: "Killed" },
  SCHEDULED: { tone: "neutral", label: "Scheduled" },
};

/** Status of an MLflow run as a tinted badge; a running run shows a spinner instead of a dot. */
export function RunStatus({ status, label }: { status: string; label?: string }) {
  const s = RUN_TONE[status] ?? { tone: "neutral" as BadgeTone, label: status.charAt(0).toUpperCase() + status.slice(1).toLowerCase() };
  const running = status === "RUNNING";
  return <Badge tone={s.tone} dot={!running} icon={running ? <Spinner size={12} className="text-current" /> : undefined}>{label ?? s.label}</Badge>;
}

const TRACE_TONE: Record<string, { tone: BadgeTone; label: string }> = {
  OK: { tone: "ok", label: "OK" },
  ERROR: { tone: "err", label: "Error" },
  IN_PROGRESS: { tone: "info", label: "In progress" },
};

/** State of an MLflow trace as a tinted badge. */
export function TraceState({ state }: { state: string }) {
  const s = TRACE_TONE[state] ?? { tone: "neutral" as BadgeTone, label: state };
  return <Badge tone={s.tone} dot>{s.label}</Badge>;
}

/** Bordered surface with a tinted header row. `actions` sit at the right edge of the header. */
export function Card({ title, count, actions, children, className, bodyClassName }: { title: ReactNode; count?: number; actions?: ReactNode; children: ReactNode; className?: string; bodyClassName?: string }) {
  return (
    <section className={cx("overflow-hidden rounded-lg border border-[var(--line)] bg-[var(--panel)] shadow-[var(--shadow-card)]", className)}>
      <header className="flex min-h-10 items-center gap-3 border-b border-[var(--divider)] bg-[var(--raised)] px-4 py-2 font-semibold">
        <span className="min-w-0 truncate">{title}{count !== undefined && <span className="ml-1.5 font-normal text-[var(--muted)]">({count})</span>}</span>
        {actions && <div className="ml-auto flex shrink-0 items-center gap-2 font-normal">{actions}</div>}
      </header>
      <div className={bodyClassName}>{children}</div>
    </section>
  );
}

/** Tinted metric tile: icon, small label and a large value. */
export function StatTile({ icon, hue, label, children, title }: { icon: ReactNode; hue: Hue; label: string; children: ReactNode; title?: string }) {
  return (
    <div className="flex min-w-0 items-center gap-3 rounded-lg border border-[var(--line)] bg-[var(--panel)] px-3.5 py-3 shadow-[var(--shadow-card)]" title={title}>
      <IconTile icon={icon} hue={hue} size="md" />
      <div className="min-w-0">
        <div className="text-[12px] leading-4 text-[var(--muted)]">{label}</div>
        <div className="truncate text-[15px] font-semibold leading-6">{children}</div>
      </div>
    </div>
  );
}

/** A request that failed, said plainly, with a way to try again. */
export function ErrorState({ message, onRetry, title = "Could not load this data", compact }: { message: string; onRetry?: () => void; title?: string; compact?: boolean }) {
  return (
    <div role="alert" className={cx("mx-auto flex max-w-[560px] flex-col items-center gap-3 text-center", compact ? "py-6" : "py-14")}>
      <IconTile icon={<AlertTriangle />} hue="rose" size="lg" glow />
      <div>
        <div className="text-[16px] font-semibold leading-6">{title}</div>
        <div className="mt-1 whitespace-pre-wrap break-words text-[var(--muted)]">{message}</div>
      </div>
      {onRetry && <Button icon={<RefreshCw />} onClick={onRetry}>Try again</Button>}
    </div>
  );
}

/** Inline accent dot for a run in a legend or table. The color is a resolved chart color, so it matches the chart marks. */
export function RunDot({ color, className }: { color: string; className?: string }) {
  return <span aria-hidden className={cx("inline-block size-2.5 shrink-0 rounded-full shadow-[0_0_8px_-1px_currentColor]", className)} style={{ background: color, color }} />;
}

/** Hue to use for a type or category chip in the experiments area. */
export const TYPE_HUE: Record<string, Hue> = { agents: "violet", machine_learning: "cyan" };
