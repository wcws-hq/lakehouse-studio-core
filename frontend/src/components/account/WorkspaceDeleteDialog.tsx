// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Check } from "@/components/admin/ui";
import { toast } from "@/components/shell";
import { useEnvironment } from "@/components/env/envStore";
import { TypedConfirmDialog } from "@/components/env/TypedConfirmDialog";
import type { Workspace } from "./WorkspaceApi";

/** Deleting a workspace stops it and removes it, its assignments and its settings; its data is removed only when asked. */
export function WorkspaceDeleteDialog({ workspace, onClose, onDeleted }: { workspace: Workspace; onClose: () => void; onDeleted: () => void }) {
  const { refresh } = useEnvironment();
  const [deleteData, setDeleteData] = useState(false);
  return (
    <TypedConfirmDialog title={`Delete ${workspace.name}`} expected={workspace.name} label="workspace name" confirmLabel="Delete workspace" danger
      body={<>The workspace <strong>{workspace.name}</strong> is stopped and removed from the account, together with its member assignments. Users, groups and roles are shared and stay.</>}
      extra={<Check checked={deleteData} onChange={setDeleteData}>Also delete the workspace&apos;s data (warehouse, notebooks, queries and settings). This cannot be undone.</Check>}
      onConfirm={async (typed) => {
        await api(`/api/account/workspaces/${encodeURIComponent(workspace.slug)}?confirm=${encodeURIComponent(typed)}&delete_data=${deleteData}`, { method: "DELETE" });
        toast.success(`Workspace ${workspace.name} deleted`);
        void refresh();
        onDeleted();
      }}
      onClose={onClose} />
  );
}
