// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import Link from "next/link";
import { ArrowLeft, ArrowRight, BookOpen, ChevronDown, ChevronRight, Clock, Crosshair, ExternalLink, LifeBuoy, RefreshCw, RotateCcw, SkipForward } from "lucide-react";
import { api, ApiError } from "@/app/lib";
import { Badge } from "@/components/shell/Badge";
import { Button } from "@/components/shell/Button";
import { Dialog } from "@/components/shell/Dialog";
import { EmptyState } from "@/components/shell/EmptyState";
import { TextArea } from "@/components/shell/Input";
import { Page } from "@/components/shell/Page";
import { Skeleton } from "@/components/shell/Skeleton";
import { toast } from "@/components/shell/toast";
import { Breadcrumb } from "@/components/shell/Breadcrumb";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import { STATE_META, neighbours } from "./model";
import { useOnboarding } from "./OnboardingProvider";
import { StateBadge, StateMark } from "./StateBadge";
import { StepActions } from "./StepActions";
import type { StepAnswer, StepView } from "./types";

function Section({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
      <div className="mb-2 flex items-center gap-2">
        <h2 className="text-[14px] font-semibold">{title}</h2>
        {aside && <span className="ml-auto">{aside}</span>}
      </div>
      {children}
    </section>
  );
}

function SkipDialog({ step, onClose, onDone }: { step: StepView; onClose: () => void; onDone: (a: StepAnswer) => void }) {
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const a = await api<StepAnswer>(`/api/onboarding/steps/${encodeURIComponent(step.id)}/skip`, { method: "POST", body: JSON.stringify({ reason: reason.trim() }) });
      onDone(a);
      onClose();
    } catch { setBusy(false); } // api() has shown the reason
  };
  return (
    <Dialog title="Skip this step" onClose={onClose} width={460} description="Skipping hides it from your to-do list for everyone in the workspace. It does not count as done, and you can resume it at any time."
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="primary" loading={busy} onClick={submit}>Skip step</Button></>}>
      <label className="flex flex-col gap-1">
        <span className="font-medium">Why are you skipping it? (optional)</span>
        <TextArea value={reason} maxLength={300} rows={3} onChange={(e) => setReason(e.target.value)} placeholder="We do not use this yet" />
        <span className="text-[12px] text-[var(--muted)]">{reason.length} of 300</span>
      </label>
    </Dialog>
  );
}

