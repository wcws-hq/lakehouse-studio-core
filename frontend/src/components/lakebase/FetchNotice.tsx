// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Notice from "@/components/compute/Notice";
import { Button } from "@/components/shell";

/**
 * What a Managed PostgreSQL tab shows when one of its fetches fails, always with a Retry button. Nothing on screen yet (`stale` false): the failure alone, in place of the
 * content. Data already on screen (`stale` true, a poll failed): a warning that says the figures may be out of date, and the data stays where it is.
 */
export default function FetchNotice({ error, stale, what, onRetry, className }: { error: string | null; stale: boolean; what: string; onRetry: () => void; className?: string }) {
  if (!error) return null;
  return (
    <Notice tone={stale ? "warn" : "err"} className={className}>
      {stale ? `Could not refresh ${what}, so what is shown may be out of date: ` : `Could not load ${what}: `}{error}{" "}
      <Button size="sm" variant="link" onClick={onRetry}>Retry</Button>
    </Notice>
  );
}
