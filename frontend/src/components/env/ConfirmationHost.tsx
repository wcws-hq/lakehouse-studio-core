// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSyncExternalStore } from "react";
import { pendingConfirmations, pendingConfirmationsServer, subscribeConfirmations } from "./confirmation";
import { TypedConfirmDialog } from "./TypedConfirmDialog";

/** Shows the confirmation the API asked for (HTTP 428), one at a time. Mounted once by the top bar. */
export function ConfirmationHost() {
  const queue = useSyncExternalStore(subscribeConfirmations, pendingConfirmations, pendingConfirmationsServer);
  const req = queue[0];
  if (!req) return null;
  return (
    <TypedConfirmDialog key={req.id} title={`Confirm change in ${req.environment}`} expected={req.environment} label="environment name" confirmLabel="Confirm and continue"
      body={<><strong>{req.action}</strong> in the <strong>{req.environment}</strong> environment needs your confirmation.</>}
      onConfirm={(typed) => req.settle(typed)} onClose={() => req.settle(null)} />
  );
}
