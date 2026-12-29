// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Component, useState, type ReactNode } from "react";
import { TriangleAlert } from "lucide-react";
import { ReportDialog } from "@/components/diagnostics/ReportDialog";
import { diag } from "@/lib/diagnostics";
import { Button } from "./Button";
import { cx } from "./cx";

type FallbackProps = { error: Error; reset: () => void };
type Variant = "panel" | "compact" | "bar";
type Props = {
  /** Short name of the region, sent with the failure (`sidebar`, `main`, `editor`). */
  name: string;
  children: ReactNode;
  /** Replaces the default panel. */
  fallback?: (props: FallbackProps) => ReactNode;
  /** The boundary clears itself when this value changes (the route, for a page region). */
  resetKey?: string;
  /** `panel` for a page region, `compact` for a small tile or a narrow column, `bar` for a single row such as the top bar. */
  variant?: Variant;
  className?: string;
};
type State = { error: Error | null };

function Fallback({ name, reset, variant, className }: { name: string; reset: () => void; variant: Variant; className?: string }) {
  const [reporting, setReporting] = useState(false);
  const report = reporting && <ReportDialog onClose={() => setReporting(false)} />;
  if (variant === "bar") {
    return (
      <div role="alert" className={cx("flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 bg-[var(--shell)] px-4 py-1 text-[13px]", className)}>
        <TriangleAlert size={16} aria-hidden className="shrink-0 text-[var(--err)]" />
        <span className="text-[var(--muted)]">This bar failed to load.</span>
        <Button size="sm" onClick={reset}>Try again</Button>
        <Button size="sm" variant="ghost" onClick={() => setReporting(true)}>Report a problem</Button>
        {report}
      </div>
    );
  }
  const compact = variant === "compact";
  return (
    <div role="alert" className={cx("flex min-h-0 flex-1 flex-col items-center justify-center text-center text-[13px]", compact ? "gap-2 p-3" : "gap-3 p-6", className)}>
      <span className={cx("flex items-center justify-center rounded-full bg-[var(--err-bg)] text-[var(--err)]", compact ? "size-8" : "size-10")}><TriangleAlert size={compact ? 16 : 20} aria-hidden /></span>
      <div className="max-w-[360px]">
        <p className="font-medium">{compact ? "This part failed to load" : "This part of the page failed to load"}</p>
        {!compact && <p className="mt-1 text-[var(--muted)]">Your work elsewhere is not affected. Try again, and report the problem if it keeps happening.</p>}
        {!compact && <p className="mt-1 text-[12px] text-[var(--faint)]">Region: {name}</p>}
      </div>
      <div className="flex flex-wrap justify-center gap-2">
        <Button size={compact ? "sm" : "md"} variant="primary" onClick={reset}>Try again</Button>
        <Button size={compact ? "sm" : "md"} onClick={() => setReporting(true)}>Report a problem</Button>
      </div>
      {report}
    </div>
  );
}

/**
 * Keeps a render failure inside one region of the app instead of replacing the whole page. The failure is captured as a `boundary` event named
 * after `name`; the default panel offers "Try again" and "Report a problem". Clears itself when `resetKey` changes.
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error): void {
    diag.boundary(error, this.props.name);
  }

  componentDidUpdate(prev: Props): void {
    if (this.state.error && prev.resetKey !== this.props.resetKey) this.reset();
  }

  reset = (): void => {
    this.setState({ error: null });
  };

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    const { fallback, name, className, variant = "panel" } = this.props;
    return fallback ? fallback({ error, reset: this.reset }) : <Fallback name={name} reset={this.reset} variant={variant} className={className} />;
  }
}
