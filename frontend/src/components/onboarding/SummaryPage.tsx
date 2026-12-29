// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ArrowLeft, Printer, RefreshCw } from "lucide-react";
import { api, ApiError } from "@/app/lib";
import { BrandLogo, BrandWordmark } from "@/components/auth/BrandLogo";
import { Button } from "@/components/shell/Button";
import { EmptyState } from "@/components/shell/EmptyState";
import { Skeleton } from "@/components/shell/Skeleton";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import { ProgressRing, scoreTone } from "./ProgressRing";
import { StateBadge } from "./StateBadge";
import { labelOf } from "./model";
import { probeLabel, type Options, type Profile, type Summary } from "./types";

const PROFILE_ROWS: [keyof Profile, string][] = [
  ["industry", "Industry"], ["company_size", "Organization size"], ["team_size", "Team size"], ["sensitivity", "Data sensitivity"],
  ["compliance", "Compliance"], ["goals", "Goals"], ["region", "Region"], ["deployment", "Deployment"], ["organization", "Organization"],
];

const OPTION_LIST: Partial<Record<keyof Profile, keyof Options>> = {
  industry: "industries", company_size: "company_sizes", team_size: "team_sizes", sensitivity: "sensitivities", compliance: "compliance",
  goals: "goals", region: "regions", deployment: "deployments",
};

/** A profile value as people read it: the server's labels when known, the raw ids otherwise. */
function shown(v: Profile[keyof Profile], key: keyof Profile, options: Options | null): string {
  const list = options && OPTION_LIST[key] ? options[OPTION_LIST[key]!] : [];
  if (Array.isArray(v)) return v.map((x) => labelOf(list, x)).join(", ");
  return v ? labelOf(list, String(v)) : "";
}

/**
 * The go-live record: readiness, every step and how it ended, what was applied from the recommended setup, the last self-test and what to do next.
 * It renders without the app chrome and prints cleanly on paper (Print, then Save as PDF to keep it).
 */
