// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { api } from "@/app/lib";

export type UcStatus = {
  state: "not_installed" | "installing" | "stopped" | "starting" | "running";
  detail: string; installed: boolean; version: string; running: boolean; pid: number | null; url: string; api: string;
  java_home: string | null; java_major: number | null; install_error: string | null; data_dir: string; tables_dir: string; log: string[]; notes: string[];
  port: number;
  /** The shared metastore this workspace is attached to (its server is the one described), else null for the workspace's own server. */
  metastore: { id: string; name: string } | null;
};

export type UcModel = { name: string; catalog_name: string; schema_name: string; full_name: string; comment: string | null; created_at: number | null; owner: string | null };

export const uc = <T,>(path: string, init?: RequestInit) => api<T>(`/api/uc${path}`, init);
