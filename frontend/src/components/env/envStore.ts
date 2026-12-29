// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useSyncExternalStore } from "react";
import { API, api, ApiError } from "@/app/lib";
import type { CurrentInfo, Env, EnvList } from "./types";

type EnvState = {
  /** `loading` until the first answer arrives. */
  phase: "loading" | "ready";
  /** False when the API runs without the launcher (no environment endpoints): no environment UI is shown. */
  managed: boolean;
  items: Env[];
  currentSlug: string | null;
  info: CurrentInfo | null;
  /** Slug being switched to, while the switch request is in flight. */
  switching: string | null;
  error: string | null;
};

const INITIAL: EnvState = { phase: "loading", managed: false, items: [], currentSlug: null, info: null, switching: null, error: null };
const POLL_MS = 2000;

let state: EnvState = INITIAL;
const listeners = new Set<() => void>();
let inflight: Promise<void> | null = null;
let loadedOnce = false;
let pollTimer: ReturnType<typeof setTimeout> | undefined;

function publish(next: EnvState) {
  state = next;
  listeners.forEach((l) => l());
}

function schedulePoll() {
  clearTimeout(pollTimer);
  if (listeners.size === 0 || !state.items.some((e) => e.status === "starting")) return;
  pollTimer = setTimeout(() => { void refreshEnvironments(); }, POLL_MS);
}

/** Reloads the environment list and the current environment; concurrent calls share one request. */
function refreshEnvironments(): Promise<void> {
  if (inflight) return inflight;
  inflight = (async () => {
    try {
      const list = await api<EnvList>("/api/environments");
      const info = await api<CurrentInfo>("/api/environment/current").catch(() => null);
      publish({ ...state, phase: "ready", managed: list.managed !== false, items: list.items, currentSlug: list.current, info, error: null });
    } catch (e) {
      const missing = e instanceof ApiError && e.status === 404;
      publish({ ...state, phase: "ready", managed: missing ? false : state.managed, items: missing ? [] : state.items, currentSlug: missing ? null : state.currentSlug, info: missing ? null : state.info, error: missing ? null : (e as Error).message });
    } finally {
      inflight = null;
      loadedOnce = true;
      schedulePoll();
    }
  })();
  return inflight;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) clearTimeout(pollTimer);
  };
}

const getSnapshot = () => state;
const getServerSnapshot = () => INITIAL;

/**
 * Where to land after switching environments: top-level sections and everything under /settings keep their path,
 * detail pages (an id in the second segment) fall back to their section because ids do not exist across environments.
 */
function routeAfterSwitch(pathname: string, search: string): string {
  const parts = pathname.split("/").filter(Boolean);
  if (parts[0] === "settings" || parts.length <= 1) return `${pathname}${search}`;
  return `/${parts[0]}`;
}

async function switchEnvironment(slug: string): Promise<void> {
  publish({ ...state, switching: slug });
  try {
    await api("/api/environments/switch", { method: "POST", body: JSON.stringify({ slug }) });
  } catch (e) {
    publish({ ...state, switching: null });
    throw e;
  }
  window.location.assign(routeAfterSwitch(window.location.pathname, window.location.search));
}

export type EnvironmentValue = EnvState & {
  loading: boolean;
  current: Env | null;
  refresh: () => Promise<void>;
  switchTo: (slug: string) => Promise<void>;
};

/** Environments of this workspace and the one the browser is using. Every caller shares one store, so the top bar and settings pages agree. */
export function useEnvironment(): EnvironmentValue {
  const s = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  useEffect(() => {
    if (!loadedOnce && !inflight) void refreshEnvironments();
    else schedulePoll();
  }, []);
  return useMemo(() => ({
    ...s,
    loading: s.phase === "loading",
    current: s.items.find((e) => e.slug === s.currentSlug) ?? null,
    refresh: refreshEnvironments,
    switchTo: switchEnvironment,
  }), [s]);
}

/**
 * API base URL for snippets that run outside the browser (curl, Python). Scripts send no environment cookie, so outside the
 * default environment the URL carries the `/__env/<slug>` prefix the proxy routes on. The shared store is filled by the top bar.
 */
export function scriptApi(): string {
  const env = state.items.find((e) => e.slug === state.currentSlug);
  return env && !env.is_default ? `${API}/__env/${env.slug}` : API;
}
