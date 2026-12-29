// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Copy } from "lucide-react";
import { api } from "@/app/lib";
import { useHeldPermission } from "@/components/auth/session";
import { Badge, IconButton, Skeleton, copyText, type BadgeTone } from "@/components/shell";
import { ErrorBanner, errorMessage } from "@/components/workspace/ui";

export { errorMessage };

/** Why every Git control that changes something is off for a role without catalog.write (the server answers 403 naming the same permission). Reading stays open. */
export const GIT_WRITE_REASON = "Your role cannot change Git folders. That needs the catalog.write permission: ask a workspace administrator to grant it.";

/** Whether the signed-in person holds catalog.write: cloning, fetch, pull, push, commits, file edits, webhooks and credentials all need it. */
export function useCanChangeGit(): boolean {
  return useHeldPermission("catalog.write");
}

const GIT = "/api/git";

export const send = <T,>(method: "POST" | "PUT" | "PATCH" | "DELETE", path: string, body?: unknown) =>
  api<T>(`${GIT}${path}`, { method, body: body === undefined ? undefined : JSON.stringify(body) });
export const get = <T,>(path: string) => api<T>(`${GIT}${path}`);
export const qs = (o: Record<string, string | number | undefined | null>) => {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(o)) if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
};

export type Loaded<T> = { data: T | null; error: string | null; loading: boolean; reload: () => void; set: (d: T) => void };

/**
 * Fetches `fn` whenever `key` changes. The previous value stays visible while a reload for the same key runs.
 * `focus` refetches when the window regains focus, `interval` refetches on a timer (ms).
 */
export function useLoad<T>(key: string, fn: () => Promise<T>, opts: { focus?: boolean; interval?: number; enabled?: boolean } = {}): Loaded<T> {
  const { focus, interval, enabled = true } = opts;
  const [tick, setTick] = useState(0);
  const [res, setRes] = useState<{ full: string; base: string; data: T | null; error: string | null }>({ full: "", base: "", data: null, error: null });
  const fnRef = useRef(fn);
  useEffect(() => { fnRef.current = fn; });
  const full = `${key}#${tick}`;

  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    fnRef.current().then(
      (d) => { if (alive) setRes({ full, base: key, data: d, error: null }); },
      (e) => { if (alive) setRes((r) => ({ full, base: key, data: r.base === key ? r.data : null, error: errorMessage(e) })); },
    );
    return () => { alive = false; };
  }, [full, key, enabled]);

  useEffect(() => {
    if (!enabled) return;
    const bump = () => setTick((t) => t + 1);
    if (focus) window.addEventListener("focus", bump);
    const timer = interval ? window.setInterval(bump, interval) : undefined;
    return () => { if (focus) window.removeEventListener("focus", bump); if (timer) window.clearInterval(timer); };
  }, [focus, interval, enabled]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const set = useCallback((d: T) => setRes((r) => ({ ...r, data: d, error: null })), []);
  const current = res.base === key;
  return { data: current ? res.data : null, error: current ? res.error : null, loading: enabled && (res.full !== full) && !(current && res.data !== null), reload, set };
}

export function relTime(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === "") return "Never";
  const ms = typeof v === "number" ? v : Date.parse(v);
  if (Number.isNaN(ms)) return String(v);
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 45) return "just now";
  const units: [number, string][] = [[60, "minute"], [3600, "hour"], [86400, "day"], [86400 * 30, "month"], [86400 * 365, "year"]];
  let out = "1 minute";
  for (let i = units.length - 1; i >= 0; i--) {
    if (s >= units[i][0]) { const n = Math.floor(s / units[i][0]); out = `${n} ${units[i][1]}${n === 1 ? "" : "s"}`; break; }
  }
  return `${out} ago`;
}

export function fullTime(v: string | number | null | undefined): string {
  if (v === null || v === undefined) return "";
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? String(v) : d.toLocaleString();
}

export function CopyButton({ text, label = "Copy", what = "Text" }: { text: string; label?: string; what?: string }) {
  return <IconButton label={label} icon={<Copy />} size="sm" onClick={() => copyText(text, what)} />;
}

export function ErrorBox({ children, onRetry }: { children: ReactNode; onRetry?: () => void }) {
  return <ErrorBanner message={children} onRetry={onRetry} />;
}

/** Loading stand-in for a pane: a few shimmering lines. `label` is announced to screen readers. */
export function PaneSkeleton({ label, lines = 5 }: { label: string; lines?: number }) {
  return (
    <div role="status" aria-label={label} className="flex flex-col gap-3 p-4">
      {Array.from({ length: lines }, (_, i) => <Skeleton key={i} className="h-3.5" style={{ width: `${[78, 54, 66, 42, 60, 48][i % 6]}%` }} />)}
    </div>
  );
}

const STATUS_NAMES: Record<string, string> = { M: "Modified", A: "Added", D: "Deleted", R: "Renamed", "?": "Untracked", U: "Conflict", C: "Copied", T: "Type changed" };
export const statusName = (c: string) => STATUS_NAMES[c] ?? c;

const TONE: Record<string, BadgeTone> = { A: "ok", "?": "ok", M: "info", D: "err", R: "info", U: "err" };

/** One-letter git status badge; untracked files show as U like in most git clients. */
export function StatusLetter({ code }: { code: string }) {
  return <Badge tone={TONE[code] ?? "neutral"} className="w-5 justify-center px-0 font-mono">{code === "?" ? "U" : code}</Badge>;
}

export function fileName(path: string) { return path.split("/").pop() ?? path; }
export function dirName(path: string) { const i = path.lastIndexOf("/"); return i < 0 ? "" : path.slice(0, i); }
