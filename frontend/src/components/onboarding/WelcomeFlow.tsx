// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useRouter } from "next/navigation";
import {
  ArrowLeft, ArrowRight, Building2, Check, Clapperboard, Cloud, Factory, GraduationCap, HeartPulse, Landmark, RadioTower, ShoppingCart, Sparkles, Truck, Umbrella, X, Zap,
  type LucideIcon,
} from "lucide-react";
import { BrandLogo, BrandWordmark } from "@/components/auth/BrandLogo";
import { brandStyle, useBranding } from "@/components/auth/useBranding";
import { Button } from "@/components/shell/Button";
import { isTopDialog, joinDialogStack, tabStops } from "@/components/shell/Dialog";
import { Input, Field } from "@/components/shell/Input";
import { cx } from "@/components/shell/cx";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";
import { profileReady, toggleCompliance, toggleGoal } from "./model";
import { useOnboarding } from "./OnboardingProvider";
import { PresetPanel } from "./PresetPanel";
import { ProgressRing, scoreTone } from "./ProgressRing";
import { SampleContentCard } from "./SampleContentCard";
import type { OnboardingState, Option, ProfileInput } from "./types";

const INDUSTRY_ICON: Record<string, LucideIcon> = {
  finance: Landmark, insurance: Umbrella, healthcare: HeartPulse, retail: ShoppingCart, manufacturing: Factory, telecom: RadioTower, energy: Zap,
  public_sector: Building2, education: GraduationCap, media: Clapperboard, logistics: Truck, saas: Cloud, other: Sparkles,
};
const SENSITIVITY_HINT: Record<string, string> = {
  public: "Anyone could see it without harm.",
  internal: "For staff only. A leak would be awkward, not harmful.",
  confidential: "Customer or business secrets. A leak would hurt.",
  regulated: "A law or contract controls it, such as health or card data.",
};
const COMPLIANCE_HINT: Record<string, string> = {
  gdpr: "Personal data of people in the EU", hipaa: "US health information", soc2: "Security audits of service providers", pci: "Payment card data",
  iso27001: "Information security management", ccpa: "Privacy law in California", none: "None of these apply",
};

type Draft = { industry: string; company_size: string; team_size: string; goals: string[]; sensitivity: string; compliance: string[]; region: string; deployment: string; organization: string };
type Screen = "intro" | "industry" | "size" | "goals" | "sensitivity" | "compliance" | "where" | "review" | "done";
const SCREENS: Screen[] = ["intro", "industry", "size", "goals", "sensitivity", "compliance", "where", "review", "done"];
const QUESTION_COUNT = 7; // industry through review

const COPY: Record<Screen, { title: string; body: string }> = {
  intro: { title: "Let's set up your workspace", body: "Answer a few short questions and we will recommend security, governance and starter content that fit you. Nothing changes until you confirm it, and you can skip any part." },
  industry: { title: "What does your organization do?", body: "This picks sensible defaults for security, personal data handling and starter content." },
  size: { title: "How big is the organization?", body: "Larger teams get stricter access defaults and more roles to start with." },
  goals: { title: "What do you want to do first?", body: "Choose everything that applies. We hide the setup steps you do not need, and you can add them back later." },
  sensitivity: { title: "How sensitive is your data?", body: "Pick the most sensitive kind you expect to keep here." },
  compliance: { title: "Which rules do you have to follow?", body: "We use this for retention periods and audit settings. It is guidance, not legal advice." },
  where: { title: "Where will it run?", body: "The region is used for guidance about data location. You can change all of this later." },
  review: { title: "Your recommended setup", body: "Compare it with what is set now, pick what you want, and apply it. Every change can be undone." },
  done: { title: "You are ready to go", body: "Your setup guide has the rest, one step at a time, with a check on every step so you know it really worked." },
};

function fromProfile(p: OnboardingState | null): Draft {
  const x = p?.profile;
  return {
    industry: x?.industry ?? "", company_size: x?.company_size ?? "", team_size: x?.team_size ?? "", goals: x?.goals ?? [], sensitivity: x?.sensitivity ?? "",
    compliance: x?.compliance ?? [], region: x?.region ?? "", deployment: x?.deployment ?? "", organization: x?.organization ?? "",
  };
}

function valid(screen: Screen, d: Draft): boolean {
  switch (screen) {
    case "industry": return d.industry !== "";
    case "size": return d.company_size !== "";
    case "goals": return d.goals.length > 0;
    case "sensitivity": return d.sensitivity !== "";
    case "compliance": return d.compliance.length > 0;
    case "where": return d.region !== "";
    default: return true;
  }
}

