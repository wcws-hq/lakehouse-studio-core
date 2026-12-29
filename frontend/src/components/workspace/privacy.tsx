// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Lock } from "lucide-react";
import { ApiError } from "@/app/lib";
import { useFetch } from "@/components/admin/ui";
import { Button, EmptyState, Tooltip } from "@/components/shell";

const PLACEHOLDER_OWNERS: Record<string, true> = { workspace: true, me: true, "": true };

/** Owner as shown in lists: the placeholder owners read `Workspace`, a person keeps their name. */
export function ownerLabel(owner: string | null | undefined): string {
  const name = (owner ?? "").trim();
  return Object.hasOwn(PLACEHOLDER_OWNERS, name) ? "Workspace" : name;
}

/** True when workspace items are private (only their creator, admins and the people they are shared with can see them). False while loading and in open mode. */
export function useWorkspacePrivate(): boolean {
  return useFetch<{ mode: "private" | "open" }>("/api/workspace/visibility").data?.mode === "private";
}

/** Small lock for an item nobody else was given access to. */
export function PrivateMark() {
  return (
    <Tooltip label="Private">
      <span role="img" aria-label="Private" className="flex size-5 shrink-0 items-center justify-center text-[var(--muted)]"><Lock size={13} /></span>
    </Tooltip>
  );
}

/** HTTP status of a failed load, or null when the failure was something else. */
export const failureStatus = (e: unknown): number | null => (e instanceof ApiError ? e.status : null);

/** Full-page answer for an item that cannot be opened: 403 means no access, 404 means gone. Anything else shows the server's message. */
export function ItemUnavailable({ status, what, message }: { status: number | null; what: string; message?: string }) {
  const back = <Button href="/workspace" variant="primary">Back to Workspace</Button>;
  if (status === 403) {
    return <EmptyState art="folder" title="You do not have access to this item" description={`Ask its owner to share this ${what} with you.`} action={back} />;
  }
  if (status === 404 && message?.includes("in the Trash")) {
    return <EmptyState art="folder" title={`This ${what} is in the Trash`} description="Restore it from the workspace Trash to open it again." action={<Button href="/workspace?view=trash" variant="primary">Open the Trash</Button>} />;
  }
  if (status === 404) {
    return <EmptyState art="search" title="This item does not exist or was deleted" description={`The ${what} may have been removed or the link may be wrong.`} action={back} />;
  }
  return <EmptyState art="search" title={`This ${what} could not be opened`} description={message} action={back} />;
}
