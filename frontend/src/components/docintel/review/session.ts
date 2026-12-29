// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useReducer, useRef, useState } from "react";

// ---------------------------------------------------------------- corrections typed but not yet submitted

type UndoStep = { kind: "field"; name: string; had: boolean; prev: unknown } | { kind: "labels"; prev: string[] | null };
/** What a reviewer changed on one item and has not sent yet: field values, the labels, and the steps to take back (newest last). */
export type Draft = { fields: Record<string, unknown>; labels: string[] | null; steps: UndoStep[] };

const EMPTY_DRAFT: Draft = { fields: {}, labels: null, steps: [] };

export const isDirty = (d: Draft | undefined): boolean => !!d && (Object.keys(d.fields).length > 0 || d.labels !== null);

/** Structural equality of two JSON values (a typed value against the proposed one). */
function sameValue(a: unknown, b: unknown): boolean {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

/**
 * Drafts of every item opened in this review session, kept by item id so moving to another item and back never loses typed corrections.
 * The store is a ref that is updated synchronously (a shortcut that submits right after an edit sees it), and a counter re-renders the screen.
 */
export function useDrafts() {
  const store = useRef<Record<string, Draft>>({});
  const [, bump] = useReducer((n: number) => n + 1, 0);

  const get = useCallback((id: string): Draft => store.current[id] ?? EMPTY_DRAFT, []);
  const put = useCallback((id: string, d: Draft) => {
    if (isDirty(d)) store.current[id] = d;
    else delete store.current[id];
    bump();
  }, []);

  /** Sets a field value. A value equal to the proposed one (`original`) removes the edit instead. */
  const setField = useCallback((id: string, name: string, value: unknown, original: unknown) => {
    const d = get(id);
    const had = name in d.fields;
    const prev = d.fields[name];
    if (had ? sameValue(prev, value) : sameValue(original, value)) return;
    const fields = { ...d.fields };
    if (sameValue(original, value)) delete fields[name];
    else fields[name] = value;
    put(id, { ...d, fields, steps: [...d.steps, { kind: "field", name, had, prev }] });
  }, [get, put]);

  /** Sets the labels; `null` or the proposed labels (`original`) mean no label correction. */
  const setLabels = useCallback((id: string, labels: string[] | null, original: string[]) => {
    const d = get(id);
    const next = labels && !sameValue([...labels].sort(), [...original].sort()) ? labels : null;
    if (sameValue(next, d.labels)) return;
    put(id, { ...d, labels: next, steps: [...d.steps, { kind: "labels", prev: d.labels }] });
  }, [get, put]);

  /** Takes back the newest edit. Returns a sentence for the screen reader, or null when there is nothing to take back. */
  const undo = useCallback((id: string): string | null => {
    const d = get(id);
    const step = d.steps[d.steps.length - 1];
    if (!step) return null;
    const steps = d.steps.slice(0, -1);
    if (step.kind === "field") {
      const fields = { ...d.fields };
      if (step.had) fields[step.name] = step.prev;
      else delete fields[step.name];
      put(id, { ...d, fields, steps });
      return `Undid the edit of ${step.name}`;
    }
    put(id, { ...d, labels: step.prev, steps });
    return "Undid the label change";
  }, [get, put]);

  const discard = useCallback((id: string) => put(id, EMPTY_DRAFT), [put]);
  /** Removes and returns the draft of an item that was submitted. */
  const take = useCallback((id: string): Draft => { const d = get(id); put(id, EMPTY_DRAFT); return d; }, [get, put]);
  const restore = useCallback((id: string, d: Draft) => put(id, d), [put]);
  return { get, setField, setLabels, undo, discard, take, restore };
}

// ---------------------------------------------------------------- statistics of the session

export type Outcome = "accepted" | "corrected" | "rejected" | "escalated";
type SessionStats = { accepted: number; corrected: number; rejected: number; escalated: number; skipped: number; labels: number; fieldCorrections: number; totalMs: number; timed: number };
const EMPTY_STATS: SessionStats = { accepted: 0, corrected: 0, rejected: 0, escalated: 0, skipped: 0, labels: 0, fieldCorrections: 0, totalMs: 0, timed: 0 };
/** An item left open overnight must not turn the average into hours. */
const MAX_ITEM_MS = 30 * 60_000;

/** Counts of what the reviewer did since the screen was opened: decisions, corrections sent to training and the time per item. */
export function useReviewSession(): ReviewSession {
  const [stats, setStats] = useState<SessionStats>(EMPTY_STATS);
  const record = useCallback((outcome: Outcome, info: { ms: number; labels: number; fields: number }) => {
    setStats((s) => ({ ...s, [outcome]: s[outcome] + 1, labels: s.labels + info.labels, fieldCorrections: s.fieldCorrections + info.fields, totalMs: s.totalMs + Math.min(info.ms, MAX_ITEM_MS), timed: s.timed + 1 }));
  }, []);
  /** An undone decision stops counting as one; the corrections it wrote stay counted because they were recorded. */
  const revert = useCallback((outcome: Outcome) => setStats((s) => ({ ...s, [outcome]: Math.max(0, s[outcome] - 1) })), []);
  const skip = useCallback(() => setStats((s) => ({ ...s, skipped: s.skipped + 1 })), []);
  return { stats, record, revert, skip };
}

export type ReviewSession = {
  stats: SessionStats;
  record: (outcome: Outcome, info: { ms: number; labels: number; fields: number }) => void;
  revert: (outcome: Outcome) => void;
  skip: () => void;
};
