// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ChevronDown, ChevronRight } from "lucide-react";
import Link from "next/link";
import { useId, useState, type ReactNode } from "react";
import { Badge, Skeleton, cx } from "@/components/shell";
import { Fact, fmtMs } from "@/components/ops/dashboard/ui";
import { useDx, userHref } from "./api";
import { BreadcrumbTimeline } from "./Breadcrumbs";
import type { Occurrence, StackFrame } from "./types";
import { LoadError, Section, StatusCode, TraceId } from "./ui";

function frameText(f: StackFrame): string {
  const at = f.line === null ? "" : `:${f.line}${f.col === null ? "" : `:${f.col}`}`;
  return `${f.file}${at}`;
}

/** Stack frames of the application are highlighted; library frames are dimmed and folded away until asked for. */
function StackView({ frames, text }: { frames: StackFrame[]; text: string }) {
  const [showLib, setShowLib] = useState(false);
  const [raw, setRaw] = useState(false);
  const panel = useId();
  if (frames.length === 0 && !text) return <p className="text-[var(--muted)]">No stack was captured for this occurrence.</p>;
  const lib = frames.filter((f) => !f.app).length;
  const shown = showLib ? frames : frames.filter((f) => f.app);
  return (
    <div>
      {frames.length > 0 && (
        <ol aria-label="Stack frames" className="mono overflow-x-auto rounded-md border border-[var(--line)] bg-[var(--surface-2)] py-1 text-[12px] leading-5">
          {shown.length === 0 && <li className="px-3 py-1 text-[var(--muted)]">Every frame is library code. Show them to see the stack.</li>}
          {shown.map((f, i) => (
            <li key={i} className={cx("flex min-w-max gap-3 border-l-2 px-3 py-0.5", f.app ? "border-[var(--accent)] bg-[var(--accent-bg)] text-[var(--text)]" : "border-transparent text-[var(--faint)]")}>
              <span className={cx("shrink-0", f.app && "font-semibold")}>{f.function || "(anonymous)"}</span>
              <span className={f.app ? "text-[var(--muted)]" : undefined}>{frameText(f)}</span>
            </li>
          ))}
        </ol>
      )}
      <div className="mt-2 flex flex-wrap gap-4 text-[12px]">
        {lib > 0 && (
          <button type="button" aria-expanded={showLib} onClick={() => setShowLib(!showLib)} className="inline-flex items-center gap-1 text-[var(--link)] hover:underline">
            {showLib ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{showLib ? "Hide library frames" : `Show ${lib} library ${lib === 1 ? "frame" : "frames"}`}
          </button>
        )}
        {text && (
          <button type="button" aria-expanded={raw} aria-controls={panel} onClick={() => setRaw(!raw)} className="inline-flex items-center gap-1 text-[var(--link)] hover:underline">
            {raw ? <ChevronDown size={14} /> : <ChevronRight size={14} />}{raw ? "Hide raw stack" : "Show raw stack"}
          </button>
        )}
      </div>
      <pre id={panel} hidden={!raw} tabIndex={0} aria-label="Raw stack" className="mono mt-2 max-h-[320px] overflow-auto whitespace-pre-wrap break-all rounded-md border border-[var(--line)] bg-[var(--surface-2)] p-3 text-[12px] leading-relaxed">{text}</pre>
    </div>
  );
}

function Grid({ children }: { children: ReactNode }) {
  return <div className="grid gap-x-8 text-[13px] sm:grid-cols-2">{children}</div>;
}

const dash = <span className="text-[var(--muted)]">none</span>;

/** One occurrence in full: stack, the steps before it, request and client context. */
export function OccurrencePanel({ issueId, occurrenceId }: { issueId: number; occurrenceId: number }) {
  const occ = useDx<Occurrence>(`/issues/${issueId}/occurrences/${occurrenceId}`);
  const { data: o, error } = occ;
  if (error && !o) return <LoadError error={error} onRetry={occ.refresh} what="this occurrence" />;
  if (!o) return <div role="status" aria-label="Loading occurrence" className="space-y-3"><Skeleton className="h-28 rounded-lg" /><Skeleton className="h-40 rounded-lg" /></div>;
  const r = o.request;
  const endsAt = Date.parse(o.ts);
  const context = Object.entries(o.context ?? {});
  return (
    <div className="space-y-4" aria-busy={occ.fetching}>
      <Section title="Stack" note={<>{new Date(o.ts).toLocaleString()} <Badge className="ml-1">{o.type_detail}</Badge></>}>
        <p className="mb-3 break-words text-[13px]">{o.message}</p>
        <StackView frames={o.stack ?? []} text={o.stack_text} />
      </Section>
      <Section title="What happened before" note="Newest step last. Offsets count back from the error.">
        <BreadcrumbTimeline items={o.breadcrumbs ?? []} endsAt={Number.isNaN(endsAt) ? undefined : endsAt} />
      </Section>
      <div className="grid gap-4 xl:grid-cols-2">
        <Section title="Request">
          <Grid>
            <Fact label="Method">{r.method ?? dash}</Fact>
            <Fact label="Route"><span className="mono text-[12px] break-all">{r.route ?? "none"}</span></Fact>
            <Fact label="Status"><StatusCode status={r.status} /></Fact>
            <Fact label="Duration">{r.duration_ms === null ? dash : fmtMs(r.duration_ms)}</Fact>
            <Fact label={r.ip ? "IP address" : "IP hash"}><span className="mono text-[12px] break-all">{r.ip ?? r.client_ip_hash ?? "none"}</span></Fact>
            <Fact label="Token"><span className="mono text-[12px] break-all">{r.token_id ?? "none"}</span></Fact>
            <Fact label="Release">{o.release ?? dash}</Fact>
            <Fact label="Environment">{o.environment ?? dash}</Fact>
            <Fact label="Trace"><TraceId id={o.trace_id} /></Fact>
            <Fact label="User">{o.user_id && o.username ? <Link href={userHref(o.user_id)} className="text-[var(--link)] hover:underline">{o.username}</Link> : (o.username ?? dash)}</Fact>
          </Grid>
        </Section>
        <Section title="Client">
          {o.client ? (
            <Grid>
              <Fact label="Browser">{o.client.browser ?? dash}</Fact>
              <Fact label="System">{o.client.os ?? dash}</Fact>
              <Fact label="Viewport">{o.client.viewport ?? dash}</Fact>
              <Fact label="Theme">{o.client.theme ?? dash}</Fact>
              <Fact label="Online">{o.client.online === null ? dash : o.client.online ? "Yes" : "No"}</Fact>
            </Grid>
          ) : <p className="text-[var(--muted)]">Not a browser event, so there is no client information.</p>}
        </Section>
      </div>
      <Section title="Context" note="Ids and names recorded with the error. Never content.">
        {context.length === 0 ? <p className="text-[var(--muted)]">No context was recorded.</p> : (
          <Grid>{context.map(([k, v]) => <Fact key={k} label={k}><span className="mono text-[12px] break-all">{typeof v === "string" ? v : JSON.stringify(v)}</span></Fact>)}</Grid>
        )}
      </Section>
    </div>
  );
}
