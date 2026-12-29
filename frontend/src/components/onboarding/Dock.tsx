// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ArrowRight, ChevronDown, ChevronUp, Crosshair, EyeOff, Rocket } from "lucide-react";
import { useAuth } from "@/components/auth/session";
import { userKey } from "@/components/auth/userStorage";
import { isEditorRoute } from "@/components/nav";
import { Button } from "@/components/shell/Button";
import { IconButton } from "@/components/shell/IconButton";
import { useNavLayout } from "@/components/shell/navState";
import { toast } from "@/components/shell/toast";
import { cx } from "@/components/shell/cx";
import { useActiveTour } from "./coach/tourStore";
import { HOME_CARD_HINT } from "./HomeCard";
import { currentStep, overallPercent, stepsLeft } from "./model";
import { useOnboarding } from "./OnboardingProvider";
import { ProgressRing, scoreTone } from "./ProgressRing";
import { StateBadge } from "./StateBadge";

const KEY = "lakehouse.onboarding.dock";
const listeners = new Set<() => void>();
const subscribe = (l: () => void) => { listeners.add(l); window.addEventListener("storage", l); return () => { listeners.delete(l); window.removeEventListener("storage", l); }; };

/** Whether the person folded the dock (null until they chose). It is kept per user in this browser, so it stays folded across pages and reloads. */
function useFolded(userId: string | null): [boolean | null, (v: boolean) => void] {
  const key = userKey(KEY, userId);
  const raw = useSyncExternalStore(subscribe, () => { try { return localStorage.getItem(key) ?? ""; } catch { return ""; } }, () => "");
  const set = useCallback((v: boolean) => {
    try { localStorage.setItem(key, v ? "1" : "0"); } catch { /* storage unavailable: the dock keeps its look for this page only */ }
    listeners.forEach((l) => l());
  }, [key]);
  return [raw === "" ? null : raw === "1", set];
}

/**
 * The floating Setup Companion: progress ring, the step to do next and what to press. It follows the person across pages, sits beside the
 * sidebar, folds to a small pill, and stays out of the way of the welcome flow, a running tour and the setup pages themselves.
 */
export function Dock() {
  const { state, error, sendTour, showWhere, welcomeOpen } = useOnboarding();
  const { status } = useAuth();
  const path = usePathname();
  const tour = useActiveTour();
  const { collapsed: navCollapsed, narrow } = useNavLayout(isEditorRoute(path));
  const [saved, setFolded] = useFolded(status.user?.id ?? null);
  const folded = saved ?? narrow; // without a choice of their own, narrow screens start with the small pill
  const [hiding, setHiding] = useState(false);

  if (!state || error || welcomeOpen || tour || state.tour.dismissed || state.tour.show_welcome) return null;
  if (path.startsWith("/get-started") || path === "/setup" || path.startsWith("/setup/")) return null;
  if (path === "/" && !state.tour.hints_dismissed.includes(HOME_CARD_HINT)) return null; // the card on Home says the same
  const next = currentStep(state);
  if (!next) return null;
  const open = stepsLeft(state);
  const score = state.mode === "admin" ? state.readiness.score : overallPercent(state.steps);
  const left = narrow || navCollapsed ? 12 : 252;

  const hide = async () => {
    if (hiding) return;
    setHiding(true);
    try {
      await sendTour({ dismissed: true });
      toast.info("Setup guide hidden. Bring it back from the account menu, under Setup guide.", { key: "dock-hidden" });
    } catch { /* api() has shown the reason */ } finally { setHiding(false); }
  };

  return (
    <div role="region" aria-label="Setup companion" data-tour="dock" style={{ left }}
      className="fixed bottom-3 z-[60] max-w-[calc(100vw-24px)] print:hidden">
      {folded ? (
        <button type="button" aria-expanded={false} onClick={() => setFolded(false)}
          className="ls-fade flex h-11 cursor-pointer items-center gap-2.5 rounded-full border border-[var(--line-strong)] bg-[var(--panel)] py-1 pl-1.5 pr-4 text-[13px] font-medium shadow-[var(--shadow-menu)] hover:border-[var(--accent-line)]">
          <ProgressRing value={score} size={32} stroke={3.5} tone={scoreTone(score)} />
          <span>Setup guide</span>
          <ChevronUp size={14} className="text-[var(--muted)]" aria-hidden />
        </button>
      ) : (
        <div className="ls-pop w-[320px] max-w-full rounded-2xl border border-[var(--line-strong)] bg-[var(--panel)] p-3.5 text-[13px] leading-5 shadow-[var(--shadow-menu)]">
          <div className="flex items-center gap-3">
            <ProgressRing value={score} size={44} tone={scoreTone(score)} label={`${score} percent ready`} />
            <div className="min-w-0 flex-1">
              <div className="font-semibold">Setup guide</div>
              <div className="text-[12px] text-[var(--muted)]">{open} {open === 1 ? "step" : "steps"} left{state.mode === "admin" ? `, ${score}% ready` : ""}</div>
            </div>
            <IconButton label="Fold the setup guide" icon={<ChevronDown />} size="sm" onClick={() => setFolded(true)} aria-expanded />
            <IconButton label="Hide the setup guide" icon={<EyeOff />} size="sm" onClick={hide} disabled={hiding} />
          </div>
          <div className="mt-3 rounded-xl border border-[var(--line)] bg-[var(--surface-2)] p-3">
            <div className="flex items-center gap-2">
              <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-[var(--faint)]">Next</span>
              <StateBadge state={next.state} className="ml-auto" />
            </div>
            <div className="mt-1 font-medium">{next.title}</div>
            <p className="mt-0.5 line-clamp-2 text-[12px] text-[var(--muted)]">{next.why}</p>
            <div className="mt-2.5 flex flex-wrap gap-2">
              <Button size="sm" variant="primary" href={`/get-started/${next.id}`} iconRight={<ArrowRight />}>Continue</Button>
              {next.where && <Button size="sm" icon={<Crosshair />} onClick={() => showWhere(next)}>Show me where</Button>}
            </div>
          </div>
          <Link href="/get-started" className={cx("mt-2.5 inline-flex items-center gap-1.5 rounded text-[12px] text-[var(--accent-text)] hover:underline")}>
            <Rocket size={13} aria-hidden />See every step
          </Link>
        </div>
      )}
    </div>
  );
}
