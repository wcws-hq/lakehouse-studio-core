// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import { ConfirmDialog } from "../ui";

/** Confirms and performs the deletion; stays open when the request fails and ignores a second click while it runs. */
export function DeleteEndpointDialog({ name, onClose, onDeleted }: { name: string; onClose: () => void; onDeleted: () => void }) {
  return (
    <ConfirmDialog title="Delete endpoint?" confirmLabel="Delete" onCancel={onClose}
      message={<>This stops and permanently deletes <b className="text-[var(--text)]">{name}</b>, its permissions and its request history. Applications that call it will start to fail.</>}
      onConfirm={async () => { await api(`/api/serving/${encodeURIComponent(name)}`, { method: "DELETE" }); toast.success("Endpoint deleted"); onDeleted(); }} />
  );
}
