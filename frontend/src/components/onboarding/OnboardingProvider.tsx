// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { api } from "@/app/lib";
import { useAuth } from "@/components/auth/session";
import { setupPromptDue } from "@/components/auth/setupPrompt";
import { THEME_OPTIONS, useThemePref } from "@/components/admin/prefs";
import { ErrorBoundary } from "@/components/shell/ErrorBoundary";
import { Coachmarks } from "./coach/Coachmarks";
import { endTour, startTour, type CoachStop } from "./coach/tourStore";
import { Dock } from "./Dock";
import { PageTip } from "./PageTip";
import { WelcomeFlow } from "./WelcomeFlow";
import type { OnboardingState, ProfileInput, Readiness, StepView, Tour, TourBody } from "./types";

export type OnboardingApi = {
  /** The caller's view of the setup state; null until the first answer. */
  state: OnboardingState | null;
  /** The message of the last failed read; the previous state stays in `state`. */
  error: string | null;
  reload: () => Promise<void>;
  /** Takes a step and readiness an action answered with, so the page updates before the next read. */
  mergeStep: (step: StepView, readiness: Readiness) => void;
  saveProfile: (input: ProfileInput) => Promise<void>;
  sendTour: (body: TourBody) => Promise<Tour>;
  welcomeOpen: boolean;
  openWelcome: () => void;
  closeWelcome: (how: "done" | "later") => void;
  /** Starts the short product tour for the caller's role (role mode) from the first stop. */
  startRoleTour: () => void;
  /** Points at the real element behind a step ("show me where"). */
  showWhere: (step: StepView) => void;
};

const Ctx = createContext<OnboardingApi | null>(null);

export function useOnboarding(): OnboardingApi {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useOnboarding must be used inside OnboardingProvider");
  return ctx;
}

function roleStops(state: OnboardingState, name: string): CoachStop[] {
  const stops = state.tour.role_tour?.stops ?? [];
  if (stops.length === 0) return [];
  const who = name ? `, ${name}` : "";
  const intro: CoachStop = {
    id: "intro", title: `Welcome${who}`,
    body: `Here is a quick look around for your role${state.tour.role ? ` (${state.tour.role})` : ""}. It takes about a minute. Use the arrow keys or the buttons, and press Escape to stop at any time. You can start it again from the account menu.`,
  };
  return [intro, ...stops];
}

/**
 * Owns the setup companion state for the signed-in shell: reads it, keeps it fresh when the tab comes back, starts the welcome flow
 * (owners and admins) or the role tour (everyone else) on a first sign-in, and mounts the overlay, the dock and the page tips.
 */
export function OnboardingProvider({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const path = usePathname();
  const [state, setState] = useState<OnboardingState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [manual, setManual] = useState(false);
  const [closed, setClosed] = useState(false);
  const seq = useRef(0);
  const launched = useRef(false);
  const userId = status.user?.id ?? null;
  const firstName = (status.user?.display_name || status.user?.username || "").split(/[\s@]+/)[0] ?? "";
  const [, setTheme] = useThemePref();
  const savedTheme = state?.person.theme;

  const reload = useCallback(async () => {
    const mine = ++seq.current;
    try {
      const next = await api<OnboardingState>("/api/onboarding/state");
      if (mine !== seq.current) return; // a newer read is on its way
      setState(next);
      setError(null);
    } catch (e) {
      if (mine === seq.current) setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the first read of the setup state
    void reload();
  }, [reload, userId]);

  useEffect(() => {
    const back = () => { if (document.visibilityState === "visible") void reload(); };
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, [reload]);

  // A theme chosen in the setup guide on another device applies here until this browser has its own choice.
  useEffect(() => {
    const saved = THEME_OPTIONS.find((o) => o.value === savedTheme);
    if (!saved) return;
    try { if (localStorage.getItem("ls-theme") !== null) return; } catch { return; }
    setTheme(saved.value);
  }, [savedTheme, setTheme]);

  const mergeStep = useCallback((step: StepView, readiness: Readiness) => {
    setState((s) => (s ? { ...s, steps: s.steps.map((x) => (x.id === step.id ? step : x)), readiness } : s));
    void reload();
  }, [reload]);

  const saveProfile = useCallback(async (input: ProfileInput) => {
    await api("/api/onboarding/profile", { method: "PUT", body: JSON.stringify(input) });
    await reload();
  }, [reload]);

  const sendTour = useCallback(async (body: TourBody) => {
    const res = await api<{ tour: Tour }>("/api/onboarding/tour", { method: "PUT", body: JSON.stringify(body) });
    setState((s) => (s ? { ...s, tour: res.tour } : s));
    return res.tour;
  }, []);

  // The first-run wizard comes first (while it is open or about to open); the companion starts once the owner is back in the app, also when they chose to finish the wizard later.
  const holdOff = path === "/setup" || path.startsWith("/setup/") || setupPromptDue(status);
  const autoWelcome = !!state && state.mode === "admin" && state.tour.show_welcome && !closed && !holdOff;
  const welcomeOpen = manual || autoWelcome;

  const openWelcome = useCallback(() => { setClosed(false); setManual(true); }, []);
  const closeWelcome = useCallback((how: "done" | "later") => {
    setManual(false);
    setClosed(true);
    void sendTour(how === "done" ? { completed: true } : { dismissed: true }).catch(() => undefined); // api() already told the person why
  }, [sendTour]);

  const startRoleTour = useCallback(() => {
    if (!state) return;
    const stops = roleStops(state, firstName);
    startTour("role", stops, (how) => { void sendTour(how === "done" ? { completed: true } : { dismissed: true }).catch(() => undefined); });
  }, [state, firstName, sendTour]);

  useEffect(() => {
    if (!state || launched.current || state.mode !== "role" || !state.tour.show_welcome || holdOff) return;
    launched.current = true;
    startRoleTour();
  }, [state, holdOff, startRoleTour]);

  // A tour never outlives the shell.
  useEffect(() => () => endTour("skip"), []);

  const showWhere = useCallback((step: StepView) => {
    if (!step.where) return;
    startTour(`where:${step.id}`, [{ id: step.id, title: step.title, body: step.why, route: step.where.route, target: step.where.target ?? undefined }]);
  }, []);

  const api_ = useMemo<OnboardingApi>(() => ({ state, error, reload, mergeStep, saveProfile, sendTour, welcomeOpen, openWelcome, closeWelcome, startRoleTour, showWhere }),
    [state, error, reload, mergeStep, saveProfile, sendTour, welcomeOpen, openWelcome, closeWelcome, startRoleTour, showWhere]);

  return (
    <Ctx.Provider value={api_}>
      {children}
      <ErrorBoundary name="setup-companion" fallback={() => null}>
        <Coachmarks />
        {welcomeOpen && state && <WelcomeFlow restart={manual} />}
        <Dock />
        <PageTip />
      </ErrorBoundary>
    </Ctx.Provider>
  );
}
