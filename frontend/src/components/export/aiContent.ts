// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { API, responseError } from "@/app/lib";
import { toast } from "@/components/shell";
import { saveBlob } from "./client";

const FILE_NAME = /filename="([^"]+)"/;

/**
 * Download one piece of AI content (a conversation, a run, an evaluation) from its export endpoint.
 * The AI governance policy in force can forbid downloads: the server then answers 403 with the policy named, and that message is shown.
 */
export async function downloadAiContent(path: string, fallbackName: string): Promise<void> {
  try {
    const res = await fetch(`${API}${path}`);
    if (!res.ok) throw await responseError(res);
    const name = FILE_NAME.exec(res.headers.get("content-disposition") ?? "")?.[1] ?? fallbackName;
    saveBlob(name, await res.blob());
    toast.success(`Downloaded ${name}`);
  } catch (e) {
    toast.error(e);
  }
}
