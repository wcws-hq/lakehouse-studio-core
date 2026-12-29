// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useMemo, useState } from "react";
import { send, useFetch } from "../api";
import { useProjectCtx } from "../ProjectShell";
import type { ConfigRecord, ConfigVersion, ExpressionCheck, ExtractionSchema, Taxonomy } from "../types";
import { flattenFields, flattenLabels, type FieldHint } from "./model";

export type ExprStatus =
  | { state: "empty" }
  | { state: "checking" }
  | { state: "ok"; variables: string[]; functions: string[] }
  | { state: "error"; message: string; hint: string | null; line: number | null; column: number | null };

/** Checks of earlier texts, so a card that remounts (reorder, tab switch) shows its status at once instead of asking again. */
const checked = new Map<string, ExpressionCheck>();
const CACHE_LIMIT = 300;

/**
 * Validates one expression on the server (`POST /expressions/check`) a moment after the last keystroke. The status is for the current text only:
 * while a newer text is being checked it reads "checking", so a squiggle never points at text that is gone.
 */
export function useExpressionCheck(expression: string): ExprStatus {
  const blank = expression.trim() === "";
  const [settled, setSettled] = useState<{ expression: string; failure: string } | null>(null);
  const [, setVersion] = useState(0);
  const cached = checked.get(expression);

  useEffect(() => {
    if (blank || checked.has(expression)) return;
    let alive = true;
    const timer = setTimeout(() => {
      send<ExpressionCheck>("POST", "/api/docintel/expressions/check", { expression }, true)
        .then((check) => {
          checked.set(expression, check);
          if (checked.size > CACHE_LIMIT) checked.delete(checked.keys().next().value as string);
          if (alive) setVersion((v) => v + 1);
        })
        .catch((e: Error) => { if (alive) setSettled({ expression, failure: e.message }); });
    }, 400);
    return () => { alive = false; clearTimeout(timer); };
  }, [expression, blank]);

  if (blank) return { state: "empty" };
  if (cached) {
    return cached.ok
      ? { state: "ok", variables: cached.variables, functions: cached.functions }
      : { state: "error", message: cached.error ?? "The expression is not valid", hint: cached.hint, line: cached.position?.line ?? null, column: cached.position?.column ?? null };
  }
  if (settled && settled.expression === expression) return { state: "error", message: settled.failure, hint: null, line: null, column: null };
  return { state: "checking" };
}

/** Field names and labels of the project's default schema and taxonomy: what expressions and sample facts can refer to. Empty while loading or when the project has none. */
export function usePolicyHints(): { fields: FieldHint[]; labels: string[] } {
  const { project } = useProjectCtx();
  const schemaRef = project.settings.default_schema;
  const taxonomyRef = project.settings.default_taxonomy;
  const schemaRecord = useFetch<ConfigRecord>(schemaRef && !schemaRef.version ? `/api/docintel/schemas/${encodeURIComponent(schemaRef.id)}` : null);
  const taxonomyRecord = useFetch<ConfigRecord>(taxonomyRef && !taxonomyRef.version ? `/api/docintel/taxonomies/${encodeURIComponent(taxonomyRef.id)}` : null);
  const schemaVersion = schemaRef?.version ?? schemaRecord.data?.latest?.version ?? null;
  const taxonomyVersion = taxonomyRef?.version ?? taxonomyRecord.data?.latest?.version ?? null;
  const schema = useFetch<ConfigVersion>(schemaRef && schemaVersion ? `/api/docintel/schemas/${encodeURIComponent(schemaRef.id)}/versions/${encodeURIComponent(schemaVersion)}` : null);
  const taxonomy = useFetch<ConfigVersion>(taxonomyRef && taxonomyVersion ? `/api/docintel/taxonomies/${encodeURIComponent(taxonomyRef.id)}/versions/${encodeURIComponent(taxonomyVersion)}` : null);
  const schemaBody = schema.data?.body as ExtractionSchema | null | undefined;
  const taxonomyBody = taxonomy.data?.body as Taxonomy | null | undefined;
  return useMemo(() => ({
    fields: schemaRef && schemaBody ? flattenFields(schemaBody.fields ?? []) : [],
    labels: taxonomyRef && taxonomyBody ? flattenLabels(taxonomyBody.labels ?? []) : [],
  }), [schemaRef, schemaBody, taxonomyRef, taxonomyBody]);
}

/**
 * Stable React keys for the items of a list that is edited in place, parallel to the list: a card keeps its editor state while it moves,
 * is renamed or has siblings added. A list that changed length from outside (discard, the JSON tab) gets fresh keys for the difference.
 */
export function useKeys(count: number): [string[], (next: string[]) => void] {
  const [keys, setKeys] = useState<string[]>([]);
  const effective = useMemo(() => (keys.length === count ? keys : Array.from({ length: count }, (_, i) => keys[i] ?? `pad-${i}`)), [keys, count]);
  return [effective, setKeys];
}
