// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Dialog } from "@/components/shell/Dialog";
import { PresetPanel } from "./PresetPanel";

/** The recommended setup for the saved profile, as a dialog: preview, Apply recommended, Undo. */
export function PresetDialog({ onClose }: { onClose: () => void }) {
  return (
    <Dialog title="Recommended setup" width={780} onClose={onClose}
      description="Compare what is set now with what we recommend for your industry and data. Nothing changes until you press Apply recommended.">
      <PresetPanel />
    </Dialog>
  );
}
