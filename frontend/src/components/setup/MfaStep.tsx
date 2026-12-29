// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ShieldAlert } from "lucide-react";
import SecuritySection from "@/components/admin/SecuritySection";
import type { MfaSummary, StepCtx } from "./types";
import { StepFooter } from "./ui";

/**
 * Step 4: the owner's own authenticator app, passkeys and recovery codes. The existing security section does the enrolment (it asks
 * for your password in its own dialogs, so the wizard never has to hold it). Skipping is not allowed while two-step verification is
 * required for everyone, because the owner would be the first person locked out.
 */
export default function MfaStep({ mfa, required, ctx }: { mfa: MfaSummary | null; required: boolean; ctx: StepCtx }) {
  const enrolled = !!mfa?.enabled;
  const blocked = required && !enrolled;
  return (
    <div>
      {blocked && (
        <div role="status" className="mb-4 flex items-start gap-2.5 rounded-lg border border-[var(--accent-5-line)] bg-[var(--warn-bg)] px-3 py-2.5">
          <ShieldAlert size={16} className="mt-0.5 shrink-0 text-[var(--warn)]" aria-hidden />
          <span>Two-step verification is now required for everyone, so set up your own first. Add an authenticator app or a passkey below to continue.</span>
        </div>
      )}
      <SecuritySection />
      <StepFooter onBack={ctx.back} onSkip={enrolled || blocked ? undefined : () => ctx.complete("skipped")}
        onNext={enrolled ? () => ctx.complete("done") : undefined} nextLabel="Continue"
        hint={enrolled ? undefined : blocked ? "You can continue after you turn on two-step verification." : "You can turn it on later from Settings, User, Profile."} />
    </div>
  );
}
