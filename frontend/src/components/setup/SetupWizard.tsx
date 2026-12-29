// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useRef, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { useFetch } from "@/components/admin/ui";
import { AuthAlert } from "@/components/auth/AuthAlert";
import { markSetupPrompted } from "@/components/auth/setupPrompt";
import AuthShell from "@/components/auth/AuthShell";
import { useAuth } from "@/components/auth/session";
import { useBranding } from "@/components/auth/useBranding";
import { Button, Skeleton } from "@/components/shell";
import EmailStep from "./EmailStep";
import MfaStep from "./MfaStep";
import OrganizationStep from "./OrganizationStep";
import OwnerStep from "./OwnerStep";
import SignInStep from "./SignInStep";
import SsoStep from "./SsoStep";
import { Stepper } from "./Stepper";
import SummaryStep, { type Outcome } from "./SummaryStep";
import { STEPS, stepIndex, type MailServer, type MfaSummary, type SettingsView, type StepCtx, type StepId, type StepState } from "./types";
import { StepHeader } from "./ui";
import { useSettingsView } from "./useSettingsView";
import { useWizardRecord } from "./useWizardRecord";

function StepSkeleton() {
  return (
    <div role="status" aria-label="Loading" className="flex flex-col gap-4">
      <Skeleton className="h-24 w-full rounded-lg" />
      <Skeleton className="h-10 w-full rounded" />
      <Skeleton className="h-10 w-full rounded" />
      <Skeleton className="h-10 w-2/3 rounded" />
    </div>
  );
}

const WORDS: Record<StepState, Outcome> = { done: { tone: "ok", label: "Done" }, skipped: { tone: "neutral", label: "Skipped" } };

/** What the summary shows for each step: the real state where the server tells us, otherwise how the step ended. */
function outcomesFor(view: SettingsView, mail: MailServer | null, mfa: MfaSummary | null, status: Partial<Record<StepId, StepState>>, owner: string): Partial<Record<StepId, Outcome>> {
  const word = (id: StepId): Outcome => {
    const st = status[id];
    return st ? WORDS[st] : { tone: "neutral", label: "Not set up" };
  };
  const ssoOn = view.sso.oidc.enabled || view.sso.saml.some((c) => c.enabled);
  const s = view.settings;
  return {
    owner: { tone: "ok", label: "Done", detail: owner },
    organization: { ...word("organization"), detail: [s.account_name, s.brand_product_name].filter(Boolean).join(", ") || undefined },
    signin: { ...word("signin"), detail: `${s.password_login ? "Password" : "Single sign-on only"}${s.passkey_login ? ", passkeys" : ""}${s.mfa_required ? ", two-step required" : ""}` },
    mfa: mfa?.enabled ? { tone: "ok", label: "On", detail: "Authenticator app or passkey added" } : { ...word("mfa"), tone: s.mfa_required ? "warn" : "neutral" },
    sso: ssoOn ? { tone: "ok", label: "On", detail: view.sso.oidc.enabled ? view.sso.oidc.name : undefined } : { tone: "neutral", label: status.sso === "skipped" ? "Skipped" : "Off" },
    email: mail?.configured ? { tone: "ok", label: "Configured", detail: mail.masked ?? undefined } : word("email"),
  };
}

