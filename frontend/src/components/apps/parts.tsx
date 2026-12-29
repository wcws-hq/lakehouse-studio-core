// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import type { ReactNode } from "react";
import { AlertCircle, Check, FlaskConical, Info, Layers, Rocket, ShieldCheck, ShieldOff, Store, Zap } from "lucide-react";
import { Badge, IconTile, Input, Tooltip, cx, hueColor } from "@/components/shell";
import { BUILD_APPS_REASON } from "./hooks";
import { COMPUTE_STATE, KIND_HUE, KIND_LABEL, type AppKind, type AppStatus } from "./types";

/** The visible half of a disabled app action: the same sentence the control carries as its tooltip, so touch screens and screen readers get it too. */
export function BuildNotice({ className }: { className?: string }) {
  return (
    <p role="note" className={cx("flex items-start gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-1)] px-3 py-2 text-[13px] text-[var(--muted)]", className)}>
      <Info size={16} className="mt-0.5 shrink-0" aria-hidden />
      <span>{BUILD_APPS_REASON}</span>
    </p>
  );
}

/** Process state as a tinted badge: a glowing dot and the honest label. A starting app pulses. */
export function ComputeStatus({ status }: { status: AppStatus }) {
  const s = COMPUTE_STATE[status];
  return <Badge tone={s.tone} dot className={status === "starting" ? "[&>span:first-child]:animate-pulse" : undefined}>{s.label}</Badge>;
}

const KIND_ICON: Record<AppKind, typeof Layers> = { streamlit: Layers, fastapi: Zap, flask: FlaskConical };

/** Whether a running app is confined by the execution sandbox. Nothing while the app is stopped, because the answer belongs to a run. */
export function SandboxChip({ sandboxed }: { sandboxed: boolean | null }) {
  if (sandboxed === null) return null;
  const label = sandboxed
    ? "This app runs in a sandbox. It can only see its own files and the network the administrator allows."
    : "This app runs without a sandbox, so it can see what the server's own account can see. An administrator can finish the sandbox setup in Settings, Code execution.";
  return (
    <Tooltip label={label}>
      <span tabIndex={0} className="inline-flex rounded-md outline-none focus-visible:shadow-[0_0_0_3px_var(--ring)]">
        <Badge tone={sandboxed ? "ok" : "warn"} icon={sandboxed ? <ShieldCheck aria-hidden /> : <ShieldOff aria-hidden />}>{sandboxed ? "Sandboxed" : "Not sandboxed"}</Badge>
      </span>
    </Tooltip>
  );
}

/** Framework glyph with its name. */
export function Framework({ kind, size = 16, showName = true, className }: { kind: AppKind; size?: number; showName?: boolean; className?: string }) {
  const Icon = KIND_ICON[kind];
  return (
    <span className={cx("inline-flex items-center gap-2", className)}>
      <Icon size={size} style={{ color: hueColor(KIND_HUE[kind]) }} aria-hidden />
      {showName && KIND_LABEL[kind]}
    </span>
  );
}

/** Framework glyph on a tinted tile in the framework's hue. */
export function FrameworkTile({ kind, size = "md", glow }: { kind: AppKind; size?: "xs" | "sm" | "md" | "lg"; glow?: boolean }) {
  const Icon = KIND_ICON[kind];
  return <IconTile icon={<Icon />} hue={KIND_HUE[kind]} size={size} glow={glow} />;
}

/** Wireframe preview of what a template builds: a window with a title bar, plus tiles and a chart for dashboards. */
export function TemplateThumb({ dashboard }: { dashboard: boolean }) {
  return (
    <svg width="100" height="72" viewBox="0 0 100 72" fill="none" aria-hidden className="shrink-0">
      <rect x="0.5" y="0.5" width="99" height="71" rx="5" fill="var(--surface-1)" stroke="var(--line-strong)" />
      <path d="M0.5 5.5a5 5 0 0 1 5-5h89a5 5 0 0 1 5 5V11H0.5Z" fill="var(--surface-3)" />
      <circle cx="7" cy="6" r="1.6" fill="var(--accent-6)" />
      <circle cx="12.5" cy="6" r="1.6" fill="var(--accent-5)" />
      <circle cx="18" cy="6" r="1.6" fill="var(--accent-4)" />
      {dashboard ? (
        <>
          {(["accent", "accent-2", "accent-3"] as const).map((c, i) => (
            <rect key={c} x={5 + i * 31} y="16" width="27" height="14" rx="3" fill={`var(--${c}-bg)`} stroke={`var(--${c}-line)`} />
          ))}
          <rect x="5" y="34" width="90" height="32" rx="3" fill="var(--surface-2)" stroke="var(--line)" />
          <path d="M10 58 22 50 32 54 46 42 58 47 70 38 84 44 90 36" stroke="var(--accent-3)" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M10 58 22 50 32 54 46 42 58 47 70 38 84 44 90 36V62H10Z" fill="var(--accent-3)" opacity="0.12" />
        </>
      ) : (
        <>
          <rect x="8" y="19" width="42" height="5" rx="2.5" fill="var(--faint)" opacity="0.7" />
          <rect x="8" y="30" width="70" height="3" rx="1.5" fill="var(--line-strong)" />
          <rect x="8" y="37" width="58" height="3" rx="1.5" fill="var(--line-strong)" />
          <rect x="8" y="50" width="26" height="9" rx="4.5" fill="var(--accent)" opacity="0.85" />
        </>
      )}
    </svg>
  );
}

