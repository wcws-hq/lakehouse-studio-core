// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { toast } from "@/components/shell";
import { TypedConfirmDialog } from "@/components/env/TypedConfirmDialog";
import type { Env } from "@/components/env/types";

/** Deleting an environment stops it and removes its definition; its data is removed only when asked. */
export function DeleteEnvDialog({ env, onClose, onDeleted }: { env: Env; onClose: () => void; onDeleted: () => void }) {
  const [deleteData, setDeleteData] = useState(false);
  return (
    <TypedConfirmDialog title={`Delete ${env.name}`} expected={env.name} label="environment name" confirmLabel="Delete environment" danger
      body={<>The environment <strong>{env.name}</strong> is stopped and removed from this workspace. Users, groups and roles are shared and stay.</>}
      extra={<Check checked={deleteData} onChange={setDeleteData}>Also delete the environment&apos;s data (warehouse, notebooks, queries and settings). This cannot be undone.</Check>}
      onConfirm={async (typed) => {
        await api(`/api/environments/${env.slug}?confirm=${encodeURIComponent(typed)}&delete_data=${deleteData}`, { method: "DELETE" });
        toast.success(`Environment ${env.name} deleted`);
        onDeleted();
      }}
      onClose={onClose} />
  );
}
