// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useContext, useMemo, type ReactNode } from "react";
import { useFetch } from "../api";
import { useProjectCtx } from "../ProjectShell";
import type { DocMeta, ExpressionCatalog, Page, QueueRecord } from "../types";
import type { ExprSource } from "./expressionLanguage";
import { usePolicyHints } from "./hooks";
import type { FieldHint } from "./model";

type Loaded<T> = { data: T | null; error: string | null };

/** Everything the rule and action editors look up: the expression catalog, the project's queues, the workspace's jobs and models, the names of schema fields and labels. */
type PolicyEnv = {
  readOnly: boolean;
  catalog: Loaded<ExpressionCatalog> & { reload: () => void };
  queues: Loaded<QueueRecord[]>;
  jobs: Loaded<{ id: number; name: string }[]>;
  models: Loaded<{ chat: string[]; chatError: string | null; allowExternal: boolean }>;
  fields: FieldHint[];
  labels: string[];
  source: ExprSource;
};

const PolicyEnvContext = createContext<PolicyEnv | null>(null);

export function usePolicyEnv(): PolicyEnv {
  const env = useContext(PolicyEnvContext);
  if (!env) throw new Error("usePolicyEnv needs PolicyEnvProvider above it");
  return env;
}

export function PolicyEnvProvider({ readOnly, children }: { readOnly: boolean; children: ReactNode }) {
  const { project } = useProjectCtx();
  const catalog = useFetch<ExpressionCatalog>("/api/docintel/expressions/catalog");
  const queues = useFetch<Page<QueueRecord>>(`/api/docintel/queues?project_id=${encodeURIComponent(project.id)}`);
  const jobs = useFetch<{ id: number; name: string }[]>("/api/jobs");
  const meta = useFetch<DocMeta>("/api/docintel/meta");
  const { fields, labels } = usePolicyHints();

  const value = useMemo<PolicyEnv>(() => ({
    readOnly,
    catalog: { data: catalog.data, error: catalog.error, reload: catalog.reload },
    queues: { data: queues.data?.items ?? null, error: queues.error },
    jobs: { data: jobs.data, error: jobs.error },
    models: { data: meta.data ? { chat: meta.data.models.chat, chatError: meta.data.models.chat_error, allowExternal: meta.data.models.allow_external } : null, error: meta.error },
    fields, labels,
    source: { catalog: catalog.data, fields, labels },
  }), [readOnly, catalog.data, catalog.error, catalog.reload, queues.data, queues.error, jobs.data, jobs.error, meta.data, meta.error, fields, labels]);

  return <PolicyEnvContext.Provider value={value}>{children}</PolicyEnvContext.Provider>;
}
