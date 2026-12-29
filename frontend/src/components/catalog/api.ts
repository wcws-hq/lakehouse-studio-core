// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useSyncExternalStore } from "react";
import { API, api, responseError, type ApiInit } from "@/app/lib";

const ENGINE_KEY = "lh.catalog.engine";
let engine: string | null = null;

export function getEngine(): string | null {
  if (engine === null && typeof window !== "undefined") engine = window.localStorage.getItem(ENGINE_KEY) ?? "";
  return engine || null;
}

const listeners = new Set<() => void>();

export function setEngine(name: string | null) {
  engine = name ?? "";
  window.localStorage.setItem(ENGINE_KEY, engine);
  listeners.forEach((l) => l());
}

const noop = () => () => {};

/** The selected engine name (null = server default). Server render and hydration see null. */
export function useEngine(): string | null {
  return useSyncExternalStore((cb) => { listeners.add(cb); return () => { listeners.delete(cb); }; }, getEngine, () => null);
}

/** False during server render and hydration, true afterwards; gates anything that reads browser storage. */
export function useHydrated(): boolean {
  return useSyncExternalStore(noop, () => true, () => false);
}

/** Catalog API call; the selected engine is attached to every request. */
export function cat<T>(path: string, init?: ApiInit): Promise<T> {
  const e = getEngine();
  const url = e ? `${path}${path.includes("?") ? "&" : "?"}engine=${encodeURIComponent(e)}` : path;
  return api<T>(`/api/catalog${url}`, init);
}

export function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  return cat<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) });
}

export const enc = encodeURIComponent;

/** The `system` catalog of the DuckDB engine holds the read-only system tables (system.access.audit): nothing in the explorer offers to change it or to grant on it. */
export const isSystemCatalog = (catalog: string, engine: string | undefined) => catalog === "system" && engine === "duckdb";

export type TableRef = { catalog: string; schema: string; name: string };
type Kind = "TABLE" | "VIEW" | "SCHEMA" | "CATALOG" | "VOLUME" | "FUNCTION";
export type Tag = { key: string; value: string };

type Meta = { owner: string; tags: Tag[] };
type TreeTable = { name: string; type: "TABLE" | "VIEW"; format?: string } & Meta;
type TreeSchema = { name: string; tables: TreeTable[]; volumes: ({ name: string } & Meta)[]; functions: ({ name: string } & Meta)[] } & Meta;
export type Tree = { engine: string; can_create_catalog?: boolean; catalogs: ({ name: string; schemas: TreeSchema[] } & Meta)[]; tag_keys: string[] };

export type Item = { fqn: string; kind: Kind; catalog: string; schema: string | null; name: string; reason?: string; ts: string | null };
export type Column = { name: string; type: string; nullable: boolean; position: number; comment: string | null; comment_saved: boolean; tags: Tag[] };
type DbtInfo = { unique_id: string; resource_type: string; materialized: string | null; description: string; path: string | null };

export type Overview = TableRef & {
  fqn: string; kind: "TABLE" | "VIEW"; columns: Column[]; comment: string | null; owner: string; tags: Tag[]; favorite: boolean;
  table_type: string; data_source: string; delta?: boolean; dbt: DbtInfo | null; dbt_error: string | null;
  created: string | null; modified: string | null; size_bytes: number | null;
  usage: { views: number; last_viewed: string | null; favorites: number }; downstream_count: number;
  quality: { available: boolean; passing: number; failing: number; not_run: number; ge_suites: number; ge_passing: number; ge_failing: number };
};

type Common = { fqn: string; name: string; engine?: string; comment: string | null; tags: Tag[]; owner: string; favorite: boolean; created: string | null; modified: string | null; id: string };
export type ChildRow = { name: string; fqn: string; owner: string; comment: string | null; created: string | null; opens: number };
export type CatalogInfo = Common & {
  storage: string | null;
  schemas: { name: string; fqn: string; tables: number; views: number; volumes: number; functions: number; owner: string; comment: string | null; created: string | null }[];
};
export type SchemaInfo = Common & {
  catalog: string;
  tables: (ChildRow & { kind: "TABLE" | "VIEW"; modified: string | null })[]; volumes: ChildRow[]; functions: ChildRow[];
};

export type VolumeInfo = Omit<Common, "engine" | "created" | "modified"> & {
  catalog: string; schema: string; created: string | null; modified: string | null; volume_type: string; storage: string; file_count: number; size_bytes: number;
};
export type VolumeEntry = { name: string; is_dir: boolean; size: number | null; modified: string };

export type FunctionInfo = Common & {
  catalog: string; schema: string; type: string;
  signatures: { parameters: { name: string; type: string | null }[]; return_type: string | null; definition: string | null }[];
};

/** multipart POST to an API path (the shared `api` helper forces a JSON content type). Failures throw the server's message. */
export async function postForm<T>(path: string, form: FormData): Promise<T> {
  const res = await fetch(`${API}${path}`, { method: "POST", body: form });
  if (!res.ok) throw await responseError(res);
  return res.json();
}

/** Multipart upload to the catalog API, for the selected engine. */
export function upload<T>(path: string, form: FormData): Promise<T> {
  const e = getEngine();
  return postForm<T>(`/api/catalog${e ? `${path}${path.includes("?") ? "&" : "?"}engine=${encodeURIComponent(e)}` : path}`, form);
}

/** Browser URL that downloads a volume file (plain link, so the browser streams it). */
export function volumeDownloadUrl(fqn: string, path: string): string {
  const [c, s, v] = fqn.split(".");
  const e = getEngine();
  return `${API}/api/catalog/volumes/${enc(c)}/${enc(s)}/${enc(v)}/download?path=${enc(path)}${e ? `&engine=${enc(e)}` : ""}`;
}



/** URL of a catalog object. The object is a query parameter (catalog/schema/table) so /catalog stays one static route. */
export function pathFor(fqn: string): string {
  return `/catalog?obj=${enc(fqn.split(".").join("/"))}`;
}


/** "3 minutes ago", "2 months ago". Falls back to the date for anything older than a year. */
export function ago(iso: string | null | undefined): string {
  if (!iso) return "";
  const t = new Date(iso).getTime();
  if (Number.isNaN(t)) return iso;
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  const unit = (n: number, w: string) => `${n} ${w}${n === 1 ? "" : "s"} ago`;
  if (s < 60) return "just now";
  if (s < 3600) return unit(Math.floor(s / 60), "minute");
  if (s < 86400) return unit(Math.floor(s / 3600), "hour");
  if (s < 86400 * 30) return unit(Math.floor(s / 86400), "day");
  if (s < 86400 * 365) return unit(Math.floor(s / (86400 * 30)), "month");
  return unit(Math.floor(s / (86400 * 365)), "year");
}

/** "Oct 14, 2026, 08:08 PM", the timestamp format of the reference detail pages. */
export function fmtStamp(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-US", { month: "short", day: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }).replace(" at ", ", ");
}

export function fmtBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return "";
  if (n < 1024) return `${n} B`;
  const u = ["KiB", "MiB", "GiB", "TiB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v >= 10 ? v.toFixed(0) : v.toFixed(1)} ${u[i]}`;
}
