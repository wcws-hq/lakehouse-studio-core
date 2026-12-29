// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState, type ComponentProps } from "react";
import { Copy } from "lucide-react";
import { api } from "@/app/lib";
import { READ_ONLY_REASON, useCanChange } from "@/components/auth/session";
import { scriptApi } from "@/components/env/envStore";
import { Badge, Button, IconButton, Spinner, copyText, toast } from "@/components/shell";
import { RUN_MODELS_REASON, useCanRunModels } from "../ui";
import type { Endpoint, EndpointStatus } from "./types";

export const STATE_LABEL: Record<EndpointStatus, string> = {
  ready: "Ready", starting: "Starting", stopped: "Stopped", failed: "Failed", scaled_to_zero: "Scaled to zero",
};

const STATE_TONE: Record<EndpointStatus, ComponentProps<typeof Badge>["tone"]> = {
  ready: "ok", starting: "info", stopped: "neutral", failed: "err", scaled_to_zero: "cyan",
};

/** Endpoint state as a tinted badge; a failed endpoint carries its error in the tooltip. */
export function StateBadge({ endpoint }: { endpoint: Pick<Endpoint, "status" | "error"> }) {
  const starting = endpoint.status === "starting";
  return (
    <span className="inline-flex" title={endpoint.status === "failed" ? endpoint.error ?? "Endpoint failed to start" : undefined}>
      <Badge tone={STATE_TONE[endpoint.status]} dot={!starting} icon={starting ? <Spinner size={12} /> : undefined}>{STATE_LABEL[endpoint.status]}</Badge>
    </span>
  );
}

export const isActive = (e: Pick<Endpoint, "status">) => e.status === "ready" || e.status === "starting" || e.status === "scaled_to_zero";

/** Starts or stops the endpoint and confirms with a toast. Returns false after a failure, which has already been toasted. */
export async function toggleEndpoint(endpoint: Pick<Endpoint, "name" | "status">): Promise<boolean> {
  const active = isActive(endpoint);
  try {
    await api(`/api/serving/${encodeURIComponent(endpoint.name)}/${active ? "stop" : "start"}`, { method: "POST" });
    toast.success(active ? `Stopped ${endpoint.name}` : `Starting ${endpoint.name}`);
    return true;
  } catch (e) { toast.error(e); return false; }
}

/** Start or stop; disabled while its request is in flight. */
export function LifecycleButton({ endpoint, onDone }: { endpoint: Endpoint; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const canChange = useCanChange(); // starting and stopping are refused (403) to a read-only role
  const canRun = useCanRunModels(); // starting runs the model's code: refused (403) without code.execute; stopping is not
  const stopping = isActive(endpoint);
  const reason = !canChange ? READ_ONLY_REASON : !stopping && !canRun ? RUN_MODELS_REASON : undefined;
  async function toggle() {
    setBusy(true);
    try { if (await toggleEndpoint(endpoint)) onDone(); } finally { setBusy(false); }
  }
  return <Button onClick={toggle} loading={busy} disabled={reason !== undefined} title={reason}>{stopping ? "Stop" : "Start"}</Button>;
}

/** Icon-only button that copies `text` and confirms with a toast naming `what`. */
export function CopyIconButton({ text, label, what }: { text: string; label: string; what: string }) {
  return <IconButton label={label} icon={<Copy />} onClick={() => { void copyText(text, what); }} />;
}

export const refLabel = (e: Pick<Endpoint, "ref_type" | "ref">) => (e.ref_type === "version" ? `Version ${e.ref}` : `@${e.ref}`);

export const invocationsUrl = (e: Pick<Endpoint, "invocations_path">) => `${scriptApi()}${e.invocations_path}`;

export const endpointHref = (name: string) => `/serving/${encodeURIComponent(name)}`;
export const endpointEditHref = (name: string) => `/serving/${encodeURIComponent(name)}/edit`;
export const modelHref = (name: string) => `/models/${encodeURIComponent(name)}`;

/** Trail above serving page titles: "Serving endpoints" and, when given, the current page. */
export function servingCrumbs(current?: string): { label: string; href?: string }[] {
  return current ? [{ label: "Serving endpoints", href: "/serving" }, { label: current }] : [{ label: "Serving endpoints" }];
}
