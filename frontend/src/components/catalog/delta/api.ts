// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api, type ApiInit } from "@/app/lib";
import { enc, getEngine, type TableRef } from "../api";

export type DeltaVersion = {
  version: number; timestamp: string | null; operation: string; user: string; read_version: number | null;
  parameters: Record<string, unknown>; metrics: Record<string, unknown>; engine_info: string; blind_append: boolean | null;
};

export type DeltaDetails = {
  id: string; name: string | null; description: string | null; location: string; version: number; created: string | null;
  partition_columns: string[]; properties: Record<string, string>;
  protocol: { min_reader_version: number; min_writer_version: number; reader_features: string[]; writer_features: string[] };
  num_files: number; size_bytes: number; total_size_on_disk: number; num_records: number | null; avg_file_size: number;
  change_data_feed: boolean; change_data_feed_since: number | null; restricted: boolean; source: string; registered_at: string; can_manage: boolean;
};

export type DeltaSample = {
  version: number; latest_version: number; limit: number; columns: { name: string; type: string }[]; rows: unknown[][];
};

export type DeltaRows = { total: number; columns: string[]; rows: unknown[][] };

/** Call the Delta API for one table; the selected catalog engine is attached like the catalog calls do. */
export function delta<T>(ref: TableRef, suffix: string, init?: ApiInit): Promise<T> {
  const e = getEngine();
  const sep = suffix.includes("?") ? "&" : "?";
  const url = `/api/delta/table/${enc(ref.catalog)}/${enc(ref.schema)}/${enc(ref.name)}${suffix}${e ? `${sep}engine=${enc(e)}` : ""}`;
  return api<T>(url, init);
}

export function post<T>(ref: TableRef, suffix: string, body: unknown): Promise<T> {
  return delta<T>(ref, suffix, { method: "POST", body: JSON.stringify(body) });
}

/** SQL that reads a table AS OF a version, for the SQL editor. */
export const versionQuery = (ref: TableRef, version: number) =>
  `select * from "${ref.catalog}"."${ref.schema}"."${ref.name}" VERSION AS OF ${version} limit 100`;
