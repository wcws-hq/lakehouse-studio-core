// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ArrowRight, X } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { IconButton } from "@/components/shell/IconButton";
import { cx } from "@/components/shell/cx";
import { currentStep, overallPercent, stepsLeft } from "./model";
import { useOnboarding } from "./OnboardingProvider";
import { ProgressRing, scoreTone } from "./ProgressRing";
import { StateBadge } from "./StateBadge";

/** The page tip id the card is dismissed under. The dock stays away from Home while the card shows, so the same next step is not offered twice. */
export const HOME_CARD_HINT = "home-card";

/** A card at the top of Home that shows setup progress and the next step. It goes away for good when dismissed, and the account menu (Setup guide) brings it back. */
export function HomeCard() {
  const { state, sendTour } = useOnboarding();
  const [gone, setGone] = useState(false);
  if (!state || gone || state.tour.show_welcome || state.tour.hints_dismissed.includes(HOME_CARD_HINT)) return null;
  const next = currentStep(state);
  if (!next) return null;
  const left = stepsLeft(state);
  const admin = state.mode === "admin";
  const pct = admin ? state.readiness.score : overallPercent(state.steps);

  const dismiss = async () => {
    setGone(true);
    try { await sendTour({ hint: HOME_CARD_HINT, dismissed: true }); } catch { setGone(false); }
  };

  return (
    <section aria-label="Setup guide" data-tour="home-card"
      className={cx("relative mt-6 flex flex-wrap items-center gap-4 rounded-xl border border-[var(--accent-line)] bg-[var(--accent-bg)] p-4 pr-12 shadow-[var(--shadow-card)]")}>
      <ProgressRing value={pct} size={52} tone={scoreTone(pct)} label={`${pct} percent ready`} />
      <div className="min-w-0 flex-1 basis-64">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-[15px] font-semibold">{admin ? "Finish setting up your workspace" : "Get the most out of your workspace"}</h2>
          <StateBadge state={next.state} />
        </div>
        <p className="mt-0.5 text-[var(--muted)]">{left} {left === 1 ? "step" : "steps"} left. Next: <span className="text-[var(--text)]">{next.title}</span></p>
      </div>
      <div className="flex gap-2">
        <Button variant="primary" href={`/get-started/${next.id}`} iconRight={<ArrowRight />}>Continue</Button>
        <Button href="/get-started">See all steps</Button>
      </div>
      <IconButton label="Dismiss the setup card" icon={<X />} size="sm" onClick={() => { void dismiss(); }} className="absolute right-3 top-3" />
    </section>
  );
}
