// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { QueryTab, Tab } from "@/components/editor/layoutModel";
import { paramsFor } from "./format";
import { engineKey } from "./useCompute";
import type { SavedQuery, Viz } from "./types";

export const snapshot = (t: QueryTab) => JSON.stringify([t.statement, t.compute, t.schema, paramsFor(t.statement, t.params)]);

/** Unsaved edits: only query tabs can have them, alert tabs keep their own form state. */
export const isDirty = (t: Tab) => t.kind === "query" && t.saved !== snapshot(t);

export function tabFromQuery(q: SavedQuery, vizs: Viz[], compute: string | null): QueryTab {
  const t: QueryTab = {
    kind: "query", id: crypto.randomUUID(), name: q.name, statement: q.statement, queryId: q.id,
    compute: compute ?? (q.engine ? engineKey(q.engine) : null), catalog: "", schema: q.schema_name ?? "",
    params: q.parameters, saved: "", vizs, view: "table",
  };
  t.saved = snapshot(t);
  return t;
}
