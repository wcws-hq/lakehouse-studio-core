// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import NotebookSkeleton from "./notebook/NotebookSkeleton";

// The editor bundles Monaco, which needs the browser.
const NotebookEditor = dynamic(() => import("./NotebookEditor"), { ssr: false, loading: () => <NotebookSkeleton /> });

export default function NotebookEditorLoader({ id }: { id: string }) {
  return <NotebookEditor key={id} id={id} />;
}