/** What this screen saves. Only answered fields are sent, so a skipped optional field never erases an earlier answer. */
function payload(screen: Screen, d: Draft): ProfileInput {
  switch (screen) {
    case "industry": return { industry: d.industry };
    case "size": return { company_size: d.company_size, ...(d.team_size ? { team_size: d.team_size } : {}) };
    case "goals": return { goals: d.goals };
    case "sensitivity": return { sensitivity: d.sensitivity };
    case "compliance": return { compliance: d.compliance };
    case "where": return { region: d.region, ...(d.deployment ? { deployment: d.deployment } : {}), organization: d.organization.trim() };
    default: return {};
  }
}

function firstOpen(d: Draft): Screen {
  if (!d.industry) return "intro";
  for (const s of SCREENS.slice(1, 7)) if (!valid(s, d)) return s;
  return "review";
}

const CARD = "relative flex cursor-pointer items-center gap-3 rounded-xl border p-3 text-left transition-colors has-[:focus-visible]:shadow-[0_0_0_3px_var(--ring)]";

/** A radio or checkbox drawn as a card. The native input stays in the page (hidden), so arrow keys, space and screen readers work as they should. */
function Choice({ type, name, value, checked, onChange, icon: Icon, title, hint, compact }:
  { type: "radio" | "checkbox"; name: string; value: string; checked: boolean; onChange: () => void; icon?: LucideIcon; title: string; hint?: string; compact?: boolean }) {
  return (
    <label className={cx(CARD, compact && "p-2.5", checked ? "border-[var(--accent-line)] bg-[var(--accent-bg)] shadow-[0_0_18px_-10px_var(--accent)]" : "border-[var(--line-strong)] bg-[var(--surface-2)] hover:border-[var(--muted)]")}>
      <input type={type} name={name} value={value} checked={checked} onChange={onChange} className="peer sr-only" />
      {Icon && <span aria-hidden className={cx("grid size-9 shrink-0 place-items-center rounded-lg border", checked ? "border-[var(--accent-line)] text-[var(--accent-text)]" : "border-[var(--line)] text-[var(--muted)]")}><Icon size={18} /></span>}
      <span className="min-w-0 flex-1">
        <span className="block text-[13px] font-medium leading-5">{title}</span>
        {hint && <span className="block text-[12px] leading-4 text-[var(--muted)]">{hint}</span>}
      </span>
      <span aria-hidden className={cx("grid size-5 shrink-0 place-items-center rounded-full border", checked ? "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-fg)]" : "border-[var(--control-border)]")}>{checked && <Check size={12} strokeWidth={3} />}</span>
    </label>
  );
}

function Group({ label, children, cols = "sm:grid-cols-2" }: { label: string; children: ReactNode; cols?: string }) {
  return (
    <fieldset className="min-w-0">
      <legend className="mb-2 text-[13px] font-medium">{label}</legend>
      <div className={cx("grid gap-2", cols)}>{children}</div>
    </fieldset>
  );
}

function radios(name: string, options: Option[], value: string, set: (v: string) => void, cols?: string, label?: string, hints?: Record<string, string>) {
  return (
    <Group label={label ?? ""} cols={cols}>
      {options.map((o) => <Choice key={o.id} type="radio" name={name} value={o.id} checked={value === o.id} onChange={() => set(o.id)} title={o.label} hint={hints?.[o.id]} compact />)}
    </Group>
  );
}

/**
 * The first-login welcome for owners and admins: a short run of profile questions (industry, size, goals, data sensitivity, compliance, region), then the
 * recommended setup as a preview diff, then a way into the setup guide. Every answer is saved as you go, so a reload or another device resumes where you stopped.
 */
