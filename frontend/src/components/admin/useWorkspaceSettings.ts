// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useState } from "react";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import type { WorkspaceSettings } from "./types";
import { useFetch } from "./ui";

export interface WorkspaceSettingsState {
  values: WorkspaceSettings["values"] | null;
  definitions: WorkspaceSettings["definitions"];
  error: string | null;
  save: (key: string, value: string | number | boolean, message: string) => Promise<void>;
  reload: () => void;
}

/** Workspace settings with a per-key save that applies immediately, as the toggles and selects do. A failed save is reported by `api()` and rethrown. */
export function useWorkspaceSettings(): WorkspaceSettingsState {
  const { data, error, reload } = useFetch<WorkspaceSettings>("/api/settings/workspace");
  const [saved, setSaved] = useState<WorkspaceSettings["values"] | null>(null);
  const values = saved ?? data?.values ?? null;

  const save = useCallback(async (key: string, value: string | number | boolean, message: string) => {
    const res = await api<WorkspaceSettings>("/api/settings/workspace", { method: "PUT", body: JSON.stringify({ values: { [key]: value } }) });
    setSaved(res.values);
    toast.success(message);
  }, []);

  return { values, definitions: data?.definitions ?? [], error, save, reload };
}
