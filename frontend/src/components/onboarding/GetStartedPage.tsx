// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowRight, ChevronDown, ChevronRight, Compass, FileText, PlayCircle, Rocket, Sparkles, UserPen } from "lucide-react";
import { Badge } from "@/components/shell/Badge";
import { Button } from "@/components/shell/Button";
import { Page, PageHeader } from "@/components/shell/Page";
import { Skeleton } from "@/components/shell/Skeleton";
import { cx } from "@/components/shell/cx";
import { ErrorBanner } from "@/components/workspace/ui";
import { PresetDialog } from "./PresetDialog";
import { ProgressRing, scoreTone } from "./ProgressRing";
import { SampleContentCard } from "./SampleContentCard";
import { SelfTestCard } from "./SelfTestCard";
import { StateBadge, StateMark } from "./StateBadge";
import { currentStep, groupByPhase, isApplicable, isOpen, labelOf, overallPercent, profileLine, stepsLeft, type PhaseGroup } from "./model";
import { useOnboarding } from "./OnboardingProvider";
import type { OnboardingState } from "./types";

function PhaseCard({ g, open, onToggle }: { g: PhaseGroup; open: boolean; onToggle: () => void }) {
  const shown = g.steps.filter(isApplicable);
  const hidden = g.steps.length - shown.length;
  const { phase } = g;
  const complete = phase.total > 0 && phase.done === phase.total;
  return (
    <section className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)]" data-tour={`phase:${phase.id}`}>
      <button type="button" aria-expanded={open} onClick={onToggle}
        className="flex w-full cursor-pointer items-center gap-3.5 rounded-xl p-3.5 text-left hover:bg-[var(--hover)] max-sm:gap-3">
        <ProgressRing value={phase.percent} size={44} tone={complete ? "ok" : "accent"} label={`${phase.percent} percent done`}>{complete ? "✓" : `${phase.done}/${phase.total}`}</ProgressRing>
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--faint)]">Phase {phase.number}</span>
            <span className="text-[14px] font-semibold">{phase.title}</span>
          </span>
          <span className="mt-0.5 block text-[13px] leading-5 text-[var(--muted)]">{phase.summary}</span>
        </span>
        {open ? <ChevronDown size={16} className="shrink-0 text-[var(--muted)]" aria-hidden /> : <ChevronRight size={16} className="shrink-0 text-[var(--muted)]" aria-hidden />}
      </button>
      {open && (
        <ul className="divide-y divide-[var(--divider)] border-t border-[var(--divider)]">
          {g.steps.map((s) => (
            <li key={s.id}>
              <Link href={`/get-started/${s.id}`} className={cx("flex items-center gap-3 px-3.5 py-2.5 hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:outline-none", s.state === "not_applicable" && "opacity-60")}>
                <StateMark state={s.state} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{s.title}</span>
                  <span className="block truncate text-[12px] text-[var(--muted)]">{s.state_detail}</span>
                </span>
                {s.optional && <Badge className="max-sm:hidden">Optional</Badge>}
                <StateBadge state={s.state} className="max-sm:hidden" />
                <ChevronRight size={14} className="shrink-0 text-[var(--faint)]" aria-hidden />
              </Link>
            </li>
          ))}
          {hidden > 0 && <li className="px-3.5 py-2 text-[12px] text-[var(--muted)]">{hidden} {hidden === 1 ? "step is" : "steps are"} marked not needed for your goals.</li>}
        </ul>
      )}
    </section>
  );
}

