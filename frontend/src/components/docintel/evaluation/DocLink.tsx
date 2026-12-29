// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { api } from "../api";
import { projectHref } from "../ProjectShell";
import type { DocumentRecord } from "../types";

/** File names by document id, shared by every link on a page so a list of examples asks for each document once. `null` is a document that no longer exists. */
const names = new Map<string, Promise<string | null>>();

function fileName(documentId: string): Promise<string | null> {
  let hit = names.get(documentId);
  if (!hit) {
    hit = api<DocumentRecord>(`/api/docintel/documents/${encodeURIComponent(documentId)}`).then((d) => d.filename, () => null);
    names.set(documentId, hit);
  }
  return hit;
}

/** A link to the document viewer showing the file name of a document (its id until the name is known). `runId` opens the viewer on that run. */
export function DocLink({ projectId, documentId, runId, className }: { projectId: string; documentId: string; runId?: string | null; className?: string }) {
  const [name, setName] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    let alive = true;
    void fileName(documentId).then((n) => { if (alive) setName(n); });
    return () => { alive = false; };
  }, [documentId]);
  const href = projectHref(projectId, "documents", documentId) + (runId ? `?run=${encodeURIComponent(runId)}` : "");
  if (name === null) return <span className="truncate text-[var(--muted)]" title={`${documentId} no longer exists`}>{documentId} (deleted)</span>;
  return (
    <Link href={href} className={className ?? "block truncate text-[var(--accent-text)] hover:underline"} title={documentId} onClick={(e) => e.stopPropagation()}>
      {name ?? documentId}
    </Link>
  );
}
