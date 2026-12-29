// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import FileEditor from "./FileEditor";

/** Remounts the editor per file, so one file's draft never leaks into the next. */
export default function FileEditorLoader({ id }: { id: string }) {
  return <FileEditor key={id} id={id} />;
}