/** The first-run wizard: a stepper, the current step and, once the owner exists, a live view of the account settings it edits. */
export default function SetupWizard() {
  const { status, refresh } = useAuth();
  const router = useRouter();
  const branding = useBranding();
  const { record, setRecord, clear } = useWizardRecord();
  const ownerExists = !status.setup_required;
  const stepId: StepId = !ownerExists ? "owner" : record.step === "owner" ? "organization" : record.step;
  const idx = stepIndex(stepId);
  const settings = useSettingsView(ownerExists);
  const mail = useFetch<MailServer>(ownerExists ? "/api/account/mail-server" : null);
  const mfa = useFetch<MfaSummary>(ownerExists && (stepId === "mfa" || stepId === "summary") ? "/api/auth/mfa" : null, stepId === "mfa" ? 4000 : 0);
  const content = useRef<HTMLDivElement>(null);
  const shownStep = useRef(stepId);
  const { reload: reloadSettings } = settings;

  // The owner is already on the wizard, so the app does not send them back to it right after they leave it on purpose.
  const userId = status.user?.id;
  useEffect(() => { if (userId) markSetupPrompted(userId); }, [userId]);

  // Moving between steps hands keyboard and screen reader focus to the new heading.
  useEffect(() => {
    if (shownStep.current === stepId) return;
    shownStep.current = stepId;
    content.current?.querySelector<HTMLElement>("h2")?.focus();
  }, [stepId]);

  // Coming back from the single sign-on settings tab refreshes what the step shows.
  useEffect(() => {
    if (stepId !== "sso") return;
    const refreshWhenVisible = () => { if (document.visibilityState === "visible") void reloadSettings(); };
    document.addEventListener("visibilitychange", refreshWhenVisible);
    return () => document.removeEventListener("visibilitychange", refreshWhenVisible);
  }, [stepId, reloadSettings]);

  const goTo = (id: StepId) => setRecord((r) => ({ ...r, step: id }));
  const ctx: StepCtx = {
    back: idx > 1 ? () => goTo(STEPS[idx - 1].id) : undefined,
    complete: (state) => setRecord((r) => ({ step: STEPS[Math.min(idx + 1, STEPS.length - 1)].id, status: { ...r.status, [stepId]: state } })),
    goTo,
    saveSettings: settings.save,
    reloadSettings,
    refreshBranding: refresh,
  };

  async function finished() {
    clear();
    await refresh();
    router.replace("/");
  }

  const meta = STEPS[idx];
  const view = settings.view;
  let body: ReactNode;
  if (stepId === "owner") {
    body = <OwnerStep onCreated={() => setRecord({ step: "organization", status: { owner: "done" } })} />;
  } else if (stepId === "email") {
    body = <EmailStep mail={mail.data} error={mail.error} reload={mail.reload} ctx={ctx} />;
  } else if (!view) {
    body = settings.error ? (
      <div className="flex flex-col items-start gap-3">
        <AuthAlert>{settings.error}</AuthAlert>
        <Button onClick={() => { void reloadSettings(); }}>Try again</Button>
      </div>
    ) : <StepSkeleton />;
  } else if (stepId === "organization") {
    body = <OrganizationStep view={view} ctx={ctx} />;
  } else if (stepId === "signin") {
    body = <SignInStep view={view} ctx={ctx} />;
  } else if (stepId === "mfa") {
    body = <MfaStep mfa={mfa.data} required={view.settings.mfa_required} ctx={ctx} />;
  } else if (stepId === "sso") {
    body = <SsoStep view={view} ctx={ctx} />;
  } else {
    body = <SummaryStep outcomes={outcomesFor(view, mail.data, mfa.data, record.status, status.user?.username ?? status.setup_user ?? "")} ctx={ctx} onFinished={finished} />;
  }

  return (
    <AuthShell size="lg" title={`Set up ${branding.product_name}`} subtitle="A few quick steps to get your account ready. Nothing here is final, and you can change all of it later."
      footer={ownerExists && (
        <button type="button" onClick={() => router.push("/")} className="inline-flex h-10 cursor-pointer items-center rounded-md px-2 text-[color:var(--link)] hover:underline">
          Finish setup later
        </button>
      )}>
      <div className="flex flex-col gap-6">
        <Stepper current={stepId} status={ownerExists ? { ...record.status, owner: "done" } : record.status} ownerExists={ownerExists} onSelect={goTo} />
        <div ref={content} className="min-h-[440px]">
          <div key={stepId} className="ls-fade">
            <StepHeader index={idx} total={STEPS.length} title={meta.title} description={meta.description} />
            {body}
          </div>
        </div>
      </div>
    </AuthShell>
  );
}
