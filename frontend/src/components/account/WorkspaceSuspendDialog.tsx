// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ConfirmDialog } from "@/components/admin/ui";
import { toast } from "@/components/shell";
import { useEnvironment } from "@/components/env/envStore";
import { TypedConfirmDialog } from "@/components/env/TypedConfirmDialog";
import { setSuspended, type Workspace } from "./WorkspaceApi";

/** Confirms suspending a workspace: its process stops and every request to it is refused until it is resumed. A protected workspace needs its name typed. */
export function WorkspaceSuspendDialog({ workspace, onClose, onDone }: { workspace: Workspace; onClose: () => void; onDone: () => void }) {
  const { refresh } = useEnvironment();
  async function suspend() {
    await setSuspended(workspace.slug, true);
    toast.success(`Workspace ${workspace.name} suspended`);
    void refresh();
    onDone();
  }
  const body = <><strong>{workspace.name}</strong> is stopped and refuses every request until an account admin resumes it. Data and settings are kept. Everyone using it loses access right away.</>;
  if (workspace.protected) {
    return <TypedConfirmDialog title={`Suspend ${workspace.name}`} expected={workspace.name} label="workspace name" confirmLabel="Suspend workspace" danger
      body={<>{body} This is a protected workspace.</>} onConfirm={suspend} onClose={onClose} />;
  }
  return <ConfirmDialog title={`Suspend ${workspace.name}`} body={body} confirmLabel="Suspend workspace" danger onConfirm={suspend} onClose={onClose} />;
}