export default function SummaryPage() {
  const [data, setData] = useState<Summary | null>(null);
  const [error, setError] = useState<{ message: string; status: number } | null>(null);
  const [loading, setLoading] = useState(false);
  const [nonce, setNonce] = useState(0);
  const [options, setOptions] = useState<Options | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setData(await api<Summary>("/api/onboarding/summary"));
      setError(null);
      api<{ options: Options }>("/api/onboarding/state").then((s) => setOptions(s.options)).catch(() => undefined); // labels only; the raw ids still read fine without them
    }
    catch (e) { setError({ message: errorMessage(e), status: e instanceof ApiError ? e.status : 0 }); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the read of the record
    void load();
  }, [load, nonce]);

  return (
    <main className="ls-print-sheet h-full overflow-y-auto bg-[var(--bg)] text-[13px] leading-5 text-[var(--text)]">
      <div className="mx-auto w-full max-w-[860px] px-5 pb-16 pt-6 max-sm:px-3">
        <div className="ls-print-hide mb-6 flex flex-wrap items-center gap-2">
          <Button href="/get-started" variant="ghost" icon={<ArrowLeft />}>Back to the setup guide</Button>
          <span className="ml-auto flex gap-2">
            <Button icon={<RefreshCw />} loading={loading} onClick={() => setNonce((n) => n + 1)}>Refresh</Button>
            <Button variant="primary" icon={<Printer />} disabled={!data} onClick={() => window.print()}>Print or save as PDF</Button>
          </span>
        </div>

        {error && !data ? (
          error.status === 403
            ? <EmptyState art="list" title="The go-live summary is for admins" description="Ask an owner or admin to share it with you." action={<Button href="/get-started">Back to the setup guide</Button>} />
            : <ErrorBanner message={error.message} onRetry={() => setNonce((n) => n + 1)} />
        ) : !data ? (
          <div role="status" aria-label="Loading the summary" className="flex flex-col gap-4"><Skeleton className="h-10 w-72" /><Skeleton className="h-28 w-full rounded-xl" /><Skeleton className="h-64 w-full rounded-xl" /></div>
        ) : (
          <article aria-label="Go-live summary">
            <header className="flex flex-wrap items-center gap-4 border-b border-[var(--line-strong)] pb-5">
              <BrandLogo size={36} />
              <div className="min-w-0 flex-1 basis-56">
                <BrandWordmark className="block text-[13px] font-semibold" />
                <h1 className="text-[26px] font-semibold leading-8 tracking-[-0.025em]">Go-live summary</h1>
                <p className="text-[var(--muted)]">{data.workspace} · generated {new Date(data.generated_at).toLocaleString()}</p>
              </div>
              <div className="flex items-center gap-3">
                <ProgressRing value={data.readiness.score} size={72} stroke={6} tone={scoreTone(data.readiness.score)} label={`${data.readiness.score} percent ready`} />
                <div><div className="text-[20px] font-semibold leading-6">{data.readiness.score}% ready</div><div className="text-[12px] text-[var(--muted)]">{data.readiness.remaining.length} {data.readiness.remaining.length === 1 ? "step" : "steps"} left</div></div>
              </div>
            </header>

            {data.profile && (
              <section className="mt-6 break-inside-avoid">
                <h2 className="mb-2 text-[16px] font-semibold">Profile</h2>
                <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-1">
                  {PROFILE_ROWS.map(([k, label]) => { const v = shown(data.profile![k], k, options); return v ? <div key={k} className="contents"><dt className="text-[var(--muted)]">{label}</dt><dd className="min-w-0 break-words">{v}</dd></div> : null; })}
                </dl>
              </section>
            )}

            {data.readiness.remaining.length > 0 && (
              <section className="mt-6 break-inside-avoid">
                <h2 className="mb-2 text-[16px] font-semibold">What is left</h2>
                <ul className="divide-y divide-[var(--divider)] border-y border-[var(--divider)]">
                  {data.readiness.remaining.map((r) => (
                    <li key={r.step_id} className="py-2"><div className="flex flex-wrap items-center gap-2"><span className="font-medium">{r.title}</span><StateBadge state={r.state} /></div><p className="text-[12px] text-[var(--muted)]">{r.why}</p>{r.skipped_reason && <p className="text-[12px] text-[var(--faint)]">Skipped: {r.skipped_reason}</p>}</li>
                  ))}
                </ul>
              </section>
            )}

            <section className="mt-6">
              <h2 className="mb-2 text-[16px] font-semibold">Every step</h2>
              <div className="flex flex-col gap-4">
                {data.phases.map((p) => (
                  <div key={p.id} className="break-inside-avoid">
                    <h3 className="mb-1 text-[13px] font-semibold uppercase tracking-[0.06em] text-[var(--muted)]">{p.title}</h3>
                    <ul className="divide-y divide-[var(--divider)] border-y border-[var(--divider)]">
                      {p.steps.map((s) => (
                        <li key={s.id} className="flex items-start gap-3 py-1.5">
                          <span className="min-w-0 flex-1"><span className="block">{s.title}</span><span className="block text-[12px] text-[var(--muted)]">{s.state_detail}{s.skipped_reason ? ` (skipped: ${s.skipped_reason})` : ""}</span></span>
                          <StateBadge state={s.state} />
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
              </div>
            </section>

            <section className="mt-6 break-inside-avoid">
              <h2 className="mb-2 text-[16px] font-semibold">Recommended setup</h2>
              {data.presets.applied.length === 0 ? <p className="text-[var(--muted)]">No recommended setup has been applied.</p> : (
                <ul className="space-y-1">{data.presets.applied.map((a) => <li key={a.apply_id}>{new Date(a.at).toLocaleString()} by {a.by}: {a.items.length} {a.items.length === 1 ? "setting" : "settings"}{a.undone ? " (undone)" : ""}</li>)}</ul>
              )}
              <p className="mt-2 text-[var(--muted)]">Sample content: {data.sample.loaded ? "loaded" : "not loaded"}.</p>
            </section>

            <section className="mt-6 break-inside-avoid">
              <h2 className="mb-2 text-[16px] font-semibold">Self-test</h2>
              {!data.selftest ? <p className="text-[var(--muted)]">The self-test has not been run.</p> : (
                <>
                  <p className="mb-1 text-[var(--muted)]">Run {new Date(data.selftest.ran_at).toLocaleString()}: {data.selftest.passed} passed, {data.selftest.failed} failed, {data.selftest.skipped} skipped.</p>
                  <ul className="divide-y divide-[var(--divider)] border-y border-[var(--divider)]">
                    {data.selftest.probes.map((p) => <li key={p.id} className="flex gap-3 py-1.5"><span className="min-w-0 flex-1">{p.label}<span className="block text-[12px] text-[var(--muted)]">{p.detail}</span></span><span className="font-medium">{probeLabel(p)}</span></li>)}
                  </ul>
                </>
              )}
            </section>

            {data.next.length > 0 && (
              <section className="ls-print-hide mt-8">
                <h2 className="mb-2 text-[16px] font-semibold">What next</h2>
                <ul className="flex flex-wrap gap-2">{data.next.map((n) => <li key={n.href}><Link href={n.href} className="inline-flex h-8 items-center rounded border border-[var(--control-border)] bg-[var(--surface-2)] px-3 hover:border-[var(--muted)]">{n.label}</Link></li>)}</ul>
              </section>
            )}
          </article>
        )}
      </div>
    </main>
  );
}
