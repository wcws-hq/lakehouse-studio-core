// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useFetch } from "@/components/admin/ui";

export type HomeFolder = { id: string; name: string; path: string };

/** The signed-in person's own home folder with its real id (`home-...`) and path, or null while it loads. Requests may keep using the alias `home`; comparisons need this id. */
export function useHomeFolder(): HomeFolder | null {
  return useFetch<HomeFolder>("/api/workspace/items/folder/home").data;
}
