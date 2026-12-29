// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import FileEditorLoader from "@/components/workspace/files/FileEditorLoader";

export default async function WorkspaceFilePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <FileEditorLoader id={id} />;
}
