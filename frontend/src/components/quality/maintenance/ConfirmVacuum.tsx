// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Button, Dialog } from "@/components/shell";

/** Explicit confirmation before a VACUUM that deletes files (it is only reachable once a qualifying dry run exists). */
export default function ConfirmVacuum({ fqn, retentionHours, onConfirm, onClose }: { fqn: string; retentionHours: number; onConfirm: () => void; onClose: () => void }) {
  return (
    <Dialog title="Run VACUUM now?" width={500} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancel</Button><Button variant="danger" onClick={() => { onClose(); onConfirm(); }}>Delete files</Button></>}>
      <p>
        <span className="mono">{fqn}</span> loses every data file that no version inside the {retentionHours}-hour retention window needs. The files are deleted
        permanently, and versions older than the window that need them can no longer be read.
      </p>
    </Dialog>
  );
}
