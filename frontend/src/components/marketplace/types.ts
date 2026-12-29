// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type Provider = {
  id: string;
  name: string;
  endpoint: string;
  auth_type: string;
  expiration_time: string | null;
  created_at: string;
};

export type SharedTable = { share: string; schema: string; name: string };

export type ColumnInfo = { name: string; type: string; nullable?: boolean; partition?: boolean };

export type Preview = { columns: string[]; rows: unknown[][] };

export type TableDetail = {
  share: string;
  schema: string;
  table: string;
  description: string | null;
  columns: ColumnInfo[];
  preview: Preview;
};

export type Publisher = { id: string; name: string; about: string; website: string };

export type OpenDataset = {
  id: string;
  name: string;
  publisher: string;
  categories: string[];
  description: string;
  source: string;
  format: "parquet" | "csv" | "json";
  size: string;
  rows: number;
  license: string | null;
  default_limit: number | null;
  default_table: string;
  url: string;
  page: string;
};


export type Installed = {
  id: string;
  kind: "delta_share" | "open_dataset";
  provider_id: string | null;
  provider_name: string | null;
  source: string;
  share: string | null;
  schema_name: string | null;
  table_name: string | null;
  local_schema: string;
  local_table: string;
  row_limit: number | null;
  rows: number;
  installed_at: string;
  refreshed_at: string;
  catalog: string;
  table_exists: boolean;
  provider_available: boolean;
};

export type InstallBody = {
  target_schema: string;
  target_table: string;
  mode: "create" | "replace";
  row_limit: number | null;
};

export function catalogHref(catalog: string, schema: string, table: string): string {
  return `/catalog?obj=${[catalog, schema, table].map(encodeURIComponent).join("/")}`;
}

/** A valid default local table name for a shared table such as "boston-housing". */
export function localName(name: string): string {
  const cleaned = name.toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
  return /^[a-z_]/.test(cleaned) ? cleaned : `t_${cleaned}`;
}
