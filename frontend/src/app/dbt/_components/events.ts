// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { NodeResult } from "./types";

/** One resource's progress through a dbt invocation, rebuilt from the log lines dbt prints ("3 of 27 OK created sql view model main.x ..... [OK in 0.05s]"). */
export type NodeEvent = {
  key: string;
  index: number;
  total: number;
  name: string;
  action: string;
  /** START has no result yet; the others are dbt's own result words. */
  state: "running" | "ok" | "pass" | "warn" | "error" | "fail" | "skip";
  clock: string;
  seconds: number | null;
  detail: string;
};

const LINE = /^(\d\d:\d\d:\d\d)\s+(\d+) of (\d+) (START|OK|ERROR|PASS|WARN|FAIL|SKIP)\s+(.*?)(?:\s*\.{2,})?\s+\[(.*)\]\s*$/;
const SKIP_LINE = /^(\d\d:\d\d:\d\d)\s+(\d+) of (\d+) (SKIP)\s+(.*?)\s*$/;
const SECONDS = /in ([\d.]+)s/;

export function parseEvents(lines: string[]): NodeEvent[] {
  const byKey = new Map<string, NodeEvent>();
  for (const line of lines) {
    const m = LINE.exec(line) ?? SKIP_LINE.exec(line);
    if (!m) continue;
    const [, clock, idx, total, word, desc] = m;
    const bracket = m[6] ?? "";
    const tokens = desc.trim().split(/\s+/);
    const full = tokens[tokens.length - 1] ?? desc;
    const name = full.includes(".") && !full.startsWith("source:") ? full.split(".").slice(-1)[0] : full;
    const action = tokens.slice(0, -1).join(" ");
    const key = `${idx}:${name}`;
    const prev = byKey.get(key);
    const state = word === "START" ? "running" : (word.toLowerCase() as NodeEvent["state"]);
    byKey.set(key, {
      key, index: Number(idx), total: Number(total), name, action: action || prev?.action || "", state, clock: prev?.clock ?? clock,
      seconds: SECONDS.exec(bracket) ? Number(SECONDS.exec(bracket)![1]) : null, detail: state === "running" ? "" : bracket,
    });
  }
  return [...byKey.values()].sort((a, b) => a.index - b.index);
}

export type Phase = { name: string; seconds: number };

/** Compile and execute durations for one node of a finished run. */
export function phasesOf(n: NodeResult): Phase[] {
  return (n.timing ?? []).filter((t) => t.started_at && t.completed_at).map((t) => ({ name: t.name, seconds: (t.completed_at! - t.started_at!) / 1000 }));
}

type LogLevel = "error" | "warn" | "ok" | "plain";
export function levelOf(line: string): LogLevel {
  if (/\b(ERROR|FAIL)\b|Runtime Error|Compilation Error|Database Error/.test(line)) return "error";
  if (/\bWARN\b|\[WARN/.test(line)) return "warn";
  if (/\b(PASS|OK)\b/.test(line)) return "ok";
  return "plain";
}
