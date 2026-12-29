// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import { Skeleton, SkeletonText } from "@/components/shell";

/** The shape of the editor (rails, tab strip, toolbar, text) while its bundle loads. */
function EditorSkeleton() {
  return (
    <div role="status" aria-label="Loading editor" className="flex h-full">
      <div className="w-11 shrink-0 border-r border-[var(--divider)] bg-[var(--shell)]" />
      <div className="flex min-w-0 flex-1 flex-col">
        <div className="flex h-10 shrink-0 items-center border-b border-[var(--divider)] bg-[var(--shell)] px-3"><Skeleton className="h-5 w-44" /></div>
        <div className="flex h-12 shrink-0 items-center gap-2 border-b border-[var(--divider)] px-3">
          <Skeleton className="h-8 w-32" /><Skeleton className="h-8 w-24" /><Skeleton className="ml-auto h-8 w-24" /><Skeleton className="h-8 w-8" />
        </div>
        <SkeletonText lines={6} className="p-4" />
      </div>
      <div className="w-11 shrink-0 border-l border-[var(--divider)] bg-[var(--shell)]" />
    </div>
  );
}

// The editor reads localStorage and the URL on first render and bundles Monaco, so it only runs in the browser.
const SqlEditor = dynamic(() => import("./SqlEditor"), { ssr: false, loading: () => <EditorSkeleton /> });

export default function SqlEditorLoader() {
  return <SqlEditor />;
}
