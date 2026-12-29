// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ConfirmDialog } from "@/components/admin/ui";
import { toast } from "@/components/shell";
import { stopMetastore, type Metastore } from "./MetastoreApi";

/** Stopping a metastore that workspaces use makes their Unity Catalog engine fail until it is started again, so it asks first. */
export function MetastoreStopDialog({ metastore: m, onClose, onStopped }: { metastore: Metastore; onClose: () => void; onStopped: () => void }) {
  return (
    <ConfirmDialog title={`Stop ${m.name}`} confirmLabel="Stop metastore" danger onClose={onClose}
      body={<>{m.workspaces.map((w) => w.name).join(", ")} {m.workspaces.length === 1 ? "uses" : "use"} this metastore. Their Unity Catalog engine cannot read or write tables until it is started again, from here or from the Unity Catalog page of one of those workspaces.</>}
      onConfirm={async () => {
        await stopMetastore(m.id);
        toast.success(`Metastore ${m.name} stopped`);
        onStopped();
      }} />
  );
}