function ProfileCard({ state, onEdit }: { state: OnboardingState; onEdit: () => void }) {
  const p = state.profile;
  const rows: [string, string][] = p ? [
    ["Industry", labelOf(state.options.industries, p.industry)],
    ["Organization size", labelOf(state.options.company_sizes, p.company_size)],
    ["Data sensitivity", labelOf(state.options.sensitivities, p.sensitivity)],
    ["Compliance", p.compliance.map((c) => labelOf(state.options.compliance, c)).join(", ")],
    ["Goals", p.goals.map((c) => labelOf(state.options.goals, c)).join(", ")],
    ["Region", labelOf(state.options.regions, p.region)],
  ].filter((r): r is [string, string] => !!r[1]) : [];
  return (
    <section className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4" aria-label="Your profile">
      <div className="flex items-center gap-2">
        <h2 className="text-[14px] font-semibold">Your profile</h2>
        {state.can_manage && <Button size="sm" variant="ghost" className="ml-auto" icon={<UserPen />} onClick={onEdit}>{p ? "Edit" : "Answer"}</Button>}
      </div>
      {rows.length === 0 ? (
        <p className="mt-2 text-[var(--muted)]">{state.can_manage ? "Answer a few questions and we will recommend a setup that fits." : "An owner or admin has not answered the profile questions yet."}</p>
      ) : (
        <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1">
          {rows.map(([k, v]) => <div key={k} className="contents"><dt className="text-[var(--muted)]">{k}</dt><dd className="min-w-0 break-words">{v}</dd></div>)}
        </dl>
      )}
    </section>
  );
}

