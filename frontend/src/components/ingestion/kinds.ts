// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Braces, Cloud, Database, FolderSync, Table2, type LucideIcon } from "lucide-react";
import type { Hue } from "@/components/shell";
import type { Kind } from "./types";

/** Icon and accent hue of each pipeline kind, for the lists and headers that show a pipeline. */
export const KIND_ICON: Record<Kind, LucideIcon> = { upload: Table2, database: Database, rest: Braces, cloud: Cloud, folder: FolderSync };
export const KIND_HUE: Record<Kind, Hue> = { upload: "emerald", database: "blue", rest: "rose", cloud: "amber", folder: "violet" };
