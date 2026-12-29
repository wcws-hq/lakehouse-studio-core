// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import { TypedConfirmDialog } from "@/components/env/TypedConfirmDialog";
import type { Metastore } from "./MetastoreApi";

/** Deleting a metastore stops its server and removes its catalogs, tables and storage directory. Workspaces must be detached first. */
export function MetastoreDeleteDialog({ metastore, onClose, onDeleted }: { metastore: Metastore; onClose: () => void; onDeleted: () => void }) {
  return (
    <TypedConfirmDialog title={`Delete ${metastore.name}`} expected={metastore.name} label="metastore name" confirmLabel="Delete metastore" danger
      body={<>The metastore <strong>{metastore.name}</strong> is stopped and removed, together with every catalog, schema and table in it, their permissions, and its storage directory. This cannot be undone.</>}
      onConfirm={async (typed) => {
        await api(`/api/account/metastores/${encodeURIComponent(metastore.id)}?confirm=${encodeURIComponent(typed)}`, { method: "DELETE" });
        toast.success(`Metastore ${metastore.name} deleted`);
        onDeleted();
      }}
      onClose={onClose} />
  );
}
