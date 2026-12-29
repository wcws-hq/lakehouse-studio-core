// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import NotebookEditorLoader from "@/components/workspace/NotebookEditorLoader";

export default async function NotebookPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <NotebookEditorLoader id={id} />;
}
