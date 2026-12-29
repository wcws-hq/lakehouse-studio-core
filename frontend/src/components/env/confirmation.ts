// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { API } from "@/app/lib";

const CONFIRM_HEADER = "X-Lakehouse-Confirm";

type ConfirmRequest = {
  id: number;
  environment: string;
  action: string;
  /** Resolves the waiting request with the typed name, or null to cancel. Only the first call counts. */
  settle: (typed: string | null) => void;
};

const EMPTY: ConfirmRequest[] = [];
let queue: ConfirmRequest[] = EMPTY;
let nextId = 1;
const listeners = new Set<() => void>();

function publish(next: ConfirmRequest[]) {
  queue = next;
  listeners.forEach((l) => l());
}

export function subscribeConfirmations(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
export const pendingConfirmations = () => queue;
export const pendingConfirmationsServer = () => EMPTY;

function requestConfirmation(environment: string, action: string): Promise<string | null> {
  return new Promise((resolve) => {
    const id = nextId++;
    let done = false;
    const settle = (typed: string | null) => {
      if (done) return;
      done = true;
      publish(queue.filter((r) => r.id !== id));
      resolve(typed);
    };
    publish([...queue, { id, environment, action, settle }]);
  });
}

type ProtectionBody = { code?: string; detail?: unknown; environment?: string; action?: string };

async function readBody(res: Response): Promise<ProtectionBody | null> {
  try {
    const body: unknown = await res.clone().json();
    return typeof body === "object" && body !== null ? (body as ProtectionBody) : null;
  } catch {
    return null;
  }
}

/**
 * Environments can require a typed confirmation before a change (HTTP 428, code confirmation_required). Rather than touching every
 * call site, fetch is wrapped once: the user is asked to type the environment name, then the same request is sent again with the
 * confirmation header and its response replaces the 428. Cancelling returns the original 428. Refusals (403) from read-only or
 * frozen environments reach the user as the error toast of the failed call.
 */
function install() {
  const w = window as typeof window & { __lakehouseEnvPatched?: boolean };
  if (w.__lakehouseEnvPatched) return;
  w.__lakehouseEnvPatched = true;

  const previous = w.fetch.bind(w);
  w.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (!url.startsWith(API)) return previous(input, init);
    const replay = input instanceof Request ? input.clone() : null;
    const res = await previous(input, init);

    if (res.status !== 428) return res;

    const body = await readBody(res);
    if (body?.code !== "confirmation_required") return res;
    const typed = await requestConfirmation(body.environment ?? "this environment", body.action ?? "This change");
    if (typed === null) return res;
    const headers = new Headers(replay ? replay.headers : init?.headers);
    headers.set(CONFIRM_HEADER, typed);
    return previous(replay ?? input, { credentials: "include", ...init, headers });
  };
}

if (typeof window !== "undefined") install();