export function WelcomeFlow({ restart }: { restart: boolean }) {
  const { state, saveProfile, closeWelcome } = useOnboarding();
  const router = useRouter();
  const branding = useBranding();
  const titleId = useId();
  const panel = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const [draft, setDraft] = useState<Draft>(() => fromProfile(state));
  const [screen, setScreen] = useState<Screen>(() => {
    const d = fromProfile(state);
    if (!restart) return firstOpen(d); // first sign-in: resume at the first unanswered question
    return d.industry ? "industry" : "intro"; // opened again on purpose: go through the answers from the top
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const options = state?.options;
  const idx = SCREENS.indexOf(screen);
  const question = idx >= 1 && idx <= QUESTION_COUNT ? idx : 0;
  const canGo = valid(screen, draft);
  const closeRef = useRef(closeWelcome);
  useEffect(() => { closeRef.current = closeWelcome; });

  // Focus stays inside, Escape means "do this later", and the page behind is not reachable while this is open.
  useEffect(() => {
    const el = panel.current;
    if (!el) return;
    const leave = joinDialogStack(el);
    const from = document.activeElement as HTMLElement | null;
    const key = (e: KeyboardEvent) => {
      if (!isTopDialog(el)) return; // a dialog opened over the welcome owns Escape and Tab
      if (e.key === "Escape" && !document.querySelector("[data-ls-popover]")) { e.stopPropagation(); closeRef.current("later"); return; }
      if (e.key !== "Tab") return;
      const f = tabStops(el);
      if (!f.length) return;
      const i = f.indexOf(document.activeElement as HTMLElement);
      if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && (i < 0 || i === f.length - 1)) { e.preventDefault(); f[0].focus(); }
    };
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("keydown", key); leave(); from?.focus?.(); };
  }, []);

  // Each new screen hands focus to its heading and tells screen readers where they are.
  const shown = useRef<Screen | null>(null);
  useEffect(() => {
    if (shown.current === screen) return;
    const first = shown.current === null;
    shown.current = screen;
    heading.current?.focus();
    if (!first) panel.current?.scrollTo({ top: 0 });
  }, [screen]);
  useEffect(() => () => { shown.current = null; }, []); // a remount (React strict mode, or a re-opened flow) hands focus to the heading again

  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => { setDraft((d) => ({ ...d, [k]: v })); setError(null); };

  const next = async () => {
    if (busy || !canGo) return;
    const body = payload(screen, draft);
    if (Object.keys(body).length > 0) {
      setBusy(true);
      setError(null);
      try { await saveProfile(body); } catch (e) { setError(errorMessage(e)); setBusy(false); return; }
      setBusy(false);
    }
    setScreen(SCREENS[Math.min(SCREENS.length - 1, idx + 1)]);
  };
  const back = () => { setError(null); setScreen(SCREENS[Math.max(0, idx - 1)]); };
  const finish = (to: string) => { closeWelcome("done"); router.push(to); };

  const ready = useMemo(() => profileReady({ ...draft, goals: draft.goals }), [draft]);
  if (!options || typeof document === "undefined") return null;
  const readiness = state?.readiness.score ?? 0;
  const copy = COPY[screen];

  return createPortal(
    <div ref={panel} role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1} style={brandStyle(branding.accent)}
      className="ls-auth-scope ls-fade fixed inset-0 z-[75] flex flex-col overflow-y-auto overflow-x-hidden bg-[var(--bg)] text-[13px] leading-5 text-[var(--text)] outline-none">
      <div aria-hidden className="ls-auth-aurora ls-auth-aurora-top"><span className="ls-auth-blob ls-auth-blob-1" /><span className="ls-auth-blob ls-auth-blob-2" /><span className="ls-auth-blob ls-auth-blob-3" /></div>
      <div role="status" aria-live="polite" className="sr-only">{question ? `Step ${question} of ${QUESTION_COUNT}: ` : ""}{COPY[screen].title}</div>

      <div className="relative flex shrink-0 items-center gap-3 px-4 py-4 sm:px-8">
        <BrandLogo size={28} />
        <BrandWordmark className="truncate text-[15px] font-semibold tracking-[-0.015em]" />
        <Button variant="ghost" size="sm" className="ml-auto max-sm:px-2" icon={<X />} onClick={() => closeWelcome("later")}>
          <span className="max-sm:sr-only">Do this later</span>
        </Button>
      </div>

      <div className="relative flex flex-1 items-start justify-center px-3 pb-10 pt-2 sm:px-6 sm:pt-6">
        <div className="ls-auth-card w-full max-w-[760px] p-5 sm:p-8">
          {question > 0 && (
            <div className="mb-5">
              <div role="progressbar" aria-label="Welcome steps" aria-valuemin={1} aria-valuemax={QUESTION_COUNT} aria-valuenow={question} aria-valuetext={`Step ${question} of ${QUESTION_COUNT}`} className="flex gap-1.5">
                {Array.from({ length: QUESTION_COUNT }, (_, i) => <span key={i} className={cx("h-1 flex-1 rounded-full transition-colors", i < question ? "bg-[var(--accent)]" : "bg-[var(--line-strong)]")} />)}
              </div>
              <p className="mt-2 text-[12px] text-[var(--muted)]">Step {question} of {QUESTION_COUNT}</p>
            </div>
          )}

          <div key={screen} className="ls-auth-step">
            <h2 id={titleId} ref={heading} tabIndex={-1} className="text-balance text-[24px] font-semibold leading-8 tracking-[-0.025em] outline-none">
              {screen === "intro" ? (<>Let&apos;s set up <span className="bg-[image:var(--grad-brand)] bg-clip-text text-transparent [html[data-theme=light]_&]:bg-none [html[data-theme=light]_&]:text-[var(--accent-text)]">your workspace</span></>) : copy.title}
            </h2>
            <p className="mt-1.5 max-w-[60ch] text-[14px] leading-6 text-[var(--muted)]">{copy.body}</p>

            <div className="mt-6 flex flex-col gap-6">
              {screen === "intro" && (
                <ul className="grid gap-3 sm:grid-cols-3">
                  {[["About two minutes", "Six short questions, then a review of the recommended setup."], ["You stay in control", "Nothing is applied until you press Apply."], ["Resume any time", "Your answers are saved as you go."]].map(([t, b]) => (
                    <li key={t} className="rounded-xl border border-[var(--line)] bg-[var(--surface-2)] p-3.5"><div className="font-medium">{t}</div><div className="mt-0.5 text-[12px] text-[var(--muted)]">{b}</div></li>
                  ))}
                </ul>
              )}

              {screen === "industry" && (
                <Group label="Industry" cols="grid-cols-1 min-[420px]:grid-cols-2 sm:grid-cols-3">
                  {options.industries.map((o) => (
                    <Choice key={o.id} type="radio" name="industry" value={o.id} checked={draft.industry === o.id} onChange={() => set("industry", o.id)} icon={INDUSTRY_ICON[o.id] ?? Sparkles} title={o.label} compact />
                  ))}
                </Group>
              )}

              {screen === "size" && (
                <>
                  {radios("company_size", options.company_sizes, draft.company_size, (v) => set("company_size", v), "grid-cols-2 sm:grid-cols-5", "People in the organization")}
                  {radios("team_size", options.team_sizes, draft.team_size, (v) => set("team_size", v), "grid-cols-2 sm:grid-cols-5", "People who will use this workspace (optional)")}
                </>
              )}

              {screen === "goals" && (
                <Group label="Goals">
                  {options.goals.map((o) => <Choice key={o.id} type="checkbox" name="goals" value={o.id} checked={draft.goals.includes(o.id)} onChange={() => set("goals", toggleGoal(draft.goals, o.id))} title={o.label} compact />)}
                </Group>
              )}

              {screen === "sensitivity" && radios("sensitivity", options.sensitivities, draft.sensitivity, (v) => set("sensitivity", v), "sm:grid-cols-2", "Data sensitivity", SENSITIVITY_HINT)}

              {screen === "compliance" && (
                <Group label="Compliance regimes (choose all that apply)">
                  {options.compliance.map((o) => <Choice key={o.id} type="checkbox" name="compliance" value={o.id} checked={draft.compliance.includes(o.id)} onChange={() => set("compliance", toggleCompliance(draft.compliance, o.id))} title={o.label} hint={COMPLIANCE_HINT[o.id]} compact />)}
                </Group>
              )}

              {screen === "where" && (
                <>
                  {radios("region", options.regions, draft.region, (v) => set("region", v), "grid-cols-2 sm:grid-cols-4", "Region")}
                  {radios("deployment", options.deployments, draft.deployment, (v) => set("deployment", v), "sm:grid-cols-2", "How it is deployed (optional)")}
                  <Field label="Organization name (optional)"><Input value={draft.organization} maxLength={120} onChange={(e) => set("organization", e.target.value)} wrapperClassName="w-full sm:w-[360px]" placeholder="Acme Health" /></Field>
                </>
              )}

              {screen === "review" && (ready ? <PresetPanel /> : <p className="text-[var(--muted)]">Finish the earlier questions to see your recommended setup.</p>)}

              {screen === "done" && (
                <div className="flex flex-col gap-4">
                  <div className="flex items-center gap-4 rounded-xl border border-[var(--line)] bg-[var(--surface-2)] p-4">
                    <ProgressRing value={readiness} size={64} stroke={5} tone={scoreTone(readiness)} label={`${readiness} percent ready`} />
                    <div>
                      <div className="font-semibold">{readiness}% ready right now</div>
                      <p className="text-[var(--muted)]">The number only goes up when a step is verified, so it is honest about what is left.</p>
                    </div>
                  </div>
                  {state?.can_manage && <SampleContentCard compact />}
                </div>
              )}
            </div>

            {error && <div className="mt-4"><ErrorBanner message={error} onRetry={() => { void next(); }} /></div>}

            <div className="mt-8 flex flex-wrap items-center gap-2">
              {idx > 1 && screen !== "done" && <Button icon={<ArrowLeft />} onClick={back} disabled={busy}>Back</Button>}
              {screen === "intro" && <Button variant="ghost" onClick={() => closeWelcome("later")}>Skip for now</Button>}
              <span className="ml-auto flex flex-wrap gap-2">
                {screen === "done" ? (
                  <>
                    <Button onClick={() => finish("/")}>Go to Home</Button>
                    <Button variant="primary" iconRight={<ArrowRight />} onClick={() => finish("/get-started")}>Open the setup guide</Button>
                  </>
                ) : (
                  <Button variant="primary" iconRight={<ArrowRight />} loading={busy} disabled={!canGo} onClick={next}>
                    {screen === "intro" ? "Start" : screen === "review" ? "Continue" : "Next"}
                  </Button>
                )}
              </span>
            </div>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
