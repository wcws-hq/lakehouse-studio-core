// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { STEPS, type StepId, type StepState, type WizardRecord } from "./types";

const KEY = "ls-setup-wizard";
const FRESH: WizardRecord = { step: "organization", status: {} };

function isStep(v: unknown): v is StepId {
  return STEPS.some((s) => s.id === v);
}

/** Reads what a previous visit stored. Anything unexpected (a stale or hand-edited value) falls back to a fresh start. */
function read(): WizardRecord {
  try {
    const raw: unknown = JSON.parse(window.localStorage.getItem(KEY) ?? "null");
    if (!raw || typeof raw !== "object" || !("step" in raw) || !isStep(raw.step)) return FRESH;
    const status: Partial<Record<StepId, StepState>> = {};
    if ("status" in raw && raw.status && typeof raw.status === "object") {
      for (const [k, v] of Object.entries(raw.status)) if (isStep(k) && (v === "done" || v === "skipped")) status[k] = v;
    }
    return { step: raw.step, status };
  } catch {
    return FRESH;
  }
}

/**
 * Which step the wizard is on and how each finished step ended, kept in this browser so a reload or a closed tab resumes in place.
 * Only step names and outcomes are stored, never a password or a setting value. Call `clear` once the wizard is finished.
 */
export function useWizardRecord() {
  const [record, setRecord] = useState<WizardRecord>(read); // the wizard only renders in the browser, after the sign-in status has loaded
  const cleared = useRef(false);

  useEffect(() => {
    if (cleared.current) return;
    try { window.localStorage.setItem(KEY, JSON.stringify(record)); } catch { /* private mode: the wizard still works, it just cannot resume */ }
  }, [record]);

  const clear = useCallback(() => {
    cleared.current = true;
    try { window.localStorage.removeItem(KEY); } catch { /* nothing stored */ }
  }, []);

  return { record, setRecord, clear };
}
