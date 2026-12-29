// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import ConfirmDialog from "../ConfirmDialog";
import type { Pool } from "./types";

export default function DeletePoolDialog({ pool, onDeleted, onClose }: { pool: Pool; onDeleted: () => void; onClose: () => void }) {
  return (
    <ConfirmDialog title="Delete serverless pool" confirmLabel="Delete pool" danger onClose={onClose}
      onConfirm={async () => { await api(`/api/serverless/pools/${pool.id}`, { method: "DELETE" }); toast.success("Pool deleted", { description: pool.name }); onDeleted(); }}>
      Delete <b>{pool.name}</b>? Its clusters are deleted first, so their disks are removed. The pool is refused while runs are active or a SQL warehouse uses it ({pool.engine}).
    </ConfirmDialog>
  );
}
