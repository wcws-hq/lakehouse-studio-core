// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api, type ApiInit } from "@/app/lib";

/** Delta Sharing provider API of this workspace (management side; the open protocol itself is served under /api/sharing/delta). */
export function sharing<T>(path: string, init?: ApiInit): Promise<T> {
  return api<T>(`/api/sharing${path}`, init);
}

export function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  return sharing<T>(path, { method, body: body === undefined ? undefined : JSON.stringify(body) });
}

export type Share = { id: string; name: string; comment: string; created_at: string; created_by: string; updated_at: string; tables: number; recipients: number };

export type SharedTableView = {
  id: string; schema: string; name: string; shared_as: string; source: string; engine: "duckdb" | "uc"; history: boolean; added_at: string; added_by: string;
  available: boolean; version: number | null; partition_columns: string[]; change_data_feed: boolean; error: string | null;
};

/** Where the credential file of a token stands: `pending` (link not opened), `activated` (downloaded once), `expired` (link ran out unused), `cancelled` (token revoked or replaced before it was
 * downloaded) or `legacy` (a token made before activation links, handed out directly and working as before). */
export type ActivationState = {
  state: "pending" | "activated" | "expired" | "cancelled" | "legacy"; created_at: string | null; expires_at: string | null; activated_at: string | null;
};

export type TokenState = {
  status: "none" | "active" | "expired" | "revoked"; hint: string | null; created_at: string | null; expires_at: string | null;
  /** Null when the recipient has no token. */
  activation: ActivationState | null;
  /** An earlier token that still works after a rotation with a grace period (`expires_at` null: until it is revoked). */
  rotated: { expires_at: string | null } | null;
};

export type Recipient = {
  id: string; name: string; comment: string; token_days: number | null; ip_allow: string[]; created_at: string; created_by: string;
  shares: number; last_active: string | null; token: TokenState;
};

export type ShareRecipient = { id: string; name: string; granted_at: string; granted_by: string };
export type ShareDetailData = { share: Share; tables: SharedTableView[]; recipients: ShareRecipient[] };
export type RecipientDetailData = { recipient: Recipient; shares: { id: string; name: string; comment: string; granted_at: string }[] };

/** The answer of create, rotate and re-issue: the activation link is shown only here (the server keeps a hash of its secret). There is no token: it stays sealed until the link is opened. */
export type Issued = { recipient: Recipient; activation_url: string; activation_expires_at: string; endpoint: string; expires_at: string | null };
export type Info = { protocol: string; endpoint: string; file_url_seconds: number; activation_days: number; activation_max_days: number };
export type Candidate = { engine: "duckdb" | "uc"; catalog: string; schema: string; name: string };

export type TestResult = {
  ok: boolean; endpoint: string; stage: "list" | "read" | "done"; error?: string; tables: { share: string; schema: string; name: string }[];
  table: { share: string; schema: string; name: string } | null; rows: number | null; columns: { name: string; type: string }[]; limit: number;
  list_ms?: number; read_ms?: number;
};

export type ActivityRow = {
  id: number; ts: string; recipient_id: string | null; recipient: string; share: string | null; schema_name: string | null; table_name: string | null;
  operation: string; status: number; rows: number; files: number; bytes: number; ip: string | null; note: string;
};

export const OPERATIONS: { value: string; label: string }[] = [
  { value: "list_shares", label: "List shares" }, { value: "get_share", label: "Get share" }, { value: "list_schemas", label: "List schemas" },
  { value: "list_tables", label: "List tables" }, { value: "list_all_tables", label: "List all tables" }, { value: "table_version", label: "Table version" },
  { value: "table_metadata", label: "Table metadata" }, { value: "query_table", label: "Read table" }, { value: "table_changes", label: "Change data feed" },
  { value: "download_file", label: "Download file" },
];

export const sharingHref = (tab?: "recipients" | "activity", params?: Record<string, string>) => {
  const q = new URLSearchParams({ ...(tab ? { tab } : {}), ...params }).toString();
  return `/catalog/sharing${q ? `?${q}` : ""}`;
};
