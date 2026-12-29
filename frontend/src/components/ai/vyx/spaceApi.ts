// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { useState } from "react";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import type { VyxSpace } from "./types";

/** Change fields of a space; resolves with the saved space. Rejects with the server's message (for example an example query that no longer validates). */
export function patchSpace(id: string, body: Record<string, unknown>): Promise<VyxSpace> {
  return api<VyxSpace>(`/api/vyx/spaces/${id}`, { method: "PATCH", body: JSON.stringify(body) });
}

export const canEditSpace = (s: VyxSpace) => s.access === "CAN_EDIT" || s.access === "CAN_MANAGE";

/** Save state for an edit-in-place form: `save` toasts `saved` and resolves true once the server accepted the change and the space was handed to `onSpace`; a failure is toasted and resolves false. */
export function useSave(onSpace: (s: VyxSpace) => void) {
  const [busy, setBusy] = useState(false);
  async function save(space: VyxSpace, body: Record<string, unknown>, saved: string): Promise<boolean> {
    setBusy(true);
    try { onSpace(await patchSpace(space.id, body)); toast.success(saved); return true; } catch (e) { toast.error(e); return false; } finally { setBusy(false); }
  }
  return { busy, save };
}
