// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { usePathname } from "next/navigation";
import { Lightbulb, X } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { IconButton } from "@/components/shell/IconButton";
import { useActiveTour } from "./coach/tourStore";
import { useOnboarding } from "./OnboardingProvider";
import { tipFor } from "./tips";

/**
 * One short tip for the page you are on, in the bottom right corner of the content. "Got it" dismisses it for good (kept on the server, so it
 * stays gone on every device). Tips wait until the welcome flow or role tour is out of the way and never show over a running tour.
 */
export function PageTip() {
  const { state, sendTour, welcomeOpen } = useOnboarding();
  const path = usePathname();
  const tour = useActiveTour();
  const [gone, setGone] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  if (!state || welcomeOpen || tour || state.tour.show_welcome) return null;
  const tip = tipFor(path);
  if (!tip || state.tour.hints_dismissed.includes(tip.id) || gone.includes(tip.id)) return null;

  const dismiss = async () => {
    if (busy) return;
    setBusy(true);
    setGone((g) => [...g, tip.id]);
    try { await sendTour({ hint: tip.id, dismissed: true }); } catch { setGone((g) => g.filter((x) => x !== tip.id)); } finally { setBusy(false); }
  };

  return (
    <aside role="note" aria-label={`Tip: ${tip.title}`} data-tour="page-tip"
      className="ls-fade fixed bottom-3 right-3 z-[55] w-[300px] max-w-[calc(100vw-24px)] rounded-xl border border-[var(--accent-line)] bg-[var(--panel)] p-3.5 text-[13px] leading-5 shadow-[var(--shadow-menu)] max-md:bottom-[68px] print:hidden">
      <div className="flex items-start gap-2.5">
        <span aria-hidden className="mt-0.5 text-[var(--accent-5)]"><Lightbulb size={16} /></span>
        <div className="min-w-0 flex-1">
          <div className="font-semibold">{tip.title}</div>
          <p className="mt-0.5 text-[var(--muted)]">{tip.body}</p>
          <Button size="sm" className="mt-2" onClick={dismiss} loading={busy}>Got it</Button>
        </div>
        <IconButton label="Close tip" icon={<X />} size="sm" tooltip={false} onClick={dismiss} />
      </div>
    </aside>
  );
}
