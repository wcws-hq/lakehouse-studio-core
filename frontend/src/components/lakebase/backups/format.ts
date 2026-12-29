// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

const SECONDS_PER_MINUTE = 60;
const SECONDS_PER_HOUR = 3600;
const DATETIME_LOCAL_LENGTH = 19; // YYYY-MM-DDTHH:MM:SS

/** "2026-10-16 12:55 UTC": every time on this page is UTC, because that is what a restore target is. */
export function utcText(iso: string | null | undefined): string {
  if (!iso) return "None";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.toISOString().slice(0, 16).replace("T", " ")} UTC`;
}

/** A length of time in words: 45 s, 3 min, 2 h 10 min. */
export function lasted(seconds: number | null | undefined): string {
  if (seconds == null) return "Running";
  if (seconds < SECONDS_PER_MINUTE) return `${seconds} s`;
  if (seconds < SECONDS_PER_HOUR) return `${Math.floor(seconds / SECONDS_PER_MINUTE)} min ${seconds % SECONDS_PER_MINUTE} s`;
  return `${Math.floor(seconds / SECONDS_PER_HOUR)} h ${Math.floor((seconds % SECONDS_PER_HOUR) / SECONDS_PER_MINUTE)} min`;
}

/** The value of a `datetime-local` input (read as UTC) for a server time. */
export function toInputValue(iso: string | null | undefined): string {
  return iso ? new Date(iso).toISOString().slice(0, DATETIME_LOCAL_LENGTH) : "";
}

/** The server time (UTC) a `datetime-local` value stands for. */
export function fromInputValue(value: string): string {
  return `${value.length === DATETIME_LOCAL_LENGTH - 3 ? `${value}:00` : value}Z`;
}

export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