/** The setup guide overview: readiness, what to do next, the profile and the recommended setup, every phase with its progress, and what is left. */
export default function GetStartedPage() {
  const { state, error, reload, openWelcome, startRoleTour, sendTour } = useOnboarding();
  const [presets, setPresets] = useState(false);
  const [opened, setOpened] = useState<Record<string, boolean>>({});

  useEffect(() => {
    void reload();
  }, [reload]);

  if (!state) {
    return (
      <Page maxWidth={1080}>
        <PageHeader title="Get started" description="Your guide to a fully running workspace." icon={<Rocket />} />
        {error ? <ErrorBanner message={error} onRetry={() => { void reload(); }} /> : (
          <div role="status" aria-label="Loading the setup guide" className="grid gap-4">
            <Skeleton className="h-32 w-full rounded-xl" />{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-20 w-full rounded-xl" />)}
          </div>
        )}
      </Page>
    );
  }

  const admin = state.mode === "admin";
  const groups = groupByPhase(state.phases, state.steps);
  const next = currentStep(state);
  const open = stepsLeft(state);
  const score = state.readiness.score;
  const firstOpenPhase = groups.find((g) => g.steps.some(isOpen))?.phase.id;
  const isOpened = (id: string) => opened[id] ?? id === firstOpenPhase;
  const line = profileLine(state.profile, state.options);

  const replay = async () => {
    try { await sendTour({ reopen: true }); } catch { return; }
    if (admin) openWelcome(); else startRoleTour();
  };

  return (
    <Page maxWidth={1080}>
      <PageHeader title="Get started" icon={<Rocket />} iconHue="violet"
        description={admin ? "Everything this platform needs to run from start to finish, one verified step at a time." : `A short guide to what you can do here${state.tour.role ? ` as ${state.tour.role}` : ""}, plus the setup steps you can help with.`}
        actions={<>
          {admin && <Button href="/get-started/summary" icon={<FileText />}>Go-live summary</Button>}
          <Button icon={<PlayCircle />} onClick={() => { void replay(); }}>{admin ? "Restart the welcome" : "Take the tour"}</Button>
        </>} />

      {error && <ErrorBanner message={error} onRetry={() => { void reload(); }} />}

      <div className="grid gap-4 lg:grid-cols-3">
        <section aria-label="Readiness" className="flex items-center gap-4 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
          <ProgressRing value={admin ? score : overallPercent(state.steps)} size={76} stroke={6} tone={scoreTone(admin ? score : 100)} label={admin ? `${score} percent ready` : undefined} />
          <div className="min-w-0">
            <div className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--faint)]">{admin ? "Readiness" : "Your steps"}</div>
            <div className="text-[18px] font-semibold leading-6">{admin ? `${score}% ready` : `${open} to do`}</div>
            <p className="text-[12px] leading-4 text-[var(--muted)]">{admin ? `${open} ${open === 1 ? "step" : "steps"} left. Only verified steps count.` : "Steps you are allowed to complete."}</p>
          </div>
        </section>

        <section aria-label="Next step" className="rounded-xl border border-[var(--accent-line)] bg-[var(--accent-bg)] p-4 lg:col-span-2" data-tour="next-step">
          {next ? (
            <div className="flex flex-wrap items-center gap-3">
              <div className="min-w-0 flex-1 basis-64">
                <div className="flex items-center gap-2"><span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--accent-text)]">Do this next</span><StateBadge state={next.state} /></div>
                <div className="mt-1 text-[16px] font-semibold leading-6">{next.title}</div>
                <p className="mt-0.5 line-clamp-2 text-[var(--muted)]">{next.why}</p>
              </div>
              <Button variant="primary" href={`/get-started/${next.id}`} iconRight={<ArrowRight />}>Continue</Button>
            </div>
          ) : (
            <div className="flex items-center gap-3"><Sparkles className="text-[var(--ok)]" aria-hidden /><div><div className="font-semibold">Everything on your list is done</div><p className="text-[var(--muted)]">Run the self-test below to confirm the whole platform works.</p></div></div>
          )}
        </section>
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <ProfileCard state={state} onEdit={openWelcome} />
        {admin ? (
          <section aria-label="Recommended setup" className="flex flex-col rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
            <div className="flex items-center gap-2"><h2 className="text-[14px] font-semibold">Recommended setup</h2>{state.presets.undoable && <Badge tone="info">Applied, can be undone</Badge>}</div>
            <p className="mt-1.5 flex-1 text-[var(--muted)]">
              {state.profile_complete
                ? `Security, personal data and AI settings recommended for ${line || "your answers"}. See the difference before anything changes.`
                : "Answer the profile questions first and we will recommend security, governance and AI settings."}
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <Button variant="primary" icon={<Compass />} disabled={!state.profile_complete} onClick={() => setPresets(true)}>Review recommended setup</Button>
            </div>
          </section>
        ) : state.hidden_steps > 0 ? (
          <section aria-label="Admin steps" className="rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4">
            <h2 className="text-[14px] font-semibold">Steps for admins</h2>
            <p className="mt-1.5 text-[var(--muted)]">{state.hidden_steps} more {state.hidden_steps === 1 ? "step needs" : "steps need"} an admin. Admins see them in their own guide.</p>
          </section>
        ) : null}
      </div>

      {admin && <div className="mt-4"><SampleContentCard /></div>}

      <h2 className="mb-3 mt-8 text-[16px] font-semibold leading-6">{admin ? "Every phase" : "Your steps"}</h2>
      {groups.length === 0 ? (
        <p className="text-[var(--muted)]">There are no steps for you right now.</p>
      ) : (
        <div className="flex flex-col gap-3">
          {groups.map((g) => <PhaseCard key={g.phase.id} g={g} open={isOpened(g.phase.id)} onToggle={() => setOpened((o) => ({ ...o, [g.phase.id]: !isOpened(g.phase.id) }))} />)}
        </div>
      )}

      {admin && (
        <>
          <h2 className="mb-3 mt-8 text-[16px] font-semibold leading-6">What is left</h2>
          {state.readiness.remaining.length === 0 ? (
            <p className="text-[var(--muted)]">Nothing is left. Every applicable step is verified.</p>
          ) : (
            <ul className="divide-y divide-[var(--divider)] overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface-1)]">
              {state.readiness.remaining.slice(0, 12).map((r) => (
                <li key={r.step_id}>
                  <Link href={`/get-started/${r.step_id}`} className="flex items-start gap-3 px-3.5 py-2.5 hover:bg-[var(--hover)] focus-visible:bg-[var(--hover)] focus-visible:outline-none">
                    <StateMark state={r.state} className="mt-0.5" />
                    <span className="min-w-0 flex-1"><span className="block font-medium">{r.title}</span><span className="block text-[12px] leading-4 text-[var(--muted)]">{r.why}</span>{r.skipped_reason && <span className="block text-[12px] text-[var(--faint)]">Skipped: {r.skipped_reason}</span>}</span>
                    <StateBadge state={r.state} className="max-sm:hidden" />
                  </Link>
                </li>
              ))}
              {state.readiness.remaining.length > 12 && <li className="px-3.5 py-2 text-[12px] text-[var(--muted)]">and {state.readiness.remaining.length - 12} more, listed under each phase above.</li>}
            </ul>
          )}
          <div className="mt-4"><SelfTestCard /></div>
        </>
      )}

      {presets && <PresetDialog onClose={() => { setPresets(false); void reload(); }} />}
    </Page>
  );
}
