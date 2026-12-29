// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Schedule } from "./types";

/** Minute and hour steps that divide the hour or day evenly, so "every N" never produces an uneven gap. */
export const MINUTE_STEPS = [1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30];
export const HOUR_STEPS = [1, 2, 3, 4, 6, 8, 12];
export const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

export type Every = "hour" | "day" | "week" | "month";
export type Builder =
  | { kind: "interval"; unit: "minute" | "hour"; n: number }
  | { kind: "schedule"; every: Every; minute: number; hour: number; dow: number; dom: number };

export const DEFAULT_SCHEDULE: Builder = { kind: "schedule", every: "day", minute: 0, hour: 9, dow: 1, dom: 1 };

export function buildCron(b: Builder): string {
  if (b.kind === "interval") {
    if (b.unit === "minute") return b.n === 1 ? "* * * * *" : `*/${b.n} * * * *`;
    return b.n === 1 ? "0 * * * *" : `0 */${b.n} * * *`;
  }
  switch (b.every) {
    case "hour": return `${b.minute} * * * *`;
    case "day": return `${b.minute} ${b.hour} * * *`;
    case "week": return `${b.minute} ${b.hour} * * ${b.dow}`;
    case "month": return `${b.minute} ${b.hour} ${b.dom} * *`;
  }
}

const num = (s: string) => /^\d+$/.test(s);

/** The builder that produces `cron`, or null when the expression needs the raw cron editor. */
export function parseCron(cron: string): Builder | null {
  const f = cron.trim().split(/\s+/);
  if (f.length !== 5) return null;
  const [mi, h, dom, mo, dow] = f;
  if (mo !== "*") return null;
  const step = /^\*\/(\d+)$/;
  if (f.every((x) => x === "*")) return { kind: "interval", unit: "minute", n: 1 };
  const ms = step.exec(mi);
  if (ms && h === "*" && dom === "*" && dow === "*" && MINUTE_STEPS.includes(Number(ms[1]))) return { kind: "interval", unit: "minute", n: Number(ms[1]) };
  if (mi === "0" && h === "*" && dom === "*" && dow === "*") return { kind: "interval", unit: "hour", n: 1 };
  const hs = step.exec(h);
  if (mi === "0" && hs && dom === "*" && dow === "*" && HOUR_STEPS.includes(Number(hs[1]))) return { kind: "interval", unit: "hour", n: Number(hs[1]) };
  const base = { kind: "schedule" as const, minute: 0, hour: 9, dow: 1, dom: 1 };
  if (num(mi) && h === "*" && dom === "*" && dow === "*") return { ...base, every: "hour", minute: Number(mi) };
  if (num(mi) && num(h) && dom === "*" && dow === "*") return { ...base, every: "day", minute: Number(mi), hour: Number(h) };
  if (num(mi) && num(h) && dom === "*" && num(dow)) return { ...base, every: "week", minute: Number(mi), hour: Number(h), dow: Number(dow) % 7 };
  if (num(mi) && num(h) && num(dom) && dow === "*") return { ...base, every: "month", minute: Number(mi), hour: Number(h), dom: Number(dom) };
  return null;
}

const pad = (n: number) => String(n).padStart(2, "0");

/** A sentence for the job page: "Every day at 09:00 (America/New_York)". */
export function describeSchedule(s: Schedule): string {
  const b = parseCron(s.cron);
  const tz = ` (${s.timezone})`;
  if (!b) return `${s.cron}${tz}`;
  if (b.kind === "interval") return `Every ${b.n === 1 ? b.unit : `${b.n} ${b.unit}s`}`;
  const at = `${pad(b.hour)}:${pad(b.minute)}`;
  switch (b.every) {
    case "hour": return `Every hour at minute ${b.minute}${tz}`;
    case "day": return `Every day at ${at}${tz}`;
    case "week": return `Every ${DAYS[b.dow]} at ${at}${tz}`;
    case "month": return `Day ${b.dom} of every month at ${at}${tz}`;
  }
}

/** "(UTC-04:00) America/New_York" for the timezone picker. */
export function zoneLabel(zone: string): string {
  try {
    const part = new Intl.DateTimeFormat("en-US", { timeZone: zone, timeZoneName: "longOffset" }).formatToParts(new Date()).find((p) => p.type === "timeZoneName")?.value ?? "GMT";
    return `(UTC${part === "GMT" ? "+00:00" : part.replace("GMT", "")}) ${zone}`;
  } catch { return zone; }
}
