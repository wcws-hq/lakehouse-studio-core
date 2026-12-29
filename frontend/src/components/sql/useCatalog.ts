// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, apiAll } from "@/app/lib";
import type { CatalogColumn, CatalogContext } from "./completion";

export type SchemaRow = { catalog: string; schema: string };
type TableRow = { name: string; type: string };
type EngineEntry = string | { name: string };

const FALLBACK_ENGINES = ["duckdb"];

/** Engines offered in the picker. GET /api/engines is owned by another slice; if it fails only duckdb is offered. */
export function useEngines(): string[] {
  const [engines, setEngines] = useState<string[]>(FALLBACK_ENGINES);
  useEffect(() => {
    api<EngineEntry[] | { engines: EngineEntry[] }>("/api/engines")
      .then((r) => {
        const names = (Array.isArray(r) ? r : r.engines).map((e) => (typeof e === "string" ? e : e.name));
        if (names.length > 0) setEngines(names);
      })
      .catch(() => setEngines(FALLBACK_ENGINES));
  }, []);
  return engines;
}

export type Catalog = {
  schemas: string[];
  /** Every catalog and schema pair the engine reports. */
  schemaRows: SchemaRow[];
  tables: Record<string, TableRow[]>;
  error: string | null;
  loading: boolean;
  defaultSchema: string;
  columns: (schema: string, table: string) => Promise<CatalogColumn[]>;
  refresh: () => void;
  context: CatalogContext;
};

export function useCatalog(engine: string, selectedSchema: string): Catalog {
  const [schemas, setSchemas] = useState<string[]>([]);
  const [schemaRows, setSchemaRows] = useState<SchemaRow[]>([]);
  const [tables, setTables] = useState<Record<string, TableRow[]>>({});
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [generation, setGeneration] = useState(0);
  const columnCache = useRef<Record<string, Promise<CatalogColumn[]>>>({});

  useEffect(() => {
    let cancelled = false;
    columnCache.current = {};
    const q = `engine=${encodeURIComponent(engine)}`;
    (async () => {
      try {
        const rows = await apiAll<SchemaRow>(`/api/catalog/schemas?${q}`);
        const names = [...new Set(rows.map((r) => r.schema))].sort();
        const entries = await Promise.all(names.map(async (s) => [s, await apiAll<TableRow>(`/api/catalog/tables?schema=${encodeURIComponent(s)}&${q}`)] as const));
        if (cancelled) return;
        setSchemas(names);
        setSchemaRows(rows);
        setTables(Object.fromEntries(entries));
        setError(null);
      } catch (e) {
        if (cancelled) return;
        setSchemas([]);
        setSchemaRows([]);
        setTables({});
        setError((e as Error).message);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [engine, generation]);

  const columns = useCallback((schema: string, table: string) => {
    const key = `${engine}|${schema}|${table}`;
    columnCache.current[key] ??= api<CatalogColumn[]>(
      `/api/catalog/columns?schema=${encodeURIComponent(schema)}&table=${encodeURIComponent(table)}&engine=${encodeURIComponent(engine)}`,
    ).catch(() => { delete columnCache.current[key]; return []; });
    return columnCache.current[key];
  }, [engine]);

  const defaultSchema = selectedSchema || (schemas.includes("main") ? "main" : (schemas[0] ?? ""));
  const refresh = useCallback(() => { setLoading(true); setGeneration((g) => g + 1); }, []);

  const context = useMemo<CatalogContext>(() => ({
    defaultSchema: () => defaultSchema,
    schemas: () => schemas,
    tables: (s) => (tables[s] ?? []).map((t) => t.name),
    columns,
  }), [defaultSchema, schemas, tables, columns]);

  return { schemas, schemaRows, tables, error, loading, defaultSchema, columns, refresh, context };
}