/** One step of the setup guide, drawn from the registry: why it matters, what to do, live checks, actions, where it lives, docs, skip and resume. */
export default function StepPage({ id }: { id: string }) {
  const { state, reload, mergeStep, showWhere } = useOnboarding();
  const [step, setStep] = useState<StepView | null>(null);
  const [error, setError] = useState<{ message: string; status: number } | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkedAt, setCheckedAt] = useState<Date | null>(null);
  const [skipOpen, setSkipOpen] = useState(false);
  const [learn, setLearn] = useState(false);
  const [busy, setBusy] = useState<"resume" | "ask" | null>(null);
  const [nonce, setNonce] = useState(0);

  const load = useCallback(async (quiet: boolean) => {
    if (!quiet) setChecking(true);
    try {
      const s = await api<StepView>(`/api/onboarding/steps/${encodeURIComponent(id)}`);
      setStep(s);
      setError(null);
      setCheckedAt(new Date());
    } catch (e) {
      if (!quiet) setError({ message: errorMessage(e), status: e instanceof ApiError ? e.status : 0 });
    } finally { setChecking(false); }
  }, [id]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the fresh read of this step
    void load(false);
  }, [load, nonce]);

  // Coming back from the page an action sent you to re-checks the step, so the badge follows what you just did.
  useEffect(() => {
    const back = () => { if (document.visibilityState === "visible") void load(true); };
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, [load]);

  const phase = state?.phases.find((p) => p.id === step?.phase);
  const crumbs = [{ label: "Get started", href: "/get-started" }, ...(phase ? [{ label: phase.title }] : []), { label: step?.title ?? "Step" }];

  if (error && !step) {
    return (
      <Page maxWidth={920}>
        <Breadcrumb items={crumbs} className="mb-3" />
        {error.status === 404
          ? <EmptyState art="list" title="This step is not available to you" description="It is either not part of your view or no longer exists." action={<Button href="/get-started">Back to the setup guide</Button>} />
          : <ErrorBanner message={error.message} onRetry={() => setNonce((n) => n + 1)} />}
      </Page>
    );
  }
  if (!step) {
    return (
      <Page maxWidth={920}>
        <div role="status" aria-label="Loading the step" className="flex flex-col gap-4">
          <Skeleton className="h-4 w-48" /><Skeleton className="h-8 w-80" /><Skeleton className="h-28 w-full rounded-xl" /><Skeleton className="h-40 w-full rounded-xl" />
        </div>
      </Page>
    );
  }

  const meta = STATE_META[step.state];
  const around = state ? neighbours(state.steps, step.id) : { prev: null, next: null };
  const blockedBy = step.blocked_by.map((b) => ({ id: b, title: state?.steps.find((s) => s.id === b)?.title ?? b }));
  const canSkip = step.state !== "done" && step.state !== "skipped" && step.state !== "not_applicable" && (step.can_act || !!state?.can_manage);

  const resume = async () => {
    if (busy) return;
    setBusy("resume");
    try {
      const a = await api<StepAnswer>(`/api/onboarding/steps/${encodeURIComponent(step.id)}/resume`, { method: "POST" });
      setStep(a.step);
      mergeStep(a.step, a.readiness);
    } catch { /* api() has shown the reason */ } finally { setBusy(null); }
  };
  const askAdmin = async () => {
    if (busy) return;
    setBusy("ask");
    try {
      const r = await api<{ notified: number; already: boolean }>("/api/onboarding/ask-admin", { method: "POST", body: JSON.stringify({ step: step.id }) });
      setStep((s) => (s ? { ...s, ask_admin_sent: true } : s));
      toast.success(r.already ? "You already asked an admin about this step." : `Asked ${r.notified} ${r.notified === 1 ? "admin" : "admins"} to help.`);
    } catch { /* api() has shown the reason */ } finally { setBusy(null); }
  };

  return (
    <Page maxWidth={1040}>
      <Breadcrumb items={crumbs} className="mb-3" />
      <header className="mb-5 flex flex-wrap items-start gap-3">
        <StateMark state={step.state} size={28} />
        <div className="min-w-0 flex-1 basis-64">
          <h1 className="text-[22px] font-semibold leading-7 tracking-[-0.02em]">{step.title}</h1>
          <div className="mt-1.5 flex flex-wrap items-center gap-2">
            <StateBadge state={step.state} />
            <span className="text-[13px] text-[var(--muted)]">{step.state_detail || meta.hint}</span>
          </div>
          <div className="mt-2 flex flex-wrap items-center gap-2 text-[12px] text-[var(--muted)]">
            <span className="inline-flex items-center gap-1"><Clock size={13} aria-hidden />About {step.minutes} {step.minutes === 1 ? "minute" : "minutes"}</span>
            {step.optional && <Badge>Optional</Badge>}
            {step.external && <Badge tone="warn">Needs something from outside</Badge>}
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {step.where && <Button icon={<Crosshair />} onClick={() => showWhere(step)}>Show me where</Button>}
          {step.where && <Button href={step.where.route} icon={<ExternalLink />}>Open the page</Button>}
        </div>
      </header>

      {step.state === "not_applicable" && (
        <div role="note" className="mb-4 rounded-xl border border-[var(--line)] bg-[var(--surface-2)] p-3.5">
          <div className="font-medium">Not needed for your goals</div>
          <p className="mt-0.5 text-[var(--muted)]">Your profile says you do not need this right now. If that changes, add a matching goal to your profile and it will appear in your list.</p>
        </div>
      )}
      {step.state === "blocked" && blockedBy.length > 0 && (
        <div role="note" className="mb-4 rounded-xl border border-[var(--accent-2-line)] bg-[var(--accent-2-bg)] p-3.5">
          <div className="font-medium">Finish these first</div>
          <ul className="mt-1 list-disc pl-5">{blockedBy.map((b) => <li key={b.id}><Link href={`/get-started/${b.id}`} className="text-[var(--accent-text)] hover:underline">{b.title}</Link></li>)}</ul>
        </div>
      )}
      {step.state === "skipped" && (
        <div role="note" className="mb-4 flex flex-wrap items-center gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-2)] p-3.5">
          <div className="min-w-0 flex-1 basis-60">
            <div className="font-medium">Skipped{step.skipped_by ? ` by ${step.skipped_by}` : ""}</div>
            <p className="text-[var(--muted)]">{step.skipped_reason || "No reason was given."}</p>
          </div>
          {(step.can_act || state?.can_manage) && <Button icon={<RotateCcw />} loading={busy === "resume"} onClick={resume}>Resume this step</Button>}
        </div>
      )}
      {error && <ErrorBanner message={error.message} onRetry={() => setNonce((n) => n + 1)} />}
      {step.error && <ErrorBanner message={`The check could not finish: ${step.error}`} onRetry={() => setNonce((n) => n + 1)} />}

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div className="flex min-w-0 flex-col gap-4">
          <Section title="Why it matters"><p className="leading-5">{step.why}</p></Section>
          {step.how.length > 0 && (
            <Section title="What to do">
              <ol className="list-decimal space-y-1.5 pl-5 leading-5">{step.how.map((h, i) => <li key={i} className="pl-1">{h}</li>)}</ol>
            </Section>
          )}
          {step.actions.length > 0 && (
            <Section title={step.can_act ? "Do it here" : "Needs an admin"}>
              {!step.can_act && (
                <div className="mb-3 flex flex-wrap items-center gap-3 rounded-lg bg-[var(--surface-3)] p-3">
                  <p className="min-w-0 flex-1 basis-56 text-[var(--muted)]">You can read this step, but changing it needs {step.permissions.length ? `the ${step.permissions.join(" or ")} permission` : "more access"}.</p>
                  <Button icon={<LifeBuoy />} loading={busy === "ask"} disabled={step.ask_admin_sent} onClick={askAdmin}>{step.ask_admin_sent ? "Admins asked" : "Ask an admin"}</Button>
                </div>
              )}
              <StepActions step={step} onStep={setStep} />
            </Section>
          )}
          {step.actions.length === 0 && !step.can_act && (
            <Section title="Needs an admin">
              <div className="flex flex-wrap items-center gap-3">
                <p className="min-w-0 flex-1 basis-56 text-[var(--muted)]">An admin completes this step.</p>
                <Button icon={<LifeBuoy />} loading={busy === "ask"} disabled={step.ask_admin_sent} onClick={askAdmin}>{step.ask_admin_sent ? "Admins asked" : "Ask an admin"}</Button>
              </div>
            </Section>
          )}
        </div>

        <aside className="flex min-w-0 flex-col gap-4">
          <Section title="Checked live" aside={
            <Button size="sm" variant="ghost" icon={<RefreshCw />} loading={checking} onClick={() => setNonce((n) => n + 1)}>Check again</Button>}>
            {step.checks.length === 0 ? <p className="text-[var(--muted)]">This step has no automatic check.</p> : (
              <ul className="flex flex-col gap-2.5" aria-live="polite">
                {step.checks.map((c) => (
                  <li key={c.id} className="flex items-start gap-2.5">
                    <StateMark state={c.ok ? "done" : "not_started"} size={18} className="mt-0.5" />
                    <div className="min-w-0"><div className="leading-5">{c.label}</div>{c.detail && <div className="text-[12px] leading-4 text-[var(--muted)]">{c.detail}</div>}</div>
                  </li>
                ))}
              </ul>
            )}
            {step.note && <p className="mt-3 text-[12px] text-[var(--muted)]">{step.note}</p>}
            {checkedAt && <p className="mt-3 text-[12px] text-[var(--faint)]">Read from the server at {checkedAt.toLocaleTimeString()}. The badge only turns green when every check passes.</p>}
          </Section>

          {(step.docs.length > 0 || step.learn.length > 0) && (
            <section className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
              <button type="button" aria-expanded={learn} onClick={() => setLearn((l) => !l)} className="flex w-full cursor-pointer items-center gap-2 p-4 text-left text-[14px] font-semibold">
                <BookOpen size={16} aria-hidden />Learn more{learn ? <ChevronDown size={16} className="ml-auto" aria-hidden /> : <ChevronRight size={16} className="ml-auto" aria-hidden />}
              </button>
              {learn && (
                <ul className="flex flex-col gap-1.5 px-4 pb-4">
                  {step.docs.map((d) => <li key={d.doc + d.anchor}><Link className="text-[var(--accent-text)] hover:underline" href={`/help/${d.doc}${d.anchor ? `#${d.anchor}` : ""}`}>{d.label}</Link></li>)}
                  {step.learn.map((c) => <li key={c}><Link className="text-[var(--accent-text)] hover:underline" href={`/learn/${c}`}>Course: {c.replace(/-/g, " ")}</Link></li>)}
                </ul>
              )}
            </section>
          )}

          {canSkip && (
            <Button icon={<SkipForward />} onClick={() => setSkipOpen(true)} className="self-start">Skip this step</Button>
          )}
        </aside>
      </div>

      <nav aria-label="Steps" className="mt-6 flex flex-wrap items-center gap-2 border-t border-[var(--divider)] pt-4">
        <Button href="/get-started" variant="ghost" icon={<ArrowLeft />}>All steps</Button>
        <span className="ml-auto flex flex-wrap gap-2">
          {around.prev && <Button href={`/get-started/${around.prev.id}`} icon={<ArrowLeft />}>{around.prev.title}</Button>}
          {around.next && <Button href={`/get-started/${around.next.id}`} variant="primary" iconRight={<ArrowRight />}>{around.next.title}</Button>}
        </span>
      </nav>
      {skipOpen && <SkipDialog step={step} onClose={() => setSkipOpen(false)} onDone={(a) => { setStep(a.step); mergeStep(a.step, a.readiness); void reload(); }} />}
    </Page>
  );
}
