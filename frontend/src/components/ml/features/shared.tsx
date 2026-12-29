// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback } from "react";
import { Skeleton } from "@/components/shell";
import { CodeBlock, ErrorBox, useFetch } from "../ui";

export type Entity = { name: string; join_key: string; value_type: "INT64" | "STRING"; description: string | null; created_at: number; views: string[] };
export type FView = {
  name: string; entity: string; key_column: string; engine: string; schema_name: string; table_name: string;
  timestamp_column: string | null; feature_columns: string[]; ttl_days: number | null; online: boolean;
  description: string | null; tags: Record<string, string>; exported_at: number | null; exported_rows: number | null;
  created_at: number; features: { name: string; dtype: string }[]; intervals: { start: number; end: number }[];
  last_materialized_at: number | null; applied: boolean;
};
export type FService = { name: string; features: { view: string; features: string[] }[]; description: string | null; created_at: number };
export type ServerStatus = { running: boolean; pid: number | null; url: string; port: number; can_manage: boolean };
export type Frame = { columns: string[]; rows: unknown[][] };

export const TABS = ["views", "entities", "services", "online", "historical", "server"] as const;
export type TabId = (typeof TABS)[number];

/** Names of entities, feature views, feature services and join keys (the same rule as routers/features.py). */
export const FEATURE_NAME_RE = /^[A-Za-z][A-Za-z0-9_]{0,62}$/;
export const NAME_RULE_HINT = "Letters, digits and underscores, starting with a letter (up to 63 characters)";

/** Error banner that shows multi-line server output (Feast CLI failures) in a code block under the first line. */
export function ErrText({ message }: { message: string | null }) {
  if (!message) return null;
  const nl = message.indexOf("\n");
  if (nl < 0) return <ErrorBox>{message}</ErrorBox>;
  return (
    <div className="space-y-2">
      <ErrorBox>{message.slice(0, nl)}</ErrorBox>
      <CodeBlock maxHeight={240}>{message.slice(nl + 1)}</CodeBlock>
    </div>
  );
}

export function ttlLabel(days: number | null): string {
  if (!days) return "None";
  return `${days} day${days === 1 ? "" : "s"}`;
}

/** Entities, feature views and services, polled lightly and reloadable together. */
export function useStore() {
  const e = useFetch<{ items: Entity[] }>("/api/features/entities", 10000);
  const v = useFetch<{ items: FView[] }>("/api/features/views", 10000);
  const s = useFetch<{ items: FService[] }>("/api/features/services", 10000);
  const data = e.data && v.data && s.data ? { entities: e.data.items, views: v.data.items, services: s.data.items } : null;
  const reload = useCallback(() => { e.reload(); v.reload(); s.reload(); }, [e.reload, v.reload, s.reload]); // eslint-disable-line react-hooks/exhaustive-deps
  return { data, error: e.error ?? v.error ?? s.error, reload };
}

/** Placeholder block shown while the store loads. */
export function Loading() {
  return (
    <div role="status" aria-label="Loading" className="space-y-3 py-2">
      <Skeleton className="h-9 w-full" />
      <Skeleton className="h-9 w-full" />
      <Skeleton className="h-9 w-4/5" />
    </div>
  );
}