/** Numbered step indicator shown above the create forms. */
export function Stepper({ steps, current }: { steps: string[]; current: number }) {
  return (
    <ol className="mb-6 flex flex-wrap items-center gap-y-2">
      {steps.map((label, i) => {
        const done = i < current;
        const active = i === current;
        return (
          <li key={label} className="flex items-center" aria-current={active ? "step" : undefined}>
            <span className={cx("flex size-7 shrink-0 items-center justify-center rounded-full border text-[12px] font-semibold",
              active ? "ls-primary border-transparent shadow-[var(--glow-soft)]"
                : done ? "border-[var(--accent-line)] bg-[var(--accent-bg)] text-[var(--accent-text)]" : "border-[var(--control-border)] text-[var(--muted)]")}>
              {done ? <Check size={14} /> : i + 1}
            </span>
            <span className={cx("ml-2 whitespace-nowrap text-[13px]", active ? "font-semibold text-[var(--text)]" : done ? "font-medium text-[var(--accent-text)]" : "text-[var(--muted)]")}>{label}</span>
            {i < steps.length - 1 && <span className={cx("mx-3 h-px w-8", done ? "bg-[var(--accent)]" : "bg-[var(--divider)]")} />}
          </li>
        );
      })}
    </ol>
  );
}

/** Rounded section card used by the create forms. */
export function FormCard({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cx("rounded-xl border border-[var(--line)] bg-[var(--panel)] p-6 shadow-[var(--shadow-card)]", className)}>{children}</div>;
}

export function FormSection({ title, badge, description, children, first }: { title: string; badge?: string; description?: ReactNode; children: ReactNode; first?: boolean }) {
  return (
    <section className={cx(!first && "mt-6 border-t border-[var(--divider)] pt-6")}>
      <h3 className="flex items-center gap-2 text-[16px] font-semibold leading-6">
        {title}
        {badge && <Badge tone="info">{badge}</Badge>}
      </h3>
      {description && <p className="mt-1 text-[var(--muted)]">{description}</p>}
      <div className="mt-3">{children}</div>
    </section>
  );
}

/** Side cards next to the create forms. */
export function InfoCards() {
  return (
    <aside className="flex w-full max-w-[360px] shrink-0 flex-col gap-4 max-xl:max-w-none">
      <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-5">
        <IconTile icon={<Rocket />} hue="blue" size="md" glow />
        <h3 className="mt-3 text-[15px] font-semibold leading-6">Run data apps next to your data</h3>
        <p className="mt-1.5 leading-5 text-[var(--muted)]">
          Build apps with Streamlit, FastAPI or Flask. Each app runs as its own process on this machine, reads from your SQL engines
          through Lakehouse Studio and is served behind the workspace address.
        </p>
        <p className="mt-3 leading-5"><strong className="font-semibold">Compute:</strong> <span className="text-[var(--muted)]">local process, one per app, each on its own port on this machine.</span></p>
      </div>
      <div className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-5">
        <IconTile icon={<Store />} hue="violet" size="md" />
        <h3 className="mt-3 text-[15px] font-semibold leading-6">Get more from the Marketplace</h3>
        <p className="mt-1.5 leading-5 text-[var(--muted)]">Browse shared datasets and listings in the Marketplace and use them from your apps.</p>
        <Link href="/marketplace" className="mt-3 inline-block text-[var(--link)] hover:underline">Browse the Marketplace</Link>
      </div>
    </aside>
  );
}

export function formatUptime(seconds: number | null): string {
  if (seconds == null) return "-";
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
}

/** The reason an app name cannot be used, or null. Mirrors the server rule so the form says it before the request is made. */
export function nameError(name: string, touched: boolean): string | null {
  const n = name.trim();
  if (!n) return touched ? "This field is required" : null;
  if (n.length > 60) return "Use at most 60 characters.";
  if (!/^[A-Za-z0-9][A-Za-z0-9 _.-]*$/.test(n)) return "Use letters, digits, spaces, dashes, underscores and dots, starting with a letter or digit.";
  return null;
}

/** App name input: label with an info icon, the fixed-name hint above the box and the error below it. */
export function NameField({ value, onChange, error, onEnter }: { value: string; onChange: (v: string) => void; error: string | null; onEnter: () => void }) {
  return (
    <div className="flex flex-col gap-1">
      <label htmlFor="app-name" className="flex items-center gap-1.5 font-medium">
        App name
        <span title="1 to 60 characters: letters, digits, spaces, dashes, underscores and dots" className="flex text-[var(--muted)]"><Info size={14} aria-hidden /></span>
      </label>
      <span className="text-[12px] text-[var(--muted)]">The name can&apos;t be changed once the app is created.</span>
      <Input id="app-name" value={value} maxLength={60} invalid={!!error} wrapperClassName="w-full" autoFocus
        onChange={(e) => onChange(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") onEnter(); }} />
      {error && <span role="alert" className="inline-flex items-center gap-1 text-[12px] text-[var(--err)]"><AlertCircle size={14} className="shrink-0" />{error}</span>}
    </div>
  );
}
