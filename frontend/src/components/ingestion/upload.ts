// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { API } from "@/app/lib";
import { UNAUTHORIZED_EVENT } from "@/components/auth/session";

export type Progress = { sent: number; total: number; phase: "sending" | "reading" };

/** POST files as multipart form data with upload progress. fetch cannot report how many bytes went out, XMLHttpRequest can. `fields` are extra form fields sent with the files. */
export function postFiles<T>(path: string, files: File[], onProgress: (p: Progress) => void, fields: Record<string, string> = {}): Promise<T> {
  const { promise, resolve, reject } = Promise.withResolvers<T>();
  const total = files.reduce((n, f) => n + f.size, 0);
  const body = new FormData();
  for (const [k, v] of Object.entries(fields)) body.append(k, v);
  for (const f of files) body.append("files", f);
  const xhr = new XMLHttpRequest();
  xhr.open("POST", `${API}${path}`);
  xhr.withCredentials = true; // the API is another origin: without this the session and environment cookies are not sent, and the files land in the default environment
  xhr.upload.onprogress = (e) => onProgress({ sent: e.loaded, total, phase: "sending" });
  xhr.upload.onload = () => onProgress({ sent: total, total, phase: "reading" });
  xhr.onerror = () => reject(new Error("Could not reach the server. Is the API running?"));
  xhr.onload = () => {
    if (xhr.status === 401) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    let json: unknown = null;
    try { json = JSON.parse(xhr.responseText); } catch { /* not JSON, handled below */ }
    if (xhr.status >= 200 && xhr.status < 300 && json) resolve(json as T);
    else {
      const detail = (json as { detail?: unknown } | null)?.detail;
      reject(new Error(typeof detail === "string" ? detail : detail ? JSON.stringify(detail) : xhr.statusText || "Upload failed"));
    }
  };
  xhr.send(body);
  return promise;
}
