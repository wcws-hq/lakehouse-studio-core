// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useSyncExternalStore } from "react";

/**
 * One stop of a guided tour. `target` is the value of a `data-tour` attribute on a real element (sidebar items use `nav:<href>`).
 * `route` is the page the stop lives on; the overlay navigates there first. A stop without a target, or whose target cannot be found, shows as a centered card.
 */
export type CoachStop = { id: string; title: string; body: string; route?: string; target?: string };

export type TourEnd = "done" | "skip";

export type ActiveTour = {
  id: string;
  stops: CoachStop[];
  index: number;
  /** Called once when the tour ends: finished on the last stop, or closed early. */
  onEnd?: (how: TourEnd) => void;
};

let active: ActiveTour | null = null;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l); }; };

/** Starts (or replaces) the tour. An empty list does nothing. */
export function startTour(id: string, stops: CoachStop[], onEnd?: (how: TourEnd) => void): void {
  if (stops.length === 0) return;
  active = { id, stops, index: 0, onEnd };
  emit();
}

export function stepTour(delta: 1 | -1): void {
  if (!active) return;
  const next = active.index + delta;
  if (next < 0) return;
  if (next >= active.stops.length) { endTour("done"); return; }
  active = { ...active, index: next };
  emit();
}

export function endTour(how: TourEnd): void {
  const done = active;
  if (!done) return;
  active = null;
  emit();
  done.onEnd?.(how);
}

export function useActiveTour(): ActiveTour | null {
  return useSyncExternalStore(subscribe, () => active, () => null);
}
